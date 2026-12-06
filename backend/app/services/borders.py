"""Country and state/province borders in memory, with a spatial index (replaces PostGIS queries).

The Natural Earth tables (`countries`, `admin_regions`) are read once per process into Shapely
geometries with an STRtree index, so lookups work the same on SQLite, SQL Server and PostgreSQL.
Every lookup checks the tables' row count and highest id: when they change (load_countries.py
reloaded them), the index is rebuilt.

All measurements are geodesic on the WGS84 ellipsoid (pyproj.Geod), like PostGIS `geography`:
areas in m², distances in m.
"""

from __future__ import annotations

import logging
import math
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import shapely
from pyproj import Geod
from shapely import STRtree
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import nearest_points
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AdminRegion, Country

LOG = logging.getLogger(__name__)
GEOD = Geod(ellps="WGS84")
METERS_PER_DEGREE_LAT = 110_574.0  # the shortest degree of latitude (at the equator)


def geodesic_area_m2(geometry: BaseGeometry) -> float:
    """Area on the ellipsoid in m² (0 for points and lines)."""
    if geometry.is_empty or geometry.geom_type not in ("Polygon", "MultiPolygon", "GeometryCollection"):
        return 0.0
    area, _ = GEOD.geometry_area_perimeter(geometry)
    return abs(area)


def geodesic_distance_m(a: Point, b: Point) -> float:
    _, _, dist = GEOD.inv(a.x, a.y, b.x, b.y)
    return float(dist)


def bbox_longest_side_m(geometry: BaseGeometry) -> float:
    """Longest side of the bounding box in metres: max(west edge, north edge)."""
    minx, miny, maxx, maxy = geometry.bounds
    return max(
        geodesic_distance_m(Point(minx, miny), Point(minx, maxy)),
        geodesic_distance_m(Point(minx, maxy), Point(maxx, maxy)),
    )


def search_box(point: Point, radius_m: float) -> BaseGeometry:
    """A lon/lat box that contains every point within `radius_m` of `point`."""
    dlat = radius_m / METERS_PER_DEGREE_LAT
    cos_lat = math.cos(math.radians(min(89.0, abs(point.y) + dlat)))
    dlon = min(180.0, dlat / max(cos_lat, 1e-6))
    return shapely.box(point.x - dlon, point.y - dlat, point.x + dlon, point.y + dlat)


@dataclass(frozen=True)
class Border:
    """One country or region: its attributes and geometry."""

    attrs: dict[str, Any]
    geom: BaseGeometry


class BorderSet:
    """Borders of one table with an STRtree for candidate search."""

    def __init__(self, borders: Sequence[Border]) -> None:
        self.borders = list(borders)
        for b in self.borders:
            shapely.prepare(b.geom)
        self.tree = STRtree([b.geom for b in self.borders])

    def __len__(self) -> int:
        return len(self.borders)

    def intersecting(self, geometry: BaseGeometry) -> list[Border]:
        idx = self.tree.query(geometry, predicate="intersects")
        return [self.borders[i] for i in sorted(idx)]

    def nearest(self, point: Point, tolerance_m: float) -> Border | None:
        """The border containing `point`, else the closest one within `tolerance_m` (geodesic)."""
        best: tuple[float, Border] | None = None
        for i in self.tree.query(search_box(point, tolerance_m)):
            border = self.borders[i]
            if border.geom.contains(point) or border.geom.touches(point):
                return border
            nearest = nearest_points(border.geom, point)[0]
            dist = geodesic_distance_m(point, nearest)
            if dist <= tolerance_m and (best is None or dist < best[0]):
                best = (dist, border)
        return best[1] if best else None


class _Cache:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.sets: dict[str, tuple[tuple[int, int], BorderSet]] = {}


_CACHE = _Cache()

_COLUMNS = {
    "countries": (Country, ("iso_a2", "iso_a3", "name")),
    "admin_regions": (AdminRegion, ("iso_a2", "iso_3166_2", "name", "region_type", "country_name")),
}


def borders(session: Session, table: str) -> BorderSet:
    """The cached BorderSet for `countries` or `admin_regions`, rebuilt when the table changed."""
    model, columns = _COLUMNS[table]
    count, max_id = session.execute(select(func.count(model.id), func.max(model.id))).one()
    version = (int(count or 0), int(max_id or 0))
    cached = _CACHE.sets.get(table)
    if cached and cached[0] == version:
        return cached[1]
    with _CACHE.lock:
        cached = _CACHE.sets.get(table)
        if cached and cached[0] == version:
            return cached[1]
        rows = session.execute(select(model.geom, *(getattr(model, c) for c in columns))).all()
        built = BorderSet(
            [Border(dict(zip(columns, row[1:], strict=True)), row[0]) for row in rows if row[0] is not None]
        )
        _CACHE.sets[table] = (version, built)
        LOG.info("Loaded %d %s borders into memory", len(built), table)
        return built


def clear_cache() -> None:
    """Forget the loaded borders (tests)."""
    with _CACHE.lock:
        _CACHE.sets.clear()
