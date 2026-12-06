"""Browser-friendly PNG previews (browsers cannot display GeoTIFF/JP2)."""

from __future__ import annotations

import io
import warnings

import numpy as np
import rasterio
from PIL import Image as PILImage
from rasterio.enums import Resampling
from rasterio.errors import NotGeoreferencedWarning

MAX_PREVIEW_PX = 1024


def _stretch(band: np.ndarray, nodata: float | None) -> np.ndarray:
    data = band.astype("float64")
    mask = np.isfinite(data)
    if nodata is not None:
        mask &= data != nodata
    if not mask.any():
        return np.zeros(band.shape, dtype=np.uint8)
    lo, hi = np.percentile(data[mask], (2, 98))
    if hi <= lo:
        hi = lo + 1
    out = np.clip((data - lo) / (hi - lo) * 255.0, 0, 255)
    out[~mask] = 0
    return out.astype(np.uint8)


def _raster_preview(data: bytes) -> bytes:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", NotGeoreferencedWarning)
        with rasterio.MemoryFile(data) as mem, mem.open() as ds:
            scale = min(1.0, MAX_PREVIEW_PX / max(ds.width, ds.height))
            out_w, out_h = max(1, int(ds.width * scale)), max(1, int(ds.height * scale))
            bands = [1, 2, 3] if ds.count >= 3 else [1]
            arr = ds.read(bands, out_shape=(len(bands), out_h, out_w), resampling=Resampling.average)
            nodata = ds.nodata
    if arr.dtype == np.uint8:
        stretched = arr
    else:
        stretched = np.stack([_stretch(b, nodata) for b in arr])
    img = PILImage.fromarray(np.moveaxis(stretched, 0, -1) if len(bands) == 3 else stretched[0])
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _pillow_preview(data: bytes) -> bytes:
    with PILImage.open(io.BytesIO(data)) as img:
        img.thumbnail((MAX_PREVIEW_PX, MAX_PREVIEW_PX))
        if img.mode not in ("RGB", "RGBA", "L"):
            img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()


def make_preview(data: bytes, mime_type: str) -> bytes:
    """PNG preview, at most MAX_PREVIEW_PX on the long side."""
    if mime_type in ("image/tiff", "image/jp2", "application/vnd.nitf"):
        try:
            return _raster_preview(data)
        except Exception:  # noqa: BLE001 - fall back to Pillow for odd rasters
            return _pillow_preview(data)
    return _pillow_preview(data)
