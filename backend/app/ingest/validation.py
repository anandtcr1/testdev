"""File validation: allowed extension + matching magic bytes."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


class InvalidImageError(ValueError):
    """Raised when a file is not an accepted image."""


@dataclass(frozen=True)
class FileKind:
    mime_type: str
    family: str  # "tiff" | "jp2" | "nitf" | "jpeg" | "png"


_EXT_KIND: dict[str, FileKind] = {
    ".tif": FileKind("image/tiff", "tiff"),
    ".tiff": FileKind("image/tiff", "tiff"),
    ".jp2": FileKind("image/jp2", "jp2"),
    ".j2k": FileKind("image/jp2", "jp2"),
    ".ntf": FileKind("application/vnd.nitf", "nitf"),
    ".nitf": FileKind("application/vnd.nitf", "nitf"),
    ".jpg": FileKind("image/jpeg", "jpeg"),
    ".jpeg": FileKind("image/jpeg", "jpeg"),
    ".png": FileKind("image/png", "png"),
}

_MAGIC: dict[str, tuple[bytes, ...]] = {
    "tiff": (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"),  # classic + BigTIFF
    "jp2": (b"\x00\x00\x00\x0cjP  \r\n\x87\n", b"\xffO\xffQ"),  # JP2 box, raw J2K codestream
    "nitf": (b"NITF", b"NSIF"),  # NITF 2.x / NSIF 1.0 (raw satellite scenes)
    "jpeg": (b"\xff\xd8\xff",),
    "png": (b"\x89PNG\r\n\x1a\n",),
}

MAX_HEADER = 16


def kind_for_extension(filename: str) -> FileKind | None:
    return _EXT_KIND.get(Path(filename).suffix.lower())


def sniff_family(header: bytes) -> str | None:
    for family, sigs in _MAGIC.items():
        if any(header.startswith(sig) for sig in sigs):
            return family
    return None


def validate_file(path: Path, filename: str, allowed_extensions: frozenset[str]) -> FileKind:
    """Return the file kind or raise InvalidImageError."""
    ext = Path(filename).suffix.lower()
    if ext not in allowed_extensions:
        raise InvalidImageError(f"extension '{ext or '(none)'}' is not allowed")
    kind = kind_for_extension(filename)
    if kind is None:
        raise InvalidImageError(f"unsupported file type '{ext}'")
    size = path.stat().st_size
    if size == 0:
        raise InvalidImageError("file is empty")
    with path.open("rb") as fh:
        header = fh.read(MAX_HEADER)
    family = sniff_family(header)
    if family is None:
        raise InvalidImageError("file content is not a recognised image format")
    if family != kind.family:
        # Trust the content over the extension (e.g. a PNG saved as .jpg).
        kind = next(k for k in _EXT_KIND.values() if k.family == family)
    return kind
