"""Text extraction with Tesseract, tuned for map screenshots.

Map labels are small, coloured and often rotated along roads, so the image is converted to
greyscale, upscaled when small, contrast-stretched, and read in "sparse text" mode
(--psm 11) at several rotations (default 0°, 90°, -90°). Words are grouped back into lines, and
each line keeps its centre in original-image pixels (used to place the screenshot's estimated
extent around the matched labels, see app/services/ocr.py).
"""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass

import pytesseract
from PIL import Image as PILImage
from PIL import ImageOps

LOG = logging.getLogger(__name__)

UPSCALE_BELOW_PX = 1600  # long side; smaller images are upscaled 2x
MAX_SIDE_PX = 3000  # larger images are downscaled first
MAX_PIXELS = 80_000_000  # skip OCR on huge rasters (no screenshot is this big)
DUPLICATE_PX = 40  # same text within this distance (original pixels) is the same label


@dataclass(frozen=True)
class TextLine:
    text: str
    confidence: float  # mean word confidence, 0-100
    rotation: int  # degrees the image was rotated for this pass
    x: float = 0.0  # line centre in original-image pixels
    y: float = 0.0


def unrotate(x: float, y: float, rotation: int, width: int, height: int) -> tuple[float, float]:
    """Map a point of an image rotated by PIL (`rotate(rotation, expand=True)`) back to the original.

    width/height are the original image's size. Only multiples of 90° are supported.
    """
    r = rotation % 360
    if r == 0:
        return x, y
    if r == 90:  # counter-clockwise: original (x, y) -> (y, W - x)
        return width - y, x
    if r == 270:  # clockwise: original (x, y) -> (H - y, x)
        return y, height - x
    if r == 180:
        return width - x, height - y
    raise ValueError(f"unsupported rotation {rotation}")


class TesseractEngine:
    """Reads text lines from image bytes."""

    def __init__(
        self,
        languages: str = "eng",
        rotations: tuple[int, ...] = (0, 90, -90),
        min_word_confidence: float = 60.0,
    ) -> None:
        self.languages = languages
        self.rotations = rotations
        self.min_word_confidence = min_word_confidence

    def _prepare(self, data: bytes) -> tuple[PILImage.Image, float] | None:
        """Greyscale, resized, contrast-stretched image plus its scale relative to the original."""
        with PILImage.open(io.BytesIO(data)) as img:
            if img.width * img.height > MAX_PIXELS:
                LOG.info("Image too large for OCR (%dx%d); skipping", img.width, img.height)
                return None
            img = ImageOps.exif_transpose(img).convert("L")
        original_width = img.width
        long_side = max(img.size)
        if long_side < UPSCALE_BELOW_PX:
            img = img.resize((img.width * 2, img.height * 2), PILImage.Resampling.LANCZOS)
        elif long_side > MAX_SIDE_PX:
            img.thumbnail((MAX_SIDE_PX, MAX_SIDE_PX), PILImage.Resampling.LANCZOS)
        return ImageOps.autocontrast(img), img.width / original_width

    def _read_pass(self, img: PILImage.Image, rotation: int, scale: float) -> list[TextLine]:
        width, height = img.size
        rotated = img.rotate(rotation, expand=True, fillcolor=255) if rotation else img
        data = pytesseract.image_to_data(
            rotated, lang=self.languages, config="--psm 11", output_type=pytesseract.Output.DICT
        )
        groups: dict[tuple[int, int, int], list[int]] = {}
        for i, word in enumerate(data["text"]):
            if word.strip() and float(data["conf"][i]) >= self.min_word_confidence:
                key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
                groups.setdefault(key, []).append(i)
        lines: list[TextLine] = []
        for idx in groups.values():
            left = min(data["left"][i] for i in idx)
            right = max(data["left"][i] + data["width"][i] for i in idx)
            top = min(data["top"][i] for i in idx)
            bottom = max(data["top"][i] + data["height"][i] for i in idx)
            x, y = unrotate((left + right) / 2, (top + bottom) / 2, rotation, width, height)
            lines.append(
                TextLine(
                    " ".join(data["text"][i].strip() for i in idx),
                    sum(float(data["conf"][i]) for i in idx) / len(idx),
                    rotation,
                    x / scale,
                    y / scale,
                )
            )
        return lines

    def read(self, data: bytes) -> list[TextLine]:
        """All text lines; a label read again in another rotation pass (same text, same place) is kept once."""
        prepared = self._prepare(data)
        if prepared is None:
            return []
        img, scale = prepared
        lines: list[TextLine] = []
        for rotation in self.rotations:
            for line in self._read_pass(img, rotation, scale):
                duplicate = any(
                    o.text.lower() == line.text.lower() and abs(o.x - line.x) + abs(o.y - line.y) < DUPLICATE_PX
                    for o in lines
                )
                if not duplicate:
                    lines.append(line)
        return lines
