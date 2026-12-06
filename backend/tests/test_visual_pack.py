"""Reference packs: sparse Parquet downloads, area selection, rendering, pack format and search.

All offline: a fake HTTP layer serves local files. Skipped when the image is built without the
visual dependencies (INSTALL_VISUAL=false).
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("faiss")
pytest.importorskip("pyarrow")

import pyarrow as pa
import pyarrow.parquet as pq
from pyproj import Geod

from app.services.visual import pack as fmt
from app.services.visual.pack import Cell, PackError, ReferencePack
from visual_pack import areas, majortom, remote
from visual_pack.build import write_pack


class FakeHttp(remote.Http):
    """Serves byte ranges of local files; counts requests."""

    def __init__(self, files: dict[str, Path]) -> None:
        super().__init__(workers=4)
        self.files = files
        self.requests = 0
        self.bytes = 0

    def size(self, url: str) -> int:
        return self.files[url].stat().st_size

    def get(self, url: str, rng: remote.Range) -> bytes:
        self.requests += 1
        self.bytes += rng[1] - rng[0]
        with self.files[url].open("rb") as fh:
            fh.seek(rng[0])
            return fh.read(rng[1] - rng[0])


def test_range_arithmetic() -> None:
    assert remote.merge([(5, 8), (0, 3), (3, 4), (7, 10)]) == [(0, 4), (5, 10)]
    assert remote.merge([(0, 3), (5, 8)], gap=2) == [(0, 8)]
    assert remote.subtract([(0, 10)], [(2, 4), (6, 7)]) == [(0, 2), (4, 6), (7, 10)]
    assert remote.subtract([(0, 10)], [(0, 10)]) == []


@pytest.fixture
def parquet_file(tmp_path: Path) -> Path:
    path = tmp_path / "src" / "data.parquet"
    path.parent.mkdir()
    n = 3000
    table = pa.table({
        "id": np.arange(n),
        "big": [np.random.default_rng(i).bytes(2000) for i in range(n)],  # incompressible
        "emb": pa.array([np.full(8, i, dtype=np.float32) for i in range(n)], type=pa.list_(pa.float32())),
    })  # fmt: skip
    pq.write_table(table, path, row_group_size=1000)
    return path


def test_sparse_parquet_downloads_only_what_is_read(
    tmp_path: Path, parquet_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(remote, "GAP_BYTES", 0)  # the test file is far smaller than the usual gap
    url = "https://example.org/data/data.parquet"
    http = FakeHttp({url: parquet_file})
    f = remote.SparseParquet(url, tmp_path / "cache", http)
    assert f.metadata().num_row_groups == 3
    t = f.read(1, ["id", "emb"])
    assert t["id"].to_pylist() == list(range(1000, 2000))
    assert t["emb"][5].as_py() == [1005.0] * 8
    assert http.bytes < parquet_file.stat().st_size / 4  # the "big" column was never fetched
    batches = list(f.iter_batches(1, ["id"], 300))
    assert sum(b.num_rows for b in batches) == 1000

    # a new instance (a second build) reuses what is cached
    again = FakeHttp({url: parquet_file})
    g = remote.SparseParquet(url, tmp_path / "cache", again)
    assert g.read(1, ["id", "emb"])["id"][0].as_py() == 1000
    assert again.requests == 0
    assert g.read(2, ["big"])["big"][0].as_py() == np.random.default_rng(2000).bytes(2000)
    assert again.requests > 0


def test_areas(tmp_path: Path) -> None:
    (b,) = areas.parse("bbox:7,45,8,46")
    assert b.geometry.bounds == (7, 45, 8, 46)
    (c,) = areas.parse("point:76.27,9.97,40")
    geod = Geod(ellps="WGS84")
    x, y = c.geometry.exterior.coords[0]
    assert abs(geod.inv(76.27, 9.97, x, y)[2] - 40_000) < 50
    gj = tmp_path / "a.geojson"
    gj.write_text(json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"name": "box"}, "geometry": {
            "type": "Polygon", "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 0]]]}}]}))  # fmt: skip
    assert [a.name for a in areas.parse(str(gj))] == ["box"]
    with pytest.raises(ValueError):
        areas.parse("bbox:8,45,7,46")


def test_cell_boxes_meet_area() -> None:
    (area,) = areas.parse("point:10,50,5")
    lat = np.array([50.0, 50.0, 50.0])
    lon = np.array([10.0, 10.0 + 9 / 71.6, 10.0 + 20 / 71.6])  # centre, 9 km east, 20 km east
    import shapely

    assert shapely.intersects(area.geometry, majortom.cell_boxes(lat, lon)).tolist() == [True, True, False]


def test_render_and_fill() -> None:
    bands = np.zeros((3, 4, 4), dtype=np.uint16)
    bands[:, :2] = 2000  # reflectance 0.2 -> 0.5 -> 128
    bands[0, 2, 0] = 1  # almost black, but valid
    bands[:, 3] = 9000  # saturates
    rgb, valid = majortom.render(bands)
    assert rgb[:, 0, 0].tolist() == [128, 128, 128]
    assert valid[2, 0] and rgb[0, 2, 0] == 1 and rgb[1, 2, 0] == 1
    assert not valid[2, 1] and rgb[:, 2, 1].tolist() == [0, 0, 0]
    assert rgb[:, 3, 3].tolist() == [255, 255, 255]

    mask = np.ones((1068, 1068), dtype=bool)
    mask[:, :600] = False
    v = majortom.fragment_valid(mask)
    assert len(v) == 25 and v[(0, 0)] == 0.0 and v[(0, 844)] == 1.0
    assert v[(211, 422)] == pytest.approx((646 - 600) / 224)


# ----------------------------------------------------------------------------- pack format


def make_pack(root: Path, n_cells: int, per_cell: int, rng: np.random.Generator, **kw: object) -> np.ndarray:
    """A synthetic pack: random unit vectors, n_cells cells; returns the float32 vectors."""
    root.mkdir(parents=True)
    n = n_cells * per_cell
    x = rng.standard_normal((n, fmt.EMBEDDING_DIM)).astype(np.float32)
    x /= np.linalg.norm(x, axis=1, keepdims=True)
    np.save(root / fmt.VECTORS, x.astype(np.float16))
    cells = [Cell(f"{i}U_{i}R", f"P{i}", "20200101T000000", float(i), float(i), None) for i in range(n_cells)]
    cell_idx = np.repeat(np.arange(n_cells), per_cell)
    box = np.tile([[0, 0, 224, 224]], (n, 1))
    write_pack(root, cells, cell_idx, box, cell_idx.astype(float), cell_idx.astype(float), {"counts": {}}, rng, **kw)  # type: ignore[arg-type]
    return x


def test_exact_pack_round_trip(tmp_path: Path) -> None:
    rng = np.random.default_rng(0)
    x = make_pack(tmp_path / "p", 20, 25, rng)
    pack = ReferencePack(tmp_path / "p")
    assert pack.exact and len(pack) == 500 and pack.check() == []
    noisy = x[[3, 250, 499]] + 0.02 * rng.standard_normal((3, fmt.EMBEDDING_DIM)).astype(np.float32)
    scores, ids = pack.search(noisy, 5)
    assert ids[:, 0].tolist() == [3, 250, 499]
    assert (np.diff(scores, axis=1) <= 1e-6).all()
    m = pack.match(int(ids[1, 0]), float(scores[1, 0]))
    assert m.cell.id == "10U_10R" and m.box == (0, 0, 224, 224)


def test_compressed_pack_reranks_exactly(tmp_path: Path) -> None:
    rng = np.random.default_rng(1)
    x = make_pack(tmp_path / "p", 120, 100, rng, exact_max=1000, nlist=16, opq=False)
    pack = ReferencePack(tmp_path / "p")
    assert not pack.exact and pack.manifest["index"]["factory"] == "IVF16,PQ64"
    q = rng.choice(len(x), 50, replace=False)
    noisy = x[q] + 0.02 * rng.standard_normal((50, fmt.EMBEDDING_DIM)).astype(np.float32)
    scores, ids = pack.search(noisy, 10)
    assert (ids[:, 0] == q).mean() >= 0.95
    # re-ranked scores are exact cosine similarities against the stored float16 vectors
    v = np.asarray(pack.vectors[ids[0, 0]], dtype=np.float32)
    assert scores[0, 0] == pytest.approx(float(fmt.normalise(noisy[:1])[0] @ v), abs=1e-5)


def test_check_finds_damage_and_rejects_unknown_format(tmp_path: Path) -> None:
    make_pack(tmp_path / "p", 4, 25, np.random.default_rng(2))
    with (tmp_path / "p" / fmt.VECTORS).open("r+b") as fh:
        fh.seek(-10, 2)
        fh.write(b"\x00" * 10)
    assert ReferencePack(tmp_path / "p").check() == [f"checksum differs: {fmt.VECTORS}"]
    manifest = json.loads((tmp_path / "p" / fmt.MANIFEST).read_text())
    manifest["format"] = 99
    (tmp_path / "p" / fmt.MANIFEST).write_text(json.dumps(manifest))
    with pytest.raises(PackError):
        ReferencePack(tmp_path / "p")
    with pytest.raises(PackError):
        ReferencePack(tmp_path / "missing")
