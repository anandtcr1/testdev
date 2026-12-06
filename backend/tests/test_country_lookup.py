"""Country lookup via PostGIS, including a footprint crossing the UAE/Oman border."""

from __future__ import annotations

import uuid

import pytest
from shapely.geometry import Point, box
from sqlalchemy.orm import Session

from app.models import Image, ImageSource, ImageStatus, LocationMethod
from app.services.country_lookup import lookup_countries
from app.services.pipeline import run_pipeline
from app.services.types import ImageInput, LocationCandidate
from app.storage import image_key
from tests.fixtures import DUBAI, InMemoryStorage, geotiff_bytes, plain_image_bytes


def _by_iso(result):  # type: ignore[no-untyped-def]
    return {c.iso_a2: c.coverage for c in result}


def test_polygon_inside_one_country(session: Session) -> None:
    result = lookup_countries(session, box(54.5, 24.0, 55.5, 25.0))
    assert _by_iso(result) == {"AE": pytest.approx(1.0)}
    assert result[0].iso_a3 == "ARE"
    assert result[0].name == "United Arab Emirates"


def test_polygon_crossing_uae_oman_border(session: Session) -> None:
    result = lookup_countries(session, box(55.5, 24.0, 56.5, 25.0))  # border at 56°E
    cov = _by_iso(result)
    assert set(cov) == {"AE", "OM"}
    assert cov["AE"] == pytest.approx(0.5, abs=0.01)
    assert cov["OM"] == pytest.approx(0.5, abs=0.01)


def test_uneven_split_sorted_by_coverage(session: Session) -> None:
    result = lookup_countries(session, box(55.25, 24.0, 56.25, 25.0))
    assert [c.iso_a2 for c in result] == ["AE", "OM"]
    assert result[0].coverage == pytest.approx(0.75, abs=0.01)
    assert result[1].coverage == pytest.approx(0.25, abs=0.01)


def test_partly_over_sea(session: Session) -> None:
    result = lookup_countries(session, box(57.0, 25.0, 59.0, 25.5))  # half east of Oman box
    assert _by_iso(result) == {"OM": pytest.approx(0.5, abs=0.01)}


def test_point_inside_country(session: Session) -> None:
    result = lookup_countries(session, Point(*DUBAI))
    assert len(result) == 1
    assert result[0].iso_a2 == "AE" and result[0].coverage == 1.0


def test_point_just_offshore_snaps_to_nearest_country(session: Session) -> None:
    result = lookup_countries(session, Point(55.0, 26.1))  # ~11 km north of the AE box
    assert [c.iso_a2 for c in result] == ["AE"]


def test_point_far_at_sea(session: Session) -> None:
    assert lookup_countries(session, Point(0.0, 0.0)) == []


def _store(session: Session, storage: InMemoryStorage, data: bytes, name: str, mime: str) -> Image:
    key = image_key(uuid.uuid4().hex, ".bin")
    storage.put_bytes(data, key, mime)
    image = Image(
        source=ImageSource.UPLOAD,
        original_filename=name,
        file_hash=uuid.uuid4().hex,
        file_size=len(data),
        storage_key=key,
        mime_type=mime,
        status=ImageStatus.DETECTED,
    )
    session.add(image)
    session.commit()
    return image


def test_pipeline_border_crossing_geotiff(session: Session, storage: InMemoryStorage) -> None:
    image = _store(session, storage, geotiff_bytes((55.5, 24.0, 56.5, 25.0)), "border.tif", "image/tiff")
    assert run_pipeline(session, storage, image.id) is ImageStatus.COMPLETED
    session.refresh(image)
    assert image.method is LocationMethod.METADATA
    assert image.confidence == pytest.approx(0.97)
    assert image.processed_at is not None
    assert {c.iso_a2 for c in image.countries} == {"AE", "OM"}
    assert sum(c.coverage for c in image.countries) == pytest.approx(1.0, abs=0.01)


def test_pipeline_no_metadata_needs_review(session: Session, storage: InMemoryStorage) -> None:
    image = _store(session, storage, plain_image_bytes("PNG"), "screenshot.png", "image/png")
    assert run_pipeline(session, storage, image.id) is ImageStatus.NEEDS_REVIEW
    session.refresh(image)
    assert image.method is None and image.confidence == 0.0 and image.countries == []


def test_pipeline_low_confidence_needs_review(session: Session, storage: InMemoryStorage) -> None:
    class WeakStep:
        name = "weak"

        def locate(self, image: ImageInput) -> list[LocationCandidate]:
            return [LocationCandidate(Point(*DUBAI), 0.3, LocationMethod.VISUAL)]

    image = _store(session, storage, plain_image_bytes("PNG"), "weak.png", "image/png")
    assert run_pipeline(session, storage, image.id, steps=[WeakStep()]) is ImageStatus.NEEDS_REVIEW
    session.refresh(image)
    # The weak suggestion is kept so the reviewer sees it on the map.
    assert image.method is LocationMethod.VISUAL
    assert image.confidence == pytest.approx(0.3)
    assert [c.iso_a2 for c in image.countries] == ["AE"]
