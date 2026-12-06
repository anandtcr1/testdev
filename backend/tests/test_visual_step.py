"""Visual step: image decoding, fragments, voting, the geometric check and the step's results.

Offline: a synthetic pack with textured reference imagery; a stand-in replaces DINOv2 (the
model's own behaviour is measured on real data, docs/VISUAL.md). Skipped without the visual
dependencies (INSTALL_VISUAL=false).
"""

from __future__ import annotations

import io
import logging
import math
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("faiss")
pytest.importorskip("cv2")

import cv2
import rasterio
from PIL import Image
from pyproj import Transformer
from rasterio.transform import Affine
from shapely.geometry import Polygon

from app.config import get_settings
from app.models import LocationMethod
from app.services.types import ImageInput
from app.services.visual import fragments, image, matcher, retrieve, step, verify
from app.services.visual import pack as fmt
from app.services.visual.pack import Cell, ReferencePack
from visual_pack.build import write_pack
from visual_pack.majortom import write_cog

CRS = "EPSG:32643"
SIZE = 1068


def texture(seed: int, size: int = SIZE) -> np.ndarray:
    """A (3, size, size) uint8 image with plenty of distinct corners and blobs (never 0 = fill)."""
    rng = np.random.default_rng(seed)
    img = np.full((size, size, 3), 90, np.uint8)
    for _ in range(900):
        colour = tuple(int(v) for v in rng.integers(30, 250, 3))
        x, y = (int(v) for v in rng.integers(0, size, 2))
        if rng.random() < 0.5:
            w, h = (int(v) for v in rng.integers(6, 40, 2))
            cv2.rectangle(img, (x, y), (x + w, y + h), colour, -1)
        else:
            cv2.circle(img, (x, y), int(rng.integers(4, 22)), colour, -1)
    img = cv2.GaussianBlur(img, (3, 3), 0)
    return np.clip(img, 1, 255).transpose(2, 0, 1).copy()


def cell_transform(i: int) -> Affine:
    return Affine(10, 0, 500_000 + i * 50_000, 0, -10, 1_100_000)  # cells 50 km apart, UTM 43N


@pytest.fixture(scope="module")
def pack_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Two cells with imagery (different textures) and one distractor cell; 25 fragments each."""
    root = tmp_path_factory.mktemp("pack")
    to_ll = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True)
    cells = []
    for i in range(2):
        t = cell_transform(i)
        rel = f"imagery/cell{i}.tif"
        write_cog(root / rel, texture(i), CRS, t)
        lon, lat = to_ll.transform(*(t @ (SIZE / 2, SIZE / 2)))
        cells.append(Cell(f"{i}U_{i}R", f"P{i}", "20200101T000000", lat, lon, rel, CRS, tuple(t)[:6], SIZE, SIZE))
    cells.append(Cell("9U_9R", "P9", "20200101T000000", 0.0, 0.0))
    n = 75
    rng = np.random.default_rng(0)
    x = rng.standard_normal((n, fmt.EMBEDDING_DIM)).astype(np.float32)
    np.save(root / fmt.VECTORS, fmt.normalise(x).astype(np.float16))
    cell_idx = np.repeat(np.arange(3), 25)
    box = np.tile([[0, 0, 224, 224]], (n, 1))
    lat = np.array([cells[c].lat for c in cell_idx])
    lon = np.array([cells[c].lon for c in cell_idx])
    write_pack(root, cells, cell_idx, box, lat, lon, {"counts": {}}, rng)
    return root


class FakeEmbedder:
    """Stands in for DINOv2: random unit vectors (the shortlist then holds every cell with imagery)."""

    def __init__(self, model_dir: Path, threads: int) -> None:
        self.rng = np.random.default_rng(1)

    def embed(self, inputs: list[np.ndarray]) -> np.ndarray:
        return fmt.normalise(self.rng.standard_normal((len(inputs), fmt.EMBEDDING_DIM)))


@pytest.fixture
def visual(pack_dir: Path, monkeypatch: pytest.MonkeyPatch) -> matcher.VisualMatcher:
    monkeypatch.setattr(matcher, "Embedder", FakeEmbedder)
    return matcher.VisualMatcher(pack_dir, 1, matcher.Params(gsd_m=(10.0,), min_inliers=20))


def jpeg(rgb_hwc: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray(rgb_hwc).save(buf, "JPEG", quality=90)
    return buf.getvalue()


def lonlat_of(cell: int, col: float, row: float) -> tuple[float, float]:
    x, y = cell_transform(cell) @ (col, row)
    lon, lat = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True).transform(x, y)
    return lon, lat


def metres(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat = math.radians(a[1])
    return math.hypot((a[0] - b[0]) * 111_320 * math.cos(lat), (a[1] - b[1]) * 110_574)


# ----------------------------------------------------------------------------- building blocks


def test_load_rgb_reduces_stretches_and_repeats_bands(tmp_path: Path) -> None:
    big = np.zeros((1, 3000, 2000), np.uint16)
    big[0, :, :] = 400
    big[0, :100, :] = 0  # fill
    path = tmp_path / "pan.tif"
    with rasterio.open(path, "w", driver="GTiff", width=2000, height=3000, count=1, dtype="uint16") as ds:
        ds.write(big)
    img = image.load_rgb(path.read_bytes(), 1000)
    assert img is not None
    assert img.rgb.shape == (1000, 667, 3) and img.scale == pytest.approx(3.0, rel=0.01)
    assert (img.original_width, img.original_height) == (2000, 3000)
    assert img.rgb[500, 300].tolist() == [220, 220, 220]  # 98th percentile -> STRETCH_TARGET
    assert not img.valid[10, 10] and img.valid[500, 300]

    small = image.load_rgb(jpeg(np.full((50, 80, 3), 128, np.uint8)), 1000)
    assert small is not None and small.rgb.shape == (50, 80, 3) and small.scale == 1.0
    assert image.load_rgb(b"not an image", 1000) is None


def test_fragment_grid_and_resolution() -> None:
    assert fragments.grid(224, 224, 64) == [(0, 0)]
    g = fragments.grid(1024, 1024, 64)
    assert len(g) == 64 and g[0] == (0, 0) and g[-1] == (800, 800)
    assert len(fragments.grid(4000, 4000, 64)) <= 64

    rgb = np.full((500, 400, 3), 100, np.uint8)
    valid = np.ones((500, 400), bool)
    assert fragments.to_reference_resolution(rgb, valid, 2.0) is None  # 800 m wide: under one fragment
    r = fragments.to_reference_resolution(rgb, valid, 20.0)
    assert r is not None and r.rgb.shape == (1000, 800, 3) and r.factor == 2.0
    r.valid[:, :400] = False  # left half is fill
    inputs, origins = fragments.cut(r, 64)
    assert inputs and all(c >= 400 - fragments.FRAGMENT_PX // 2 for _, c in origins)
    assert inputs[0].shape == (3, 224, 224) and inputs[0].max() == pytest.approx(100 / 510)


def test_rank_cells_counts_each_cell_once_per_fragment() -> None:
    fragment_cell = np.array([0, 0, 1, 2, 3])
    has_image = np.array([True, True, True, False])
    ids = np.array([[0, 1, 2, 3], [4, 2, 0, -1]])
    scores = np.array([[0.9, 0.8, 0.7, 0.6], [0.95, 0.5, 0.4, 0.0]])
    ranked = retrieve.rank_cells(scores, ids, fragment_cell, has_image)
    assert [v.cell for v in ranked] == [0, 1, 2]  # cell 3 has no imagery
    assert ranked[0].votes == pytest.approx(1 + 1 / 3, abs=1e-3) and ranked[0].fragments == 2
    assert ranked[1].votes == pytest.approx(1 / 3 + 1 / 2, abs=1e-3) and ranked[1].best_score == pytest.approx(0.7)


def test_confidence_scale() -> None:
    assert step.confidence(20, 20, False) == 0.4
    assert step.confidence(100, 20, False) == 0.9
    assert step.confidence(500, 20, False) == 0.9
    assert step.confidence(60, 20, False) == pytest.approx(0.65)
    assert step.confidence(100, 20, True) == pytest.approx(0.675)


# ----------------------------------------------------------------------------- end to end


def test_finds_a_crop_and_its_outline(visual: matcher.VisualMatcher) -> None:
    ref = texture(1).transpose(1, 2, 0)
    crop = ref[300:812, 200:840]  # 512 x 640 px of cell 1
    result = visual.locate(jpeg(crop))
    assert result is not None and result.verified is not None and result.ambiguous_with is None
    v = result.verified
    assert visual.pack.cells[v.vote.cell].id == "1U_1R"
    assert v.fit.inliers >= 100 and abs(v.fit.rotation_deg) < 0.5
    assert v.ground_resolution_m == pytest.approx(10.0, rel=0.01)
    assert metres(v.outline[0], lonlat_of(1, 200, 300)) < 15  # top-left corner
    assert metres(v.centre, lonlat_of(1, 520, 556)) < 15
    # the wrong cell was checked and failed, or skipped after the strong match
    checks = result.attempts[0]["checked"]
    assert all(c["inliers"] == 0 for c in checks if c["cell"] == "0U_0R")

    (cand,) = step.to_candidates(visual, result, 20)
    assert cand.method is LocationMethod.VISUAL and cand.confidence == 0.9
    assert cand.details["checked"] and cand.details["reference"]["cell"] == "1U_1R"
    truth = Polygon([lonlat_of(1, 200, 300), lonlat_of(1, 840, 300), lonlat_of(1, 840, 812), lonlat_of(1, 200, 812)])
    assert cand.geometry.symmetric_difference(truth).area / truth.area < 0.01


def test_rotated_and_coarser_image(visual: matcher.VisualMatcher) -> None:
    """A crop rotated 25 degrees and at 20 m per pixel: found with the 20 m assumption."""
    ref = texture(0).transpose(1, 2, 0)
    crop = ref[100:900, 100:900]
    rot = cv2.warpAffine(crop, cv2.getRotationMatrix2D((400, 400), 25, 1.0), (800, 800))  # black corners = fill
    small = cv2.resize(rot, (400, 400), interpolation=cv2.INTER_AREA)
    visual.params = matcher.Params(gsd_m=(10.0, 20.0), min_inliers=20)
    result = visual.locate(jpeg(small))
    assert result is not None and result.verified is not None
    v = result.verified
    assert v.gsd_assumed == 20.0 and visual.pack.cells[v.vote.cell].id == "0U_0R"
    assert abs(abs(v.fit.rotation_deg) - 25) < 1.0
    assert v.ground_resolution_m == pytest.approx(20.0, rel=0.03)
    assert metres(v.centre, lonlat_of(0, 500, 500)) < 30
    assert result.attempts[0]["assumedResolutionM"] == 10.0  # 10 m tried first and failed: 4 km image


def test_unknown_place_gives_an_unconfirmed_suggestion(visual: matcher.VisualMatcher) -> None:
    other = texture(7).transpose(1, 2, 0)[:600, :600]
    result = visual.locate(jpeg(other))
    assert result is not None and result.verified is None and result.shortlist
    (cand,) = step.to_candidates(visual, result, 20)
    assert cand.confidence == step.UNCONFIRMED_CONFIDENCE and cand.details["checked"] is False
    assert cand.details["shortlist"][0]["cell"] in {"0U_0R", "1U_1R"}


def test_mosaic_spans_neighbouring_cells(pack_dir: Path) -> None:
    imagery = verify.ReferenceImagery(ReferencePack(pack_dir))
    m = imagery.mosaic(0, 700)
    assert m.rgb.shape == (1400, 1400, 3) and m.frame.cells == (0,)  # cell 1 is 50 km away
    assert m.rgb[700, 700].any() and not m.rgb[5, 5].any()  # centre has imagery, corner is outside
    # cached keypoints moved into the same frame land where the mosaic's own keypoints are
    ref, frame = imagery.region(0, 700)
    assert frame == m.frame and len(ref.points) > 500
    own = verify.features(m.rgb, m.rgb.max(axis=2) > 0, 4000)
    nearest = np.sqrt(((ref.points[:200, None] - own.points[None]) ** 2).sum(axis=2)).min(axis=1)
    assert np.median(nearest) < 1.0


# ----------------------------------------------------------------------------- the step


def test_step_off_without_a_pack(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    img = ImageInput(jpeg(np.full((300, 300, 3), 90, np.uint8)), "x.jpg", "image/jpeg")
    monkeypatch.setenv("VISUAL_PACK_PATH", "")
    get_settings.cache_clear()
    assert step.VisualStep().locate(img) == []
    monkeypatch.setenv("VISUAL_PACK_PATH", "/nonexistent/pack")
    get_settings.cache_clear()
    s = step.VisualStep()
    with caplog.at_level(logging.ERROR):
        assert s.locate(img) == [] and s.locate(img) == []
    assert sum("Visual step disabled" in r.message for r in caplog.records) == 1  # logged once
    get_settings.cache_clear()


def test_step_end_to_end(pack_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(matcher, "Embedder", FakeEmbedder)
    monkeypatch.setenv("VISUAL_PACK_PATH", str(pack_dir))
    monkeypatch.setenv("VISUAL_GSD_M", "10")
    get_settings.cache_clear()
    crop = texture(1).transpose(1, 2, 0)[100:700, 300:900]
    (cand,) = step.VisualStep().locate(ImageInput(jpeg(crop), "crop.jpg", "image/jpeg"))
    assert cand.method is LocationMethod.VISUAL and cand.confidence >= 0.6
    assert metres((cand.geometry.centroid.x, cand.geometry.centroid.y), lonlat_of(1, 600, 400)) < 20
    get_settings.cache_clear()
