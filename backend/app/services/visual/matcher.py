"""Visual geolocation against a reference pack: the algorithm behind the visual step.

For each assumed ground resolution (VISUAL_GSD_M, in order):
  1. Resample the image to 10 m per pixel and cut it into overlapping 224-pixel fragments
     (fragments.py).
  2. Embed them with DINOv2 (embed.py) and search the pack for the most similar reference
     fragments (pack.py).
  3. Vote for reference cells and shortlist the best VISUAL_VERIFY_CELLS (retrieve.py).
  4. Check each shortlisted cell geometrically (verify.py). A passing check gives the image's
     exact position, rotation and ground resolution.
Within one resolution it stops checking as soon as a check is strong (STRONG_INLIERS agreeing
matches); the remaining resolutions are skipped once any check has passed, since a passing check
measures the true resolution. The best check wins; another location with nearly as many matches
makes the result ambiguous.
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from pyproj import Transformer

from app.services.footprint import edge_pixels
from app.services.visual import fragments, image, retrieve, verify
from app.services.visual.embed import Embedder
from app.services.visual.pack import Cell, ReferencePack

LOG = logging.getLogger(__name__)

MODEL = "dinov2-large"
TOP_K = 50  # reference fragments per query fragment
STRONG_INLIERS = 100
AMBIGUOUS_RATIO = 0.7  # a second location with >= 70 % of the best's matches
SAME_PLACE_M = 2000.0
MAX_QUERY_PX = 5000  # at 10 m: 50 km, larger than the reference frame around a cell
PIXEL_M = verify.PIXEL_M


@dataclass(frozen=True)
class Params:
    gsd_m: tuple[float, ...] = (10.0, 20.0, 5.0)
    max_side: int = 4096
    max_fragments: int = 64
    verify_cells: int = 12
    min_inliers: int = 20


@dataclass
class Verified:
    """A passing check, with the image's outline on the ground."""

    gsd_assumed: float
    vote: retrieve.CellVote
    fit: verify.Fit
    outline: list[tuple[float, float]]  # lon, lat
    centre: tuple[float, float]  # lon, lat
    ground_resolution_m: float  # per original pixel


@dataclass
class Result:
    verified: Verified | None = None
    ambiguous_with: Verified | None = None
    shortlist: list[retrieve.CellVote] = field(default_factory=list)  # of the first resolution tried
    attempts: list[dict[str, Any]] = field(default_factory=list)
    seconds: float = 0.0


def _distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat = math.radians((a[1] + b[1]) / 2)
    return math.hypot((a[0] - b[0]) * 111_320 * math.cos(lat), (a[1] - b[1]) * 110_574)


def cell_outline(cell: Cell) -> list[tuple[float, float]] | None:
    """The cell image's outline (lon, lat)."""
    if cell.transform is None or cell.crs is None:
        return None
    from rasterio.transform import Affine

    t = Affine(*cell.transform)
    to_ll = Transformer.from_crs(cell.crs, "EPSG:4326", always_xy=True)
    xy = [t @ p for p in edge_pixels(cell.width, cell.height, 4)]
    lon, lat = to_ll.transform([p[0] for p in xy], [p[1] for p in xy])
    return list(zip(lon, lat, strict=True))


class VisualMatcher:
    """A pack and the model, loaded once per worker process."""

    def __init__(self, pack_dir: Path, threads: int, params: Params) -> None:
        t0 = time.monotonic()
        self.pack = ReferencePack(pack_dir)
        self.imagery = verify.ReferenceImagery(self.pack)
        self.embedder = Embedder(self.pack.model_path(MODEL), threads)
        self.params = params
        self.name = pack_dir.name
        LOG.info("Visual pack %s: %d cells with imagery, %d fragments; ready in %.1f s", self.name,
                 int(self.imagery.has_image.sum()), len(self.pack), time.monotonic() - t0)  # fmt: skip

    def _outline(self, img: image.RgbImage, res: fragments.Resampled, f: verify.Fit) -> list[tuple[float, float]]:
        """Original-pixel outline -> decoded -> resampled -> frame pixel -> CRS -> lon/lat."""
        pts = np.array(edge_pixels(img.original_width, img.original_height), dtype=np.float64)
        q = pts / img.scale * res.factor
        m = q @ f.matrix[:, :2].T + f.matrix[:, 2]
        t = f.frame.transform
        x = t.c + m[:, 0] * t.a + m[:, 1] * t.b
        y = t.f + m[:, 0] * t.d + m[:, 1] * t.e
        lon, lat = Transformer.from_crs(f.frame.crs, "EPSG:4326", always_xy=True).transform(x, y)
        return list(zip(np.asarray(lon).tolist(), np.asarray(lat).tolist(), strict=True))

    def locate(self, data: bytes) -> Result | None:
        """Search and check; None if the image cannot be decoded."""
        t0 = time.monotonic()
        p = self.params
        img = image.load_rgb(data, p.max_side)
        if img is None:
            return None
        result = Result()
        found: list[Verified] = []
        for gsd in p.gsd_m:
            res = fragments.to_reference_resolution(img.rgb, img.valid, gsd * img.scale)
            attempt: dict[str, Any] = {"assumedResolutionM": gsd}
            result.attempts.append(attempt)
            if res is None or max(res.rgb.shape[:2]) > MAX_QUERY_PX:
                attempt["skipped"] = "image too small" if res is None else "image too large"
                continue
            inputs, _ = fragments.cut(res, p.max_fragments)
            attempt["fragments"] = len(inputs)
            if not inputs:
                attempt["skipped"] = "no valid fragments"
                continue
            t1 = time.monotonic()
            scores, ids = self.pack.search(self.embedder.embed(inputs), TOP_K)
            attempt["searchSeconds"] = round(time.monotonic() - t1, 1)
            shortlist = retrieve.rank_cells(scores, ids, self.pack.fragment_cell, self.imagery.has_image)
            shortlist = shortlist[: p.verify_cells]
            if not result.shortlist:
                result.shortlist = shortlist
            t1 = time.monotonic()
            qf = verify.features(res.rgb, res.valid, verify.QUERY_FEATURES)
            h, w = res.rgb.shape[:2]
            half = int(self.pack.cells[0].width / 2 + math.hypot(h, w) / 2) + 20 if self.pack.cells else 0
            checked = []
            for vote in shortlist:
                cell = self.pack.cells[vote.cell]
                if any(_distance_m((cell.lon, cell.lat), v.centre) < 8000 for v in found):
                    continue  # the place is already confirmed through a neighbouring cell's frame
                ref, frame = self.imagery.region(vote.cell, half)
                f = verify.fit(qf, (h, w), ref, frame, p.min_inliers)
                checked.append({"cell": cell.id, "inliers": f.inliers if f else 0})
                if f is None:
                    continue
                outline = self._outline(img, res, f)
                centre = (float(np.mean([q[0] for q in outline])), float(np.mean([q[1] for q in outline])))
                found.append(Verified(gsd, vote, f, outline, centre, PIXEL_M * f.scale * res.factor / img.scale))
                if f.inliers >= STRONG_INLIERS:
                    break
            attempt["checked"] = checked
            attempt["verifySeconds"] = round(time.monotonic() - t1, 1)
            if found:  # the fitted scale gives the real resolution: other assumptions add nothing
                break
        if found:
            found.sort(key=lambda v: -v.fit.inliers)
            result.verified = found[0]
            for other in found[1:]:
                if (_distance_m(other.centre, found[0].centre) > SAME_PLACE_M
                        and other.fit.inliers >= AMBIGUOUS_RATIO * found[0].fit.inliers):  # fmt: skip
                    result.ambiguous_with = other
                    break
        result.seconds = round(time.monotonic() - t0, 1)
        return result
