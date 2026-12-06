"""Which countries does a footprint cover?

* Polygon footprint: intersect with every country polygon; coverage = area(intersection) /
  area(footprint), with geodesic areas (true ellipsoidal m², see app/services/borders.py), so the
  result is not distorted by lat/lon degrees. Coverages may sum to < 1 when part of the image
  is sea.
* Point (EXIF): the containing country, coverage 1.0. If the point is just offshore, the nearest
  country within POINT_COAST_TOLERANCE_M is used.
"""

from __future__ import annotations

from dataclasses import dataclass

from shapely.geometry.base import BaseGeometry
from sqlalchemy.orm import Session

from app.services.borders import borders, geodesic_area_m2

POINT_COAST_TOLERANCE_M = 25_000
MIN_COVERAGE = 0.001  # drop slivers caused by boundary generalisation (< 0.1 % of the footprint)


@dataclass(frozen=True)
class CountryCoverage:
    iso_a2: str | None
    iso_a3: str | None
    name: str
    coverage: float


def lookup_point(session: Session, geometry: BaseGeometry) -> list[CountryCoverage]:
    point = geometry if geometry.geom_type == "Point" else geometry.centroid
    border = borders(session, "countries").nearest(point, POINT_COAST_TOLERANCE_M)
    if border is None:
        return []
    a = border.attrs
    return [CountryCoverage(a["iso_a2"], a["iso_a3"], a["name"], 1.0)]


def lookup_countries(session: Session, geometry: BaseGeometry) -> list[CountryCoverage]:
    """Countries covered by `geometry` (EPSG:4326), largest coverage first."""
    if geometry.is_empty:
        return []
    if geometry.geom_type in ("Point", "MultiPoint"):
        return lookup_point(session, geometry.centroid)

    total = geodesic_area_m2(geometry)
    if total <= 0:  # degenerate polygon: treat like a point
        return lookup_point(session, geometry.centroid)
    result = []
    for border in borders(session, "countries").intersecting(geometry):
        coverage = geodesic_area_m2(border.geom.intersection(geometry)) / total
        if coverage >= MIN_COVERAGE:
            a = border.attrs
            result.append(CountryCoverage(a["iso_a2"], a["iso_a3"], a["name"], round(min(1.0, coverage), 4)))
    return sorted(result, key=lambda c: c.coverage, reverse=True)
