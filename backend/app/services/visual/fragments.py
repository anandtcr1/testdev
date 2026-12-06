"""Cut a query image into fragments comparable with the pack's reference fragments.

The pack's fragments are 224 x 224 pixels of 10 m Sentinel-2 imagery (2.24 km on the ground). A
query image of unknown ground resolution is therefore resampled for each assumed resolution
(VISUAL_GSD_M) to 10 m per pixel, then cut into overlapping 224-pixel windows on a regular grid.
Windows that are mostly fill are skipped.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np

REFERENCE_GSD_M = 10.0
FRAGMENT_PX = 224
FRAGMENT_STEP = 112  # half a fragment: neighbouring windows overlap by half
MIN_VALID_FRACTION = 0.5
#: An 8-bit true-colour value v is given to the model as v / 510: Sentinel-2 true-colour (TCI)
#: images then match how Major TOM fed its imagery to DINOv2 (reflectance x 2.5).
INPUT_DIVISOR = 510.0


@dataclass(frozen=True)
class Resampled:
    """The query at the reference resolution.

    factor: pixels of rgb per pixel of the decoded image (decoded image x factor = rgb).
    """

    rgb: np.ndarray
    valid: np.ndarray
    factor: float


def to_reference_resolution(rgb: np.ndarray, valid: np.ndarray, gsd_m: float) -> Resampled | None:
    """Resample an image whose pixels are gsd_m metres to REFERENCE_GSD_M; None if under one fragment."""
    factor = gsd_m / REFERENCE_GSD_M
    h, w = rgb.shape[:2]
    out_w, out_h = round(w * factor), round(h * factor)
    if min(out_w, out_h) < FRAGMENT_PX:
        return None
    interp = cv2.INTER_AREA if factor < 1 else cv2.INTER_LINEAR
    out = cv2.resize(rgb, (out_w, out_h), interpolation=interp)
    mask = cv2.resize(valid.astype(np.uint8), (out_w, out_h), interpolation=cv2.INTER_NEAREST).astype(bool)
    return Resampled(out, mask, out_w / w)


def _positions(size: int, count: int) -> list[int]:
    if count <= 1:
        return [(size - FRAGMENT_PX) // 2]
    return [round(v) for v in np.linspace(0, size - FRAGMENT_PX, count)]


def grid(height: int, width: int, max_fragments: int) -> list[tuple[int, int]]:
    """Top-left (row, col) of each window: FRAGMENT_STEP apart, thinned to at most max_fragments."""
    rows = math.ceil((height - FRAGMENT_PX) / FRAGMENT_STEP) + 1
    cols = math.ceil((width - FRAGMENT_PX) / FRAGMENT_STEP) + 1
    if rows * cols > max_fragments:
        k = math.sqrt(max_fragments / (rows * cols))
        rows, cols = max(1, int(rows * k)), max(1, int(cols * k))
    return [(r, c) for r in _positions(height, rows) for c in _positions(width, cols)]


def cut(image: Resampled, max_fragments: int) -> tuple[list[np.ndarray], list[tuple[int, int]]]:
    """Model inputs (3, 224, 224) float32 and their top-left (row, col), mostly-fill windows skipped."""
    h, w = image.rgb.shape[:2]
    inputs, origins = [], []
    for r, c in grid(h, w, max_fragments):
        if image.valid[r : r + FRAGMENT_PX, c : c + FRAGMENT_PX].mean() < MIN_VALID_FRACTION:
            continue
        window = image.rgb[r : r + FRAGMENT_PX, c : c + FRAGMENT_PX]
        x = window.transpose(2, 0, 1).astype(np.float32) / INPUT_DIVISOR
        inputs.append(np.clip(x, 0.0, 1.0))
        origins.append((r, c))
    return inputs, origins
