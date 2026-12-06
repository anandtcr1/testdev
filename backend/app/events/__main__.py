"""Entrypoint: `python -m app.events` (the `publisher` service)."""

from __future__ import annotations

import logging
import signal
import threading
from pathlib import Path

import redis

from app.config import get_settings
from app.db import get_session_factory
from app.events.publisher import EventPublisher
from app.logging_setup import configure_logging

LOG = logging.getLogger("app.events")


def build_publisher() -> EventPublisher:
    s = get_settings()
    return EventPublisher(
        get_session_factory(),
        redis.Redis.from_url(s.eventbus_url, socket_connect_timeout=5, socket_timeout=10),
        Path(s.subscribers_file),
        prefix=s.event_stream_prefix,
        retention_days=s.event_retention_days,
        poll_seconds=s.event_poll_seconds,
    )


def main() -> None:
    configure_logging()
    stop = threading.Event()

    def _handle(signum: int, _frame: object) -> None:
        LOG.info("Received signal %s, stopping publisher", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)
    if not get_settings().events_enabled:
        LOG.info("EVENTS_ENABLED=false: events are recorded in the database but not published")
        stop.wait()
        return
    build_publisher().run_forever(stop)
    LOG.info("Publisher stopped")


if __name__ == "__main__":
    main()
