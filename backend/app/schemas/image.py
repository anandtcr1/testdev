"""Image result schemas (the contract consumed by the World Map app)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, field_validator
from shapely.geometry import mapping

from app.auth.signing import signed_path
from app.models import Image, ImageSource, ImageStatus, LocationMethod
from app.schemas.common import CamelModel

GeoJSONGeometry = dict[str, Any]


class CountryCoverageOut(CamelModel):
    iso: str | None = Field(description="ISO 3166-1 alpha-2")
    iso3: str | None = Field(description="ISO 3166-1 alpha-3")
    name: str
    coverage: float = Field(ge=0, le=1, description="Share of the footprint inside this country")


class AddressOut(CamelModel):
    """Address of the footprint's centre, finest parts first. Every part is optional."""

    house_number: str | None = None
    road: str | None = None
    hamlet: str | None = None
    neighbourhood: str | None = None
    quarter: str | None = None
    suburb: str | None = None
    city_district: str | None = None
    village: str | None = None
    town: str | None = None
    city: str | None = None
    municipality: str | None = None
    county: str | None = Field(None, description="County / taluk / sub-district")
    district: str | None = Field(None, description="District (Nominatim state_district)")
    state: str | None = Field(None, description="State, province, emirate, ... (admin level 1)")
    state_code: str | None = Field(None, description="ISO 3166-2, e.g. IN-KL")
    state_type: str | None = Field(None, description="What the state is called there: State, Province, Emirate, ...")
    region: str | None = None
    postcode: str | None = None
    country: str | None = None
    country_code: str | None = Field(None, description="ISO 3166-1 alpha-2")
    detail: str | None = Field(
        None, description="Finest level the address describes: building, street, suburb, city, county, state or country"
    )
    sources: list[str] = Field(default_factory=list, description="natural_earth (offline) and/or nominatim")


class ImageResult(CamelModel):
    image_id: uuid.UUID
    source: ImageSource
    source_path: str | None
    original_filename: str
    status: ImageStatus
    method: LocationMethod | None
    confidence: float | None
    location_label: str | None = Field(description="What the location is based on, e.g. matched OCR labels")
    location_details: dict[str, Any] | None = Field(
        None,
        description="How the location was worked out: georeferencing type, source CRS, sensor details "
        "(offNadirDeg, cloudCover, acquired), drone camera pose, estimated error in metres (errorM)",
    )
    latitude: float | None = Field(description="Centre of the footprint, WGS84")
    longitude: float | None = Field(description="Centre of the footprint, WGS84")
    place_name: str | None = Field(description="Full readable name of the place at the centre")
    address: AddressOut | None
    countries: list[CountryCoverageOut]
    footprint: GeoJSONGeometry | None = Field(description="GeoJSON geometry, WGS84 (EPSG:4326)")
    duplicate_of: uuid.UUID | None
    error_message: str | None
    preview_url: str = Field(description="PNG preview; a signed link when login is enabled (use as <img src>)")
    file_url: str = Field(description="Original file download; signed when login is enabled")
    file_hash: str
    file_size: int
    mime_type: str
    sidecars: list[str] = Field(default_factory=list, description="Georeferencing files stored with the image")
    detected_at: datetime
    processed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ImageList(CamelModel):
    items: list[ImageResult]
    total: int
    page: int
    page_size: int


class UploadItem(CamelModel):
    filename: str
    accepted: bool
    image_id: uuid.UUID | None = None
    status: ImageStatus | None = None
    duplicate_of: uuid.UUID | None = None
    error: str | None = None


class UploadResponse(CamelModel):
    items: list[UploadItem]


class ConfirmRequest(CamelModel):
    geometry: GeoJSONGeometry = Field(
        description="GeoJSON Point, Polygon or MultiPolygon in WGS84 (lon, lat)",
        examples=[{"type": "Point", "coordinates": [55.27, 25.2]}],
    )

    @field_validator("geometry")
    @classmethod
    def _check_type(cls, v: GeoJSONGeometry) -> GeoJSONGeometry:
        if v.get("type") not in ("Point", "Polygon", "MultiPolygon"):
            raise ValueError("geometry.type must be Point, Polygon or MultiPolygon")
        if "coordinates" not in v:
            raise ValueError("geometry.coordinates is required")
        return v


class Feature(CamelModel):
    type: Literal["Feature"] = "Feature"
    id: str
    geometry: GeoJSONGeometry | None
    properties: dict[str, Any]


class FeatureCollection(CamelModel):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[Feature]


class CountrySummary(CamelModel):
    iso: str | None
    iso3: str | None
    name: str
    image_count: int


def footprint_geojson(image: Image) -> GeoJSONGeometry | None:
    if image.footprint is None:
        return None
    return dict(mapping(image.footprint))


def to_result(image: Image) -> ImageResult:
    return ImageResult(
        image_id=image.id,
        source=image.source,
        source_path=image.source_path,
        original_filename=image.original_filename,
        status=image.status,
        method=image.method,
        confidence=image.confidence,
        location_label=image.location_label,
        location_details=image.location_details,
        latitude=image.latitude,
        longitude=image.longitude,
        place_name=image.place_name,
        address=AddressOut.model_validate(image.address) if image.address else None,
        countries=[
            CountryCoverageOut(iso=c.iso_a2, iso3=c.iso_a3, name=c.country_name, coverage=c.coverage)
            for c in image.countries
        ],
        footprint=footprint_geojson(image),
        duplicate_of=image.duplicate_of,
        error_message=image.error_message,
        preview_url=signed_path(f"/api/v1/images/{image.id}/preview"),
        file_url=signed_path(f"/api/v1/images/{image.id}/file"),
        file_hash=image.file_hash,
        file_size=image.file_size,
        mime_type=image.mime_type,
        sidecars=[s["name"] for s in image.sidecars or []],
        detected_at=image.detected_at,
        processed_at=image.processed_at,
        created_at=image.created_at,
        updated_at=image.updated_at,
    )
