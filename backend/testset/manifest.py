"""The manifest: one JSON line per test item (manifest.jsonl in the test-set folder)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

#: Where the test set lives (mounted at /testdata in the dev containers).
DEFAULT_DIR = Path(os.environ.get("TESTSET_DIR", "/testdata"))
MANIFEST = "manifest.jsonl"


@dataclass
class Item:
    """One test image (plus its sidecar files) and what the metadata step should find.

    expect: "footprint" (a confident footprint matching truth), "review" (a footprint below the
            review threshold), or "none" (no location: the metadata has been stripped).
    truth_wkt: WGS84 footprint, or None when the truth is given as GCPs (real drone photos).
    tolerance_m: largest acceptable distance between the found and true outlines.
    gcps: real drone photos: surveyed ground points and where they appear in the photo,
          [{"col", "row", "lon", "lat", "z"}].
    """

    id: str
    group: str  # satellite-rpc | satellite-ortho | drone-real | drone-synthetic
    variant: str
    files: list[str]  # relative to the test-set folder (or absolute); the image first
    expect: str
    truth_wkt: str | None
    truth_source: str
    tolerance_m: float | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    gcps: list[dict[str, float]] = field(default_factory=list)


def save(items: list[Item], folder: Path) -> Path:
    path = folder / MANIFEST
    with path.open("w") as fh:
        for item in items:
            fh.write(json.dumps(asdict(item)) + "\n")
    return path


def load(folder: Path) -> list[Item]:
    path = folder / MANIFEST
    return [Item(**json.loads(line)) for line in path.read_text().splitlines() if line.strip()]


def merge(folder: Path, new: list[Item], groups: set[str]) -> list[Item]:
    """Replace the given groups in an existing manifest with `new`, keep the other groups."""
    old = load(folder) if (folder / MANIFEST).exists() else []
    return [i for i in old if i.group not in groups] + new
