"""String enums shared by models, schemas and the pipeline."""

from __future__ import annotations

from enum import StrEnum


class ImageSource(StrEnum):
    FOLDER = "folder"
    UPLOAD = "upload"


class ImageStatus(StrEnum):
    DETECTED = "detected"
    PROCESSING = "processing"
    COMPLETED = "completed"
    NEEDS_REVIEW = "needs_review"
    FAILED = "failed"
    DUPLICATE = "duplicate"


class LocationMethod(StrEnum):
    METADATA = "metadata"
    EXIF = "exif"
    OCR = "ocr"
    VISUAL = "visual"
    MANUAL = "manual"


#: Statuses after which the pipeline is finished with an image (used by the watcher's "move" action).
TERMINAL_STATUSES: frozenset[ImageStatus] = frozenset(
    {ImageStatus.COMPLETED, ImageStatus.NEEDS_REVIEW, ImageStatus.FAILED, ImageStatus.DUPLICATE}
)
