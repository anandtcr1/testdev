"""Ground-truth geometry: raster outlines, an ellipsoidal DEM, and RPC projection onto terrain.

The RPC ground truth projects each outline pixel onto the Copernicus GLO-30 DEM (EGM2008 geoid
heights, converted to WGS84 ellipsoid heights, which RPC models use), by iteration:
  h0 = model mean height;  (lon, lat) = RPC(pixel, h);  h = DEM(lon, lat);  repeat until stable.
This is independent of GDAL's RPC_DEM code, which the application can use.
"""

from __future__ import annotations

import logging
import math
import os
from pathlib import Path

import numpy as np
import rasterio
from pyproj import CRS, Transformer
from rasterio.merge import merge
from rasterio.rpc import RPC
from rasterio.transform import Affine, RPCTransformer
from shapely.geometry import Polygon

LOG = logging.getLogger(__name__)
COP_DEM = "https://copernicus-dem-30m.s3.amazonaws.com/{name}/{name}.tif"
EDGE = 16


def outline_pixels(width: float, height: float, n: int = EDGE) -> tuple[np.ndarray, np.ndarray]:
    """(cols, rows) around the raster's outer edge, clockwise from the top-left corner."""
    t = np.arange(n) / n
    cols = np.concatenate([t * width, np.full(n, width), (1 - t) * width, np.zeros(n)])
    rows = np.concatenate([np.zeros(n), t * height, np.full(n, height), (1 - t) * height])
    return cols, rows


def outline_wgs84(transform: Affine, crs: CRS, width: int, height: int) -> Polygon:
    """True footprint of a raster with a geotransform."""
    cols, rows = outline_pixels(width, height)
    xs = transform.c + transform.a * cols + transform.b * rows
    ys = transform.f + transform.d * cols + transform.e * rows
    lon, lat = Transformer.from_crs(crs, "EPSG:4326", always_xy=True).transform(xs, ys)
    return Polygon(zip(lon, lat, strict=True))


# ----------------------------------------------------------------------------- DEM


def _tile_name(lat: int, lon: int) -> str:
    ns = f"{'N' if lat >= 0 else 'S'}{abs(lat):02d}_00"
    ew = f"{'E' if lon >= 0 else 'W'}{abs(lon):03d}_00"
    return f"Copernicus_DSM_COG_10_{ns}_{ew}_DEM"


def geoid_undulation(lon: float, lat: float) -> float:
    """EGM2008 geoid height above the WGS84 ellipsoid (m); fetches PROJ's grid once."""
    os.environ.setdefault("PROJ_NETWORK", "ON")
    tr = Transformer.from_crs("EPSG:4326+3855", "EPSG:4979", always_xy=True)
    return float(tr.transform(lon, lat, 0.0)[2])


def ellipsoidal_dem(bounds: tuple[float, float, float, float], cache: Path) -> Path:
    """A GeoTIFF of WGS84-ellipsoid heights covering bounds (lon/lat), from Copernicus GLO-30.

    The geoid undulation is taken at the centre: it varies by well under a metre across a scene.
    """
    w, s, e, n = bounds
    key = f"dem_{w:.3f}_{s:.3f}_{e:.3f}_{n:.3f}.tif".replace("-", "m")
    path = cache / key
    if path.exists():
        return path
    tiles = [
        f"/vsicurl/{COP_DEM.format(name=_tile_name(lat, lon))}"
        for lat in range(math.floor(s), math.floor(n) + 1)
        for lon in range(math.floor(w), math.floor(e) + 1)
    ]
    sources = [rasterio.open(t) for t in tiles]
    try:
        arr, transform = merge(sources, bounds=bounds)
    finally:
        for src in sources:
            src.close()
    undulation = geoid_undulation((w + e) / 2, (s + n) / 2)
    arr = arr.astype("float32") + undulation
    cache.mkdir(parents=True, exist_ok=True)
    with rasterio.open(path, "w", driver="GTiff", width=arr.shape[2], height=arr.shape[1], count=1,
                       dtype="float32", crs="EPSG:4326", transform=transform, compress="deflate") as ds:  # fmt: skip
        ds.write(arr)
        ds.update_tags(GEOID_UNDULATION_M=str(undulation), SOURCE="Copernicus GLO-30 + EGM2008")
    LOG.info("DEM %s (geoid %.1f m)", path.name, undulation)
    return path


class Dem:
    """Bilinear height lookups in an ellipsoidal DEM."""

    def __init__(self, path: Path) -> None:
        with rasterio.open(path) as ds:
            self.arr = ds.read(1).astype("float64")
            self.inv = ~ds.transform

    def heights(self, lon: np.ndarray, lat: np.ndarray) -> np.ndarray:
        col, row = self.inv * (np.asarray(lon), np.asarray(lat))
        col, row = np.asarray(col) - 0.5, np.asarray(row) - 0.5
        c0 = np.clip(np.floor(col).astype(int), 0, self.arr.shape[1] - 2)
        r0 = np.clip(np.floor(row).astype(int), 0, self.arr.shape[0] - 2)
        fc, fr = np.clip(col - c0, 0, 1), np.clip(row - r0, 0, 1)
        a = self.arr
        top = a[r0, c0] * (1 - fc) + a[r0, c0 + 1] * fc
        bottom = a[r0 + 1, c0] * (1 - fc) + a[r0 + 1, c0 + 1] * fc
        return top * (1 - fr) + bottom * fr


def rpc_on_dem(
    rpc: RPC, cols: np.ndarray, rows: np.ndarray, dem: Dem, iterations: int = 8
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(lon, lat, h) where the pixels' lines of sight meet the terrain."""
    h = np.full(len(cols), rpc.height_off, dtype="float64")
    with RPCTransformer(rpc) as tr:
        for _ in range(iterations):
            lon, lat = (np.asarray(v) for v in tr.xy(rows, cols, zs=h, offset="ul"))
            new_h = dem.heights(lon, lat)
            if np.max(np.abs(new_h - h)) < 0.05:
                h = new_h
                break
            h = new_h
        lon, lat = (np.asarray(v) for v in tr.xy(rows, cols, zs=h, offset="ul"))
    return lon, lat, h


def rpc_truth(
    rpc: RPC, width: int, height: int, dem: Dem, window: tuple[int, int, int, int] | None = None
) -> tuple[Polygon, np.ndarray]:
    """True footprint of an RPC image (or of a window col0, row0, col1, row1 of it) on the terrain,
    and the terrain heights along it."""
    col0, row0, col1, row1 = window or (0, 0, width, height)
    cols, rows = outline_pixels(col1 - col0, row1 - row0)
    cols, rows = cols + col0, rows + row0
    lon, lat, h = rpc_on_dem(rpc, cols, rows, dem)
    return Polygon(zip(lon, lat, strict=True)), h
