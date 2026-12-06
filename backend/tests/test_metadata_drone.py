"""Step 1, drone photos: XMP parsing and the camera footprint (checked against hand geometry)."""

from __future__ import annotations

import math

import numpy as np
import pytest
from pyproj import Geod

from app.models import LocationMethod
from app.services.metadata import MetadataStep
from app.services.metadata_drone import (
    FULL_FRAME_DIAGONAL_MM,
    DronePose,
    pose_footprint,
    project_pixels,
    read_pose,
    read_xmp,
)
from app.services.types import ImageInput
from tests.fixtures import DUBAI, drone_jpeg_bytes

GEOD = Geod(ellps="WGS84")
LON, LAT = DUBAI


def _pose(**kw: float) -> DronePose:
    base = {"lat": LAT, "lon": LON, "altitude_m": 100.0, "yaw_deg": 0.0, "pitch_deg": -90.0, "roll_deg": 0.0,
                "focal_px": 500.0, "cx": 200.0, "cy": 150.0, "width": 400, "height": 300}  # fmt: skip
    base.update(kw)
    return DronePose(**base)  # type: ignore[arg-type]


def _north_east(lon: float, lat: float) -> tuple[float, float]:
    az, _, dist = GEOD.inv(LON, LAT, lon, lat)
    return dist * math.cos(math.radians(az)), dist * math.sin(math.radians(az))


def _ground(pose: DronePose, col: float, row: float) -> tuple[float, float]:
    lons, lats, clipped = project_pixels(pose, np.array([col]), np.array([row]), 5000.0)
    assert not clipped[0]
    return _north_east(float(lons[0]), float(lats[0]))


@pytest.mark.parametrize("prefix", ["drone-dji", "drone"])  # DJI and Autel use different prefixes
def test_read_xmp_by_namespace_not_prefix(prefix: str) -> None:
    xmp = read_xmp(drone_jpeg_bytes(LAT, LON, altitude=62.4, yaw=92.5, pitch=-75.1, prefix=prefix))
    assert xmp["RelativeAltitude"] == "+62.40"
    assert xmp["GimbalYawDegree"] == "+92.50"
    assert xmp["tiff:Model"] == "FC-TEST"


def test_nadir_footprint_matches_field_of_view() -> None:
    """Straight down, yaw 0: a rectangle centred on the drone, top edge to the north."""
    pose = _pose()
    half_w, half_h = 100.0 * 200 / 500, 100.0 * 150 / 500  # altitude * (half size / focal)
    n, e = _ground(pose, 0, 0)  # top-left pixel corner
    assert n == pytest.approx(half_h, abs=0.01) and e == pytest.approx(-half_w, abs=0.01)
    n, e = _ground(pose, 400, 300)
    assert n == pytest.approx(-half_h, abs=0.01) and e == pytest.approx(half_w, abs=0.01)
    poly, clipped = pose_footprint(pose, 2000.0)
    assert poly is not None and not clipped
    area = abs(GEOD.geometry_area_perimeter(poly)[0])
    assert area == pytest.approx(4 * half_w * half_h, rel=1e-3)


def test_yaw_rotates_the_footprint_clockwise() -> None:
    """Yaw 90° (facing east): the top of the image is east of the drone."""
    n, e = _ground(_pose(yaw_deg=90.0), 200, 0)
    assert n == pytest.approx(0.0, abs=0.01) and e == pytest.approx(100.0 * 150 / 500, abs=0.01)


def test_oblique_centre_lands_forward() -> None:
    """Pitch -45°, yaw 30°: the image centre is `altitude` metres away, bearing 30°."""
    n, e = _ground(_pose(pitch_deg=-45.0, yaw_deg=30.0), 200, 150)
    assert math.hypot(n, e) == pytest.approx(100.0, abs=0.01)
    assert math.degrees(math.atan2(e, n)) == pytest.approx(30.0, abs=0.01)
    # the image top looks further away than the bottom
    assert math.hypot(*_ground(_pose(pitch_deg=-45.0), 200, 0)) > math.hypot(*_ground(_pose(pitch_deg=-45.0), 200, 300))


def test_roll_spins_the_view_about_the_optical_axis() -> None:
    """Roll turns the picture around the lens axis: the centre stays, the corners move.

    Looking straight down, roll and yaw are the same rotation (Euler angles at pitch -90°).
    """
    for col, row in ((0, 0), (400, 0), (200, 150)):
        assert _ground(_pose(roll_deg=10.0), col, row) == pytest.approx(_ground(_pose(yaw_deg=10.0), col, row), abs=1e-6)
    oblique, rolled = _pose(pitch_deg=-45.0), _pose(pitch_deg=-45.0, roll_deg=10.0)
    assert _ground(rolled, 200, 150) == pytest.approx(_ground(oblique, 200, 150), abs=1e-6)
    # rolled right: the top-right corner now looks further down (nearer) than the top-left
    assert math.hypot(*_ground(rolled, 400, 0)) < math.hypot(*_ground(rolled, 0, 0))


def test_view_reaching_the_horizon_is_clipped() -> None:
    pose = _pose(pitch_deg=-10.0)
    poly, clipped = pose_footprint(pose, 2000.0)
    assert poly is not None and clipped
    far = max(math.hypot(*_north_east(x, y)) for x, y in poly.exterior.coords)
    assert far == pytest.approx(2000.0, rel=1e-3)


def test_focal_length_from_35mm_equivalent() -> None:
    pose = read_pose(drone_jpeg_bytes(LAT, LON, focal35=24.0, size=(400, 300)), (LAT, LON))
    assert pose is not None and pose.focal_source == "35mm-equivalent"
    assert pose.focal_px == pytest.approx(24.0 / FULL_FRAME_DIAGONAL_MM * 500.0)


def test_calibrated_focal_length_wins() -> None:
    pose = read_pose(drone_jpeg_bytes(LAT, LON, calibrated_px=777.0), (LAT, LON))
    assert pose is not None and pose.focal_px == pytest.approx(777.0) and pose.focal_source == "calibrated"


def test_step_returns_drone_footprint() -> None:
    data = drone_jpeg_bytes(LAT, LON, altitude=80.0, yaw=45.0, pitch=-88.0)
    [cand] = MetadataStep().locate(ImageInput(data, "DJI_0001.JPG", "image/jpeg"))
    assert cand.method is LocationMethod.EXIF
    assert cand.geometry.geom_type == "Polygon" and cand.geometry.contains(cand.geometry.centroid)
    assert cand.confidence == pytest.approx(0.9)
    assert cand.details["georef"] == "drone-camera" and cand.details["pose"]["yaw_deg"] == pytest.approx(45.0)


def test_step_falls_back_to_gps_point_without_focal_length() -> None:
    data = drone_jpeg_bytes(LAT, LON, focal35=None)
    [cand] = MetadataStep().locate(ImageInput(data, "DJI_0002.JPG", "image/jpeg"))
    assert cand.geometry.geom_type == "Point"


def test_no_gps_anywhere_means_no_footprint() -> None:
    data = drone_jpeg_bytes(LAT, LON, gps=False)
    assert MetadataStep().locate(ImageInput(data, "DJI_0003.JPG", "image/jpeg")) == []
