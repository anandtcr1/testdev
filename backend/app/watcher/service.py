"""The folder watcher service.

Loop (one `tick()` per second):

1. **Availability** – check the watched folder can be listed. If not (share disconnected), stop the
   observer, record the error in `watcher_state`, and retry with exponential backoff. Never crash.
   When it comes back, an immediate full rescan is scheduled.
2. **Discovery** – filesystem events (watchdog, native or polling) give fast hints; a periodic
   full rescan (RESCAN_INTERVAL_SECONDS, plus at startup and on demand via the API) catches
   everything else, including files that existed before the service started.
3. **Stability** – candidate files wait in a pending set until their size/mtime are unchanged for
   FILE_STABLE_SECONDS and they can be opened.
4. **Ingest** – the file is copied locally while hashing (one read over the network), checked
   again for changes, then handed to the shared ingest module (dedupe -> object storage -> queue).
5. **Post-process** – with POST_PROCESS_ACTION=move, files whose image has finished processing
   are moved to PROCESSED_FOLDER / FAILED_FOLDER, preserving sub-folders.

Restart safety: on startup the watcher loads every known source path (with size+mtime) from the
database, so files already ingested are never queued again; images stuck in "detected" (queued
but never picked up, e.g. Redis was down) are re-queued.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import and_, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.dbtypes import utcnow
from app.ingest.hashing import copy_file_and_hash
from app.ingest.service import Enqueue, enqueue_processing, ingest_file
from app.ingest.sidecars import Sidecar, find_sidecars
from app.ingest.validation import InvalidImageError
from app.models import (
    TERMINAL_STATUSES,
    WATCHER_STATE_ID,
    Image,
    ImageSource,
    ImageStatus,
    WatcherState,
)
from app.storage import ObjectStorage
from app.watcher.filters import PathFilter
from app.watcher.mover import move_file, move_sidecars
from app.watcher.observer import FolderObserver
from app.watcher.scanner import FileInfo, FolderUnavailableError, check_folder, scan_folder, stat_file
from app.watcher.stability import StabilityTracker

LOG = logging.getLogger(__name__)

STALE_DETECTED_AFTER = timedelta(minutes=10)
MOVE_BATCH = 200


@dataclass(frozen=True)
class WatcherConfig:
    root: Path
    extensions: frozenset[str]
    mode: str = "polling"
    polling_interval: float = 5.0
    rescan_interval: float = 300.0
    stable_seconds: float = 10.0
    post_process_action: str = "leave"
    processed_folder: Path | None = None
    failed_folder: Path | None = None
    retry_max_seconds: float = 60.0
    tick_seconds: float = 1.0

    @classmethod
    def from_settings(cls, s: Settings) -> WatcherConfig:
        return cls(
            root=s.watch_folder,
            extensions=s.watch_extension_set,
            mode=s.watch_mode,
            polling_interval=s.polling_interval_seconds,
            rescan_interval=float(s.rescan_interval_seconds),
            stable_seconds=float(s.file_stable_seconds),
            post_process_action=s.post_process_action,
            processed_folder=s.processed_folder,
            failed_folder=s.failed_folder,
            retry_max_seconds=float(s.watcher_retry_max_seconds),
        )


FileKey = tuple[int, float]  # (size, mtime)


class WatcherService:
    def __init__(
        self,
        config: WatcherConfig,
        session_factory: sessionmaker[Session],
        storage: ObjectStorage,
        *,
        enqueue: Enqueue = enqueue_processing,
        clock: Callable[[], float] = time.monotonic,
        use_observer: bool = True,
    ) -> None:
        self.config = config
        self.session_factory = session_factory
        self.storage = storage
        self.enqueue = enqueue
        self.clock = clock
        excluded = [p for p in (config.processed_folder, config.failed_folder) if p is not None]
        self.filter = PathFilter(config.root, config.extensions, excluded)
        self.tracker = StabilityTracker(config.stable_seconds)
        self.observer = FolderObserver(config.mode, config.polling_interval) if use_observer else None

        self.known: dict[str, FileKey] = {}  # source_path -> (size, mtime) already ingested
        self.rejected: dict[str, FileKey] = {}  # invalid files, not retried until they change
        self.pending: set[Path] = set()
        self.present: set[Path] = set()  # candidate files currently in the folder
        self.available: bool | None = None
        self.files_seen = 0
        self.files_queued = 0
        self._next_rescan = 0.0  # scan on the first tick
        self._next_retry = 0.0
        self._backoff = 1.0
        self._backoff_db = 1.0
        self._last_rescan_request: datetime | None = None
        self._started = False

    # ------------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Reconcile with the database. Call once before ticking."""
        with self.session_factory() as session:
            rows = session.execute(
                select(Image.source_path, Image.file_size, Image.file_mtime)
                .where(
                    Image.source == ImageSource.FOLDER,
                    Image.source_path.is_not(None),
                    Image.post_action_done == False,  # noqa: E712 (portable; IS 0 fails on SQL Server)
                )
                .order_by(Image.source_path, Image.created_at.desc())
            ).all()
            rows = list({r.source_path: r for r in reversed(rows)}.values())  # newest row per path
            self.known = {r.source_path: (int(r.file_size), float(r.file_mtime or 0.0)) for r in rows}
            state = self._state(session)
            self.files_queued = state.files_queued
            self._last_rescan_request = state.rescan_requested_at
            state.watch_folder = str(self.config.root)
            state.mode = self.config.mode
            state.post_process_action = self.config.post_process_action
            state.started_at = datetime.now(UTC)
            state.heartbeat_at = state.started_at
            session.commit()
        LOG.info(
            "Watcher starting: folder=%s mode=%s rescan=%ss stable=%ss action=%s known_paths=%d",
            self.config.root,
            self.config.mode,
            self.config.rescan_interval,
            self.config.stable_seconds,
            self.config.post_process_action,
            len(self.known),
        )
        self.requeue_stale()
        self._started = True

    def stop(self) -> None:
        if self.observer:
            self.observer.stop()

    def run_forever(self, stop_event: threading.Event) -> None:
        """Run until stop_event is set. Any error is logged and retried; the loop never dies."""
        while not stop_event.is_set():
            try:
                if not self._started:
                    self.start()
                self.tick()
                self._backoff_db = 1.0
            except Exception as exc:  # noqa: BLE001 - e.g. database unavailable
                delay = self._backoff_db
                self._backoff_db = min(self._backoff_db * 2, self.config.retry_max_seconds)
                LOG.error("Watcher loop error (retrying in %.0fs): %s", delay, exc, exc_info=LOG.isEnabledFor(logging.DEBUG))
                stop_event.wait(delay)
                continue
            stop_event.wait(self.config.tick_seconds)
        self.stop()

    # ------------------------------------------------------------------ main tick

    def tick(self) -> None:
        now = self.clock()
        if not self._ensure_available(now):
            self._write_state()
            return
        try:
            if self._rescan_requested() or now >= self._next_rescan:
                self.full_scan()
                self._next_rescan = now + self.config.rescan_interval
            if self.observer:
                for path in self.observer.drain():
                    if self.filter.accepts(path):
                        self.pending.add(path)
            self.process_pending(now)
            if self.config.post_process_action == "move":
                self.post_process()
        except OSError as exc:
            # Most likely the share dropped mid-operation; re-check on the next tick.
            try:
                check_folder(self.config.root)
                LOG.warning("I/O error in watcher: %s", exc)
                self._record_error(f"I/O error: {exc}")
            except FolderUnavailableError as unavailable:
                self._mark_unavailable(now, unavailable)
        self._write_state()

    # ------------------------------------------------------------------ availability

    def _ensure_available(self, now: float) -> bool:
        if self.available is False and now < self._next_retry:
            return False
        try:
            check_folder(self.config.root)
        except FolderUnavailableError as exc:
            self._mark_unavailable(now, exc)
            return False
        if self.available is not True:
            if self.available is False:
                LOG.info("Watch folder %s is available again", self.config.root)
            self.available = True
            self._backoff = 1.0
            self._next_rescan = now  # reconcile everything after (re)connect
            if self.observer:
                try:
                    self.observer.start(self.config.root)
                except Exception as exc:  # noqa: BLE001 - fall back to rescans only
                    LOG.warning("Could not start %s observer (%s); relying on rescans", self.config.mode, exc)
        return True

    def _mark_unavailable(self, now: float, exc: Exception) -> None:
        if self.available is not False:
            LOG.error("Watch folder unavailable: %s", exc)
        else:
            LOG.warning("Watch folder still unavailable (next retry in %.0fs): %s", self._backoff, exc)
        self.available = False
        if self.observer:
            self.observer.stop()
        self._next_retry = now + self._backoff
        self._backoff = min(self._backoff * 2, self.config.retry_max_seconds)
        self._record_error(str(exc))

    # ------------------------------------------------------------------ discovery

    def _rescan_requested(self) -> bool:
        with self.session_factory() as session:
            requested = session.scalar(
                select(WatcherState.rescan_requested_at).where(WatcherState.id == WATCHER_STATE_ID)
            )
        if requested is not None and (self._last_rescan_request is None or requested > self._last_rescan_request):
            self._last_rescan_request = requested
            LOG.info("Rescan requested via API")
            return True
        return False

    def needs_attention(self, info: FileInfo) -> bool:
        key = str(info.path)
        sig = (info.size, info.mtime)
        return self.known.get(key) != sig and self.rejected.get(key) != sig

    def full_scan(self) -> int:
        """Walk the whole folder; add new/changed files to the pending set. Returns files seen."""
        started = time.monotonic()
        seen: set[Path] = set()
        for info in scan_folder(self.config.root, self.filter):
            seen.add(info.path)
            if self.needs_attention(info):
                self.pending.add(info.path)
        # Forget files that disappeared before becoming stable.
        self.pending &= seen
        self.tracker.retain_only(self.pending)
        self.present = seen
        self.files_seen = len(seen)
        with self.session_factory() as session:
            state = self._state(session)
            state.last_scan_at = datetime.now(UTC)
            state.files_seen = self.files_seen
            session.commit()
        self.requeue_stale()
        LOG.info(
            "Full scan: %d file(s), %d pending, took %.1fs", len(seen), len(self.pending), time.monotonic() - started
        )
        return len(seen)

    # ------------------------------------------------------------------ ingest

    def process_pending(self, now: float) -> None:
        for path in sorted(self.pending):
            info = stat_file(path)
            if info is None:
                self.pending.discard(path)
                self.present.discard(path)
                self.tracker.forget(path)
                continue
            self.present.add(path)
            if not self.needs_attention(info):
                self.pending.discard(path)
                self.tracker.forget(path)
                continue
            if not self.tracker.check(path, info.size, info.mtime, now):
                continue
            if self.ingest(info):
                self.pending.discard(path)
                self.tracker.forget(path)

    def ingest(self, info: FileInfo) -> bool:
        """Copy+hash a stable file and ingest it. Returns False if it changed and must wait again."""
        key = str(info.path)
        with tempfile.TemporaryDirectory(prefix="sic-watch-") as tmp:
            local = Path(tmp) / info.path.name
            sha256, copied = copy_file_and_hash(info.path, local)
            after = stat_file(info.path)
            if after is None:
                return True  # vanished; nothing to do
            if copied != info.size or (after.size, after.mtime) != (info.size, info.mtime):
                LOG.info("%s changed while copying; waiting for it to settle", info.path)
                self.tracker.forget(info.path)
                return False

            sidecars = self._copy_sidecars(info.path, Path(tmp) / "sidecars")
            with self.session_factory() as session:
                if self._same_content_as_known(session, key, sha256, info):
                    return True
                try:
                    result = ingest_file(
                        session,
                        self.storage,
                        local_path=local,
                        original_filename=info.path.name,
                        source=ImageSource.FOLDER,
                        source_path=key,
                        file_mtime=info.mtime,
                        sha256=sha256,
                        enqueue=self.enqueue,
                        sidecars=sidecars,
                    )
                except InvalidImageError as exc:
                    LOG.warning("Rejected %s: %s", info.path, exc)
                    self.rejected[key] = (info.size, info.mtime)
                    if self.config.post_process_action == "move" and self.config.failed_folder:
                        self._move(info.path, self.config.failed_folder)
                    return True

        self.known[key] = (info.size, info.mtime)
        if not result.is_duplicate:
            self.files_queued += 1
        LOG.info(
            "Queued %s as %s (%s)", info.path, result.image_id, "duplicate" if result.is_duplicate else "new"
        )
        return True

    @staticmethod
    def _copy_sidecars(image_path: Path, dest: Path) -> list[Sidecar]:
        """Local copies of the georeferencing files next to an image (app/ingest/sidecars.py)."""
        copies: list[Sidecar] = []
        for sidecar in find_sidecars(image_path):
            dest.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copyfile(sidecar.path, dest / sidecar.path.name)
            except OSError as exc:
                LOG.warning("Could not copy sidecar %s: %s", sidecar.path, exc)
                continue
            copies.append(Sidecar(sidecar.kind, dest / sidecar.path.name))
        if copies:
            LOG.info("%s: with %s", image_path.name, ", ".join(c.path.name for c in copies))
        return copies

    def _same_content_as_known(self, session: Session, key: str, sha256: str, info: FileInfo) -> bool:
        """A known path whose mtime changed but content did not (e.g. touched): just update bookkeeping."""
        if key not in self.known:
            return False
        latest = session.scalars(
            select(Image)
            .where(Image.source == ImageSource.FOLDER, Image.source_path == key, Image.post_action_done == False)  # noqa: E712
            .order_by(Image.created_at.desc())
            .limit(1)
        ).first()
        if latest is None or latest.file_hash != sha256:
            return False
        latest.file_mtime = info.mtime
        latest.file_size = info.size
        session.commit()
        self.known[key] = (info.size, info.mtime)
        LOG.info("%s was touched but its content is unchanged; not reprocessing", info.path)
        return True

    def requeue_stale(self) -> int:
        """Re-queue images stuck in "detected" (e.g. the queue was down when they were ingested)."""
        cutoff = datetime.now(UTC) - STALE_DETECTED_AFTER
        with self.session_factory() as session:
            ids = session.scalars(
                select(Image.id).where(and_(Image.status == ImageStatus.DETECTED, Image.updated_at < cutoff))
            ).all()
            for image_id in ids:
                session.execute(update(Image).where(Image.id == image_id).values(updated_at=utcnow()))
            session.commit()
        for image_id in ids:
            try:
                self.enqueue(image_id)
            except Exception as exc:  # noqa: BLE001
                LOG.error("Could not re-queue image %s: %s", image_id, exc)
        if ids:
            LOG.info("Re-queued %d image(s) stuck in 'detected'", len(ids))
        return len(ids)

    # ------------------------------------------------------------------ post-process (move)

    def _move(self, src: Path, dest_root: Path) -> Path | None:
        """Move an image, and the sidecar files next to it, under dest_root."""
        sidecars = find_sidecars(src)
        try:
            dest = move_file(src, self.config.root, dest_root)
        except OSError as exc:
            LOG.error("Could not move %s to %s: %s", src, dest_root, exc)
            self._record_error(f"move failed for {src}: {exc}")
            return None
        LOG.info("Moved %s -> %s", src, dest)
        for problem in move_sidecars([s.path for s in sidecars], src, dest):
            self._record_error(problem)
        return dest

    def post_process(self) -> int:
        """Move files whose images reached a terminal status. Returns number of files moved."""
        processed, failed = self.config.processed_folder, self.config.failed_folder
        if processed is None or failed is None:
            return 0
        moved = 0
        with self.session_factory() as session:
            images = session.scalars(
                select(Image)
                .where(
                    Image.source == ImageSource.FOLDER,
                    Image.post_action_done == False,  # noqa: E712 (portable; IS 0 fails on SQL Server)
                    Image.status.in_([s.value for s in TERMINAL_STATUSES]),
                )
                .order_by(Image.created_at)
                .limit(MOVE_BATCH)
            ).all()
            for image in images:
                src = Path(image.source_path or "")
                info = stat_file(src) if image.source_path else None
                image.post_action_done = True
                if info is None or (info.size, info.mtime) != (image.file_size, image.file_mtime):
                    # File gone or replaced by a newer version (which has its own record).
                    continue
                target = failed if image.status is ImageStatus.FAILED else processed
                dest = self._move(src, target)
                if dest is None:
                    continue
                image.post_action_path = str(dest)
                self.known.pop(str(src), None)
                self.present.discard(src)
                moved += 1
            session.commit()
        return moved

    # ------------------------------------------------------------------ state

    @staticmethod
    def _state(session: Session) -> WatcherState:
        state = session.get(WatcherState, WATCHER_STATE_ID)
        if state is None:
            state = WatcherState(id=WATCHER_STATE_ID)
            session.add(state)
            session.flush()
        return state

    def _record_error(self, message: str) -> None:
        try:
            with self.session_factory() as session:
                state = self._state(session)
                state.last_error = message[:2000]
                state.last_error_at = datetime.now(UTC)
                session.commit()
        except Exception:  # noqa: BLE001 - never let status reporting crash the watcher
            LOG.debug("Could not record watcher error", exc_info=True)

    def _write_state(self) -> None:
        values: dict[str, Any] = {
            "folder_available": bool(self.available),
            "files_seen": len(self.present),
            "files_queued": self.files_queued,
            "files_pending": len(self.pending),
            "heartbeat_at": datetime.now(UTC),
        }
        with self.session_factory() as session:
            state = self._state(session)
            for k, v in values.items():
                setattr(state, k, v)
            session.commit()


def build_service(settings: Settings | None = None, **kwargs: Any) -> WatcherService:
    from app.db import get_session_factory
    from app.storage import get_storage

    settings = settings or get_settings()
    return WatcherService(WatcherConfig.from_settings(settings), get_session_factory(), get_storage(), **kwargs)
