"""The single ingestion path shared by the folder watcher and manual uploads.

validate -> SHA-256 -> duplicate check -> store in object storage (with any sidecar files) ->
insert `images` row (+ an `image.detected` event; not for duplicates) -> queue pipeline

Duplicates are detected on the image content alone. A copy of a known image that brings sidecar
files the first copy lacked is still a duplicate: its sidecars are not used.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.events.outbox import IMAGE_DETECTED, record_event
from app.ingest.hashing import sha256_file
from app.ingest.sidecars import MAX_SIDECAR_BYTES, Sidecar
from app.ingest.validation import validate_file
from app.models import Image, ImageSource, ImageStatus
from app.storage import ObjectStorage, image_key, sidecar_key

LOG = logging.getLogger(__name__)

Enqueue = Callable[[uuid.UUID], None]


def enqueue_processing(image_id: uuid.UUID) -> None:
    """Queue the Celery pipeline task (imported lazily to keep this module light)."""
    from app.worker import process_image_task

    process_image_task.delay(str(image_id))


@dataclass(frozen=True)
class IngestResult:
    image_id: uuid.UUID
    status: ImageStatus
    duplicate_of: uuid.UUID | None
    original_filename: str

    @property
    def is_duplicate(self) -> bool:
        return self.status is ImageStatus.DUPLICATE


def store_sidecars(storage: ObjectStorage, sidecars: Sequence[Sidecar]) -> list[dict[str, object]]:
    """Put sidecar files in object storage; returns the records kept on the image."""
    records: list[dict[str, object]] = []
    for sidecar in sidecars:
        size = sidecar.path.stat().st_size
        if size > MAX_SIDECAR_BYTES:
            LOG.warning("Ignoring sidecar %s: larger than %d bytes", sidecar.path.name, MAX_SIDECAR_BYTES)
            continue
        key = sidecar_key(sha256_file(sidecar.path), sidecar.path.name)
        if not storage.exists(key):
            storage.put_file(sidecar.path, key, "application/octet-stream")
        records.append({"kind": sidecar.kind, "name": sidecar.path.name, "key": key, "size": size})
    return records


def find_original(session: Session, file_hash: str) -> Image | None:
    """The first non-duplicate image with this content hash, if any."""
    stmt = (
        select(Image)
        .where(Image.file_hash == file_hash, Image.status != ImageStatus.DUPLICATE)
        .order_by(Image.created_at.asc())
        .limit(1)
    )
    return session.scalars(stmt).first()


def ingest_file(
    session: Session,
    storage: ObjectStorage,
    *,
    local_path: Path,
    original_filename: str,
    source: ImageSource,
    source_path: str | None = None,
    file_mtime: float | None = None,
    sha256: str | None = None,
    enqueue: Enqueue | None = None,
    sidecars: Sequence[Sidecar] = (),
) -> IngestResult:
    """Ingest one local file. Raises InvalidImageError for unacceptable files.

    `local_path` must be a stable local copy (an upload temp file, or the watcher's copy of a
    share file). `sha256` may be passed when the caller already hashed while copying.
    `sidecars` are local copies of georeferencing files that came with the image
    (app/ingest/sidecars.py); their `path.name` is the name they had next to the image.
    Commits the session.
    """
    settings = get_settings()
    kind = validate_file(local_path, original_filename, settings.watch_extension_set)
    file_hash = sha256 or sha256_file(local_path)
    file_size = local_path.stat().st_size

    def new_image() -> Image:
        return Image(
            id=uuid.uuid4(),
            source=source,
            source_path=source_path,
            original_filename=original_filename,
            file_hash=file_hash,
            file_size=file_size,
            file_mtime=file_mtime,
            mime_type=kind.mime_type,
        )

    original = find_original(session, file_hash)
    if original is None:
        # Store first (content-addressed key, so a concurrent ingest of the same file writes the
        # same object), then claim the content: the unique index uq_images_original_hash lets only
        # one original per hash in. The losing ingest of a race becomes a duplicate below.
        key = image_key(file_hash, Path(original_filename).suffix or ".bin")
        if not storage.exists(key):
            storage.put_file(local_path, key, kind.mime_type)
        image = new_image()
        image.storage_key = key
        image.sidecars = store_sidecars(storage, sidecars) or None
        image.status = ImageStatus.DETECTED
        session.add(image)
        record_event(session, IMAGE_DETECTED, image)  # same transaction as the new row
        try:
            session.commit()  # commit before queueing so the worker can see the row
        except IntegrityError:
            session.rollback()
            original = find_original(session, file_hash)
            if original is None:
                raise
        else:
            LOG.info("Ingested %s as image %s (%s)", original_filename, image.id, source.value)
            (enqueue or enqueue_processing)(image.id)
            return IngestResult(image.id, image.status, None, original_filename)

    image = new_image()
    image.status = ImageStatus.DUPLICATE
    image.duplicate_of = original.id
    image.storage_key = original.storage_key
    session.add(image)
    session.commit()
    LOG.info("Duplicate content %s (%s) of image %s", original_filename, file_hash[:12], original.id)
    return IngestResult(image.id, image.status, original.id, original_filename)
