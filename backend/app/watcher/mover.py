"""POST_PROCESS_ACTION=move: relocate processed files, preserving sub-folder structure.

Sidecar files (world files, .RPB, ...; app/ingest/sidecars.py) move with their image and are
renamed with it when the image gets a "_1" suffix, so they keep matching it.
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Iterable
from pathlib import Path

from app.ingest.sidecars import renamed_for

LOG = logging.getLogger(__name__)


def destination_for(src: Path, root: Path, dest_root: Path) -> Path:
    """dest_root/<path of src relative to root>, with _1, _2... appended if the name is taken."""
    try:
        rel = src.relative_to(root)
    except ValueError:
        rel = Path(src.name)
    dest = dest_root / rel
    if not dest.exists():
        return dest
    stem, suffix = dest.stem, dest.suffix
    n = 1
    while True:
        candidate = dest.with_name(f"{stem}_{n}{suffix}")
        if not candidate.exists():
            return candidate
        n += 1


def move_file(src: Path, root: Path, dest_root: Path) -> Path:
    """Move src under dest_root (creating folders). Returns the new path."""
    dest = destination_for(src, root, dest_root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dest))
    return dest


def move_sidecars(sidecars: Iterable[Path], old_image: Path, new_image: Path) -> list[str]:
    """Move sidecars next to the moved image, renamed to match it. Returns problems, if any."""
    problems: list[str] = []
    for src in sidecars:
        dest = new_image.parent / renamed_for(src.name, old_image.name, new_image.name)
        try:
            if dest.exists():
                raise OSError(f"{dest} already exists")
            shutil.move(str(src), str(dest))
        except OSError as exc:
            LOG.error("Could not move sidecar %s: %s", src, exc)
            problems.append(f"move failed for {src}: {exc}")
    return problems
