"""Location details for a located image: centre coordinates, address and place name.

Runs after the footprint and countries are known (pipeline.apply_location):

1. **Centre point** of the footprint (the point itself, or the polygon's centroid; a point inside
   the polygon if the centroid falls outside it).
2. **Offline layer (always):** country from `countries` and state/province from `admin_regions`
   (Natural Earth admin-1), from the in-memory border index.
3. **Detailed layer (when a geocoder is available):** Nominatim reverse geocoding adds district,
   city/town/village, suburb, road, postcode, ... It is asked only for as much detail as the
   location supports (see `detail_zoom`), so an approximate OCR area is not described down to a
   house number. If the service is disabled or unreachable, the offline layer is kept.

The address is a flat dict with camelCase keys (see ADDRESS_KEYS) plus `detail` (how fine the
description is) and `sources`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from shapely.geometry.base import BaseGeometry
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import LocationMethod
from app.services.borders import bbox_longest_side_m, borders
from app.services.country_lookup import POINT_COAST_TOLERANCE_M, lookup_point
from app.services.geocoder import GeocoderError, ReverseGeocoder

LOG = logging.getLogger(__name__)

# Nominatim address key -> our key, finest first.
ADDRESS_KEYS: dict[str, str] = {
    "house_number": "houseNumber",
    "road": "road",
    "hamlet": "hamlet",
    "neighbourhood": "neighbourhood",
    "quarter": "quarter",
    "suburb": "suburb",
    "city_district": "cityDistrict",
    "village": "village",
    "town": "town",
    "city": "city",
    "municipality": "municipality",
    "county": "county",
    "state_district": "district",
    "state": "state",
    "ISO3166-2-lvl4": "stateCode",
    "region": "region",
    "postcode": "postcode",
    "country": "country",
    "country_code": "countryCode",
}

# Nominatim reverse zoom -> the finest level it describes
DETAIL_FOR_ZOOM = {18: "building", 17: "street", 14: "suburb", 10: "city", 8: "county", 5: "state"}

@dataclass
class LocationDetails:
    latitude: float
    longitude: float
    place_name: str | None
    address: dict[str, Any] = field(default_factory=dict)


def center_point(geometry: BaseGeometry) -> BaseGeometry:
    """The point that represents the footprint."""
    if geometry.geom_type == "Point":
        return geometry
    centroid = geometry.centroid
    return centroid if geometry.contains(centroid) else geometry.representative_point()


def footprint_size_m(geometry: BaseGeometry) -> float:
    """Longest side of the footprint's bounding box, in metres."""
    if geometry.geom_type == "Point":
        return 0.0
    return bbox_longest_side_m(geometry)


def detail_zoom(method: LocationMethod, geometry: BaseGeometry, size_m: float) -> int:
    """How much detail the location supports, as a Nominatim reverse zoom level.

    * exact points (EXIF GPS, coordinates in a screenshot, a user's click) -> building (18)
    * OCR place-name areas: approximate, often 1-2 km off                  -> suburb/village (14)
    * raster footprints: by size: < 1.5 km street, < 8 km suburb, < 40 km city, < 200 km county,
      larger -> state
    """
    if geometry.geom_type == "Point":
        return 18
    if method is LocationMethod.OCR:
        return 14
    for limit_m, zoom in ((1_500, 17), (8_000, 14), (40_000, 10), (200_000, 8)):
        if size_m < limit_m:
            return zoom
    return 5


def offline_address(session: Session, point: BaseGeometry) -> dict[str, Any]:
    """Country and state/province from the Natural Earth tables."""
    address: dict[str, Any] = {}
    countries = lookup_point(session, point)
    if countries:
        address["country"] = countries[0].name
        if countries[0].iso_a2:
            address["countryCode"] = countries[0].iso_a2
    region = borders(session, "admin_regions").nearest(point, POINT_COAST_TOLERANCE_M)
    if region is not None:
        r = region.attrs
        address["state"] = r["name"]
        if r["iso_3166_2"]:
            address["stateCode"] = r["iso_3166_2"]
        if r["region_type"]:
            address["stateType"] = r["region_type"]
        if "countryCode" not in address and r["iso_a2"]:
            address["countryCode"] = r["iso_a2"]
    if address:
        address["sources"] = ["natural_earth"]
    return address


def merge_reverse(address: dict[str, Any], reverse_address: dict[str, str]) -> dict[str, Any]:
    """Overlay Nominatim's components (finer, usually better names) on the offline address."""
    merged = dict(address)
    if reverse_address.get("state") and reverse_address["state"] != address.get("state"):
        # a different state than the generalised offline boundaries: drop their code and type
        merged.pop("stateCode", None)
        merged.pop("stateType", None)
    for key, ours in ADDRESS_KEYS.items():
        value = reverse_address.get(key)
        if value:
            merged[ours] = value.upper() if ours == "countryCode" else value
    merged["sources"] = [*address.get("sources", []), "nominatim"]
    return merged


def compose_place_name(address: dict[str, Any]) -> str | None:
    """A readable name from the address when no geocoder display name is available."""
    parts = [address.get(k) for k in ("village", "town", "city", "district", "state", "country")]
    names = [p for p in dict.fromkeys(parts) if p]
    return ", ".join(names) or None


@lru_cache
def _default_reverse_geocoder() -> ReverseGeocoder:
    from app.services.ocr import _default_geocoder  # same client, cache and rate limit

    return _default_geocoder()


def describe_location(
    session: Session,
    geometry: BaseGeometry,
    method: LocationMethod,
    reverse_geocoder: ReverseGeocoder | None = None,
) -> LocationDetails:
    """Centre coordinates, address and place name for a footprint. Never raises for geocoder problems."""
    point = center_point(geometry)
    zoom = detail_zoom(method, geometry, footprint_size_m(geometry))
    address = offline_address(session, point)
    place_name: str | None = None

    settings = get_settings()
    if settings.geocoder_enabled and settings.geocoder_reverse_enabled:
        try:
            result = (reverse_geocoder or _default_reverse_geocoder()).reverse(point.y, point.x, zoom)
        except GeocoderError as exc:
            LOG.warning("Reverse geocoding failed at %.5f,%.5f: %s", point.y, point.x, exc)
            result = None
        if result is not None:
            address = merge_reverse(address, result.address)
            place_name = result.display_name

    if "nominatim" in address.get("sources", []):
        address["detail"] = DETAIL_FOR_ZOOM[zoom]
    elif address:
        address["detail"] = "state" if "state" in address else "country"
    return LocationDetails(
        latitude=round(point.y, 6),
        longitude=round(point.x, 6),
        place_name=place_name or compose_place_name(address),
        address=address,
    )
