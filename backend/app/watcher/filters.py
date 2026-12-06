"""Which files in the watched folder should be considered at all?

Ignored:
* hidden files/folders (name starts with ".") and Office lock files ("~$...")
* partial/temporary downloads and copies (.tmp, .part, .crdownload, ...)
* NAS housekeeping folders (#recycle, @eaDir, $RECYCLE.BIN, ...)
* anything inside the processed/failed folders (they may live inside the watched folder)
* extensions not listed in WATCH_EXTENSIONS
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

TEMP_PREFIXES: tuple[str, ...] = ("~$", ".")
TEMP_SUFFIXES: tuple[str, ...] = (
    ".tmp",
    ".temp",
    ".part",
    ".partial",
    ".crdownload",
    ".download",
    ".filepart",
    ".!sync",
    "~",
)
IGNORED_DIR_NAMES: frozenset[str] = frozenset(
    {"#recycle", "@eadir", "$recycle.bin", "system volume information", "#snapshot", ".snapshot", "lost+found"}
)


def is_temp_name(name: str) -> bool:
    lower = name.lower()
    return name.startswith(TEMP_PREFIXES) or lower.endswith(TEMP_SUFFIXES)


def is_ignored_dir_name(name: str) -> bool:
    return name.startswith(".") or name.lower() in IGNORED_DIR_NAMES


class PathFilter:
    """Decides whether a path under `root` is a candidate image file."""

    def __init__(self, root: Path, extensions: Iterable[str], excluded_dirs: Iterable[Path] = ()) -> None:
        self.root = Path(root)
        self.extensions = frozenset(e.lower() for e in extensions)
        self.excluded_dirs = tuple(Path(p) for p in excluded_dirs)

    def is_excluded_dir(self, path: Path) -> bool:
        """True for directories the scanner must not descend into."""
        if is_ignored_dir_name(path.name):
            return True
        return any(path == ex or ex in path.parents for ex in self.excluded_dirs)

    def accepts(self, path: Path) -> bool:
        path = Path(path)
        try:
            rel = path.relative_to(self.root)
        except ValueError:
            return False
        if any(is_ignored_dir_name(part) for part in rel.parts[:-1]):
            return False
        if any(ex == path or ex in path.parents for ex in self.excluded_dirs):
            return False
        if is_temp_name(path.name):
            return False
        return path.suffix.lower() in self.extensions
