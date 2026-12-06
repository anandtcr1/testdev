"""Watcher status schemas."""

from __future__ import annotations

from datetime import datetime

from app.schemas.common import CamelModel


class WatcherStatus(CamelModel):
    watch_folder: str | None
    mode: str | None
    post_process_action: str | None
    running: bool  # watcher heartbeat seen recently
    available: bool  # watched folder reachable
    last_scan_at: datetime | None
    last_error: str | None
    last_error_at: datetime | None
    files_seen: int
    files_queued: int
    files_pending: int
    rescan_requested_at: datetime | None
    started_at: datetime | None
    heartbeat_at: datetime | None
    counts: dict[str, int]  # folder-sourced images by status


class RescanResponse(CamelModel):
    requested_at: datetime
