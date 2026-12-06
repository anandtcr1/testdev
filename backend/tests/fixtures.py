"""Generated test images (no binary fixtures in the repo) and an in-memory object store."""

from __future__ import annotations

import io
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO

import numpy as np
import rasterio
import rasterio.shutil
from PIL import ExifTags
from PIL import Image as PILImage
from rasterio.control import GroundControlPoint
from rasterio.crs import CRS
from rasterio.transform import from_bounds

from testset.writers import drone_jpeg, rpb_text, rpc_txt  # noqa: F401 - re-exported for tests

if TYPE_CHECKING:
    from rasterio.rpc import RPC

# Synthetic test "countries" (boxes) sharing a border at lon 56°E – roughly where the UAE meets Oman.
TEST_COUNTRIES = [
    ("AE", "ARE", "United Arab Emirates", "POLYGON((54 23, 56 23, 56 26, 54 26, 54 23))"),
    ("OM", "OMN", "Oman", "POLYGON((56 23, 58 23, 58 26, 56 26, 56 23))"),
]
# Synthetic states (admin_regions): Dubai covers the eastern half of the AE box.
TEST_REGIONS = [
    ("AE", "AE-DU", "Dubai", "Emirate", "United Arab Emirates", "POLYGON((55 23, 56 23, 56 26, 55 26, 55 23))"),
    ("AE", "AE-AZ", "Abu Dhabi", "Emirate", "United Arab Emirates", "POLYGON((54 23, 55 23, 55 26, 54 26, 54 23))"),
]
DUBAI = (55.27, 25.20)  # lon, lat


def geotiff_bytes(
    bounds: tuple[float, float, float, float],
    crs: str = "EPSG:4326",
    size: tuple[int, int] = (64, 64),
    bands: int = 3,
    dtype: str = "uint8",
) -> bytes:
    width, height = size
    data = (np.random.default_rng(42).random((bands, height, width)) * 200).astype(dtype)
    with rasterio.MemoryFile() as mem:
        with mem.open(
            driver="GTiff",
            width=width,
            height=height,
            count=bands,
            dtype=dtype,
            crs=CRS.from_string(crs),
            transform=from_bounds(*bounds, width, height),
        ) as ds:
            ds.write(data)
        return mem.read()


def gcp_geotiff_bytes(bounds: tuple[float, float, float, float], size: tuple[int, int] = (64, 64)) -> bytes:
    w, s, e, n = bounds
    width, height = size
    gcps = [
        GroundControlPoint(row=0, col=0, x=w, y=n),
        GroundControlPoint(row=0, col=width, x=e, y=n),
        GroundControlPoint(row=height, col=width, x=e, y=s),
        GroundControlPoint(row=height, col=0, x=w, y=s),
    ]
    with rasterio.MemoryFile() as mem:
        with mem.open(driver="GTiff", width=width, height=height, count=1, dtype="uint8") as ds:
            ds.write(np.zeros((1, height, width), dtype="uint8"))
            ds.gcps = (gcps, CRS.from_epsg(4326))
        return mem.read()


def plain_tiff_bytes(size: tuple[int, int] = (32, 32)) -> bytes:
    buf = io.BytesIO()
    PILImage.new("RGB", size, (10, 120, 30)).save(buf, format="TIFF")
    return buf.getvalue()


def _dms(value: float) -> tuple[Fraction, Fraction, Fraction]:
    value = abs(value)
    deg = int(value)
    minutes_f = (value - deg) * 60
    minutes = int(minutes_f)
    seconds = round((minutes_f - minutes) * 60, 4)
    return (Fraction(deg), Fraction(minutes), Fraction(seconds).limit_denominator(10000))


def image_with_gps_bytes(lat: float, lon: float, fmt: str = "JPEG") -> bytes:
    img = PILImage.new("RGB", (32, 32), (200, 180, 120))
    exif = img.getexif()
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    gps[ExifTags.GPS.GPSLatitudeRef] = "N" if lat >= 0 else "S"
    gps[ExifTags.GPS.GPSLatitude] = _dms(lat)
    gps[ExifTags.GPS.GPSLongitudeRef] = "E" if lon >= 0 else "W"
    gps[ExifTags.GPS.GPSLongitude] = _dms(lon)
    buf = io.BytesIO()
    img.save(buf, format=fmt, exif=exif.tobytes())  # bytes: PNG writer skips an Exif object with an empty main IFD
    return buf.getvalue()


def plain_image_bytes(fmt: str = "PNG", color: tuple[int, int, int] = (1, 2, 3)) -> bytes:
    buf = io.BytesIO()
    PILImage.new("RGB", (16, 16), color).save(buf, format=fmt)
    return buf.getvalue()


def write(path: Path, data: bytes) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


class InMemoryStorage:
    """ObjectStorage implementation for tests."""

    def __init__(self) -> None:
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.puts = 0

    def ensure_bucket(self) -> None:
        return None

    def exists(self, key: str) -> bool:
        return key in self.objects

    def put_file(self, path: Path, key: str, content_type: str) -> None:
        self.put_bytes(Path(path).read_bytes(), key, content_type)

    def put_bytes(self, data: bytes, key: str, content_type: str) -> None:
        self.objects[key] = (data, content_type)
        self.puts += 1

    def get_bytes(self, key: str) -> bytes:
        return self.objects[key][0]

    def open_stream(self, key: str) -> BinaryIO:
        return io.BytesIO(self.objects[key][0])

    def presigned_url(self, key: str, expires_seconds: int = 3600, filename: str | None = None) -> str:
        return f"http://storage.test/{key}?expires={expires_seconds}"

    def ping(self) -> None:
        return None


# --------------------------------------------------------------------------- sensor models

def linear_rpc(
    bounds: tuple[float, float, float, float] = (55.0, 25.0, 56.0, 26.0),
    size: tuple[int, int] = (100, 80),
    height_off: float = 30.0,
    lean: float = 0.0,
) -> RPC:
    """An RPC model whose image covers `bounds` exactly at height_off, north up.

    lean: sample shift (in normalised units) per normalised height, i.e. a sideways-looking
    sensor: the footprint moves east as the height increases.
    """
    from rasterio.rpc import RPC

    w, s, e, n = bounds
    width, height = size
    zero = [0.0] * 20
    line_num, samp_num = zero.copy(), zero.copy()
    line_num[2] = -1.0  # line grows southwards (coefficient order: 1, L(on), P(lat), H, ...)
    samp_num[1] = 1.0  # sample grows eastwards
    samp_num[3] = -lean
    den = [1.0] + [0.0] * 19
    return RPC(
        height_off=height_off,
        height_scale=500.0,
        lat_off=(s + n) / 2,
        lat_scale=n - s,
        long_off=(w + e) / 2,
        long_scale=e - w,
        # RPC line/sample numbers refer to pixel centres: line -0.5 is the image's top edge.
        # (NITF stores offsets and scales as whole numbers: use odd sizes for NITF.)
        line_off=height / 2 - 0.5,
        line_scale=height,
        samp_off=width / 2 - 0.5,
        samp_scale=width,
        line_num_coeff=line_num,
        line_den_coeff=den,
        samp_num_coeff=samp_num,
        samp_den_coeff=den,
    )


def rpc_tiff_bytes(
    rpc: RPC | None, size: tuple[int, int] = (100, 80), driver: str = "GTiff", pixels: np.ndarray | None = None
) -> bytes:
    """A raster with an embedded RPC model (or none). NITF is made by copying a GeoTIFF, as
    gdal_translate does: GDAL writes the RPC00B header only when copying."""
    width, height = size
    arr = pixels if pixels is not None else np.full((1, height, width), 90, dtype="uint8")
    with rasterio.MemoryFile() as mem:
        with mem.open(driver="GTiff", width=width, height=height, count=arr.shape[0], dtype="uint8") as ds:
            ds.write(arr)
            if rpc is not None:
                ds.rpcs = rpc
        if driver == "GTiff":
            return mem.read()
        with rasterio.MemoryFile(ext=".ntf") as out:
            rasterio.shutil.copy(mem.name, out.name, driver=driver)
            return out.read()


# --------------------------------------------------------------------------- drone photos

def drone_jpeg_bytes(
    lat: float,
    lon: float,
    *,
    altitude: float = 100.0,
    yaw: float = 0.0,
    pitch: float = -90.0,
    roll: float = 0.0,
    size: tuple[int, int] = (400, 300),
    focal35: float | None = 24.0,
    calibrated_px: float | None = None,
    prefix: str = "drone-dji",
    gps: bool = True,
) -> bytes:
    """A JPEG like a DJI photo (testset/writers.py)."""
    return drone_jpeg(None, lat, lon, altitude=altitude, yaw=yaw, pitch=pitch, roll=roll, size=size,
                      focal35=focal35, calibrated_px=calibrated_px, prefix=prefix, gps=gps)  # fmt: skip
