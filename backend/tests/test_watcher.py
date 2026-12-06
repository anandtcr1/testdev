"""Folder watcher: stability, temp files, duplicates, rescans, restarts, unavailable folder, move."""

from __future__ import annotations

import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db import get_session_factory
from app.models import WATCHER_STATE_ID, Image, ImageSource, ImageStatus, WatcherState
from app.watcher.filters import PathFilter
from app.watcher.service import WatcherConfig, WatcherService
from app.watcher.stability import StabilityTracker
from tests.conftest import EnqueueRecorder
from tests.fixtures import InMemoryStorage, geotiff_bytes, write

EXTS = frozenset({".tif", ".tiff", ".jp2", ".jpg", ".jpeg", ".png"})


class FakeClock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def root(tmp_path: Path) -> Path:
    r = tmp_path / "share"
    r.mkdir()
    return r


def make_service(
    root: Path,
    storage: InMemoryStorage,
    enqueued: EnqueueRecorder,
    clock: FakeClock,
    **overrides: object,
) -> WatcherService:
    cfg = WatcherConfig(
        root=root,
        extensions=EXTS,
        mode="polling",
        rescan_interval=300,
        stable_seconds=10,
        post_process_action=str(overrides.pop("post_process_action", "leave")),
        processed_folder=root / "_processed",
        failed_folder=root / "_failed",
        retry_max_seconds=60,
    )
    svc = WatcherService(cfg, get_session_factory(), storage, enqueue=enqueued, clock=clock, use_observer=False)
    svc.start()
    return svc


def run(svc: WatcherService, clock: FakeClock, *, seconds: float, step: float = 1.0) -> None:
    end = clock.t + seconds
    while clock.t < end:
        svc.tick()
        clock.t += step
    svc.tick()


def images(session: Session) -> list[Image]:
    session.expire_all()
    return list(session.scalars(select(Image).order_by(Image.created_at)))


TIF = geotiff_bytes((55.0, 25.0, 55.5, 25.4))
TIF2 = geotiff_bytes((56.2, 24.0, 56.6, 24.4))


# --------------------------------------------------------------------------- unit-level


def test_filter_ignores_temp_and_hidden_files(root: Path) -> None:
    f = PathFilter(root, EXTS, [root / "_processed"])
    assert f.accepts(root / "a" / "img.TIF")
    for name in ["~$img.tif", ".img.tif", "img.tif.part", "img.tmp", "img.tif.crdownload", "notes.txt", "x.tif.tmp"]:
        assert not f.accepts(root / name), name
    assert not f.accepts(root / ".hidden" / "img.tif")
    assert not f.accepts(root / "_processed" / "img.tif")
    assert not f.accepts(root / "@eaDir" / "img.tif")


def test_stability_tracker_requires_unchanged_and_openable(tmp_path: Path) -> None:
    p = write(tmp_path / "a.tif", b"x")
    tracker = StabilityTracker(10)
    assert not tracker.check(p, 1, 1.0, now=0)
    assert not tracker.check(p, 1, 1.0, now=9)
    assert not tracker.check(p, 2, 2.0, now=10)  # changed -> timer restarts
    assert not tracker.check(p, 2, 2.0, now=19)
    assert tracker.check(p, 2, 2.0, now=20)
    locked = StabilityTracker(10, opener=lambda _: False)
    locked.check(p, 2, 2.0, now=0)
    assert not locked.check(p, 2, 2.0, now=100)  # cannot open (e.g. still locked by the writer)


# --------------------------------------------------------------------------- service-level


def test_file_still_being_written_is_not_ingested(
    root: Path, storage: InMemoryStorage, enqueued: EnqueueRecorder, session: Session
) -> None:
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock)
    path = root / "incoming" / "scene.tif"
    write(path, TIF[: len(TIF) // 2])  # first half arrives
    run(svc, clock, seconds=6)
    assert images(session) == []
    assert path in svc.pending

    with path.open("ab") as fh:  # copy continues
        fh.write(TIF[len(TIF) // 2 :])
    os.utime(path, (clock.t, clock.t))  # make sure mtime changes even on coarse filesystems
    run(svc, clock, seconds=8)
    assert images(session) == []  # unchanged for only 8 s

    run(svc, clock, seconds=4)
    [img] = images(session)
    assert img.source is ImageSource.FOLDER
    assert img.source_path == str(path)
    assert img.file_size == len(TIF)
    assert img.status is ImageStatus.DETECTED
    assert enqueued.ids == [img.id]
    assert svc.pending == set()


def test_temp_and_unsupported_files_are_ignored(
    root: Path, storage: InMemoryStorage, enqueued: EnqueueRecorder, session: Session
) -> None:
    for name in ["~$scene.tif", ".scene.tif", "scene.tif.part", "scene.tmp", "scene.tif.crdownload", "readme.txt"]:
        write(root / name, TIF)
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock)
    run(svc, clock, seconds=15)
    assert images(session) == []
    assert svc.pending == set()


def test_duplicate_content_recorded_not_reprocessed(
    root: Path, storage: InMemoryStorage, enqueued: EnqueueRecorder, session: Session
) -> None:
    write(root / "a" / "first.tif", TIF)
    write(root / "b" / "copy.tif", TIF)
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock)
    run(svc, clock, seconds=12)
    imgs = images(session)
    assert len(imgs) == 2
    original = next(i for i in imgs if i.status is not ImageStatus.DUPLICATE)
    dup = next(i for i in imgs if i.status is ImageStatus.DUPLICATE)
    assert dup.duplicate_of == original.id
    assert dup.storage_key == original.storage_key
    assert enqueued.ids == [original.id]  # only the original is processed
    assert storage.puts == 1


def test_preexisting_files_found_on_startup_and_new_files_on_rescan(
    root: Path, storage: InMemoryStorage, enqueued: EnqueueRecorder, session: Session
) -> None:
    write(root / "2026" / "12" / "old.tif", TIF)  # existed before the watcher started
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock)
    run(svc, clock, seconds=12)
    assert [i.original_filename for i in images(session)] == ["old.tif"]

    # No observer in this test: a new file is only discovered by the next rescan.
    write(root / "new.tif", TIF2)
    run(svc, clock, seconds=30)
    assert len(images(session)) == 1
    clock.t += 300  # periodic rescan interval
    run(svc, clock, seconds=12)
    assert sorted(i.original_filename for i in images(session)) == ["new.tif", "old.tif"]

    state = session.get(WatcherState, WATCHER_STATE_ID)
    assert state is not None and state.files_seen == 2 and state.files_queued == 2 and state.last_scan_at


def test_rescan_requested_via_api_flag(
    root: Path, storage: InMemoryStorage, enqueued: EnqueueRecorder, session: Session
) -> None:
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock)
    run(svc, clock, seconds=2)
    write(root / "late.tif", TIF)
    session.execute(update(WatcherState).values(rescan_requested_at=datetime.now(UTC)))
    session.commit()
    run(svc, clock, seconds=12)
    assert [i.original_filename for i in images(session)] == ["late.tif"]


def test_same_path_never_queued_twice_even_after_restart(
    root: Path, storage: InMemoryStorage, enqueued: EnqueueRecorder, session: Session
) -> None:
    write(root / "scene.tif", TIF)
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock)
    run(svc, clock, seconds=12)
    for _ in range(3):  # several periodic rescans
        clock.t += 301
        run(svc, clock, seconds=12)
    assert len(images(session)) == 1

    restarted = make_service(root, storage, enqueued, FakeClock())  # reconcile from DB
    run(restarted, restarted.clock, seconds=15)  # type: ignore[arg-type]
    assert len(images(session)) == 1
    assert len(enqueued.ids) == 1


def test_changed_content_at_same_path_is_ingested_again(
    root: Path, storage: InMemoryStorage, enqueued: EnqueueRecorder, session: Session
) -> None:
    path = write(root / "scene.tif", TIF)
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock)
    run(svc, clock, seconds=12)
    path.write_bytes(TIF2)
    os.utime(path, (clock.t + 5, clock.t + 5))
    clock.t += 301
    run(svc, clock, seconds=12)
    imgs = images(session)
    assert len(imgs) == 2 and {i.source_path for i in imgs} == {str(path)}
    assert imgs[0].file_hash != imgs[1].file_hash


def test_touched_file_with_same_content_not_reprocessed(
    root: Path, storage: InMemoryStorage, enqueued: EnqueueRecorder, session: Session
) -> None:
    path = write(root / "scene.tif", TIF)
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock)
    run(svc, clock, seconds=12)
    os.utime(path, (clock.t + 50, clock.t + 50))
    clock.t += 301
    run(svc, clock, seconds=12)
    assert len(images(session)) == 1 and len(enqueued.ids) == 1


def test_invalid_file_is_rejected_once(
    root: Path, storage: InMemoryStorage, enqueued: EnqueueRecorder, session: Session
) -> None:
    write(root / "fake.tif", b"this is not a tiff")
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock)
    run(svc, clock, seconds=12)
    clock.t += 301
    run(svc, clock, seconds=12)
    assert images(session) == []
    assert str(root / "fake.tif") in svc.rejected
    assert svc.pending == set()


def test_folder_disappears_and_comes_back(
    root: Path, storage: InMemoryStorage, enqueued: EnqueueRecorder, session: Session
) -> None:
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock)
    run(svc, clock, seconds=2)
    assert session.get(WatcherState, WATCHER_STATE_ID).folder_available is True  # type: ignore[union-attr]

    shutil.rmtree(root)  # share disconnected
    run(svc, clock, seconds=5)  # must not raise
    session.expire_all()
    state = session.get(WatcherState, WATCHER_STATE_ID)
    assert state is not None
    assert state.folder_available is False
    assert "does not exist" in (state.last_error or "")
    assert state.heartbeat_at is not None

    root.mkdir()  # share reconnected, with a new file
    write(root / "after.tif", TIF)
    run(svc, clock, seconds=90)  # covers the retry backoff + stability window
    session.expire_all()
    assert session.get(WatcherState, WATCHER_STATE_ID).folder_available is True  # type: ignore[union-attr]
    assert [i.original_filename for i in images(session)] == ["after.tif"]


def test_move_after_processing_preserves_subfolders(
    root: Path, storage: InMemoryStorage, enqueued: EnqueueRecorder, session: Session
) -> None:
    good = write(root / "2026" / "12" / "good.tif", TIF)
    bad = write(root / "2026" / "12" / "bad.tif", TIF2)
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock, post_process_action="move")
    run(svc, clock, seconds=12)
    assert good.exists() and bad.exists()  # still processing: not moved yet

    by_name = {i.original_filename: i for i in images(session)}
    session.execute(update(Image).where(Image.id == by_name["good.tif"].id).values(status=ImageStatus.COMPLETED))
    session.execute(update(Image).where(Image.id == by_name["bad.tif"].id).values(status=ImageStatus.FAILED))
    session.commit()
    run(svc, clock, seconds=2)

    assert not good.exists() and not bad.exists()
    assert (root / "_processed" / "2026" / "12" / "good.tif").read_bytes() == TIF
    assert (root / "_failed" / "2026" / "12" / "bad.tif").read_bytes() == TIF2
    moved = {i.original_filename: i for i in images(session)}
    assert moved["good.tif"].post_action_done and moved["good.tif"].post_action_path.endswith("_processed/2026/12/good.tif")

    # The processed/failed folders live inside the watched folder but are never re-ingested.
    clock.t += 301
    run(svc, clock, seconds=12)
    assert session.scalar(select(func.count()).select_from(Image)) == 2
