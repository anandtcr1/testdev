"""Step 1 – location from the image's own metadata, and from sidecar files stored with it.

Tried in order; the first that works wins:
1. Raster georeferencing (app/services/metadata_raster.py): GeoTIFF/JP2/NITF map coordinates,
   world files, .aux.xml, RPC sensor models (.RPB, _RPC.TXT), GCPs -> footprint, method "metadata".
2. Drone camera pose (app/services/metadata_drone.py): DJI-style XMP gimbal angles and altitude
   -> footprint on the ground, method "exif".
3. EXIF GPS tags -> a single point (the camera position), method "exif".
"""

from __future__ import annotations

import io
import logging
from typing import Any

import exifread
from PIL import ExifTags
from PIL import Image as PILImage
from shapely.geometry import Point

from app.config import get_settings
from app.models import LocationMethod
from app.services.metadata_drone import drone_footprint
from app.services.metadata_raster import raster_footprint
from app.services.types import ImageInput, LocationCandidate

LOG = logging.getLogger(__name__)

CONFIDENCE_EXIF = 0.9

RASTER_MIMES = {"image/tiff", "image/jp2", "application/vnd.nitf"}
#: Sidecars that georeference an image of any format (JPEG and PNG included).
GEOREF_SIDECARS = {"world", "aux", "rpb", "rpc"}


# ----------------------------------------------------------------------------- EXIF

def _dms_to_deg(dms: Any, ref: str) -> float:
    deg, minutes, seconds = (float(v) for v in dms)
    value = deg + minutes / 60.0 + seconds / 3600.0
    return -value if ref.upper() in ("S", "W") else value


def _gps_from_pillow(data: bytes) -> tuple[float, float] | None:
    try:
        with PILImage.open(io.BytesIO(data)) as img:
            gps = img.getexif().get_ifd(ExifTags.IFD.GPSInfo)
            if not gps and img.format == "PNG":
                # PNG eXIf chunks may follow the image data; Pillow reads them only after load().
                img.load()
                gps = img.getexif().get_ifd(ExifTags.IFD.GPSInfo)
    except Exception:  # noqa: BLE001 - unreadable/odd files just mean "no EXIF"
        return None
    if not gps or not all(k in gps for k in (1, 2, 3, 4)):
        return None
    try:
        lat = _dms_to_deg(gps[2], str(gps[1]))
        lon = _dms_to_deg(gps[4], str(gps[3]))
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    return lat, lon


def _gps_from_exifread(data: bytes) -> tuple[float, float] | None:
    try:
        tags = exifread.process_file(io.BytesIO(data), details=False)
    except Exception:  # noqa: BLE001
        return None
    try:
        lat_tag, lat_ref = tags["GPS GPSLatitude"], tags["GPS GPSLatitudeRef"]
        lon_tag, lon_ref = tags["GPS GPSLongitude"], tags["GPS GPSLongitudeRef"]
        lat = _dms_to_deg([float(r.num) / float(r.den) for r in lat_tag.values], str(lat_ref.values))
        lon = _dms_to_deg([float(r.num) / float(r.den) for r in lon_tag.values], str(lon_ref.values))
    except (KeyError, ZeroDivisionError, TypeError, ValueError, AttributeError):
        return None
    return lat, lon


def exif_gps(data: bytes) -> tuple[float, float] | None:
    """(lat, lon) from EXIF GPS tags (Pillow first, exifread as fallback), if plausible."""
    coords = _gps_from_pillow(data) or _gps_from_exifread(data)
    if coords is None:
        return None
    lat, lon = coords
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        LOG.info("Ignoring implausible EXIF GPS position %s,%s", lat, lon)
        return None
    return lat, lon


def exif_gps_point(data: bytes) -> LocationCandidate | None:
    """The EXIF GPS position as a point candidate."""
    coords = exif_gps(data)
    if coords is None:
        return None
    lat, lon = coords
    return LocationCandidate(
        Point(lon, lat), CONFIDENCE_EXIF, LocationMethod.EXIF, label="EXIF GPS position", details={"lat": lat, "lon": lon}
    )


# ----------------------------------------------------------------------------- step

class MetadataStep:
    """Pipeline step 1: raster georeferencing, then drone camera footprint, then EXIF GPS point."""

    name = "metadata"

    def locate(self, image: ImageInput) -> list[LocationCandidate]:
        settings = get_settings()
        if image.mime_type in RASTER_MIMES or GEOREF_SIDECARS & image.sidecars.keys():
            candidate = raster_footprint(
                image.data, image.sidecars, image.filename, settings.metadata_dem_path or None
            )
            if candidate is not None:
                return [candidate]
        gps = exif_gps(image.data)
        if image.mime_type in ("image/jpeg", "image/tiff"):
            candidate = drone_footprint(image.data, gps, settings.drone_max_range_m)
            if candidate is not None:
                return [candidate]
        if gps is None:
            return []
        point = exif_gps_point(image.data)
        return [point] if point is not None else []


__all__ = ["MetadataStep", "exif_gps", "exif_gps_point", "raster_footprint"]
