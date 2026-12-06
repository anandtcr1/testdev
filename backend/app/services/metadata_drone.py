"""Ground footprint of a drone photo from its camera pose (DJI-style XMP + EXIF).

DJI drones, and others that use DJI's XMP namespace (Autel, for one), record in each photo:
  GPS position (EXIF), RelativeAltitude (metres above the take-off point),
  GimbalYawDegree (0 = north, clockwise), GimbalPitchDegree (-90 = straight down, 0 = horizon),
  GimbalRollDegree, and sometimes CalibratedFocalLength (pixels) and the optical centre.
The focal length otherwise comes from EXIF FocalLengthIn35mmFilm.

Camera model: a pinhole camera (lens distortion ignored) at the GPS position, RelativeAltitude
above flat ground. Each pixel's ray is rotated into north-east-down coordinates
(yaw, then pitch, then roll: the aerospace Z-Y-X order) and intersected with the ground.
Rays that point at or above the horizon, or hit the ground further than DRONE_MAX_RANGE_M away,
are cut off at that range, so an oblique photo's footprint is a bounded shape (details["clipped"]).

Accuracy depends mostly on the ground being flat and at take-off height: a field 10 m lower than
the take-off point makes the footprint about 10/RelativeAltitude larger, and shifts it for
oblique photos. Without gimbal angles or focal length, only the GPS point is used.
"""

from __future__ import annotations

import io
import logging
import math
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass

import numpy as np
from PIL import ExifTags
from PIL import Image as PILImage
from shapely.geometry import Polygon

from app.models import LocationMethod
from app.services.footprint import edge_pixels, offset_lonlat, polygon_from_lonlat
from app.services.types import LocationCandidate

LOG = logging.getLogger(__name__)

DJI_NS = "http://www.dji.com/drone-dji/1.0/"
TIFF_NS = "http://ns.adobe.com/tiff/1.0/"
FULL_FRAME_DIAGONAL_MM = 43.2666  # 36 x 24 mm
MIN_ALTITUDE_M = 2.0
CONFIDENCE_NADIR = 0.9  # pitch within 10° of straight down
CONFIDENCE_OBLIQUE = 0.85
CONFIDENCE_CLIPPED = 0.7  # part of the view reaches the horizon or past DRONE_MAX_RANGE_M
NADIR_LIMIT_DEG = -80.0


@dataclass(frozen=True)
class DronePose:
    """Where the camera was and where it pointed."""

    lat: float
    lon: float
    altitude_m: float  # above the take-off point, used as height above the ground
    yaw_deg: float
    pitch_deg: float
    roll_deg: float
    focal_px: float
    cx: float
    cy: float
    width: int
    height: int
    camera: str = ""
    focal_source: str = ""


# ----------------------------------------------------------------------------- reading

def read_xmp(data: bytes) -> dict[str, str]:
    """DJI-namespace XMP values ({"RelativeAltitude": "+62.40", ...}) plus tiff:Make/Model."""
    start, end = data.find(b"<x:xmpmeta"), data.find(b"</x:xmpmeta>")
    if start < 0 or end < 0:
        return {}
    try:
        root = ET.fromstring(data[start : end + len(b"</x:xmpmeta>")])
    except ET.ParseError:
        return {}
    out: dict[str, str] = {}
    for el in root.iter():
        for key, value in el.attrib.items():
            for ns, prefix in ((DJI_NS, ""), (TIFF_NS, "tiff:")):
                if key.startswith(f"{{{ns}}}"):
                    out[prefix + key[len(ns) + 2 :]] = value
        for ns, prefix in ((DJI_NS, ""), (TIFF_NS, "tiff:")):
            if el.tag.startswith(f"{{{ns}}}") and el.text and el.text.strip():
                out[prefix + el.tag[len(ns) + 2 :]] = el.text.strip()
    return out


def _number(values: dict[str, str], *keys: str) -> float | None:
    for key in keys:
        raw = values.get(key)
        if raw is None:
            continue
        match = re.match(r"\s*([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", raw)
        if match:
            value = float(match.group(1))
            if math.isfinite(value):
                return value
    return None


def _exif_focal_35mm(img: PILImage.Image) -> float | None:
    exif = img.getexif().get_ifd(ExifTags.IFD.Exif)
    value = exif.get(ExifTags.Base.FocalLengthIn35mmFilm)
    try:
        return float(value) if value else None
    except (TypeError, ValueError):
        return None


def read_pose(data: bytes, gps: tuple[float, float] | None) -> DronePose | None:
    """The camera pose of a drone photo, or None if the photo lacks the needed tags.

    gps: (lat, lon) from EXIF, if any; the XMP GpsLatitude/GpsLongitude is used otherwise.
    """
    xmp = read_xmp(data)
    if not xmp:
        return None
    altitude = _number(xmp, "RelativeAltitude")
    pitch = _number(xmp, "GimbalPitchDegree")
    yaw = _number(xmp, "GimbalYawDegree")
    roll = _number(xmp, "GimbalRollDegree") or 0.0
    if gps is None:
        lat, lon = _number(xmp, "GpsLatitude", "Latitude"), _number(xmp, "GpsLongitude", "GpsLongtitude", "Longitude")
        gps = (lat, lon) if lat is not None and lon is not None else None
    if gps is None or altitude is None or pitch is None or yaw is None:
        return None
    if altitude < MIN_ALTITUDE_M:
        LOG.info("Drone photo taken %.1f m above take-off; too low for a footprint", altitude)
        return None
    try:
        with PILImage.open(io.BytesIO(data)) as img:
            width, height = img.size
            focal35 = _exif_focal_35mm(img)
    except Exception:  # noqa: BLE001 - unreadable image: no pose
        return None
    focal = _number(xmp, "CalibratedFocalLength")
    source = "calibrated"
    if not focal or focal <= 0:
        if not focal35:
            LOG.info("Drone photo without a usable focal length; using the GPS point only")
            return None
        focal = focal35 / FULL_FRAME_DIAGONAL_MM * math.hypot(width, height)
        source = "35mm-equivalent"
    cx = _number(xmp, "CalibratedOpticalCenterX") or 0.0
    cy = _number(xmp, "CalibratedOpticalCenterY") or 0.0
    camera = " ".join(v for v in (xmp.get("tiff:Make"), xmp.get("tiff:Model")) if v)
    return DronePose(
        lat=gps[0],
        lon=gps[1],
        altitude_m=altitude,
        yaw_deg=yaw,
        pitch_deg=pitch,
        roll_deg=roll,
        focal_px=focal,
        cx=cx if 0 < cx < width else width / 2.0,
        cy=cy if 0 < cy < height else height / 2.0,
        width=width,
        height=height,
        camera=camera,
        focal_source=source,
    )


# ----------------------------------------------------------------------------- geometry

def rotation_ned(yaw_deg: float, pitch_deg: float, roll_deg: float) -> np.ndarray:
    """Body (forward, right, down) -> north-east-down, Z-Y-X order (yaw, pitch, roll)."""
    y, p, r = (math.radians(v) for v in (yaw_deg, pitch_deg, roll_deg))
    rz = np.array([[math.cos(y), -math.sin(y), 0], [math.sin(y), math.cos(y), 0], [0, 0, 1]])
    ry = np.array([[math.cos(p), 0, math.sin(p)], [0, 1, 0], [-math.sin(p), 0, math.cos(p)]])
    rx = np.array([[1, 0, 0], [0, math.cos(r), -math.sin(r)], [0, math.sin(r), math.cos(r)]])
    return rz @ ry @ rx


def ground_offsets(
    pose: DronePose, cols: np.ndarray, rows: np.ndarray, max_range_m: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """North/east ground offsets (m) from the camera for pixel positions, and a clipped mask."""
    x = (np.asarray(cols, dtype=float) - pose.cx) / pose.focal_px  # camera: right
    y = (np.asarray(rows, dtype=float) - pose.cy) / pose.focal_px  # camera: down
    body = np.stack([np.ones_like(x), x, y])  # forward = optical axis, right, down
    north, east, down = rotation_ned(pose.yaw_deg, pose.pitch_deg, pose.roll_deg) @ body
    horizontal = np.hypot(north, east)
    with np.errstate(divide="ignore", invalid="ignore"):
        scale = np.where(down > 1e-9, pose.altitude_m / down, np.inf)
    reach = scale * horizontal
    clipped = ~np.isfinite(scale) | (reach > max_range_m)
    with np.errstate(divide="ignore", invalid="ignore"):
        scale = np.where(clipped, max_range_m / np.maximum(horizontal, 1e-12), scale)
    return north * scale, east * scale, clipped


def project_pixels(
    pose: DronePose, cols: np.ndarray, rows: np.ndarray, max_range_m: float
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """WGS84 (lon, lat) of the ground seen at pixel positions, plus the clipped mask."""
    north, east, clipped = ground_offsets(pose, cols, rows, max_range_m)
    lons, lats = offset_lonlat(pose.lon, pose.lat, north, east)
    return lons, lats, clipped


def pose_footprint(pose: DronePose, max_range_m: float) -> tuple[Polygon | None, bool]:
    """The ground footprint polygon and whether any part of it was cut off at max_range_m."""
    cols, rows = (np.array(v) for v in zip(*edge_pixels(pose.width, pose.height), strict=True))
    lons, lats, clipped = project_pixels(pose, cols, rows, max_range_m)
    return polygon_from_lonlat(list(zip(lons.tolist(), lats.tolist(), strict=True))), bool(clipped.any())


def drone_footprint(
    data: bytes, gps: tuple[float, float] | None, max_range_m: float
) -> LocationCandidate | None:
    """A footprint candidate for a drone photo, or None if its camera pose is incomplete."""
    pose = read_pose(data, gps)
    if pose is None:
        return None
    poly, clipped = pose_footprint(pose, max_range_m)
    if poly is None:
        return None
    if clipped:
        confidence = CONFIDENCE_CLIPPED
    elif pose.pitch_deg <= NADIR_LIMIT_DEG:
        confidence = CONFIDENCE_NADIR
    else:
        confidence = CONFIDENCE_OBLIQUE
    label = (
        f"Drone camera footprint ({pose.camera or 'unknown camera'}, {pose.altitude_m:.0f} m above take-off, "
        f"gimbal pitch {pose.pitch_deg:.0f}°, yaw {pose.yaw_deg:.0f}°)"
    )
    details = {
        "georef": "drone-camera",
        "pose": {k: (round(v, 7) if isinstance(v, float) else v) for k, v in asdict(pose).items()},
        "clipped": clipped,
        "groundSampleM": round(pose.altitude_m / pose.focal_px, 4),
    }
    return LocationCandidate(poly, confidence, LocationMethod.EXIF, label=label, details=details)
