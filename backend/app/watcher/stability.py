"""Detect when a file has finished being copied.

A file is "stable" when its size and mtime have not changed for FILE_STABLE_SECONDS (measured
with the watcher's clock across successive observations) AND it can be opened for reading.
Copies over SMB/NFS can take minutes; until a file is stable it stays in the pending set.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


def can_open(path: Path) -> bool:
    """True if the file can be opened and read (fails for files locked by a Windows writer)."""
    try:
        with Path(path).open("rb") as fh:
            fh.read(1)
        return True
    except OSError:
        return False


@dataclass
class _Observation:
    size: int
    mtime: float
    unchanged_since: float


class StabilityTracker:
    """Remembers the last (size, mtime) seen per path and since when it has been unchanged."""

    def __init__(self, stable_seconds: float, opener: Callable[[Path], bool] = can_open) -> None:
        self.stable_seconds = stable_seconds
        self._opener = opener
        self._seen: dict[Path, _Observation] = {}

    def check(self, path: Path, size: int, mtime: float, now: float) -> bool:
        """Record an observation; return True once the file is stable and readable."""
        obs = self._seen.get(path)
        if obs is None or obs.size != size or obs.mtime != mtime:
            self._seen[path] = _Observation(size, mtime, now)
            return False
        if now - obs.unchanged_since < self.stable_seconds:
            return False
        return self._opener(path)

    def forget(self, path: Path) -> None:
        self._seen.pop(path, None)

    def retain_only(self, paths: set[Path]) -> None:
        for p in list(self._seen):
            if p not in paths:
                del self._seen[p]

    def __len__(self) -> int:
        return len(self._seen)
