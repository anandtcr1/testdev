"""Synthetic drone photos rendered from OpenAerialMap orthophotos with known camera poses.

The camera is built here from east-north-up basis vectors (heading, then depression below the
horizon, then roll about the lens axis): a different derivation from the application's
yaw-pitch-roll matrices, so a sign or order mistake in either shows up as a mismatch. Poses
cover nadir and oblique views, all headings, roll, 30-120 m altitude, and views reaching the
horizon (cut off at DRONE_MAX_RANGE_M like the application does). The ground is flat at the
take-off height, which is what the application assumes: real terrain is tested by drone-real.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path

import numpy as np
import rasterio
from pyproj import Geod, Transformer
from rasterio.enums import Resampling
from rasterio.windows import from_bounds
from shapely.geometry import Polygon

from app.config import get_settings
from testset.geo import outline_pixels
from testset.manifest import Item
from testset.sources import OAM_BASES, OrthoBase
from testset.writers import FULL_FRAME_DIAGONAL_MM, drone_jpeg, without_metadata

LOG = logging.getLogger(__name__)
GEOD = Geod(ellps="WGS84")
SIZE = (1200, 900)
FOCAL35 = 24.0
# (altitude m, yaw °, pitch °, roll °)
POSES = (
    (80.0, 0.0, -90.0, 0.0),
    (60.0, 37.0, -90.0, 0.0),
    (120.0, 200.0, -85.0, 3.0),
    (50.0, 300.0, -70.0, 0.0),
    (70.0, 95.0, -60.0, -5.0),
    (40.0, 135.0, -45.0, 0.0),
    (100.0, 250.0, -55.0, 8.0),
    (30.0, 15.0, -25.0, 0.0),  # top of the view above the horizon: clipped
)


def camera_rays(yaw: float, pitch: float, roll: float, cols: np.ndarray, rows: np.ndarray,
                focal: float, cx: float, cy: float) -> np.ndarray:  # fmt: skip
    """Unit-free ray directions (E, N, U) for pixel positions."""
    y, p, r = (math.radians(v) for v in (yaw, pitch, roll))
    forward = np.array([math.sin(y) * math.cos(p), math.cos(y) * math.cos(p), math.sin(p)])
    right0 = np.array([math.cos(y), -math.sin(y), 0.0])
    up0 = np.cross(right0, forward)
    right = right0 * math.cos(r) - up0 * math.sin(r)
    up = up0 * math.cos(r) + right0 * math.sin(r)
    xn = (cols - cx) / focal
    yn = (rows - cy) / focal
    return forward[:, None] + right[:, None] * xn - up[:, None] * yn


def ground_enu(rays: np.ndarray, altitude: float, max_range: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(east, north) where rays meet flat ground `altitude` below, cut off at max_range."""
    east, north, upc = rays
    horizontal = np.hypot(east, north)
    hits = upc < -1e-9
    t = np.where(hits, altitude / np.where(hits, -upc, 1.0), np.inf)
    clipped = ~hits | (t * horizontal > max_range)
    t = np.where(clipped, max_range / np.maximum(horizontal, 1e-12), t)
    return east * t, north * t, clipped


def _lonlat(lon: float, lat: float, east: np.ndarray, north: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    dist = np.hypot(east, north)
    az = np.degrees(np.arctan2(east, north))
    lons, lats, _ = GEOD.fwd(np.full_like(dist, lon), np.full_like(dist, lat), az, dist)
    return np.asarray(lons), np.asarray(lats)


def _render(ds: rasterio.DatasetReader, lon0: float, lat0: float, pose: tuple[float, float, float, float],
            focal: float, max_range: float) -> tuple[np.ndarray, Polygon, bool]:  # fmt: skip
    altitude, yaw, pitch, roll = pose
    width, height = SIZE
    cx, cy = width / 2, height / 2
    # truth outline (same sampling as the application: 16 points per edge)
    oc, orow = outline_pixels(width, height)
    e, n, clip = ground_enu(camera_rays(yaw, pitch, roll, oc, orow, focal, cx, cy), altitude, max_range)
    lons, lats = _lonlat(lon0, lat0, e, n)
    truth = Polygon(zip(lons, lats, strict=True))
    # pixels: every output pixel's ground point, sampled from the orthophoto (nearest neighbour)
    cols, rows = np.meshgrid(np.arange(width) + 0.5, np.arange(height) + 0.5)
    e, n, sky = ground_enu(
        camera_rays(yaw, pitch, roll, cols.ravel(), rows.ravel(), focal, cx, cy), altitude, max_range
    )
    plons, plats = _lonlat(lon0, lat0, e, n)
    xs, ys = Transformer.from_crs("EPSG:4326", ds.crs, always_xy=True).transform(plons, plats)
    left, bottom, right, top = min(xs), min(ys), max(xs), max(ys)
    window = from_bounds(left, bottom, right, top, ds.transform).round_offsets().round_lengths()
    gsd = altitude / focal
    scale = max(1.0, gsd / abs(ds.transform.a), window.width / 4096, window.height / 4096)
    out_shape = (3, max(1, int(window.height / scale)), max(1, int(window.width / scale)))
    arr = ds.read(
        [1, 2, 3], window=window, out_shape=out_shape, resampling=Resampling.average, boundless=True, fill_value=0
    )
    wt = ds.window_transform(window) * rasterio.Affine.scale(window.width / out_shape[2], window.height / out_shape[1])
    c, r = ~wt * (np.asarray(xs), np.asarray(ys))
    c = np.clip(np.asarray(c).astype(int), 0, out_shape[2] - 1)
    r = np.clip(np.asarray(r).astype(int), 0, out_shape[1] - 1)
    img = arr[:, r, c].reshape(3, height, width)
    img[:, sky.reshape(height, width)] = np.array([170, 200, 230], dtype=np.uint8)[:, None]  # sky
    return img.astype(np.uint8), truth, bool(clip.any())


def _base(base: OrthoBase, out: Path, max_range: float) -> list[Item]:
    folder = out / "drone-synthetic" / base.id
    folder.mkdir(parents=True, exist_ok=True)
    rel = folder.relative_to(out)
    focal = FOCAL35 / FULL_FRAME_DIAGONAL_MM * math.hypot(*SIZE)
    items: list[Item] = []
    with rasterio.open(f"/vsicurl/{base.url}") as ds:
        cx, cy = (ds.bounds.left + ds.bounds.right) / 2, (ds.bounds.bottom + ds.bounds.top) / 2
        lon0, lat0 = Transformer.from_crs(ds.crs, "EPSG:4326", always_xy=True).transform(cx, cy)
        for k, pose in enumerate(POSES):
            img, truth, clipped = _render(ds, lon0, lat0, pose, focal, max_range)
            altitude, yaw, pitch, roll = pose
            name = f"DJI_{k:04d}.JPG"
            data = drone_jpeg(img, lat0, lon0, altitude=altitude, yaw=yaw, pitch=pitch, roll=roll,
                              focal35=FOCAL35, model="FC-SYNTH")  # fmt: skip
            (folder / name).write_bytes(data)
            (folder / f"stripped_{k:04d}.jpg").write_bytes(without_metadata(data))
            attrs = {"base": base.id, "note": base.note, "altitudeM": altitude, "yawDeg": yaw, "pitchDeg": pitch,
                     "rollDeg": roll, "clipped": clipped, "focal35": FOCAL35}  # fmt: skip
            tol = 0.005 * altitude + 0.05
            ident = f"{base.id}-{k:02d}"
            items.append(Item(id=ident, group="drone-synthetic", variant="dji-xmp", files=[str(rel / name)],
                              expect="footprint", truth_wkt=truth.wkt, truth_source="camera pose it was rendered with",
                              tolerance_m=tol, attributes=attrs))  # fmt: skip
            items.append(Item(id=f"{ident}-stripped", group="drone-synthetic", variant="stripped",
                              files=[str(rel / f"stripped_{k:04d}.jpg")], expect="none", truth_wkt=truth.wkt,
                              truth_source="camera pose it was rendered with", tolerance_m=tol, attributes=attrs))  # fmt: skip
    LOG.info("%s: %d synthetic photos", base.id, len(POSES))
    return items


def build(out: Path, cache: Path) -> list[Item]:
    max_range = get_settings().drone_max_range_m
    items: list[Item] = []
    for base in OAM_BASES:
        items += _base(base, out, max_range)
    return items
