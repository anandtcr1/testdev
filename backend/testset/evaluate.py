"""Run the metadata step on every test item and compare with the truth.

    python -m testset.evaluate [--dir /testdata] [--groups satellite-rpc,...]

Pass rules:
* expect "none":      no location found (metadata stripped: the metadata step must not guess).
* expect "review":    a footprint below the review threshold, within tolerance of the truth.
* expect "footprint": a footprint at or above the threshold whose outline is within tolerance_m
                      of the truth (Hausdorff distance: the furthest any point of one outline is
                      from the other). Real drone photos: the GCP pixels, projected through the
                      photo's own pose, land within 5 % of the flying height + 2 m of the
                      surveyed points (median over the photo's GCPs).
Writes results.jsonl and report.md next to the manifest.
"""

from __future__ import annotations

import argparse
import json
import logging
import statistics
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
from shapely import wkt

from app.config import get_settings
from app.ingest.sidecars import match_sidecars
from app.ingest.validation import InvalidImageError, validate_file
from app.services.metadata import MetadataStep, exif_gps
from app.services.metadata_drone import project_pixels, read_pose
from app.services.types import ImageInput
from testset.manifest import DEFAULT_DIR, Item, load
from testset.metrics import compare, distance_m

LOG = logging.getLogger(__name__)
ALL_EXTENSIONS = frozenset({".tif", ".tiff", ".jp2", ".j2k", ".ntf", ".nitf", ".jpg", ".jpeg", ".png"})


def _north_east(lon0: float, lat0: float, lon: float, lat: float) -> tuple[float, float]:
    from pyproj import Geod

    az, _, dist = Geod(ellps="WGS84").inv(lon0, lat0, lon, lat)
    return dist * np.cos(np.radians(az)), dist * np.sin(np.radians(az))


def gcp_rule_m(altitude_m: float) -> float:
    return 0.05 * altitude_m + 2.0


def image_input(item: Item, root: Path) -> ImageInput:
    paths = [Path(f) if Path(f).is_absolute() else root / f for f in item.files]
    image = paths[0]
    kind = validate_file(image, image.name, ALL_EXTENSIONS)
    names = {p.name: p for p in paths[1:]}
    sidecars = {k: names[n].read_bytes() for k, n in match_sidecars(image.name, list(names)).items()}
    return ImageInput(data=image.read_bytes(), filename=image.name, mime_type=kind.mime_type, sidecars=sidecars)


def _gcp_errors(item: Item, data: bytes) -> dict[str, Any]:
    pose = read_pose(data, exif_gps(data))
    if pose is None:
        return {"gcpError": "no camera pose"}
    cols = np.array([g["col"] for g in item.gcps])
    rows = np.array([g["row"] for g in item.gcps])
    lons, lats, clipped = project_pixels(pose, cols, rows, get_settings().drone_max_range_m)
    errors = [
        distance_m(float(lo), float(la), g["lon"], g["lat"]) for lo, la, g in zip(lons, lats, item.gcps, strict=True)
    ]
    ranges = [distance_m(pose.lon, pose.lat, g["lon"], g["lat"]) for g in item.gcps]
    # Split the error into a shift common to all GCPs (typically the drone's GPS position error)
    # and what is left (camera geometry: angles, focal length, lens distortion, terrain).
    vectors = np.array(
        [_north_east(g["lon"], g["lat"], float(lo), float(la)) for lo, la, g in zip(lons, lats, item.gcps, strict=True)]
    )
    offset = vectors.mean(axis=0)
    residual = np.hypot(*(vectors - offset).T)
    split = (
        {"offsetNorthM": round(float(offset[0]), 2), "offsetEastM": round(float(offset[1]), 2),
         "residualMedianM": round(float(np.median(residual)), 2)}
        if len(item.gcps) >= 3 else {}
    )  # fmt: skip
    return {
        **split,
        "gcpErrorsM": [round(e, 2) for e in errors],
        "gcpMedianM": round(statistics.median(errors), 2),
        "gcpMaxM": round(max(errors), 2),
        "gcpRangeM": [round(r, 1) for r in ranges],
        "gcpClipped": int(clipped.sum()),
        "altitudeM": pose.altitude_m,
        "pitchDeg": pose.pitch_deg,
        "yawDeg": pose.yaw_deg,
        "ruleM": round(gcp_rule_m(pose.altitude_m), 2),
    }


def evaluate_item(item: Item, root: Path, step: MetadataStep, threshold: float) -> dict[str, Any]:
    started = time.perf_counter()
    result: dict[str, Any] = {"id": item.id, "group": item.group, "variant": item.variant, "expect": item.expect,
                              "toleranceM": item.tolerance_m, "attributes": item.attributes}  # fmt: skip
    try:
        image = image_input(item, root)
    except (OSError, InvalidImageError) as exc:
        return {**result, "passed": False, "reason": f"cannot read: {exc}"}
    candidates = step.locate(image)
    cand = candidates[0] if candidates else None
    result["seconds"] = round(time.perf_counter() - started, 3)
    if cand is not None:
        result.update(method=cand.method.value, georef=cand.details.get("georef"), confidence=cand.confidence,
                      geometryType=cand.geometry.geom_type, label=cand.label)  # fmt: skip
        if "validWindow" in cand.details:
            result["validWindow"] = cand.details["validWindow"]
    if item.expect == "none":
        passed = cand is None
        return {**result, "passed": passed, "reason": "" if passed else "found a location in a stripped file"}
    if cand is None:
        return {**result, "passed": False, "reason": "no location found"}
    confident = cand.confidence >= threshold
    if item.expect == "review" and confident:
        return {**result, "passed": False, "reason": f"confidence {cand.confidence} should be below {threshold}"}
    if item.expect == "footprint" and not confident:
        return {**result, "passed": False, "reason": f"confidence {cand.confidence} below {threshold}"}
    if item.gcps:
        g = _gcp_errors(item, image.data)
        result.update(g)
        if "gcpMedianM" not in g:
            return {**result, "passed": False, "reason": g.get("gcpError", "")}
        passed = g["gcpMedianM"] <= g["ruleM"]
        return {
            **result,
            "passed": passed,
            "reason": "" if passed else f"median GCP error {g['gcpMedianM']} m > {g['ruleM']} m",
        }
    if cand.geometry.geom_type != "Polygon":
        return {**result, "passed": False, "reason": f"a {cand.geometry.geom_type}, not a footprint"}
    cmp = compare(cand.geometry, wkt.loads(item.truth_wkt or "POLYGON EMPTY"))
    result.update(hausdorffM=round(cmp.hausdorff_m, 3), centroidM=round(cmp.centroid_m, 3), iou=round(cmp.iou, 5),
                  areaRatio=round(cmp.area_ratio, 5))  # fmt: skip
    tol = item.tolerance_m or 0.0
    passed = cmp.hausdorff_m <= tol
    return {
        **result,
        "passed": passed,
        "reason": "" if passed else f"outline {cmp.hausdorff_m:.2f} m from truth > {tol:.2f} m",
    }


# ----------------------------------------------------------------------------- report


def _fmt(values: list[float]) -> str:
    if not values:
        return "–"
    v = sorted(values)
    p95 = v[min(len(v) - 1, round(0.95 * (len(v) - 1)))]
    return f"{statistics.median(v):.2f} / {p95:.2f} / {v[-1]:.2f}"


def report(results: list[dict[str, Any]], threshold: float) -> str:
    lines = ["# Location test set: metadata step", "",
             (f"Review threshold {threshold}. Distances in metres; \"med / p95 / max\" of the outline "
              "distance (Hausdorff) to the truth."), ""]  # fmt: skip
    passed = sum(r["passed"] for r in results)
    lines += [f"**{passed} of {len(results)} items pass.**", "", "## By group and variant", "",
              "| group | variant | items | pass | outline error med / p95 / max (m) |", "|---|---|---|---|---|"]  # fmt: skip
    groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in results:
        groups[(r["group"], r["variant"])].append(r)
    for (group, variant), rs in sorted(groups.items()):
        errs = [r["hausdorffM"] for r in rs if "hausdorffM" in r]
        lines.append(f"| {group} | {variant} | {len(rs)} | {sum(r['passed'] for r in rs)} | {_fmt(errs)} |")

    rpc = [r for r in results if r["group"] == "satellite-rpc" and r["expect"] == "footprint"]
    if rpc:
        lines += ["", "## Raw satellite scenes (RPC, no DEM) by scene", "",
                  ("Without a DEM the step projects at the model's mean height; the error grows with the terrain's "
                   "distance from that height and with the off-nadir angle. Tolerance = 5 m + 1.2 x that effect."), "",
                  "| scene | terrain | off-nadir ° | season | relief along outline (m) | items | pass | error med / max (m) | tolerance (m) | vs Maxar outline (m) |",
                  "|---|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
        by_scene: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in rpc:
            by_scene[r["id"].rsplit("-w", 1)[0].removesuffix("-full")].append(r)
        for scene, rs in sorted(by_scene.items(), key=lambda kv: kv[1][0]["attributes"].get("offNadirDeg") or 0):
            a = rs[0]["attributes"]
            errs = [r["hausdorffM"] for r in rs if "hausdorffM" in r]
            relief = max(r["attributes"].get("terrainMaxM", 0) - r["attributes"].get("terrainMinM", 0) for r in rs)
            maxar = next(
                (
                    r["attributes"].get("vsMaxarOutline", {}).get("hausdorffM")
                    for r in rs
                    if "vsMaxarOutline" in r["attributes"]
                ),
                None,
            )
            tols = [r["toleranceM"] for r in rs if r["toleranceM"]]
            lines.append(
                f"| {scene} | {a.get('terrain')} | {a.get('offNadirDeg')} | {a.get('season')} | {relief:.0f} | {len(rs)} | "
                f"{sum(r['passed'] for r in rs)} | {statistics.median(errs):.1f} / {max(errs):.1f} | "
                f"{min(tols):.1f}–{max(tols):.1f} | {maxar if maxar is not None else '–'} |"
            )

    real = [r for r in results if r["group"] == "drone-real" and r["expect"] == "footprint"]
    if real:
        lines += ["", "## Real drone photos against surveyed GCPs", "",
                  ("Each GCP's pixel projected through the photo's XMP pose, compared with the surveyed point. "
                   "With 3+ GCPs the error is split into a shift common to all of them (usually the drone's GPS "
                   "error) and the residual (camera geometry)."), "",
                  "| photo | altitude (m) | pitch ° | yaw ° | GCPs | error med / max (m) | common shift N / E (m) | residual med (m) | rule (m) | pass |",
                  "|---|---|---|---|---|---|---|---|---|---|"]  # fmt: skip
        for r in real:
            shift = f"{r['offsetNorthM']:+.1f} / {r['offsetEastM']:+.1f}" if "offsetNorthM" in r else "–"
            lines.append(f"| {r['id']} | {r.get('altitudeM', '–')} | {r.get('pitchDeg', '–')} | {r.get('yawDeg', '–')} | "
                         f"{len(r.get('gcpErrorsM', []))} | {r.get('gcpMedianM', '–')} / {r.get('gcpMaxM', '–')} | "
                         f"{shift} | {r.get('residualMedianM', '–')} | {r.get('ruleM', '–')} | {'yes' if r['passed'] else 'NO'} |")  # fmt: skip

    synth = [r for r in results if r["group"] == "drone-synthetic" and r["expect"] == "footprint"]
    if synth:
        lines += [
            "",
            "## Synthetic drone photos by view",
            "",
            "| view | items | pass | error med / max (m) |",
            "|---|---|---|---|",
        ]
        views: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for r in synth:
            a = r["attributes"]
            view = "clipped at horizon" if a.get("clipped") else ("nadir" if a.get("pitchDeg", 0) <= -80 else "oblique")
            views[view].append(r)
        for view, rs in sorted(views.items()):
            errs = [r["hausdorffM"] for r in rs if "hausdorffM" in r]
            lines.append(
                f"| {view} | {len(rs)} | {sum(r['passed'] for r in rs)} | {statistics.median(errs):.3f} / {max(errs):.3f} |"
            )

    ortho = [r for r in results if r["group"] == "satellite-ortho"]
    if ortho:
        lines += [
            "",
            "## Sentinel-2 crops by season and sky",
            "",
            "| season | sky | items | pass |",
            "|---|---|---|---|",
        ]
        cells: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for r in ortho:
            cells[(str(r["attributes"].get("season")), str(r["attributes"].get("sky")))].append(r)
        for (season, sky), rs in sorted(cells.items()):
            lines.append(f"| {season} | {sky} | {len(rs)} | {sum(r['passed'] for r in rs)} |")

    failures = [r for r in results if not r["passed"]]
    lines += ["", "## Failures", ""]
    lines += [f"- `{r['id']}`: {r['reason']}" for r in failures] or ["None."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--groups", default="", help="comma-separated groups (default: all)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    groups = {g for g in args.groups.split(",") if g}
    items = [i for i in load(args.dir) if not groups or i.group in groups]
    threshold = get_settings().review_confidence_threshold
    step = MetadataStep()
    results = []
    for item in items:
        results.append(evaluate_item(item, args.dir, step, threshold))
        if not results[-1]["passed"]:
            LOG.warning("FAIL %s: %s", item.id, results[-1]["reason"])
    with (args.dir / "results.jsonl").open("w") as fh:
        for r in results:
            fh.write(json.dumps(r) + "\n")
    (args.dir / "report.md").write_text(report(results, threshold))
    passed = sum(r["passed"] for r in results)
    print(f"{passed}/{len(results)} passed; report: {args.dir / 'report.md'}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
