"""The processing pipeline run by the Celery worker for every ingested image.

Steps are tried in order (metadata -> OCR -> visual). The pipeline stops at the first step that
returns a candidate with confidence >= REVIEW_CONFIDENCE_THRESHOLD. Lower-confidence candidates
are remembered; if nothing better turns up, the best one is stored as a suggestion and the image
is marked "needs_review" (step 4) so a user can confirm it on the map. No candidate at all also
yields "needs_review". A completed image gets an `image.located` event (app/events), committed
together with the result.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from shapely.geometry.base import BaseGeometry
from sqlalchemy.orm import Session

from app.config import get_settings
from app.events.outbox import IMAGE_LOCATED, record_event
from app.models import TERMINAL_STATUSES, Image, ImageCountry, ImageStatus, LocationMethod
from app.services.address import describe_location
from app.services.country_lookup import lookup_countries
from app.services.geocoder import ReverseGeocoder
from app.services.metadata import MetadataStep
from app.services.ocr import OcrStep
from app.services.types import ImageInput, LocationCandidate, LocatorStep
from app.services.visual import VisualStep
from app.storage import ObjectStorage

LOG = logging.getLogger(__name__)

DEFAULT_STEPS: tuple[LocatorStep, ...] = (MetadataStep(), OcrStep(), VisualStep())


def choose_candidate(
    steps: Sequence[LocatorStep], image: ImageInput, threshold: float
) -> LocationCandidate | None:
    """Run steps in order; return the first confident candidate, else the best weak one (or None)."""
    best: LocationCandidate | None = None
    for step in steps:
        candidates = step.locate(image)
        LOG.info("Step %s -> %d candidate(s) for %s", step.name, len(candidates), image.filename)
        if not candidates:
            continue
        top = max(candidates, key=lambda c: c.confidence)
        if best is None or top.confidence > best.confidence:
            best = top
        if top.confidence >= threshold:
            break
    return best


def apply_location(
    session: Session,
    image: Image,
    geometry: BaseGeometry,
    method: LocationMethod,
    confidence: float,
    threshold: float,
    label: str | None = None,
    reverse_geocoder: ReverseGeocoder | None = None,
    location_details: dict[str, Any] | None = None,
) -> None:
    """Store footprint, countries and location details; set completed/needs_review. Does not commit."""
    countries = lookup_countries(session, geometry)
    details = describe_location(session, geometry, method, reverse_geocoder)
    image.latitude = details.latitude
    image.longitude = details.longitude
    image.place_name = details.place_name
    image.address = details.address or None
    image.footprint = geometry
    image.method = method
    image.confidence = round(float(confidence), 4)
    image.location_label = label
    image.location_details = location_details or None
    image.countries = [  # delete-orphan cascade removes the previous rows
        ImageCountry(iso_a2=c.iso_a2, iso_a3=c.iso_a3, country_name=c.name, coverage=c.coverage) for c in countries
    ]
    confident = confidence >= threshold and bool(countries)
    image.status = ImageStatus.COMPLETED if confident else ImageStatus.NEEDS_REVIEW
    image.error_message = None if countries else "Location found but it is not inside any known country"
    image.processed_at = datetime.now(UTC)


def load_input(storage: ObjectStorage, image: Image) -> ImageInput:
    """The image bytes plus its sidecar files ({kind: bytes}) from object storage."""
    sidecars = {s["kind"]: storage.get_bytes(s["key"]) for s in image.sidecars or []}
    return ImageInput(
        data=storage.get_bytes(image.storage_key),
        filename=image.original_filename,
        mime_type=image.mime_type,
        sidecars=sidecars,
    )


def clear_location_details(image: Image) -> None:
    image.location_details = None
    image.latitude = image.longitude = None
    image.place_name = None
    image.address = None


def run_pipeline(
    session: Session,
    storage: ObjectStorage,
    image_id: uuid.UUID,
    steps: Sequence[LocatorStep] = DEFAULT_STEPS,
) -> ImageStatus | None:
    """Process one image end to end. Exceptions propagate (the Celery task marks the image failed)."""
    threshold = get_settings().review_confidence_threshold
    image = session.get(Image, image_id)
    if image is None:
        LOG.warning("Image %s not found; skipping", image_id)
        return None
    if image.status in TERMINAL_STATUSES:
        # Already finished (duplicate, or a re-delivered/re-queued task). /reprocess resets the
        # status to "detected" first, so explicit reprocessing still runs.
        LOG.info("Image %s is already %s; skipping", image_id, image.status.value)
        return image.status

    image.status = ImageStatus.PROCESSING
    image.error_message = None
    session.commit()

    candidate = choose_candidate(steps, load_input(storage, image), threshold)

    if candidate is None:
        image.status = ImageStatus.NEEDS_REVIEW
        image.method = None
        image.confidence = 0.0
        image.footprint = None
        image.location_label = None
        clear_location_details(image)
        image.countries = []
        image.processed_at = datetime.now(UTC)
        LOG.info("Image %s: no location found -> needs_review", image_id)
    else:
        apply_location(
            session,
            image,
            candidate.geometry,
            candidate.method,
            candidate.confidence,
            threshold,
            candidate.label,
            location_details=candidate.details,
        )
        LOG.info(
            "Image %s: %s (confidence %.2f) -> %s [%s]",
            image_id,
            candidate.method.value,
            candidate.confidence,
            image.status.value,
            ", ".join(c.iso_a2 or c.country_name for c in image.countries) or "no country",
        )
        if image.status is ImageStatus.COMPLETED:
            record_event(session, IMAGE_LOCATED, image)
    session.commit()
    return image.status


def mark_failed(session: Session, image_id: uuid.UUID, message: str) -> None:
    """Record a pipeline failure on the image (uses a clean transaction)."""
    session.rollback()
    image = session.get(Image, image_id)
    if image is None:
        return
    image.status = ImageStatus.FAILED
    image.error_message = message[:4000]
    image.processed_at = datetime.now(UTC)
    session.commit()
