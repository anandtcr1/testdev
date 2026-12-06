"""Real drone photos with surveyed ground control points (OpenDroneMap example datasets).

Each GCP line says: this surveyed ground point appears at pixel (x, y) of photo P. That is ground
truth for the camera model itself, independent of anything in this code base: the evaluation
projects each GCP's pixel through the photo's own XMP pose and measures how far from the
surveyed point it lands. sheffield_cross is a DJI Phantom 3 flying obliquely (gimbal -75°, not
north-up); helenenschacht an Autel EVO II with RTK positions and GCPs surveyed to 1-2 cm.
A stripped copy of each photo (no EXIF/XMP) is added for the visual step (expect nothing).
"""

from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import Path

from pyproj import CRS, Transformer

from testset import fetch
from testset.manifest import Item
from testset.sources import DRONE_DATASETS, DroneDataset
from testset.writers import without_metadata

LOG = logging.getLogger(__name__)


def parse_gcp_file(text: str) -> tuple[CRS, list[dict[str, float | str]]]:
    """ODM gcp_list.txt: a CRS line, then "geo_x geo_y geo_z im_x im_y image [extra]" per line."""
    lines = [line.strip() for line in text.splitlines() if line.strip() and not line.startswith("#")]
    crs = CRS.from_user_input(lines[0])
    rows: list[dict[str, float | str]] = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) < 6:
            continue
        rows.append({"x": float(parts[0]), "y": float(parts[1]), "z": float(parts[2]),
                     "col": float(parts[3]), "row": float(parts[4]), "image": parts[5]})  # fmt: skip
    return crs, rows


def _dataset(ds: DroneDataset, out: Path, cache: Path) -> list[Item]:
    crs, rows = parse_gcp_file(fetch.get_text(f"{ds.raw_base}/{ds.gcp_file}"))
    to_wgs84 = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    by_image: dict[str, list[dict[str, float]]] = defaultdict(list)
    for r in rows:
        lon, lat = to_wgs84.transform(r["x"], r["y"])
        by_image[str(r["image"])].append({"col": r["col"], "row": r["row"], "lon": lon, "lat": lat, "z": r["z"]})  # type: ignore[dict-item]
    chosen = sorted(by_image, key=lambda name: (-len(by_image[name]), name))[: ds.max_images]
    folder = out / "drone-real" / ds.id
    folder.mkdir(parents=True, exist_ok=True)
    items: list[Item] = []
    for name in sorted(chosen):
        src = fetch.download(f"{ds.raw_base}/{ds.image_dir}{name}", cache / "drone" / ds.id)
        dest = folder / name
        if not dest.exists():
            dest.write_bytes(src.read_bytes())
        stripped = folder / f"stripped_{Path(name).stem}.jpg"
        if not stripped.exists():
            stripped.write_bytes(without_metadata(src.read_bytes()))
        attrs = {"dataset": ds.id, "camera": ds.camera, "gcpCount": len(by_image[name]), "gcpCrs": crs.to_string()}
        base = f"{ds.id}-{Path(name).stem}"
        rel = folder.relative_to(out)
        items.append(Item(id=base, group="drone-real", variant="dji-xmp", files=[str(rel / name)], expect="footprint",
                          truth_wkt=None, truth_source="surveyed GCPs (pixel -> ground)", attributes=attrs,
                          gcps=by_image[name]))  # fmt: skip
        items.append(Item(id=f"{base}-stripped", group="drone-real", variant="stripped", files=[str(rel / stripped.name)],
                          expect="none", truth_wkt=None, truth_source="surveyed GCPs", attributes=attrs,
                          gcps=by_image[name]))  # fmt: skip
    LOG.info("%s: %d photos with %d GCP observations", ds.id, len(chosen), sum(len(by_image[n]) for n in chosen))
    return items


def build(out: Path, cache: Path) -> list[Item]:
    items: list[Item] = []
    for ds in DRONE_DATASETS:
        items += _dataset(ds, out, cache)
    return items
