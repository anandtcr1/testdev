"""Single-row table holding the folder watcher's live status."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Integer, String, UnicodeText, false
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.dbtypes import UTCDateTime, utcnow

WATCHER_STATE_ID = 1


class WatcherState(Base):
    __tablename__ = "watcher_state"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False, default=WATCHER_STATE_ID)
    watch_folder: Mapped[str | None] = mapped_column(UnicodeText)
    mode: Mapped[str | None] = mapped_column(String(20))
    post_process_action: Mapped[str | None] = mapped_column(String(20))
    folder_available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    last_scan_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str | None] = mapped_column(UnicodeText)
    last_error_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    files_seen: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    files_queued: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    files_pending: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    rescan_requested_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, onupdate=utcnow
    )
