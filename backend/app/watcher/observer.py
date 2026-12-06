"""watchdog wrapper: turns filesystem events into "please look at this path" hints.

Events are only hints. The periodic full rescan is the safety net, because SMB/CIFS/NFS mounts
often do not deliver inotify events (use WATCH_MODE=polling there).
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer
from watchdog.observers.api import BaseObserver
from watchdog.observers.polling import PollingObserver

LOG = logging.getLogger(__name__)


class _Collector(FileSystemEventHandler):
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._paths: set[Path] = set()

    def _add(self, raw: str | bytes) -> None:
        path = Path(raw.decode() if isinstance(raw, bytes) else raw)
        with self._lock:
            self._paths.add(path)

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._add(event.src_path)

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._add(event.src_path)

    def on_closed(self, event: FileSystemEvent) -> None:
        self._add(event.src_path)

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._add(event.dest_path)

    def drain(self) -> set[Path]:
        with self._lock:
            paths, self._paths = self._paths, set()
        return paths


class FolderObserver:
    """Starts/stops a watchdog observer (native events or polling) for one folder."""

    def __init__(self, mode: str, polling_interval: float) -> None:
        self.mode = mode
        self.polling_interval = polling_interval
        self._collector = _Collector()
        self._observer: BaseObserver | None = None

    @property
    def running(self) -> bool:
        return self._observer is not None and self._observer.is_alive()

    def start(self, root: Path) -> None:
        self.stop()
        observer: BaseObserver = (
            PollingObserver(timeout=self.polling_interval) if self.mode == "polling" else Observer()
        )
        observer.schedule(self._collector, str(root), recursive=True)
        observer.daemon = True
        observer.start()
        self._observer = observer
        LOG.info("Started %s observer on %s", self.mode, root)

    def stop(self) -> None:
        if self._observer is None:
            return
        try:
            self._observer.stop()
            self._observer.join(timeout=5)
        except Exception:  # noqa: BLE001 - a dead share can make stop() fail; we drop it anyway
            LOG.debug("Error stopping observer", exc_info=True)
        self._observer = None

    def drain(self) -> set[Path]:
        return self._collector.drain()
