"""The reference pack: what the visual step compares images with, read from a folder on disk.

A pack is built on a machine with internet access (``python -m visual_pack build``) and copied to
the server; nothing is downloaded at run time. Layout (format 1):

    manifest.json        format, build date, areas, sources and their revisions, model, index
                         settings, and the size and SHA-256 of every other file
    cells.json           one entry per Major TOM grid cell: product, date, coordinate system,
                         geotransform and size of its reference image (image is null for
                         "distractor" cells, which have embeddings but no imagery)
    fragments.npz        one row per embedding: cell index, pixel box in the cell image
                         [row0, col0, row1, col1] (Major TOM order), centre lat/lon
    vectors.f16.npy      the embeddings, L2-normalised, float16, row i = fragment i
    index.faiss          FAISS index over the same rows (inner product)
    imagery/<cell>.tif   8-bit RGB COG of each cell, exactly as DINOv2 saw it
                         (Sentinel-2 L2A B04/B03/B02, value x 2.5 / 10000, clipped to 0..1)
    models/<name>/       model weights (Hugging Face layout), loaded offline

A small pack uses an exact index (float16 scalar quantiser). A large one uses OPQ + IVF + PQ
codes in RAM and re-ranks the best candidates exactly against vectors.f16.npy, which stays on
disk (memory-mapped): measured recall@10 0.98 at 0.2 ms per query on 613k Major TOM embeddings.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

PACK_FORMAT = 1
MANIFEST = "manifest.json"
CELLS = "cells.json"
FRAGMENTS = "fragments.npz"
VECTORS = "vectors.f16.npy"
INDEX = "index.faiss"
IMAGERY = "imagery"
MODELS = "models"

EMBEDDING_MODEL = "facebook/dinov2-large"
EMBEDDING_DIM = 1024
#: Major TOM's input scaling of Sentinel-2 L2A values before DINOv2 (confirmed: cosine 0.9999)
REFLECTANCE_GAIN = 2.5 / 10_000


class PackError(RuntimeError):
    """The pack is missing, incomplete or of an unknown format."""


@dataclass(frozen=True)
class Cell:
    """A Major TOM grid cell (about 10.7 x 10.7 km) and its reference image, if the pack has one."""

    id: str
    product: str
    acquired: str
    lat: float
    lon: float
    image: str | None = None  # path relative to the pack
    crs: str | None = None
    transform: tuple[float, float, float, float, float, float] | None = None  # rasterio Affine a..f
    width: int = 0
    height: int = 0
    #: 0.1th percentile of each stored band value (B04, B03, B02) over valid pixels: about 1000
    #: or more where the product stores reflectance with the +1000 offset (processing baseline 04.00+)
    dark: tuple[float, float, float] | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id, "product": self.product, "acquired": self.acquired, "lat": self.lat,
            "lon": self.lon, "image": self.image, "crs": self.crs,
            "transform": list(self.transform) if self.transform else None,
            "width": self.width, "height": self.height, "dark": list(self.dark) if self.dark else None,
        }  # fmt: skip

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> Cell:
        t = d.get("transform")
        return cls(
            id=d["id"], product=d["product"], acquired=d["acquired"], lat=d["lat"], lon=d["lon"],
            image=d.get("image"), crs=d.get("crs"), transform=tuple(t) if t else None,  # type: ignore[arg-type]
            width=d.get("width", 0), height=d.get("height", 0),
            dark=tuple(d["dark"]) if d.get("dark") else None,  # type: ignore[arg-type]
        )  # fmt: skip


@dataclass(frozen=True)
class Match:
    """One search result: a fragment of a reference cell and its cosine similarity to the query."""

    fragment: int
    score: float
    cell: Cell
    box: tuple[int, int, int, int]  # [row0, col0, row1, col1] in the cell image
    lat: float
    lon: float


def sha256(path: Path, chunk: int = 1 << 22) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            h.update(block)
    return h.hexdigest()


def file_entries(root: Path, paths: Iterable[Path]) -> dict[str, dict[str, Any]]:
    """manifest["files"]: relative path -> size and SHA-256."""
    return {str(p.relative_to(root)): {"bytes": p.stat().st_size, "sha256": sha256(p)} for p in sorted(paths)}


def normalise(x: np.ndarray) -> np.ndarray:
    """Rows scaled to unit length (float32), so inner product = cosine similarity."""
    x = np.asarray(x, dtype=np.float32)
    return x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-12)


class ReferencePack:
    """A reference pack opened for searching. Loading reads the index into RAM; vectors stay on disk."""

    def __init__(self, root: Path) -> None:
        import faiss  # optional dependency (requirements-visual.txt)

        self.root = root
        manifest_path = root / MANIFEST
        if not manifest_path.is_file():
            raise PackError(f"no {MANIFEST} in {root}")
        self.manifest: dict[str, Any] = json.loads(manifest_path.read_text())
        if self.manifest.get("format") != PACK_FORMAT:
            raise PackError(f"pack format {self.manifest.get('format')!r}, expected {PACK_FORMAT}")
        self.cells = [Cell.from_json(c) for c in json.loads((root / CELLS).read_text())]
        with np.load(root / FRAGMENTS) as z:
            self.fragment_cell = z["cell"]
            self.fragment_box = z["box"]
            self.fragment_lat = z["lat"]
            self.fragment_lon = z["lon"]
        self.vectors = np.load(root / VECTORS, mmap_mode="r")
        self.index = faiss.read_index(str(root / INDEX))
        idx = self.manifest["index"]
        self.exact: bool = idx["kind"] == "exact"
        self.k_factor: int = int(idx.get("k_factor", 4))
        ivf = faiss.try_extract_index_ivf(self.index)
        if ivf is not None:
            ivf.nprobe = int(idx.get("nprobe", 64))
        n = len(self.fragment_cell)
        if not (self.vectors.shape == (n, EMBEDDING_DIM) and self.index.ntotal == n):
            raise PackError(
                f"pack is inconsistent: {n} fragments, vectors {self.vectors.shape}, index {self.index.ntotal}"
            )

    def __len__(self) -> int:
        return len(self.fragment_cell)

    def model_path(self, name: str) -> Path:
        return self.root / MODELS / name

    def match(self, fragment: int, score: float) -> Match:
        cell = self.cells[int(self.fragment_cell[fragment])]
        r0, c0, r1, c1 = (int(v) for v in self.fragment_box[fragment])
        return Match(fragment, float(score), cell, (r0, c0, r1, c1),
                     float(self.fragment_lat[fragment]), float(self.fragment_lon[fragment]))  # fmt: skip

    def search(self, queries: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
        """Top-k fragments for each query row: (scores, ids), both (m, k), best first.

        With a compressed index, k x k_factor candidates are re-ranked by exact cosine similarity
        against the float16 vectors.
        """
        q = normalise(queries)
        if self.exact:
            scores, ids = self.index.search(q, k)
            return scores, ids
        scores, ids = self.index.search(q, k * self.k_factor)
        out_s = np.full((len(q), k), -np.inf, dtype=np.float32)
        out_i = np.full((len(q), k), -1, dtype=np.int64)
        for row, cand in enumerate(ids):
            cand = cand[cand >= 0]
            if not len(cand):
                continue
            order = np.argsort(cand)  # sorted reads from the memory-mapped file
            exact = np.asarray(self.vectors[cand[order]], dtype=np.float32) @ q[row]
            best = np.argsort(-exact)[:k]
            out_s[row, : len(best)] = exact[best]
            out_i[row, : len(best)] = cand[order][best]
        return out_s, out_i

    def check(self) -> list[str]:
        """Problems found by comparing every file with the manifest's sizes and checksums."""
        problems = []
        for rel, entry in self.manifest.get("files", {}).items():
            path = self.root / rel
            if not path.is_file():
                problems.append(f"missing: {rel}")
            elif path.stat().st_size != entry["bytes"]:
                problems.append(f"size differs: {rel}")
            elif sha256(path) != entry["sha256"]:
                problems.append(f"checksum differs: {rel}")
        return problems
