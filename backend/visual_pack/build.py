"""Build a reference pack for the given areas (see app/services/visual/pack.py for the layout).

Steps:
  1. select the Major TOM grid cells that meet the areas (imagery metadata)
  2. find the embeddings row groups holding their grid rows; scan their small columns
  3. download each cell's RGB bands and write its 8-bit COG; note fill per fragment
  4. assign pack rows (area fragments first, then distractors), stream the embeddings into
     vectors.f16.npy
  5. build the FAISS index, copy the model weights, write cells.json, fragments.npz and the
     manifest with checksums

The pack is built in <out>.building and renamed to <out> when complete. Downloads are cached in
the cache folder, so a failed or repeated build doesn't download again.
"""

from __future__ import annotations

import json
import logging
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from app.services.visual import pack as fmt
from app.services.visual.pack import Cell
from visual_pack import index as index_mod
from visual_pack import majortom
from visual_pack.areas import Area
from visual_pack.models import copy_models
from visual_pack.remote import Http

LOG = logging.getLogger(__name__)
BUILDER_VERSION = 1
LICENCES = {
    "imagery": "Major TOM Core-S2L2A (CC-BY-SA-4.0), contains modified Copernicus Sentinel data",
    "embeddings": "Major TOM Core-S2RGB-DINOv2 (CC-BY-SA-4.0)",
    "dinov2-large": "DINOv2 weights (Apache-2.0)",
}


def build(
    out: Path,
    cache: Path,
    areas: list[Area],
    *,
    distractors: int = 0,
    workers: int = 8,
    threads: int = 0,
    seed: int = 0,
    models: bool = True,
    replace: bool = False,
) -> dict[str, Any]:
    """Build the pack into out; returns its manifest."""
    if out.exists() and not replace:
        raise FileExistsError(f"{out} exists (use --replace)")
    t0 = time.monotonic()
    work = out.with_name(out.name + ".building")
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    rng = np.random.default_rng(seed)
    http = Http(workers)

    images = majortom.Source.resolve(majortom.IMAGES_REPO)
    embeddings = majortom.Source.resolve(majortom.EMBEDDINGS_REPO)
    LOG.info("Sources: %s @ %s, %s @ %s", images.repo, images.revision, embeddings.repo, embeddings.revision)

    records = majortom.select_cells(images, http, cache, areas)
    if not records:
        raise ValueError("no Major TOM grid cells in the given areas")
    groups = majortom.embedding_groups(embeddings, http, cache, {r.row for r in records})
    LOG.info("%d grid cells; their embeddings are in %d row groups", len(records), len(groups))
    cells, masks = majortom.scan(groups, records)

    LOG.info("Imagery: %d cells", len(cells))
    pack_cells: list[Cell] = []
    for i, cell in enumerate(majortom.fetch_images(cells, http, cache, work, workers), 1):
        pack_cells.append(cell)
        if i % 50 == 0 or i == len(cells):
            LOG.info("Imagery: %d / %d", i, len(cells))

    n_area = majortom.plan(groups, masks, cells, distractors, rng)
    n = max(int(g.target.max(initial=-1)) for g in groups) + 1
    vectors = np.lib.format.open_memmap(work / fmt.VECTORS, mode="w+", dtype=np.float16, shape=(n, fmt.EMBEDDING_DIM))
    frag = majortom.read_embeddings(groups, vectors)
    vectors.flush()

    key_of = {f"{c.id}|{c.product}": i for i, c in enumerate(pack_cells)}
    all_cells = list(pack_cells)
    cell_idx = np.zeros(n, dtype=np.int32)
    for i in range(n):
        key = f"{frag.cell_key[i]}|{frag.product[i]}"
        if key not in key_of:  # a distractor cell: embeddings only
            key_of[key] = len(all_cells)
            all_cells.append(
                Cell(frag.cell_key[i], frag.product[i], frag.timestamp[i], float(frag.lat[i]), float(frag.lon[i]))
            )
        cell_idx[i] = key_of[key]
    if (cell_idx[:n_area] >= len(pack_cells)).any():
        raise RuntimeError("an area fragment has no imagery")
    del vectors
    info = {
        "areas": [a.to_json() for a in areas],
        "sources": {
            "imagery": {"repo": images.repo, "revision": images.revision},
            "embeddings": {"repo": embeddings.repo, "revision": embeddings.revision},
        },
        "counts": {
            "cells": len(pack_cells),
            "fragments": n_area,
            "distractor_cells": len(all_cells) - len(pack_cells),
            "distractors": n - n_area,
        },
    }
    model_entries = copy_models(work / fmt.MODELS) if models else {}
    manifest = write_pack(work, all_cells, cell_idx, frag.box, frag.lat, frag.lon, info, rng,
                          threads=threads, models=model_entries)  # fmt: skip
    if out.exists():
        shutil.rmtree(out)
    work.rename(out)
    LOG.info("Pack %s: %d cells, %d fragments, %d distractors, %.0f min", out, len(pack_cells), n_area,
             n - n_area, (time.monotonic() - t0) / 60)  # fmt: skip
    return manifest


def write_pack(
    root: Path,
    cells: list[Cell],
    cell_idx: np.ndarray,
    box: np.ndarray,
    lat: np.ndarray,
    lon: np.ndarray,
    info: dict[str, Any],
    rng: np.random.Generator,
    *,
    threads: int = 0,
    models: dict[str, Any] | None = None,
    exact_max: int = index_mod.EXACT_MAX,
    nlist: int | None = None,
    opq: bool = True,
) -> dict[str, Any]:
    """Write fragments, cells, the index and the manifest; root/vectors.f16.npy must exist.

    info: manifest entries describing the content (areas, sources, counts).
    """
    import faiss

    np.savez(root / fmt.FRAGMENTS, cell=cell_idx.astype(np.int32), box=box.astype(np.int16),
             lat=lat.astype(np.float32), lon=lon.astype(np.float32))  # fmt: skip
    (root / fmt.CELLS).write_text(json.dumps([c.to_json() for c in cells], separators=(",", ":")))
    vectors = np.load(root / fmt.VECTORS, mmap_mode="r")
    index, settings = index_mod.build(vectors, rng, threads, exact_max=exact_max, nlist=nlist, opq=opq)
    faiss.write_index(index, str(root / fmt.INDEX))
    del index, vectors
    files = [p for p in root.rglob("*") if p.is_file() and p.name != fmt.MANIFEST]
    manifest: dict[str, Any] = {
        "format": fmt.PACK_FORMAT,
        "builder": BUILDER_VERSION,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
        **info,
        "licences": LICENCES,
        "embedding": {
            "model": fmt.EMBEDDING_MODEL,
            "dim": fmt.EMBEDDING_DIM,
            "gsd_m": 10,
            "fragment_px": majortom.FRAGMENT_PX,
            "step_px": majortom.FRAGMENT_STEP,
            "input": "Sentinel-2 L2A B04,B03,B02 x 2.5/10000 clipped to 0..1; resize 256, centre crop 224, "
            "ImageNet normalisation; mean of all output tokens",
        },
        "index": settings,
        "models": models or {},
        "files": fmt.file_entries(root, files),
    }
    (root / fmt.MANIFEST).write_text(json.dumps(manifest, indent=1))
    return manifest
