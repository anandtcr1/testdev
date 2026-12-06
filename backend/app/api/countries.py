"""/api/v1/countries – images per country (GeoJSON for the map)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_session
from app.models import Country, Image, ImageCountry, ImageStatus
from app.schemas.image import CountrySummary, Feature, FeatureCollection, footprint_geojson

router = APIRouter(prefix="/countries", tags=["countries"])
SessionDep = Annotated[Session, Depends(get_session)]


@router.get("", response_model=list[CountrySummary], summary="Countries that have at least one image")
def list_countries(session: SessionDep) -> list[CountrySummary]:
    rows = session.execute(
        select(
            ImageCountry.iso_a2,
            ImageCountry.iso_a3,
            ImageCountry.country_name,
            func.count(func.distinct(ImageCountry.image_id)).label("n"),
        )
        .group_by(ImageCountry.iso_a2, ImageCountry.iso_a3, ImageCountry.country_name)
        .order_by(func.count(func.distinct(ImageCountry.image_id)).desc())
    ).all()
    return [CountrySummary(iso=r.iso_a2, iso3=r.iso_a3, name=r.country_name, image_count=r.n) for r in rows]


@router.get(
    "/{iso}/images",
    response_model=FeatureCollection,
    summary="Images covering a country, as a GeoJSON FeatureCollection",
)
def country_images(
    iso: str,
    session: SessionDep,
    status_: Annotated[list[ImageStatus] | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=5000)] = 1000,
) -> FeatureCollection:
    code = iso.strip().upper()
    if len(code) not in (2, 3):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "iso must be an ISO 3166-1 alpha-2 or alpha-3 code")
    country_col = Country.iso_a2 if len(code) == 2 else Country.iso_a3
    if session.scalar(select(func.count()).select_from(Country).where(country_col == code)) == 0:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Unknown country code {code}")

    link_col = ImageCountry.iso_a2 if len(code) == 2 else ImageCountry.iso_a3
    stmt = (
        select(Image, ImageCountry.coverage)
        .join(ImageCountry, ImageCountry.image_id == Image.id)
        .where(link_col == code)
        .order_by(Image.detected_at.desc())
        .limit(limit)
    )
    if status_:
        stmt = stmt.where(Image.status.in_([s.value for s in status_]))
    features = [
        Feature(
            id=str(image.id),
            geometry=footprint_geojson(image),
            properties={
                "imageId": str(image.id),
                "filename": image.original_filename,
                "source": image.source.value,
                "sourcePath": image.source_path,
                "status": image.status.value,
                "method": image.method.value if image.method else None,
                "confidence": image.confidence,
                "latitude": image.latitude,
                "longitude": image.longitude,
                "placeName": image.place_name,
                "state": (image.address or {}).get("state"),
                "coverage": coverage,
                "countries": [
                    {"iso": c.iso_a2, "iso3": c.iso_a3, "name": c.country_name, "coverage": c.coverage}
                    for c in image.countries
                ],
                "detectedAt": image.detected_at.isoformat(),
                "processedAt": image.processed_at.isoformat() if image.processed_at else None,
            },
        )
        for image, coverage in session.execute(stmt).all()
    ]
    return FeatureCollection(features=features)
