"""Decode an uploaded image into the 8-bit RGB array the visual step works on.

Any format GDAL reads (JPEG, PNG, GeoTIFF, JPEG 2000, NITF) is accepted; Pillow is the fallback.
Large images are read at reduced resolution (long side at most max_side pixels) straight from the
file, so a 2 GB scene is never decoded in full. The result keeps a record of that reduction so
ground resolutions can still be expressed per original pixel.

Bands: red, green and blue by colour interpretation when the file says so, otherwise bands 1-3;
a single band (panchromatic) is repeated. Values other than 8-bit are stretched so that the 98th
percentile becomes STRETCH_TARGET, which puts them in the range of a Sentinel-2 true-colour image.
All-zero pixels are taken as fill (collars of rotated or clipped images).
"""

from __future__ import annotations

import io
import logging
import warnings
from dataclasses import dataclass

import numpy as np

LOG = logging.getLogger(__name__)

STRETCH_TARGET = 220.0


@dataclass(frozen=True)
class RgbImage:
    """rgb: (H, W, 3) uint8; valid: (H, W) bool; scale: original pixels per pixel of rgb (>= 1)."""

    rgb: np.ndarray
    valid: np.ndarray
    scale: float
    original_width: int
    original_height: int


def _to_uint8(bands: np.ndarray) -> np.ndarray:
    """(3, H, W) of any numeric type -> uint8, stretched unless already 8-bit."""
    if bands.dtype == np.uint8:
        return bands
    x = bands.astype(np.float32)
    nonzero = x[(x > 0) & np.isfinite(x)]
    if nonzero.size == 0:
        return np.zeros(bands.shape, dtype=np.uint8)
    hi = float(np.percentile(nonzero, 98))
    if hi <= 0:
        return np.zeros(bands.shape, dtype=np.uint8)
    out = np.clip(np.nan_to_num(x) * (STRETCH_TARGET / hi), 0, 255)
    return out.astype(np.uint8)


def _rgb_band_indexes(colorinterp: tuple[object, ...], count: int) -> list[int]:
    names = [getattr(c, "name", str(c)).lower() for c in colorinterp]
    if all(n in names for n in ("red", "green", "blue")):
        return [names.index(n) + 1 for n in ("red", "green", "blue")]
    return [1, 2, 3] if count >= 3 else [1, 1, 1]


def _read_gdal(data: bytes, max_side: int) -> RgbImage:
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.errors import NotGeoreferencedWarning
    from rasterio.io import MemoryFile

    with MemoryFile(data) as mem:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", NotGeoreferencedWarning)  # expected: plain photos and screenshots
            ds = mem.open()
        with ds:
            w, h = ds.width, ds.height
            scale = max(1.0, max(w, h) / max_side)
            out_w, out_h = max(1, round(w / scale)), max(1, round(h / scale))
            idx = _rgb_band_indexes(ds.colorinterp, ds.count)
            with rasterio.Env(GDAL_PAM_ENABLED=False):
                bands = ds.read(idx, out_shape=(3, out_h, out_w), resampling=Resampling.average)
    rgb = _to_uint8(bands)
    valid = rgb.max(axis=0) > 0
    return RgbImage(np.ascontiguousarray(rgb.transpose(1, 2, 0)), valid, w / out_w, w, h)


def _read_pillow(data: bytes, max_side: int) -> RgbImage:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        w, h = im.size
        im.draft("RGB", (max_side, max_side))  # JPEG: decode at a reduced size directly
        rgb_im = im.convert("RGB")
        if max(rgb_im.size) > max_side:
            rgb_im.thumbnail((max_side, max_side), Image.Resampling.BOX)
        rgb = np.asarray(rgb_im, dtype=np.uint8)
    valid = rgb.max(axis=2) > 0
    return RgbImage(rgb, valid, w / rgb.shape[1], w, h)


def load_rgb(data: bytes, max_side: int) -> RgbImage | None:
    """The image as 8-bit RGB with long side <= max_side, or None if it cannot be decoded."""
    for reader in (_read_gdal, _read_pillow):
        try:
            return reader(data, max_side)
        except Exception as exc:  # noqa: BLE001 - try the next decoder; report below
            LOG.debug("%s could not read the image: %s", reader.__name__, exc)
    LOG.warning("Visual step: the image could not be decoded")
    return None
