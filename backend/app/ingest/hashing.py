"""Streaming SHA-256 helpers."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import BinaryIO

CHUNK = 1024 * 1024


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def copy_and_hash(src: BinaryIO, dst: BinaryIO) -> tuple[str, int]:
    """Copy src to dst in one pass, returning (sha256, bytes copied).

    Used by the watcher so a file on a (slow) network share is read only once.
    """
    h = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: src.read(CHUNK), b""):
        h.update(chunk)
        dst.write(chunk)
        size += len(chunk)
    dst.flush()
    return h.hexdigest(), size


def copy_file_and_hash(src: Path, dst: Path) -> tuple[str, int]:
    with src.open("rb") as fin, dst.open("wb") as fout:
        result = copy_and_hash(fin, fout)
    shutil.copystat(src, dst, follow_symlinks=True)
    return result
