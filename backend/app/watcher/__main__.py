"""Entrypoint: `python -m app.watcher`."""

from __future__ import annotations

import logging
import signal
import threading

from app.logging_setup import configure_logging
from app.storage import get_storage
from app.watcher.service import build_service

LOG = logging.getLogger("app.watcher")


def main() -> None:
    configure_logging()
    stop = threading.Event()

    def _handle(signum: int, _frame: object) -> None:
        LOG.info("Received signal %s, stopping watcher", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    delay = 1.0
    while not stop.is_set():
        try:
            get_storage().ensure_bucket()
            break
        except Exception as exc:  # noqa: BLE001 - storage not up yet
            LOG.warning("Object storage not ready (%s); retrying in %.0fs", exc, delay)
            stop.wait(delay)
            delay = min(delay * 2, 30)

    build_service().run_forever(stop)
    LOG.info("Watcher stopped")


if __name__ == "__main__":
    main()
