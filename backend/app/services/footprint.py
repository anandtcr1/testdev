"""Geometry helpers shared by the metadata readers: image outlines and ground offsets.

All footprints are WGS84 (lon, lat) polygons. A footprint is computed by sampling points along
the image outline (EDGE_SAMPLES per edge), converting each to the ground and joining them, so
curved edges (map projections, sensor models) are followed closely.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence

import numpy as np
from pyproj import Geod
from shapely.geometry import Polygon
from shapely.validation import make_valid

LOG = logging.getLogger(__name__)

EDGE_SAMPLES = 16  # points per edge
GEOD = Geod(ellps="WGS84")


def edge_pixels(width: float, height: float, samples: int = EDGE_SAMPLES) -> list[tuple[float, float]]:
    """(col, row) pixel coordinates around the image outline, clockwise from the top-left corner.

    Coordinates are pixel *edges*: (0, 0) is the outer corner of the first pixel and
    (width, height) the outer corner of the last, matching GDAL's geotransform convention.
    """
    n = samples
    pts: list[tuple[float, float]] = []
    pts += [(width * i / n, 0.0) for i in range(n)]
    pts += [(float(width), height * i / n) for i in range(n)]
    pts += [(width * (n - i) / n, float(height)) for i in range(n)]
    pts += [(0.0, height * (n - i) / n) for i in range(n)]
    return pts


def polygon_from_lonlat(lonlat: Sequence[tuple[float, float]]) -> Polygon | None:
    """A valid polygon from outline points, or None if they are off the globe or degenerate."""
    if not lonlat or not all(
        math.isfinite(x) and math.isfinite(y) and -180.0 <= x <= 180.0 and -90.0 <= y <= 90.0 for x, y in lonlat
    ):
        LOG.warning("Footprint outside WGS84 bounds; ignoring it")
        return None
    poly = make_valid(Polygon(lonlat))
    if poly.geom_type != "Polygon":
        poly = poly.convex_hull
    if poly.is_empty or poly.geom_type != "Polygon" or poly.area == 0:
        return None
    return poly  # type: ignore[return-value]


def offset_lonlat(
    lon: float, lat: float, north_m: np.ndarray, east_m: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Points at the given north/east offsets (metres) from (lon, lat), along geodesics."""
    north = np.asarray(north_m, dtype="float64")
    east = np.asarray(east_m, dtype="float64")
    dist = np.hypot(north, east)
    az = np.degrees(np.arctan2(east, north))
    lons, lats, _ = GEOD.fwd(np.full_like(dist, lon), np.full_like(dist, lat), az, dist)
    return np.asarray(lons), np.asarray(lats)
