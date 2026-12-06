"""Full recursive scan of the watched folder, and availability checks."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from app.watcher.filters import PathFilter

LOG = logging.getLogger(__name__)


class FolderUnavailableError(OSError):
    """The watched folder (network share) cannot be accessed."""


@dataclass(frozen=True)
class FileInfo:
    path: Path
    size: int
    mtime: float


def check_folder(root: Path) -> None:
    """Raise FolderUnavailableError unless `root` exists, is a directory and can be listed."""
    try:
        if not root.is_dir():
            raise FolderUnavailableError(f"watch folder {root} does not exist or is not a directory")
        with os.scandir(root) as it:
            next(it, None)
    except FolderUnavailableError:
        raise
    except OSError as exc:
        raise FolderUnavailableError(f"watch folder {root} is not accessible: {exc}") from exc


def stat_file(path: Path) -> FileInfo | None:
    """FileInfo for a regular file, or None if it vanished / is not a file."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    if not path.is_file():
        return None
    return FileInfo(path, st.st_size, st.st_mtime)


def scan_folder(root: Path, path_filter: PathFilter) -> Iterator[FileInfo]:
    """Yield every candidate file below `root` (recursive). Unreadable sub-folders are logged and skipped.

    Raises FolderUnavailableError if the root itself cannot be read.
    """
    check_folder(root)

    def on_error(exc: OSError) -> None:
        if Path(exc.filename or "") == root:
            raise FolderUnavailableError(f"watch folder {root} is not accessible: {exc}") from exc
        LOG.warning("Cannot read %s: %s", exc.filename, exc)

    for dirpath, dirnames, filenames in os.walk(root, onerror=on_error, followlinks=False):
        current = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if not path_filter.is_excluded_dir(current / d))
        for name in sorted(filenames):
            path = current / name
            if not path_filter.accepts(path):
                continue
            info = stat_file(path)
            if info is not None:
                yield info
