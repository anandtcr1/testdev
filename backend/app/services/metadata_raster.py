"""Footprints of georeferenced rasters: map projections, RPC sensor models and GCPs.

The image and its sidecar files are placed side by side in GDAL's in-memory file system under
canonical names (app/ingest/sidecars.py), so GDAL itself finds world files, .aux.xml, .RPB and
_RPC.TXT. Then, in order of preference:

1. Map georeferencing: a geotransform with a coordinate system (GeoTIFF, JP2, world file with
   .prj or .aux.xml). Rotated (non-north-up) geotransforms are handled: the outline is mapped
   pixel by pixel. Confidence 0.97.
2. RPC sensor model (raw satellite scenes: in the TIFF/NITF, or .RPB/_RPC.TXT next to it).
   Used before (1) for NITF, whose corner coordinates are only approximate. The outline is
   projected to the ground at the model's mean height (HEIGHT_OFF), or onto a DEM when
   METADATA_DEM_PATH is set. Without a DEM, terrain above or below the mean height shifts the
   footprint sideways, by more the further off-nadir the scene was taken; details["shiftPer100mM"]
   says by how much. Confidence 0.9 (0.95 with a DEM).
3. Ground control points: GDAL's GCP transformer (polynomial fitted to all GCPs). Confidence 0.85.
4. A world file without any coordinate system: if its numbers look like degrees, WGS84 is
   assumed, at a confidence below the review threshold, so a person confirms it (0.5).

Raw scenes with an RPC model (2) are often padded to whole tiles with fill (Maxar: up to ~1000 pixels on the
right and bottom). Edge rows and columns that are zero in every band are left out of the
footprint (valid_window); details["validWindow"] gives the part used.
"""

from __future__ import annotations

import logging
import uuid
import warnings
from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from pyproj import CRS, Transformer
from rasterio.enums import Resampling
from rasterio.errors import NotGeoreferencedWarning, RasterioIOError
from rasterio.io import DatasetReader
from rasterio.rpc import RPC
from rasterio.transform import Affine, GCPTransformer, RPCTransformer
from shapely.geometry import Polygon

from app.ingest.sidecars import canonical_name
from app.models import LocationMethod
from app.services.footprint import edge_pixels, polygon_from_lonlat
from app.services.sensor_files import parse_imd, parse_prj, parse_rpb, parse_rpc_txt
from app.services.types import LocationCandidate

LOG = logging.getLogger(__name__)

CONFIDENCE_GEOTRANSFORM = 0.97
CONFIDENCE_RPC_DEM = 0.95
CONFIDENCE_RPC = 0.9
CONFIDENCE_GCPS = 0.85
CONFIDENCE_ASSUMED_WGS84 = 0.5

#: Sidecars GDAL reads itself when they sit next to the image.
_GDAL_SIDECARS = ("world", "aux", "rpb", "rpc", "imd", "xml")
WGS84 = CRS.from_epsg(4326)


@contextmanager
def open_raster(data: bytes, filename: str, sidecars: Mapping[str, bytes]) -> Iterator[DatasetReader]:
    """Open image bytes with GDAL, its sidecar files next to it in memory."""
    ext = Path(filename).suffix.lower() or ".img"
    dirname = f"sic-{uuid.uuid4().hex}"
    with ExitStack() as stack, warnings.catch_warnings():
        warnings.simplefilter("ignore", NotGeoreferencedWarning)
        for kind, content in sidecars.items():
            if kind in _GDAL_SIDECARS:
                stack.enter_context(rasterio.MemoryFile(content, dirname=dirname, filename=canonical_name(kind, ext)))
        mem = stack.enter_context(rasterio.MemoryFile(data, dirname=dirname, filename=f"image{ext}"))
        yield stack.enter_context(mem.open())


# ----------------------------------------------------------------------------- outlines


def _to_wgs84(xs: np.ndarray, ys: np.ndarray, crs: CRS) -> list[tuple[float, float]]:
    if not crs.equals(WGS84):
        tr = Transformer.from_crs(crs, WGS84, always_xy=True)
        xs, ys = tr.transform(xs, ys)
    return list(zip(np.asarray(xs, dtype=float).tolist(), np.asarray(ys, dtype=float).tolist(), strict=True))


def geotransform_outline(width: int, height: int, transform: Affine, crs: CRS) -> Polygon | None:
    pts = [transform @ p for p in edge_pixels(width, height)]
    return polygon_from_lonlat(_to_wgs84(np.array([p[0] for p in pts]), np.array([p[1] for p in pts]), crs))


def _rpc_options(rpc: RPC, dem_path: str | None) -> dict[str, str]:
    if not dem_path:
        return {}
    return {"RPC_DEM": dem_path, "RPC_DEMINTERPOLATION": "bilinear", "RPC_DEM_MISSING_VALUE": str(rpc.height_off)}


Window = tuple[int, int, int, int]  # col0, row0, col1, row1 (pixel edges)


def _window_edges(width: int, height: int, window: Window | None) -> tuple[list[float], list[float]]:
    col0, row0, col1, row1 = window or (0, 0, width, height)
    pts = edge_pixels(col1 - col0, row1 - row0)
    return [c + col0 for c, _ in pts], [r + row0 for _, r in pts]


def rpc_outline(
    rpc: RPC, width: int, height: int, dem_path: str | None = None, window: Window | None = None
) -> Polygon | None:
    """Footprint from an RPC model: on a DEM if given, else at the model's mean height."""
    cols, rows = _window_edges(width, height, window)
    with RPCTransformer(rpc, **_rpc_options(rpc, dem_path)) as tr:
        zs = [0.0 if dem_path else rpc.height_off] * len(rows)
        xs, ys = tr.xy(list(rows), list(cols), zs=zs, offset="ul")
    return polygon_from_lonlat(_to_wgs84(np.asarray(xs), np.asarray(ys), WGS84))


def rpc_parallax(rpc: RPC, width: int, height: int) -> float:
    """Horizontal ground shift (m) of the image centre per metre of terrain height."""
    with RPCTransformer(rpc) as tr:
        xs, ys = tr.xy([height / 2] * 2, [width / 2] * 2, zs=[rpc.height_off, rpc.height_off + 100.0], offset="ul")
    lon0, lat0, lon1, lat1 = float(xs[0]), float(ys[0]), float(xs[1]), float(ys[1])
    north = (lat1 - lat0) * 111_320.0
    east = (lon1 - lon0) * 111_320.0 * np.cos(np.radians(lat0))
    return float(np.hypot(north, east) / 100.0)


def gcp_outline(gcps: list[Any], gcp_crs: CRS, width: int, height: int, window: Window | None = None) -> Polygon | None:
    cols, rows = _window_edges(width, height, window)
    with GCPTransformer(gcps) as tr:
        xs, ys = tr.xy(list(rows), list(cols), offset="ul")
    return polygon_from_lonlat(_to_wgs84(np.asarray(xs), np.asarray(ys), gcp_crs))


def _looks_like_degrees(width: int, height: int, transform: Affine) -> bool:
    pts = [transform @ p for p in edge_pixels(width, height, samples=1)]
    return all(-180.0 <= x <= 180.0 and -90.0 <= y <= 90.0 for x, y in pts) and abs(transform.a) < 1.0


# ----------------------------------------------------------------------------- fill margins

#: Longest side of the decimated read used to find fill margins.
FILL_SCAN_PX = 1024
#: Blocks of the decimated read searched at full resolution on each side of a rough edge.
FILL_SLACK_BLOCKS = 6
#: Rows (or columns) of a full-resolution edge strip read at a time.
FILL_STRIP_CHUNK_PX = 4096


def _valid(a: np.ndarray, nodata: float | None) -> np.ndarray:
    """(bands, h, w) -> (h, w): pixel is not fill in at least one band."""
    fill = 0 if nodata is None else nodata
    return np.asarray((a != fill).any(axis=0))


def valid_window(ds: DatasetReader) -> Window | None:
    """The image without edge margins that are fill (0, or nodata) in every band, or None if none.

    A decimated read finds the margins roughly; if there are any, every pixel of a strip along
    each edge is then read to place it exactly. The strips must be full resolution: decimated
    JPEG 2000 reads come from reduced wavelet levels, whose blur spreads into the fill by up to
    a few hundred pixels. Only whole rows and columns at the edges are trimmed, so dark content
    inside the image is never touched. Margins thinner than one block of the decimated read
    (under 0.1 % of the image) go unnoticed when they are the only ones.
    """
    width, height = ds.width, ds.height
    f = max(1, -(-max(width, height) // FILL_SCAN_PX))
    shape = (ds.count, -(-height // f), -(-width // f))
    valid = _valid(ds.read(out_shape=shape, resampling=Resampling.nearest), ds.nodata)
    if valid.all() or not valid.any():
        return None
    rows, cols = np.flatnonzero(valid.any(axis=1)), np.flatnonzero(valid.any(axis=0))
    slack = FILL_SLACK_BLOCKS * f
    col0, col1 = cols[0] * f, min(width, (cols[-1] + 1) * f)
    row0, row1 = rows[0] * f, min(height, (rows[-1] + 1) * f)

    def hits(c0: int, c1: int, r0: int, r1: int, axis: int) -> np.ndarray:
        """Indices along `axis` (1: columns, 0: rows) of the strip that hold valid pixels."""
        found = np.zeros(c1 - c0 if axis == 1 else r1 - r0, dtype=bool)
        step = FILL_STRIP_CHUNK_PX
        for start in range(r0 if axis == 1 else c0, r1 if axis == 1 else c1, step):
            if axis == 1:
                win = ((start, min(start + step, r1)), (c0, c1))
            else:
                win = ((r0, r1), (start, min(start + step, c1)))
            found |= _valid(ds.read(window=win), ds.nodata).any(axis=1 - axis)
        return np.flatnonzero(found)

    c0, c1 = max(0, col0 - slack), min(width, col0 + slack)
    found = hits(c0, c1, 0, height, 1)
    col0 = c0 + int(found[0]) if found.size else c0
    c0, c1 = max(0, col1 - slack), min(width, col1 + slack)
    found = hits(c0, c1, 0, height, 1)
    col1 = c0 + int(found[-1]) + 1 if found.size else c1
    r0, r1 = max(0, row0 - slack), min(height, row0 + slack)
    found = hits(col0, col1, r0, r1, 0)
    row0 = r0 + int(found[0]) if found.size else r0
    r0, r1 = max(0, row1 - slack), min(height, row1 + slack)
    found = hits(col0, col1, r0, r1, 0)
    row1 = r0 + int(found[-1]) + 1 if found.size else r1
    if (col0, row0, col1, row1) == (0, 0, width, height):
        return None
    return int(col0), int(row0), int(col1), int(row1)  # plain ints: stored as JSON


# ----------------------------------------------------------------------------- reader


def _sidecar_rpc(sidecars: Mapping[str, bytes]) -> RPC | None:
    if "rpb" in sidecars:
        return parse_rpb(sidecars["rpb"].decode("utf-8", "replace"))
    if "rpc" in sidecars:
        return parse_rpc_txt(sidecars["rpc"].decode("utf-8", "replace"))
    return None


def _sensor_details(ds: DatasetReader, sidecars: Mapping[str, bytes]) -> dict[str, Any]:
    """Acquisition details: from the .IMD sidecar, else from NITF headers."""
    if "imd" in sidecars:
        return parse_imd(sidecars["imd"].decode("utf-8", "replace"))
    out: dict[str, Any] = {}
    tags = ds.tags()
    if tags.get("NITF_IDATIM"):
        out["acquired"] = tags["NITF_IDATIM"]
    try:
        # USE00A: ANGLE_TO_NORTH(3) MEAN_GSD(5) -(1) DYNAMIC_RANGE(5) -(3) -(1) -(3) OBL_ANG(5) ...
        obliquity = float(ds.tags(ns="TRE").get("USE00A", "")[21:26]) if ds.driver == "NITF" else None
    except (ValueError, TypeError):
        obliquity = None
    if obliquity is not None and 0 <= obliquity <= 90:
        out["obliquityDeg"] = obliquity
    return out


def raster_footprint(
    data: bytes,
    sidecars: Mapping[str, bytes] | None = None,
    filename: str = "image.tif",
    dem_path: str | None = None,
) -> LocationCandidate | None:
    """Footprint of a georeferenced raster, or None if it has no usable georeferencing."""
    sidecars = sidecars or {}
    try:
        with open_raster(data, filename, sidecars) as ds:
            return _locate(ds, sidecars, dem_path)
    except RasterioIOError as exc:
        LOG.info("GDAL could not read %s: %s", filename, exc)
        return None


def _locate(ds: DatasetReader, sidecars: Mapping[str, bytes], dem_path: str | None) -> LocationCandidate | None:
    width, height = ds.width, ds.height
    details: dict[str, Any] = {"driver": ds.driver, "width": width, "height": height}
    sensor = _sensor_details(ds, sidecars)
    if sensor:
        details["sensor"] = sensor
    has_transform = not ds.transform.is_identity
    crs: CRS | None = CRS.from_wkt(ds.crs.to_wkt()) if ds.crs is not None else None
    if crs is None and has_transform and "prj" in sidecars:
        crs = parse_prj(sidecars["prj"].decode("utf-8", "replace"))
        details["crsFrom"] = "prj"
    rpc = ds.rpcs or _sidecar_rpc(sidecars)

    def done(poly: Polygon | None, georef: str, confidence: float, label: str) -> LocationCandidate | None:
        if poly is None:
            return None
        details["georef"] = georef
        return LocationCandidate(poly, confidence, LocationMethod.METADATA, label=label, details=details)

    rotated = has_transform and (ds.transform.b != 0 or ds.transform.d != 0)
    if crs is not None and has_transform and not (rpc is not None and ds.driver == "NITF"):
        details["sourceCrs"] = crs.to_string()
        details["rotated"] = rotated
        poly = geotransform_outline(width, height, ds.transform, crs)
        return done(poly, "geotransform", CONFIDENCE_GEOTRANSFORM, f"geotransform ({details['sourceCrs']})")

    window = valid_window(ds) if rpc is not None else None
    if window is not None:
        details["validWindow"] = list(window)

    if rpc is not None:
        poly = rpc_outline(rpc, width, height, dem_path, window)
        if poly is not None:
            details["heightM"] = None if dem_path else rpc.height_off
            details["dem"] = bool(dem_path)
            if not dem_path:
                shift = rpc_parallax(rpc, width, height) * 100.0
                details["shiftPer100mM"] = round(shift, 1)
                label = (
                    f"RPC sensor model at {rpc.height_off:.0f} m; terrain 100 m higher or lower moves it ~{shift:.0f} m"
                )
                return done(poly, "rpc", CONFIDENCE_RPC, label)
            return done(poly, "rpc", CONFIDENCE_RPC_DEM, "RPC sensor model on the DEM")

    gcps, gcp_crs = ds.gcps
    if gcps and gcp_crs is not None:
        crs_g = CRS.from_wkt(gcp_crs.to_wkt())
        details["sourceCrs"] = crs_g.to_string()
        details["gcpCount"] = len(gcps)
        return done(gcp_outline(gcps, crs_g, width, height), "gcps", CONFIDENCE_GCPS, f"{len(gcps)} GCPs")

    if has_transform and crs is None and _looks_like_degrees(width, height, ds.transform):
        details["sourceCrs"] = "EPSG:4326"
        details["assumedCrs"] = True
        poly = geotransform_outline(width, height, ds.transform, WGS84)
        return done(
            poly, "world-file", CONFIDENCE_ASSUMED_WGS84, "world file without a coordinate system; WGS84 assumed"
        )
    if has_transform and crs is None:
        LOG.info("World file without a coordinate system and not in degrees; add a .prj file")
    return None
