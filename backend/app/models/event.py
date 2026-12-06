"""Event log (outbox): one row per published image event, kept as permanent history."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Integer, String, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.dbtypes import UTCDateTime, utcnow

# SQLite only auto-numbers an INTEGER PRIMARY KEY
SEQ_TYPE = BigInteger().with_variant(Integer(), "sqlite")


class Event(Base):
    __tablename__ = "events"

    seq: Mapped[int] = mapped_column(SEQ_TYPE, primary_key=True, autoincrement=True)  # global order
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid, unique=True, nullable=False, default=uuid.uuid4)
    type: Mapped[str] = mapped_column(String(50), index=True, nullable=False)
    image_id: Mapped[uuid.UUID] = mapped_column(Uuid, index=True, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True, nullable=False, default=utcnow)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)  # the ImageResult JSON
    published_at: Mapped[datetime | None] = mapped_column(UTCDateTime)  # NULL = not yet in the broker
