"""Major TOM: which grid cells cover an area, their DINOv2 embeddings and their Sentinel-2 imagery.

Sources (Hugging Face datasets, pinned to the revision current when the pack is built):
  Major-TOM/Core-S2L2A          metadata.parquet: one row per grid cell (about 10.7 x 10.7 km,
                                1068 x 1068 px at 10 m), with the imagery file and row holding it;
                                images/part_*.parquet: the bands as small GeoTIFFs, one cell per
                                row group
  Major-TOM/Core-S2RGB-DINOv2   embeddings/part_*.parquet: DINOv2 ViT-L/14 embeddings (1024-d) of
                                224 x 224 px fragments of each cell, 25 per cell (every 211 px);
                                each file is a band of grid rows (latitudes), in two row groups

An embeddings row group has no page index, so it can't be read in parts: the builder downloads
the embedding column of each row group whose grid rows overlap the area (about 4.3 GB each,
cached), then keeps the area's rows while streaming through it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import rasterio
import shapely
from rasterio.io import MemoryFile

from app.services.visual.pack import EMBEDDING_DIM, REFLECTANCE_GAIN, Cell
from visual_pack.areas import Area
from visual_pack.remote import Http, SparseParquet

LOG = logging.getLogger(__name__)

IMAGES_REPO = "Major-TOM/Core-S2L2A"
EMBEDDINGS_REPO = "Major-TOM/Core-S2RGB-DINOv2"
CELL_HALF_KM = 10.68 / 2
FRAGMENT_STEP, FRAGMENT_PX = 211, 224
#: Fragments with less valid (non-fill) imagery than this are left out: their embedding shows fill.
MIN_VALID_FRACTION = 0.5
META_COLUMNS = ["grid_cell", "grid_row_u", "grid_col_r", "product_id", "timestamp", "centre_lat",
                "centre_lon", "crs", "parquet_url", "parquet_row", "nodata"]  # fmt: skip
SCAN_COLUMNS = ["grid_row_u", "grid_cell", "product_id", "pixel_bbox"]
READ_COLUMNS = ["grid_cell", "product_id", "timestamp", "pixel_bbox", "centre_lat", "centre_lon", "embedding"]


@dataclass(frozen=True)
class Source:
    """A Hugging Face dataset at a fixed revision."""

    repo: str
    revision: str
    files: tuple[str, ...]

    def url(self, path: str) -> str:
        return f"https://huggingface.co/datasets/{self.repo}/resolve/{self.revision}/{path}"

    @classmethod
    def resolve(cls, repo: str) -> Source:
        from huggingface_hub import HfApi

        info = HfApi().dataset_info(repo, files_metadata=False)
        files = tuple(sorted(s.rfilename for s in info.siblings or []))
        return cls(repo, str(info.sha), files)


@dataclass
class CellRecord:
    """A grid cell from the imagery metadata."""

    grid_cell: str
    row: int
    product: str
    timestamp: str
    lat: float
    lon: float
    crs: str
    parquet_url: str
    parquet_row: int
    nodata: float
    #: valid fraction of each standard 224-px fragment, keyed by (row0, col0); set with the imagery
    valid: dict[tuple[int, int], float] = field(default_factory=dict)
    dark: list[float] = field(default_factory=list)  # 0.1th percentile per band of valid pixels


def cell_boxes(lat: np.ndarray, lon: np.ndarray) -> np.ndarray:
    """Approximate cell outlines (shapely boxes) from their centres, for intersecting with areas."""
    dlat = CELL_HALF_KM / 111.32
    dlon = CELL_HALF_KM / (111.32 * np.maximum(np.cos(np.radians(lat)), 0.01))
    return shapely.box(lon - dlon, lat - dlat, lon + dlon, lat + dlat)


def select_cells(images: Source, http: Http, cache: Path, areas: Sequence[Area]) -> list[CellRecord]:
    """Grid cells whose outline meets any of the areas."""
    meta = SparseParquet(images.url("metadata.parquet"), cache, http).read_all(META_COLUMNS)
    lat = meta["centre_lat"].to_numpy()
    lon = meta["centre_lon"].to_numpy()
    keep = np.zeros(len(lat), dtype=bool)
    for area in areas:
        w, s, e, n = area.geometry.bounds
        near = np.flatnonzero((lat > s - 0.2) & (lat < n + 0.2) & (lon > w - 0.5) & (lon < e + 0.5))
        hit = shapely.intersects(area.geometry, cell_boxes(lat[near], lon[near]))
        keep[near[hit]] = True
        LOG.info("Area %s: %d grid cells", area.name, int(hit.sum()))
    rows = meta.filter(pa.array(keep)).to_pylist()
    main = f"/datasets/{images.repo}/resolve/main/"
    pinned = f"/datasets/{images.repo}/resolve/{images.revision}/"
    return [
        CellRecord(
            r["grid_cell"],
            r["grid_row_u"],
            r["product_id"],
            r["timestamp"],
            r["centre_lat"],
            r["centre_lon"],
            r["crs"],
            r["parquet_url"].replace(main, pinned),
            r["parquet_row"],
            r["nodata"],
        )
        for r in rows
    ]


# ----------------------------------------------------------------------------- embeddings


@dataclass
class Group:
    """An embeddings row group whose grid rows overlap the area."""

    file: SparseParquet
    index: int
    rows: int
    #: per row of this group: index into the pack's fragments, or -1 (set by plan())
    target: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.int64))


def embedding_groups(src: Source, http: Http, cache: Path, grid_rows: set[int]) -> list[Group]:
    groups = []
    for path in src.files:
        if not (path.startswith("embeddings/") and path.endswith(".parquet")):
            continue
        f = SparseParquet(src.url(path), cache, http)
        meta = f.metadata()
        for g in range(meta.num_row_groups):
            rg = meta.row_group(g)
            col = next(rg.column(i) for i in range(rg.num_columns) if rg.column(i).path_in_schema == "grid_row_u")
            st = col.statistics
            if st is not None and st.has_min_max and any(st.min <= r <= st.max for r in grid_rows):
                groups.append(Group(f, g, rg.num_rows))
    return groups


def scan(groups: list[Group], records: list[CellRecord]) -> tuple[list[CellRecord], list[np.ndarray]]:
    """First pass over the small columns: which rows belong to the area's cells.

    Returns the cells that have embeddings and, per group, a boolean mask of their rows.
    """
    wanted = {f"{r.grid_cell}|{r.product}": r for r in records}
    keys = pa.array(list(wanted))
    masks, found = [], set()
    for grp in groups:
        t = grp.file.read(grp.index, SCAN_COLUMNS)
        key = pc.binary_join_element_wise(t["grid_cell"], t["product_id"], "|")
        mask = pc.is_in(key, value_set=keys).to_numpy(zero_copy_only=False)
        masks.append(mask)
        found.update(pc.unique(key.filter(pa.array(mask))).to_pylist())
        LOG.info(
            "%s group %d: %d of %d rows in the area", Path(grp.file.path).name, grp.index, int(mask.sum()), grp.rows
        )
    cells = [r for k, r in wanted.items() if k in found]
    if len(cells) < len(records):
        LOG.warning("%d grid cells have no embeddings and are left out", len(records) - len(cells))
    return cells, masks


def plan(groups: list[Group], masks: list[np.ndarray], cells: list[CellRecord], distractors: int,
         rng: np.random.Generator) -> int:  # fmt: skip
    """Assign each kept row its index in the pack; returns the number of area fragments.

    Area fragments with mostly fill (see MIN_VALID_FRACTION) are dropped. Distractors (random
    rows from the same row groups, outside the area) come after the area's fragments.
    """
    by_key = {f"{c.grid_cell}|{c.product}": c for c in cells}
    n_area = 0
    keep_masks = []
    for grp, mask in zip(groups, masks, strict=True):
        t = grp.file.read(grp.index, SCAN_COLUMNS)
        idx = np.flatnonzero(mask)
        cell_col = t["grid_cell"].take(pa.array(idx)).to_pylist()
        prod_col = t["product_id"].take(pa.array(idx)).to_pylist()
        boxes = np.asarray(t["pixel_bbox"].take(pa.array(idx)).to_pylist(), dtype=np.int64).reshape(-1, 4)
        ok = np.array([by_key[f"{c}|{p}"].valid.get((int(b[0]), int(b[1])), 1.0) >= MIN_VALID_FRACTION
                       for c, p, b in zip(cell_col, prod_col, boxes, strict=True)], dtype=bool)  # fmt: skip
        keep = np.zeros(grp.rows, dtype=bool)
        keep[idx[ok]] = True
        keep_masks.append(keep)
        n_area += int(keep.sum())
    if n_area < sum(int(m.sum()) for m in masks):
        LOG.info("%d fragments left out: mostly fill", sum(int(m.sum()) for m in masks) - n_area)
    # distractors: uniformly from rows outside the area, across all scanned groups
    outside = [np.flatnonzero(~m) for m in masks]
    total_outside = sum(len(o) for o in outside)
    n_dis = min(distractors, total_outside)
    chosen = np.sort(rng.choice(total_outside, n_dis, replace=False)) if n_dis else np.zeros(0, dtype=np.int64)
    pos_area, pos_dis, start = 0, n_area, 0
    for grp, keep, out in zip(groups, keep_masks, outside, strict=True):
        target = np.full(grp.rows, -1, dtype=np.int64)
        k = np.flatnonzero(keep)
        target[k] = np.arange(pos_area, pos_area + len(k))
        pos_area += len(k)
        sel = chosen[(chosen >= start) & (chosen < start + len(out))] - start
        target[out[sel]] = np.arange(pos_dis, pos_dis + len(sel))
        pos_dis += len(sel)
        start += len(out)
        grp.target = target
    return n_area


@dataclass
class Fragments:
    """Per-fragment arrays in pack order (filled by read_embeddings)."""

    cell_key: list[str]
    box: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    product: list[str]
    timestamp: list[str]


def read_embeddings(groups: list[Group], vectors: np.ndarray, batch_rows: int = 32_768) -> Fragments:
    """Second pass: stream the embedding columns, writing kept rows into vectors (pack order).

    vectors: (n, 1024) array to fill (a float16 memory map); rows are L2-normalised.
    """
    n = len(vectors)
    frag = Fragments([""] * n, np.zeros((n, 4), dtype=np.int16), np.zeros(n, dtype=np.float32),
                     np.zeros(n, dtype=np.float32), [""] * n, [""] * n)  # fmt: skip
    for grp in groups:
        offset = 0
        LOG.info("Reading embeddings: %s group %d (%d rows kept)", Path(grp.file.path).name, grp.index,
                 int((grp.target >= 0).sum()))  # fmt: skip
        for batch in grp.file.iter_batches(grp.index, READ_COLUMNS, batch_rows):
            m = batch.num_rows
            tgt = grp.target[offset : offset + m]
            offset += m
            sel = np.flatnonzero(tgt >= 0)
            if not len(sel):
                continue
            take = pa.array(sel)
            emb = batch.column("embedding").take(take)
            flat = emb.flatten().to_numpy(zero_copy_only=False).astype(np.float32, copy=False)
            x = flat.reshape(len(sel), EMBEDDING_DIM)
            x = x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-12)
            dst = tgt[sel]
            vectors[dst] = x.astype(np.float16)
            boxes = batch.column("pixel_bbox").take(take).flatten().to_numpy(zero_copy_only=False).reshape(-1, 4)
            frag.box[dst] = boxes.astype(np.int16)
            frag.lat[dst] = batch.column("centre_lat").take(take).to_numpy(zero_copy_only=False)
            frag.lon[dst] = batch.column("centre_lon").take(take).to_numpy(zero_copy_only=False)
            for col, out in (("grid_cell", frag.cell_key), ("product_id", frag.product), ("timestamp", frag.timestamp)):
                for d, v in zip(dst, batch.column(col).take(take).to_pylist(), strict=True):
                    out[int(d)] = v
        if offset != grp.rows:
            raise RuntimeError(f"{grp.file.url} group {grp.index}: read {offset} rows, expected {grp.rows}")
    return frag


# ----------------------------------------------------------------------------- imagery


def render(bands: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """L2A values (3, h, w) -> the 8-bit RGB DINOv2 saw (x 2.5 / 10000, clipped), and the valid mask.

    Fill (0 in every band) stays 0; valid pixels are at least 1, so 0 always means fill.
    """
    valid = (bands > 0).any(axis=0)
    rgb = np.rint(np.clip(bands.astype(np.float32) * REFLECTANCE_GAIN, 0, 1) * 255).astype(np.uint8)
    rgb[:, valid] = np.maximum(rgb[:, valid], 1)
    return rgb, valid


def fragment_valid(valid: np.ndarray) -> dict[tuple[int, int], float]:
    h, w = valid.shape
    out = {}
    for r0 in range(0, h - FRAGMENT_PX + 1, FRAGMENT_STEP):
        for c0 in range(0, w - FRAGMENT_PX + 1, FRAGMENT_STEP):
            out[(r0, c0)] = float(valid[r0 : r0 + FRAGMENT_PX, c0 : c0 + FRAGMENT_PX].mean())
    return out


def write_cog(path: Path, rgb: np.ndarray, crs: str, transform: rasterio.Affine) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    profile = {
        "driver": "COG", "width": rgb.shape[2], "height": rgb.shape[1], "count": 3, "dtype": "uint8",
        "crs": crs, "transform": transform, "compress": "JPEG", "quality": 85, "blocksize": 256,
        "overview_resampling": "average",
    }  # fmt: skip
    with rasterio.open(tmp, "w", **profile) as ds:
        ds.write(rgb)
    tmp.replace(path)


def fetch_image(rec: CellRecord, http: Http, cache: Path, out_dir: Path, files: dict[str, SparseParquet]) -> Cell:
    """Download one cell's RGB bands, write its 8-bit COG, and fill rec.valid / rec.dark."""
    rel = f"imagery/{rec.grid_cell}_{rec.timestamp[:8]}.tif"
    f = files.setdefault(rec.parquet_url, SparseParquet(rec.parquet_url, cache, http))
    meta = f.metadata()
    group, start = 0, 0
    while start + meta.row_group(group).num_rows <= rec.parquet_row:
        start += meta.row_group(group).num_rows
        group += 1
    t = f.read(group, ["grid_cell", "product_id", "B04", "B03", "B02"])
    row = rec.parquet_row - start
    if (t["grid_cell"][row].as_py(), t["product_id"][row].as_py()) != (rec.grid_cell, rec.product):
        raise RuntimeError(f"{rec.parquet_url} row {rec.parquet_row} is not {rec.grid_cell} / {rec.product}")
    bands = []
    for b in ("B04", "B03", "B02"):
        with MemoryFile(t[b][row].as_py()) as mem, mem.open() as ds:
            bands.append(ds.read(1))
            crs, transform = ds.crs.to_string(), ds.transform
    arr = np.stack(bands)
    rgb, valid = render(arr)
    rec.valid = fragment_valid(valid)
    rec.dark = [float(np.percentile(a[valid], 0.1)) if valid.any() else 0.0 for a in arr]
    write_cog(out_dir / rel, rgb, crs, transform)
    return Cell(rec.grid_cell, rec.product, rec.timestamp, rec.lat, rec.lon, rel, crs,
                tuple(transform)[:6], rgb.shape[2], rgb.shape[1], tuple(rec.dark))  # type: ignore[arg-type]  # fmt: skip


def fetch_images(records: list[CellRecord], http: Http, cache: Path, out_dir: Path, workers: int) -> Iterator[Cell]:
    files: dict[str, SparseParquet] = {}
    for rec in records:  # footers first, one thread per file would race on the same cache file
        files.setdefault(rec.parquet_url, SparseParquet(rec.parquet_url, cache, http)).metadata()
    with ThreadPoolExecutor(workers) as pool:
        yield from pool.map(lambda r: fetch_image(r, http, cache, out_dir, files), records)
