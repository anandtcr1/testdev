"""The location test-set tooling, offline: variant writers + evaluator, and the two camera models.

The drone check compares the application's camera (yaw-pitch-roll matrices, NED) with the test
set's independently derived one (ENU basis vectors) over many poses.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest
from pyproj import CRS
from rasterio.transform import from_origin
from shapely.geometry import Polygon

from app.services.metadata import MetadataStep
from testset.drone_real import parse_gcp_file
from testset.drone_synthetic import _lonlat, camera_rays, ground_enu
from testset.evaluate import evaluate_item
from testset.geo import outline_pixels
from testset.manifest import Item, load, save
from testset.satellite_ortho import VARIANTS, write_variants
from testset.writers import drone_jpeg


def test_ortho_variants_round_trip(tmp_path: Path) -> None:
    """Every map-georeferencing form, rotated and not, is read back to its exact footprint."""
    rng = np.random.default_rng(1)
    arr = (rng.random((3, 200, 240)) * 250).astype("uint8")
    transform = from_origin(322_000, 2_793_000, 10, 10)  # UTM 40N, near Dubai
    crs = CRS.from_epsg(32640)
    items: list[Item] = []
    for k in range(len(VARIANTS)):
        items += write_variants(tmp_path / f"crop{k}", tmp_path, f"crop{k}", arr, transform, crs, k, {"site": "test"})
    save(items, tmp_path)
    step = MetadataStep()
    results = [evaluate_item(item, tmp_path, step, threshold=0.6) for item in load(tmp_path)]
    failed = [(r["id"], r["reason"]) for r in results if not r["passed"]]
    assert not failed
    assert {r["variant"] for r in results} == {"geotiff", "stripped", *VARIANTS}
    assert max(r["hausdorffM"] for r in results if "hausdorffM" in r) < 1.0  # well under a pixel


POSES = [
    (80, 0, -90, 0), (60, 37, -90, 0), (120, 200, -85, 3), (50, 300, -70, 0), (70, 95, -60, -5),
    (40, 135, -45, 0), (100, 250, -55, 8), (30, 15, -25, 0), (45, 359, -30, -12),
]  # fmt: skip


@pytest.mark.parametrize("altitude,yaw,pitch,roll", POSES)
def test_application_camera_matches_independent_camera(
    tmp_path: Path, altitude: float, yaw: float, pitch: float, roll: float
) -> None:
    lat, lon, size, focal35 = 25.2, 55.27, (400, 300), 24.0
    focal = focal35 / 43.2666 * math.hypot(*size)
    cols, rows = outline_pixels(*size)
    e, n, _ = ground_enu(camera_rays(yaw, pitch, roll, cols, rows, focal, size[0] / 2, size[1] / 2), altitude, 2000.0)
    truth = Polygon(zip(*_lonlat(lon, lat, e, n), strict=True))
    (tmp_path / "DJI.JPG").write_bytes(
        drone_jpeg(None, lat, lon, altitude=altitude, yaw=yaw, pitch=pitch, roll=roll, size=size, focal35=focal35)
    )
    item = Item(id="p", group="drone-synthetic", variant="dji-xmp", files=["DJI.JPG"], expect="footprint",
                truth_wkt=truth.wkt, truth_source="test", tolerance_m=0.01)  # fmt: skip
    result = evaluate_item(item, tmp_path, MetadataStep(), threshold=0.6)
    assert result["passed"], result["reason"]


def test_parse_gcp_files() -> None:
    crs, rows = parse_gcp_file("+proj=utm +zone=17 +datum=WGS84 +units=m +no_defs\n333158.20\t3102916.18\t3\t2699.43\t1668.72\tDJI_0065.JPG\n")
    assert crs.to_epsg() == 32617 and rows[0]["image"] == "DJI_0065.JPG" and rows[0]["col"] == pytest.approx(2699.43)
    crs, rows = parse_gcp_file("EPSG:4326\n16.47592207 47.64350399 463.662 2501.09 2452.00 MAX_0029.JPG 1\n")
    assert crs.to_epsg() == 4326 and rows[0]["x"] == pytest.approx(16.47592207)
