"""Write one image in the georeferencing forms the metadata step must read.

Every writer takes pixels plus the exact georeferencing they were made with, and returns the
file names it wrote (image first). No network access: the unit tests use these directly.
"""

from __future__ import annotations

import io
import math
from pathlib import Path

import numpy as np
import rasterio
import rasterio.shutil
from PIL import Image as PILImage
from pyproj import CRS
from rasterio.control import GroundControlPoint
from rasterio.rpc import RPC
from rasterio.transform import Affine
from rasterio.warp import Resampling, reproject

# ----------------------------------------------------------------------------- RPC text files


def rpb_text(rpc: RPC) -> str:
    """The model as a Maxar .RPB file."""
    scalars = [
        ("lineOffset", rpc.line_off), ("sampOffset", rpc.samp_off), ("latOffset", rpc.lat_off),
        ("longOffset", rpc.long_off), ("heightOffset", rpc.height_off), ("lineScale", rpc.line_scale),
        ("sampScale", rpc.samp_scale), ("latScale", rpc.lat_scale), ("longScale", rpc.long_scale),
        ("heightScale", rpc.height_scale),
    ]  # fmt: skip
    lines = ['satId = "WV03";', 'bandId = "P";', 'SpecId = "RPC00B";', "BEGIN_GROUP = IMAGE", "\terrBias = -1.0;"]
    lines += [f"\t{k} = {v:+.10E};" for k, v in scalars]
    for key, coeffs in (
        ("lineNumCoef", rpc.line_num_coeff), ("lineDenCoef", rpc.line_den_coeff),
        ("sampNumCoef", rpc.samp_num_coeff), ("sampDenCoef", rpc.samp_den_coeff),
    ):  # fmt: skip
        lines.append(f"\t{key} = (\n" + ",\n".join(f"\t\t\t{c:+.10E}" for c in coeffs) + ");")
    return "\n".join([*lines, "END_GROUP = IMAGE", "END;", ""])


def rpc_txt(rpc: RPC) -> str:
    """The model as a "_RPC.TXT" file."""
    out = [
        f"LINE_OFF: {rpc.line_off} pixels", f"SAMP_OFF: {rpc.samp_off} pixels", f"LAT_OFF: {rpc.lat_off} degrees",
        f"LONG_OFF: {rpc.long_off} degrees", f"HEIGHT_OFF: {rpc.height_off} meters",
        f"LINE_SCALE: {rpc.line_scale} pixels", f"SAMP_SCALE: {rpc.samp_scale} pixels",
        f"LAT_SCALE: {rpc.lat_scale} degrees", f"LONG_SCALE: {rpc.long_scale} degrees",
        f"HEIGHT_SCALE: {rpc.height_scale} meters",
    ]  # fmt: skip
    for key, coeffs in (
        ("LINE_NUM_COEFF", rpc.line_num_coeff), ("LINE_DEN_COEFF", rpc.line_den_coeff),
        ("SAMP_NUM_COEFF", rpc.samp_num_coeff), ("SAMP_DEN_COEFF", rpc.samp_den_coeff),
    ):  # fmt: skip
        out += [f"{key}_{i}: {c:+.10E}" for i, c in enumerate(coeffs, start=1)]
    return "\n".join(out) + "\n"


def shifted_rpc(rpc: RPC, col_off: int, row_off: int) -> RPC:
    """The model of a crop starting at (col_off, row_off)."""
    return RPC(
        height_off=rpc.height_off, height_scale=rpc.height_scale, lat_off=rpc.lat_off, lat_scale=rpc.lat_scale,
        long_off=rpc.long_off, long_scale=rpc.long_scale, line_off=rpc.line_off - row_off,
        line_scale=rpc.line_scale, samp_off=rpc.samp_off - col_off, samp_scale=rpc.samp_scale,
        line_num_coeff=list(rpc.line_num_coeff), line_den_coeff=list(rpc.line_den_coeff),
        samp_num_coeff=list(rpc.samp_num_coeff), samp_den_coeff=list(rpc.samp_den_coeff),
    )  # fmt: skip


# ----------------------------------------------------------------------------- plain pixels


def _rgb(arr: np.ndarray) -> np.ndarray:
    """(bands, h, w) uint8 -> (h, w, 3) or (h, w) for Pillow."""
    return np.moveaxis(arr, 0, -1) if arr.shape[0] == 3 else arr[0]


def write_jpeg(path: Path, arr: np.ndarray, quality: int = 90) -> None:
    PILImage.fromarray(_rgb(arr)).save(path, format="JPEG", quality=quality)


def write_png(path: Path, arr: np.ndarray) -> None:
    PILImage.fromarray(_rgb(arr)).save(path, format="PNG", optimize=True)


def write_tiff(path: Path, arr: np.ndarray, **georef: object) -> None:
    """GeoTIFF (deflate); georef: crs=, transform=, gcps=(list, crs), rpcs=."""
    bands, height, width = arr.shape
    profile = {"driver": "GTiff", "width": width, "height": height, "count": bands, "dtype": "uint8",
               "compress": "deflate", "tiled": True}  # fmt: skip
    if "crs" in georef:
        profile.update(crs=georef["crs"], transform=georef["transform"])
    with rasterio.open(path, "w", **profile) as ds:
        ds.write(arr)
        if "gcps" in georef:
            ds.gcps = georef["gcps"]
        if "rpcs" in georef:
            ds.rpcs = georef["rpcs"]


def recentred_rpc(rpc: RPC, width: int, height: int) -> RPC:
    """The same model with integer line/sample offsets and scales at the image centre.

    NITF RPC00B stores LINE_OFF/SAMP_OFF/..._SCALE as unsigned integers, so the model of a crop
    beyond the original centre (negative offset) cannot be written as it is. The image side of an
    RPC is linear (line = P/Q * scale + off), so new values are exact: P' = (P*scale + (off-off')*Q) / scale'.
    """

    def refit(num: list[float], den: list[float], off: float, scale: float, size: int) -> tuple[list[float], int, int]:
        new_off, new_scale = size // 2, max(1, (size + 1) // 2)
        c = (off - new_off) / new_scale
        return [n * scale / new_scale + c * d for n, d in zip(num, den, strict=True)], new_off, new_scale

    line_num, line_off, line_scale = refit(
        list(rpc.line_num_coeff), list(rpc.line_den_coeff), rpc.line_off, rpc.line_scale, height
    )
    samp_num, samp_off, samp_scale = refit(
        list(rpc.samp_num_coeff), list(rpc.samp_den_coeff), rpc.samp_off, rpc.samp_scale, width
    )
    return RPC(
        height_off=rpc.height_off, height_scale=rpc.height_scale, lat_off=rpc.lat_off, lat_scale=rpc.lat_scale,
        long_off=rpc.long_off, long_scale=rpc.long_scale, line_off=line_off, line_scale=line_scale,
        samp_off=samp_off, samp_scale=samp_scale, line_num_coeff=line_num, line_den_coeff=list(rpc.line_den_coeff),
        samp_num_coeff=samp_num, samp_den_coeff=list(rpc.samp_den_coeff),
    )  # fmt: skip


def write_nitf(path: Path, arr: np.ndarray, rpc: RPC) -> None:
    """NITF with an RPC00B header (GDAL writes it only when copying, as gdal_translate does).

    The model is re-centred first (see recentred_rpc) so that any crop's model can be written.
    """
    bands, height, width = arr.shape
    with rasterio.MemoryFile() as mem:
        with mem.open(driver="GTiff", width=width, height=height, count=bands, dtype="uint8") as ds:
            ds.write(arr)
            ds.rpcs = recentred_rpc(rpc, width, height)
        rasterio.shutil.copy(mem.name, str(path), driver="NITF")


def world_file(transform: Affine) -> str:
    """ESRI world file: A D B E C F, with C/F the centre of the top-left pixel."""
    centre = transform * (0.5, 0.5)
    return (
        "\n".join(f"{v:.12f}" for v in (transform.a, transform.d, transform.b, transform.e, centre[0], centre[1]))
        + "\n"
    )


def aux_xml(transform: Affine, crs: CRS) -> str:
    gt = ", ".join(f"{v:.12f}" for v in transform.to_gdal())
    wkt = crs.to_wkt().replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return f"<PAMDataset>\n  <SRS>{wkt}</SRS>\n  <GeoTransform>{gt}</GeoTransform>\n</PAMDataset>\n"


# ----------------------------------------------------------------------------- rotation


def rotate_raster(arr: np.ndarray, transform: Affine, crs: CRS, angle_deg: float) -> tuple[np.ndarray, Affine]:
    """The same ground, resampled into a raster whose rows run `angle_deg` clockwise from east.

    Returns pixels and a rotated geotransform (non-zero rotation terms): north is no longer up.
    """
    _, height, width = arr.shape
    a = math.radians(angle_deg)
    # new pixel -> old pixel: rotate about the old centre, size the new raster to fit
    new_w = math.ceil(abs(width * math.cos(a)) + abs(height * math.sin(a)))
    new_h = math.ceil(abs(width * math.sin(a)) + abs(height * math.cos(a)))
    to_old = (
        Affine.translation(width / 2, height / 2)
        * Affine.rotation(angle_deg)
        * Affine.translation(-new_w / 2, -new_h / 2)
    )
    new_transform = transform * to_old
    out = np.zeros((arr.shape[0], new_h, new_w), dtype=arr.dtype)
    reproject(arr, out, src_transform=transform, src_crs=crs, dst_transform=new_transform, dst_crs=crs,
              resampling=Resampling.bilinear, dst_nodata=0, src_nodata=None)  # fmt: skip
    return out, new_transform


def gcps_for(transform: Affine, width: int, height: int, n: int = 3) -> list[GroundControlPoint]:
    """An n x n grid of GCPs that reproduce `transform` exactly."""
    out: list[GroundControlPoint] = []
    for i in range(n):
        for j in range(n):
            col, row = width * j / (n - 1), height * i / (n - 1)
            x, y = transform * (col, row)
            out.append(GroundControlPoint(row=row, col=col, x=x, y=y))
    return out


def stretch_to_uint8(arr: np.ndarray, nodata: float | None = None) -> np.ndarray:
    """Per-band 2-98 % stretch to 8 bits (raw scenes are 11-16 bit)."""
    out = np.zeros(arr.shape, dtype=np.uint8)
    for b in range(arr.shape[0]):
        band = arr[b].astype("float64")
        mask = band != nodata if nodata is not None else np.isfinite(band)
        if not mask.any():
            continue
        lo, hi = np.percentile(band[mask], (2, 98))
        out[b] = np.clip((band - lo) / max(hi - lo, 1e-9) * 254 + 1, 1, 255).astype(np.uint8)
    return out


def jpeg_bytes(arr: np.ndarray) -> bytes:
    buf = io.BytesIO()
    PILImage.fromarray(_rgb(arr)).save(buf, format="JPEG", quality=90)
    return buf.getvalue()


# ----------------------------------------------------------------------------- drone photos

FULL_FRAME_DIAGONAL_MM = 43.2666


def _dms(value: float) -> tuple:
    from fractions import Fraction

    value = abs(value)
    deg = int(value)
    minutes_f = (value - deg) * 60
    minutes = int(minutes_f)
    seconds = round((minutes_f - minutes) * 60, 6)
    return (Fraction(deg), Fraction(minutes), Fraction(seconds).limit_denominator(1_000_000))


def drone_jpeg(
    pixels: np.ndarray | None,
    lat: float,
    lon: float,
    *,
    altitude: float,
    yaw: float,
    pitch: float,
    roll: float = 0.0,
    size: tuple[int, int] = (400, 300),
    focal35: float | None = 24.0,
    calibrated_px: float | None = None,
    prefix: str = "drone-dji",
    gps: bool = True,
    model: str = "FC-TEST",
) -> bytes:
    """A JPEG like a DJI photo: EXIF GPS + 35 mm focal length, XMP gimbal angles and altitude."""
    from PIL import ExifTags

    img = PILImage.new("RGB", size, (90, 120, 80)) if pixels is None else PILImage.fromarray(_rgb(pixels))
    exif = img.getexif()
    if gps:
        info = exif.get_ifd(ExifTags.IFD.GPSInfo)
        info[ExifTags.GPS.GPSLatitudeRef] = "N" if lat >= 0 else "S"
        info[ExifTags.GPS.GPSLatitude] = _dms(lat)
        info[ExifTags.GPS.GPSLongitudeRef] = "E" if lon >= 0 else "W"
        info[ExifTags.GPS.GPSLongitude] = _dms(lon)
    if focal35:
        exif.get_ifd(ExifTags.IFD.Exif)[ExifTags.Base.FocalLengthIn35mmFilm] = int(focal35)
    attrs = {
        "RelativeAltitude": f"{altitude:+.2f}",
        "GimbalYawDegree": f"{yaw:+.2f}",
        "GimbalPitchDegree": f"{pitch:+.2f}",
        "GimbalRollDegree": f"{roll:+.2f}",
    }
    if calibrated_px:
        attrs["CalibratedFocalLength"] = f"{calibrated_px:.6f}"
    body = "\n".join(f'   {prefix}:{k}="{v}"' for k, v in attrs.items())
    xmp = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        f'<rdf:Description rdf:about="DJI Meta Data" xmlns:tiff="http://ns.adobe.com/tiff/1.0/" '
        f'xmlns:{prefix}="http://www.dji.com/drone-dji/1.0/" tiff:Make="DJI" tiff:Model="{model}"\n{body}>'
        "</rdf:Description></rdf:RDF></x:xmpmeta>"
    )
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90, exif=exif.tobytes(), xmp=xmp.encode())
    return buf.getvalue()


def without_metadata(jpeg: bytes) -> bytes:
    """The same picture with no EXIF or XMP (re-encoded)."""
    with PILImage.open(io.BytesIO(jpeg)) as img:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=90)
        return buf.getvalue()
