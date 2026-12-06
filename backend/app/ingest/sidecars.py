"""Sidecar files: georeferencing metadata stored next to an image under the same name.

For an image "scene.tif" the recognised sidecars are (any letter case, since shares are often
Windows file servers):

  world   scene.tfw, scene.tifw, scene.wld (.jgw/.pgw/.j2w ... for other formats)
  aux     scene.tif.aux.xml or scene.aux.xml   (GDAL: coordinate system, geotransform, GCPs, RPC)
  prj     scene.prj                            (coordinate system for a world file)
  rpb     scene.RPB                            (Maxar RPC sensor model)
  rpc     scene_RPC.TXT                        (RPC sensor model, text form)
  imd     scene.IMD                            (Maxar acquisition details: off-nadir angle, clouds)
  xml     scene.XML                            (Maxar product metadata; also holds the RPC model)

They are stored with the image and handed to the metadata step together with it. A sidecar that
arrives after its image was ingested is not picked up: copy metadata files first or together
with the image (the watcher waits until the image has stopped changing), or reprocess.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MAX_SIDECAR_BYTES = 8 * 1024 * 1024

#: Order of preference when several files of one kind exist.
KINDS = ("world", "aux", "prj", "rpb", "rpc", "imd", "xml")

_WORLD_SUFFIXES = {
    ".wld",
    ".tfw", ".tifw", ".tiffw",
    ".jgw", ".jpgw", ".jpegw",
    ".pgw", ".pngw",
    ".j2w", ".jp2w",
    ".ntw", ".ntfw",
}  # fmt: skip

#: Name the metadata step gives each kind next to "image<ext>" so GDAL finds it.
CANONICAL_NAMES = {
    "world": "image.wld",
    "aux": "image{ext}.aux.xml",
    "prj": "image.prj",
    "rpb": "image.RPB",
    "rpc": "image_RPC.TXT",
    "imd": "image.IMD",
    "xml": "image.XML",
}


@dataclass(frozen=True)
class Sidecar:
    kind: str
    path: Path


def sidecar_kind(image_name: str, other_name: str) -> str | None:
    """The sidecar kind of `other_name` for the image `image_name`, or None if unrelated."""
    image = Path(image_name)
    stem, full = image.stem.lower(), image.name.lower()
    name = other_name.lower()
    if name == full:
        return None
    if name in (f"{full}.aux.xml", f"{stem}.aux.xml"):
        return "aux"
    if name == f"{stem}_rpc.txt":
        return "rpc"
    other = Path(name)
    if other.stem != stem:
        return None
    suffix = other.suffix
    if suffix in _WORLD_SUFFIXES:
        return "world"
    return {".prj": "prj", ".rpb": "rpb", ".imd": "imd", ".xml": "xml"}.get(suffix)


def match_sidecars(image_name: str, candidates: list[str]) -> dict[str, str]:
    """Pick at most one sidecar per kind from file names: {kind: name}."""
    found: dict[str, str] = {}
    for name in sorted(candidates):
        kind = sidecar_kind(image_name, name)
        if kind and kind not in found:
            found[kind] = name
    return found


def find_sidecars(image_path: Path) -> list[Sidecar]:
    """Sidecar files present next to an image on disk (small regular files only)."""
    try:
        names = [p.name for p in image_path.parent.iterdir() if p.name != image_path.name]
    except OSError:
        return []
    out: list[Sidecar] = []
    for kind, name in match_sidecars(image_path.name, names).items():
        path = image_path.parent / name
        try:
            if path.is_file() and path.stat().st_size <= MAX_SIDECAR_BYTES:
                out.append(Sidecar(kind, path))
        except OSError:
            continue
    return sorted(out, key=lambda s: KINDS.index(s.kind))


def canonical_name(kind: str, image_ext: str) -> str:
    """File name for a sidecar next to "image<image_ext>" in the metadata step's work area."""
    return CANONICAL_NAMES[kind].format(ext=image_ext.lower())


def renamed_for(sidecar_name: str, old_image_name: str, new_image_name: str) -> str:
    """The sidecar's name after its image was renamed, e.g. when moved as "scene_1.tif"."""
    old, new = Path(old_image_name), Path(new_image_name)
    lower = sidecar_name.lower()
    for prefix, replacement in ((old.name, new.name), (old.stem, new.stem)):
        if lower.startswith(prefix.lower()):
            return replacement + sidecar_name[len(prefix):]
    return sidecar_name
