"""Step 3 - visual geolocation: find the place by comparing the image with a reference pack.

Used when the image has no georeferencing (step 1) and no readable place names (step 2). The pack
(VISUAL_PACK_PATH, built with ``python -m visual_pack build``) holds Sentinel-2 reference imagery
and DINOv2 embeddings of the areas it covers; matcher.py describes the search and the check.

Results:
  * Checked match: the image's outline on the ground, from the geometric check. Confidence grows
    with the number of agreeing feature matches (see confidence()): from 0.40 at VISUAL_MIN_INLIERS
    to 0.90 at 100 or more. Another location with nearly as many matches makes it ambiguous
    (confidence x 0.75), and the details name both.
  * No check passed: the most similar cell as an unconfirmed suggestion (confidence 0.20, so the
    image goes to review), with the shortlist in the details for the reviewer.
  * Pack not configured, missing or unreadable, or the visual libraries not installed: no result,
    logged once.

What it can find: images similar to the pack's imagery in scale and look, i.e. satellite images
of roughly 2.5-20 m per pixel covering at least ~2.5 km. Drone photos and very high resolution
crops (under one 2.24 km reference fragment) are outside its reach. The reference has one date
per cell, so a different season (snow, flooding, new construction) can hide the place.

The model takes about 0.4 s per fragment on a CPU (up to VISUAL_MAX_FRAGMENTS per assumed
resolution): measured 26-38 s for an image that is found, 45-160 s when nothing is found. The
model and pack are loaded once per worker process (about 1.3 GB of RAM with the test pack).
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from app.models import LocationMethod
from app.services.footprint import polygon_from_lonlat
from app.services.types import ImageInput, LocationCandidate

LOG = logging.getLogger(__name__)

STRONG = 100  # agreeing matches for the top confidence
TOP_CONFIDENCE = 0.9
BASE_CONFIDENCE = 0.4
AMBIGUITY_FACTOR = 0.75
UNCONFIRMED_CONFIDENCE = 0.2
SHORTLIST_IN_DETAILS = 5


def confidence(inliers: int, min_inliers: int, ambiguous: bool) -> float:
    """0.40 at min_inliers, rising linearly to 0.90 at STRONG agreeing matches."""
    span = max(1, STRONG - min_inliers)
    c = BASE_CONFIDENCE + (TOP_CONFIDENCE - BASE_CONFIDENCE) * min(1.0, max(0, inliers - min_inliers) / span)
    return round(c * (AMBIGUITY_FACTOR if ambiguous else 1.0), 4)


def default_threads() -> int:
    """CPU threads per worker process: the machine's CPUs shared among WORKER_CONCURRENCY processes."""
    workers = max(1, int(os.environ.get("WORKER_CONCURRENCY", "2") or 2))
    return max(1, (os.cpu_count() or 1) // workers)


class VisualStep:
    """Pipeline step 3. The matcher (pack + model) is loaded on first use, once per process."""

    name = "visual"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._matcher: Any = None
        self._failed_for: str | None = None

    def _get_matcher(self, settings: Settings) -> Any:
        path = settings.visual_pack_path
        with self._lock:
            if self._matcher is not None and str(self._matcher.pack.root) == path:
                return self._matcher
            if self._failed_for == path:
                return None
            try:
                from app.services.visual.matcher import Params, VisualMatcher

                params = Params(
                    gsd_m=tuple(settings.visual_gsd_list),
                    max_side=settings.visual_max_side,
                    max_fragments=settings.visual_max_fragments,
                    verify_cells=settings.visual_verify_cells,
                    min_inliers=settings.visual_min_inliers,
                )
                self._matcher = VisualMatcher(Path(path), settings.visual_threads or default_threads(), params)
                return self._matcher
            except Exception as exc:  # noqa: BLE001 - missing pack/libraries: the step is off, not an error
                LOG.error("Visual step disabled: cannot load the reference pack %s: %s", path, exc)
                self._failed_for = path
                return None

    def locate(self, image: ImageInput) -> list[LocationCandidate]:
        settings = get_settings()
        if not settings.visual_enabled or not settings.visual_pack_path:
            LOG.debug("Visual step off (VISUAL_ENABLED / VISUAL_PACK_PATH)")
            return []
        matcher = self._get_matcher(settings)
        if matcher is None:
            return []
        try:
            result = matcher.locate(image.data)
        except Exception:  # a step must not fail the pipeline
            LOG.exception("Visual step failed for %s", image.filename)
            return []
        if result is None:
            return []
        LOG.info("Visual step for %s: %s in %.0f s", image.filename,
                 "checked match" if result.verified else "no checked match", result.seconds)  # fmt: skip
        return to_candidates(matcher, result, settings.visual_min_inliers)


def _vote_json(matcher: Any, vote: Any) -> dict[str, Any]:
    cell = matcher.pack.cells[vote.cell]
    return {"cell": cell.id, "lat": round(cell.lat, 5), "lon": round(cell.lon, 5), "votes": vote.votes,
            "fragments": vote.fragments, "similarity": vote.best_score, "referenceDate": cell.acquired[:8]}  # fmt: skip


def to_candidates(matcher: Any, result: Any, min_inliers: int) -> list[LocationCandidate]:
    """LocationCandidates (at most one) from a matcher Result."""
    from app.services.visual.matcher import cell_outline

    details: dict[str, Any] = {
        "pack": matcher.name,
        "shortlist": [_vote_json(matcher, v) for v in result.shortlist[:SHORTLIST_IN_DETAILS]],
        "attempts": result.attempts,
        "seconds": result.seconds,
    }
    v = result.verified
    if v is not None:
        geometry = polygon_from_lonlat(v.outline)
        if geometry is not None:
            cell = matcher.pack.cells[v.vote.cell]
            details.update({
                "checked": True,
                "inliers": v.fit.inliers,
                "matches": v.fit.matches,
                "assumedResolutionM": v.gsd_assumed,
                "groundResolutionM": round(v.ground_resolution_m, 3),
                "rotationDeg": round(v.fit.rotation_deg, 2),
                "reference": {"cell": cell.id, "product": cell.product, "date": cell.acquired[:8]},
            })  # fmt: skip
            ambiguous = result.ambiguous_with is not None
            if ambiguous:
                a = result.ambiguous_with
                details["ambiguousWith"] = {"lon": round(a.centre[0], 5), "lat": round(a.centre[1], 5),
                                             "inliers": a.fit.inliers}  # fmt: skip
            label = f"Visual match: {v.fit.inliers} features agree with reference {cell.id} ({cell.acquired[:8]})"
            return [LocationCandidate(geometry, confidence(v.fit.inliers, min_inliers, ambiguous),
                                      LocationMethod.VISUAL, label, details)]  # fmt: skip
    if not result.shortlist:
        return []
    top = matcher.pack.cells[result.shortlist[0].cell]
    outline = cell_outline(top)
    geometry = polygon_from_lonlat(outline) if outline else None
    if geometry is None:
        return []
    details["checked"] = False
    label = f"Similar-looking area, not confirmed (reference {top.id})"
    return [LocationCandidate(geometry, UNCONFIRMED_CONFIDENCE, LocationMethod.VISUAL, label, details)]
