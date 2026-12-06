"""Geometric check of a shortlisted cell: does the query really show that place, and where exactly?

1. Reference frame: the pack's imagery of the cell and its neighbours in the cell's UTM grid at
   10 m, large enough to contain the query wherever it overlaps the cell.
2. SIFT keypoints on both (contrast-equalised greyscale, CLAHE), RootSIFT descriptors, nearest
   neighbours with Lowe's ratio test.
3. A similarity transform (shift, rotation, uniform scale) fitted with RANSAC. Accepted only if
   enough matches agree (min_inliers), the scale is plausible for the assumed ground resolution,
   and the agreeing points are spread over the query (not one cluster, e.g. on clouds).

Keypoints of each reference image are computed once and cached (CACHED_CELLS per process).

Measured on the test sites (Sentinel-2 crops, other dates and seasons than the reference): right
cells give 50-1000 agreeing matches and place the image within 3-15 m; wrong cells give few, and
the scale and spread checks reject the degenerate fits that sometimes reach 30-40.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from pyproj import Transformer
from rasterio.transform import Affine

from app.services.visual.pack import Cell, ReferencePack

LOG = logging.getLogger(__name__)

PIXEL_M = 10.0
RATIO = 0.85
RANSAC_PX = 4.0
SCALE_RANGE = (0.67, 1.5)  # fitted scale vs the assumed resolution
MIN_SPREAD = 0.08  # std of inlier positions, as a fraction of the query's width and height
QUERY_FEATURES = 8000
REFERENCE_FEATURES_PER_MPX = 2500
MAX_MOSAIC_HALF_PX = 2500
CACHED_CELLS = 128
EXACT_MATCH_MAX = 20_000  # reference keypoints


@dataclass(frozen=True)
class Features:
    points: np.ndarray  # (n, 2) float32, (x, y) pixels
    descriptors: np.ndarray  # (n, 128) float32, RootSIFT


@dataclass(frozen=True)
class Frame:
    """A 10 m pixel grid in a cell's coordinate system, around that cell: where fits are expressed."""

    transform: Affine  # pixel -> CRS
    crs: str
    size: int  # pixels, square
    cells: tuple[int, ...]  # pack cells whose imagery it contains


@dataclass(frozen=True)
class Mosaic:
    rgb: np.ndarray  # (H, W, 3) uint8, 0 = no imagery
    frame: Frame


@dataclass(frozen=True)
class Fit:
    """Query pixel -> mosaic pixel: matrix (2 x 3) maps [x, y, 1]."""

    matrix: np.ndarray
    inliers: int
    matches: int
    scale: float
    rotation_deg: float
    frame: Frame


def features(rgb: np.ndarray, valid: np.ndarray, n: int) -> Features:
    """SIFT keypoints and RootSIFT descriptors of an RGB image, ignoring invalid pixels."""
    grey = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY))
    mask = cv2.erode(valid.astype(np.uint8), np.ones((5, 5), np.uint8))  # no keypoints on fill edges
    kps, desc = cv2.SIFT_create(nfeatures=n).detectAndCompute(grey, mask)  # type: ignore[attr-defined]
    if desc is None or not kps:
        return Features(np.zeros((0, 2), np.float32), np.zeros((0, 128), np.float32))
    desc = desc / (desc.sum(axis=1, keepdims=True) + 1e-7)
    return Features(np.array([k.pt for k in kps], dtype=np.float32), np.sqrt(desc).astype(np.float32))


class ReferenceImagery:
    """Reads and mosaics the pack's cell images."""

    def __init__(self, pack: ReferencePack) -> None:
        self.pack = pack
        self.has_image = np.array([c.image is not None for c in pack.cells])
        self.lat = np.radians([c.lat for c in pack.cells])
        self.lon = np.radians([c.lon for c in pack.cells])
        self._read = lru_cache(maxsize=16)(self._read_cell)
        # about 1.5 MB of descriptors per cell
        self._cell_features = lru_cache(maxsize=CACHED_CELLS)(self._cell_features)  # type: ignore[method-assign]

    def _read_cell(self, index: int) -> tuple[np.ndarray, Affine, str]:
        import rasterio

        cell = self.pack.cells[index]
        assert cell.image is not None
        with rasterio.open(Path(self.pack.root) / cell.image) as ds:
            return ds.read(), ds.transform, ds.crs.to_string()

    def near(self, index: int, radius_m: float) -> np.ndarray:
        """Cells with imagery whose centre is within radius_m of cell index's centre."""
        lat0, lon0 = self.lat[index], self.lon[index]
        a = np.sin((self.lat - lat0) / 2) ** 2 + np.cos(lat0) * np.cos(self.lat) * np.sin((self.lon - lon0) / 2) ** 2
        d = 2 * 6_371_000 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))
        return np.flatnonzero(self.has_image & (d <= radius_m))

    def _frame_transform(self, index: int, half_px: int) -> tuple[Cell, Affine, int]:
        cell: Cell = self.pack.cells[index]
        assert cell.transform is not None and cell.crs is not None
        half_px = min(half_px, MAX_MOSAIC_HALF_PX)
        cx, cy = Affine(*cell.transform) @ (cell.width / 2, cell.height / 2)
        return cell, Affine(PIXEL_M, 0, cx - half_px * PIXEL_M, 0, -PIXEL_M, cy + half_px * PIXEL_M), half_px

    def _neighbours(self, index: int, half_px: int) -> np.ndarray:
        # a cell overlaps the frame if its centre is within the frame's half-diagonal plus its own
        return self.near(index, (half_px * PIXEL_M + 5400) * math.sqrt(2))

    def _cell_features(self, index: int) -> Features:
        rgb, _, _ = self._read(index)
        hwc = np.ascontiguousarray(rgb.transpose(1, 2, 0))
        valid = hwc.max(axis=2) > 0
        return features(hwc, valid, max(500, int(REFERENCE_FEATURES_PER_MPX * valid.sum() / 1e6)))

    def _to_frame(self, j: int, xy: np.ndarray, crs: str, t: Affine) -> np.ndarray:
        """Pixel positions in cell j's image -> pixel positions in the frame (crs, t)."""
        cj = self.pack.cells[j]
        assert cj.transform is not None and cj.crs is not None
        tj = Affine(*cj.transform)
        x = tj.c + xy[:, 0] * tj.a + xy[:, 1] * tj.b
        y = tj.f + xy[:, 0] * tj.d + xy[:, 1] * tj.e
        if cj.crs != crs:
            x, y = _transformer(cj.crs, crs).transform(x, y)
        inv = ~t
        return np.column_stack([inv.c + x * inv.a + y * inv.b, inv.f + x * inv.d + y * inv.e]).astype(np.float32)

    def region(self, index: int, half_px: int) -> tuple[Features, Frame]:
        """Reference keypoints of the cell and its neighbours, in a (2 half_px)^2 frame around it.

        Keypoints are computed once per cell image (cached) and moved into the frame, which is much
        faster than mosaicking and re-detecting for every candidate. Where neighbouring images
        overlap, each keypoint is kept only from the cell whose centre is nearest, so the same
        point never appears twice (it would fail the ratio test).
        """
        cell, t, half_px = self._frame_transform(index, half_px)
        assert cell.crs is not None
        n = 2 * half_px
        near = [int(j) for j in self._neighbours(index, half_px)]
        centres = np.vstack([
            self._to_frame(j, np.array([[self.pack.cells[j].width / 2, self.pack.cells[j].height / 2]]), cell.crs, t)
            for j in near
        ])  # fmt: skip
        points, descs, used = [], [], []
        for k, j in enumerate(near):
            f = self._cell_features(j)
            if not len(f.points):
                continue
            p = self._to_frame(j, f.points, cell.crs, t)
            d2 = ((p[:, None, :] - centres[None, :, :]) ** 2).sum(axis=2)
            keep = (d2.argmin(axis=1) == k) & (p >= 0).all(axis=1) & (p < n).all(axis=1)
            if keep.any():
                points.append(p[keep])
                descs.append(f.descriptors[keep])
                used.append(j)
        if not points:
            return Features(np.zeros((0, 2), np.float32), np.zeros((0, 128), np.float32)), Frame(t, cell.crs, n, ())
        return Features(np.concatenate(points), np.concatenate(descs)), Frame(t, cell.crs, n, tuple(used))

    def mosaic(self, index: int, half_px: int) -> Mosaic:
        """The imagery of the same frame as region(), as one RGB image (for display and checks)."""
        from rasterio.warp import Resampling, reproject

        cell, t, half_px = self._frame_transform(index, half_px)
        assert cell.crs is not None
        n = 2 * half_px
        out = np.zeros((3, n, n), np.uint8)
        used = []
        for j in self._neighbours(index, half_px):
            data, src_t, src_crs = self._read(int(j))
            tmp = np.zeros_like(out)
            reproject(data, tmp, src_transform=src_t, src_crs=src_crs, dst_transform=t, dst_crs=cell.crs,
                      resampling=Resampling.bilinear, src_nodata=0, dst_nodata=0)  # fmt: skip
            fill = (tmp.max(axis=0) > 0) & (out.max(axis=0) == 0)
            if fill.any():
                out[:, fill] = tmp[:, fill]
                used.append(int(j))
        return Mosaic(np.ascontiguousarray(out.transpose(1, 2, 0)), Frame(t, cell.crs, n, tuple(used)))


def _matcher(n_ref: int) -> cv2.DescriptorMatcher:
    """Exact matching for small reference sets, FLANN k-d trees (approximate, much faster) above."""
    if n_ref <= EXACT_MATCH_MAX:
        return cv2.BFMatcher(cv2.NORM_L2)
    return cv2.FlannBasedMatcher({"algorithm": 1, "trees": 4}, {"checks": 64})


@lru_cache(maxsize=64)
def _transformer(src: str, dst: str) -> Transformer:
    return Transformer.from_crs(src, dst, always_xy=True)


def fit(query: Features, query_shape: tuple[int, int], ref: Features, frame: Frame, min_inliers: int) -> Fit | None:
    """The similarity transform from query pixels to frame pixels, or None if the check fails."""
    if len(query.points) < min_inliers or len(ref.points) < min_inliers:
        return None
    pairs = _matcher(len(ref.points)).knnMatch(query.descriptors, ref.descriptors, k=2)
    good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < RATIO * p[1].distance]
    if len(good) < min_inliers:
        return None
    src = query.points[[g.queryIdx for g in good]]
    dst = ref.points[[g.trainIdx for g in good]]
    matrix, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=RANSAC_PX,
                                              maxIters=20000, confidence=0.999, refineIters=10)  # fmt: skip
    if matrix is None:
        return None
    mask = inl.ravel().astype(bool)
    n_in = int(mask.sum())
    scale = float(math.hypot(matrix[0, 0], matrix[1, 0]))
    if n_in < min_inliers or not (SCALE_RANGE[0] <= scale <= SCALE_RANGE[1]):
        return None
    h, w = query_shape
    spread = src[mask].std(axis=0)
    if spread[0] < MIN_SPREAD * w or spread[1] < MIN_SPREAD * h:
        return None
    rotation = math.degrees(math.atan2(matrix[1, 0], matrix[0, 0]))
    return Fit(matrix, n_in, len(good), scale, rotation, frame)
