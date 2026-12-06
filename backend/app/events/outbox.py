"""Recording events. Every event is a row in `events`, written in the caller's transaction.

Because the row commits (or rolls back) together with the change it describes, no event is
lost and none is published for a change that did not happen. The publisher service moves
committed rows to the broker.
"""

from __future__ import annotations

import uuid
from typing import Final

from sqlalchemy.orm import Session

from app.models import Event, Image

IMAGE_DETECTED: Final = "image.detected"  # a new file in the watched folder, or a new upload
IMAGE_LOCATED: Final = "image.located"  # processing (or a user) set a confident location
EVENT_TYPES: Final = (IMAGE_DETECTED, IMAGE_LOCATED)


def record_event(session: Session, event_type: str, image: Image) -> Event:
    """Add an event with a snapshot of the image's API result. Does not commit."""
    from app.schemas.image import to_result  # schemas import models; keep this module light

    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown event type {event_type!r}")
    session.flush()  # the image row must exist (and have its server defaults) for the snapshot
    payload = to_result(image).model_dump(mode="json", by_alias=True)
    event = Event(event_id=uuid.uuid4(), type=event_type, image_id=image.id, payload=payload)
    session.add(event)
    return event
