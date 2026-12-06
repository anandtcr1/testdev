"""Generate sample images for trying out the service.

    mkdir -p samples && docker compose run --rm --no-deps -v "$PWD/samples:/out" backend python scripts/make_samples.py /out

Creates:
  dubai_utm.tif          GeoTIFF in UTM 40N over Dubai                      -> AE, method "metadata"
  uae_oman_border.tif    GeoTIFF straddling the UAE/Oman border (Al Ain)    -> AE + OM with coverage
  hatta_border.jp2       JPEG 2000 with georeferencing                      -> AE/OM, method "metadata"
  dubai_photo.jpg        JPEG with EXIF GPS (Burj Khalifa)                  -> AE, method "exif"
  screenshot.png         PNG without any metadata                          -> needs_review
"""

from __future__ import annotations

import io
import sys
from fractions import Fraction
from pathlib import Path

import numpy as np
import rasterio
import rasterio.shutil
from PIL import ExifTags
from PIL import Image as PILImage
from rasterio.crs import CRS
from rasterio.transform import from_bounds


def _texture(bands: int, h: int, w: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w]
    base = (np.sin(xx / 17.0) + np.cos(yy / 23.0)) * 40 + 120
    return np.stack([(base + rng.normal(0, 15, (h, w)) + i * 20).clip(0, 255) for i in range(bands)]).astype("uint8")


def geotiff(path: Path, bounds: tuple[float, float, float, float], crs: str, size: int = 512, seed: int = 1) -> None:
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=size,
        height=size,
        count=3,
        dtype="uint8",
        crs=CRS.from_string(crs),
        transform=from_bounds(*bounds, size, size),
        compress="deflate",
    ) as ds:
        ds.write(_texture(3, size, size, seed))


def _dms(value: float) -> tuple[Fraction, Fraction, Fraction]:
    value = abs(value)
    d = int(value)
    m = int((value - d) * 60)
    s = Fraction((value - d - m / 60) * 3600).limit_denominator(10000)
    return Fraction(d), Fraction(m), s


def photo_with_gps(path: Path, lat: float, lon: float) -> None:
    img = PILImage.fromarray(np.moveaxis(_texture(3, 480, 640, 7), 0, -1))
    exif = img.getexif()
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    gps[ExifTags.GPS.GPSLatitudeRef] = "N" if lat >= 0 else "S"
    gps[ExifTags.GPS.GPSLatitude] = _dms(lat)
    gps[ExifTags.GPS.GPSLongitudeRef] = "E" if lon >= 0 else "W"
    gps[ExifTags.GPS.GPSLongitude] = _dms(lon)
    img.save(path, format="JPEG", exif=exif.tobytes(), quality=85)


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    geotiff(out / "dubai_utm.tif", (320_000, 2_780_000, 335_000, 2_795_000), "EPSG:32640", seed=1)
    geotiff(out / "uae_oman_border.tif", (55.60, 24.10, 56.00, 24.40), "EPSG:4326", seed=2)

    tmp = out / ".hatta_tmp.tif"
    geotiff(tmp, (56.05, 24.75, 56.25, 24.90), "EPSG:4326", size=256, seed=3)
    rasterio.shutil.copy(tmp, out / "hatta_border.jp2", driver="JP2OpenJPEG")
    tmp.unlink()
    for aux in out.glob("*.aux.xml"):
        aux.unlink()

    photo_with_gps(out / "dubai_photo.jpg", 25.1972, 55.2744)
    buf = io.BytesIO()
    PILImage.fromarray(np.moveaxis(_texture(3, 400, 600, 9), 0, -1)).save(buf, format="PNG")
    (out / "screenshot.png").write_bytes(buf.getvalue())
    for p in sorted(out.iterdir()):
        print(f"{p.name:24s} {p.stat().st_size:>10,d} bytes")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "samples"))
