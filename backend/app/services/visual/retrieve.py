"""Turn fragment search results into a shortlist of reference cells.

Every query fragment's top-k results vote for the cells they come from: 1 / (rank + 1) for the
best-ranked result of each cell, so a fragment counts once per cell and confident first hits
outweigh long tails. Only cells with reference imagery can be checked (verify.py), so distractor
cells (embeddings only) take part in the search but not in the shortlist.

Measured on the test sites (Sentinel-2 crops from other dates than the reference): the right cell
is first for most in-season images, but out of season it can be 10th-80th, which is why the
shortlist is checked geometrically rather than trusted.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class CellVote:
    cell: int  # index into pack.cells
    votes: float  # sum of 1 / (rank + 1)
    fragments: int  # query fragments that found this cell in their top k
    best_score: float  # highest cosine similarity of any of its fragments


def rank_cells(scores: np.ndarray, ids: np.ndarray, fragment_cell: np.ndarray, has_image: np.ndarray) -> list[CellVote]:
    """Cells with imagery, most votes first, from search results (scores, ids) of shape (m, k)."""
    votes: dict[int, float] = defaultdict(float)
    count: dict[int, int] = defaultdict(int)
    best: dict[int, float] = defaultdict(lambda: -1.0)
    for srow, irow in zip(scores, ids, strict=True):
        seen: set[int] = set()
        for rank, (s, i) in enumerate(zip(srow, irow, strict=True)):
            if i < 0:
                continue
            c = int(fragment_cell[i])
            if c in seen or not has_image[c]:
                continue
            seen.add(c)
            votes[c] += 1.0 / (rank + 1)
            count[c] += 1
            best[c] = max(best[c], float(s))
    ranked = sorted(votes, key=lambda c: (-votes[c], c))
    return [CellVote(c, round(votes[c], 4), count[c], round(best[c], 4)) for c in ranked]
