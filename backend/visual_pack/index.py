"""The pack's FAISS index over vectors.f16.npy.

Up to EXACT_MAX fragments: an exact index (float16 scalar quantiser, 2 KB per vector in RAM).
Above: OPQ64 + IVF + PQ64 codes in RAM (about 70 bytes per vector), re-ranked exactly against the
float16 vectors on disk at search time. Measured on 613k Major TOM embeddings: recall@10 0.98,
0.2 ms per query with nprobe 64 and k_factor 4 (the ceiling below 1 comes from duplicate vectors).
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any

import numpy as np

LOG = logging.getLogger(__name__)
EXACT_MAX = 300_000
CHUNK = 100_000


def nlist_for(n: int) -> int:
    """IVF list count: about 8 x sqrt(n), a power of two, 1024..65536."""
    return int(min(65536, max(1024, 2 ** round(math.log2(8 * math.sqrt(n))))))


def build(
    vectors: np.ndarray, rng: np.random.Generator, threads: int = 0, *, exact_max: int = EXACT_MAX,
    nlist: int | None = None, opq: bool = True,
) -> tuple[Any, dict[str, Any]]:  # fmt: skip
    """Index over vectors (n, d) float16, L2-normalised; returns (faiss index, manifest settings).

    exact_max, nlist and opq (OPQ training takes minutes) can be changed for tests.
    """
    import faiss

    if threads:
        faiss.omp_set_num_threads(threads)
    n, d = vectors.shape
    t0 = time.monotonic()
    if n <= exact_max:
        index = faiss.IndexScalarQuantizer(d, faiss.ScalarQuantizer.QT_fp16, faiss.METRIC_INNER_PRODUCT)
        settings: dict[str, Any] = {"kind": "exact", "factory": "SQfp16"}
    else:
        nlist = nlist or nlist_for(n)
        factory = f"OPQ64_{d},IVF{nlist},PQ64" if opq else f"IVF{nlist},PQ64"
        index = faiss.index_factory(d, factory, faiss.METRIC_INNER_PRODUCT)
        n_train = min(n, max(200_000, 40 * nlist), 500_000)  # PQ needs >= 256 x 39 points
        sample = np.sort(rng.choice(n, n_train, replace=False))
        LOG.info("Training %s on %d of %d vectors", factory, n_train, n)
        index.train(np.asarray(vectors[sample], dtype=np.float32))
        settings = {"kind": "ivfpq", "factory": factory, "nlist": nlist, "nprobe": 64, "k_factor": 4,
                    "trained_on": n_train}  # fmt: skip
    for start in range(0, n, CHUNK):
        index.add(np.asarray(vectors[start : start + CHUNK], dtype=np.float32))
    settings["seconds"] = round(time.monotonic() - t0, 1)
    LOG.info("Index %s over %d vectors in %.0f s", settings["factory"], n, settings["seconds"])
    return index, settings
