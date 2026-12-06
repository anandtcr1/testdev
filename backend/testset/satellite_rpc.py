"""Raw WorldView-3 scenes with RPC sensor models (IARPA MVS / CORE3D data on AWS, public).

Two sites: Buenos Aires (flat, off-nadir 5-43°) and San Diego/UCSD (hilly, 1-24°), different
seasons. Per scene:
* the untouched full scene (NITF, RPC00B inside). Maxar pads it to whole 1024-pixel tiles with
  fill; the truth is the outline of the valid pixels, found at full resolution (_valid_extent),
  and is also compared with Maxar's own valid-pixel outline (PIXEL_SHAPE);
* three crops, each written four ways: NITF with RPC00B, GeoTIFF with RPC tags, plain TIFF with
  .RPB and .IMD sidecars, JPEG with an _RPC.TXT sidecar; plus a stripped JPEG (expect nothing).

Truth: the RPC model projected onto the Copernicus DEM (testset/geo.py). The application,
without a DEM, projects at the model's mean height; the tolerance is what that costs, worked out
from the terrain along the outline and the scene's viewing geometry, plus 5 m.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tarfile
from functools import partial
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from rasterio.rpc import RPC
from rasterio.transform import RPCTransformer
from rasterio.windows import Window
from shapely.geometry import shape

from app.services.sensor_files import parse_imd
from testset import fetch
from testset.geo import Dem, ellipsoidal_dem, rpc_truth
from testset.manifest import Item
from testset.metrics import compare, distance_m
from testset.sources import WV3_SCENES, Wv3Scene
from testset.writers import (
    rpb_text,
    rpc_txt,
    shifted_rpc,
    stretch_to_uint8,
    write_jpeg,
    write_nitf,
    write_tiff,
)

LOG = logging.getLogger(__name__)
CROP = 1536
WINDOWS = ((0.5, 0.5), (0.25, 0.3), (0.75, 0.7))
MSI_RGB = (5, 3, 2)  # WorldView-3 multispectral: red, green, blue


def _metres_per_metre(rpc: RPC, width: int, height: int) -> float:
    """Ground shift of the image centre per metre of height (the viewing geometry)."""
    with RPCTransformer(rpc) as tr:
        xs, ys = tr.xy([height / 2] * 2, [width / 2] * 2, zs=[rpc.height_off, rpc.height_off + 100.0], offset="ul")
    return distance_m(float(xs[0]), float(ys[0]), float(xs[1]), float(ys[1])) / 100.0


def _season(month: int, lat: float) -> str:
    north = (
        "winter",
        "winter",
        "spring",
        "spring",
        "spring",
        "summer",
        "summer",
        "summer",
        "autumn",
        "autumn",
        "autumn",
        "winter",
    )
    south = {"winter": "summer", "summer": "winter", "spring": "autumn", "autumn": "spring"}
    name = north[month - 1]
    return name if lat >= 0 else south[name]


def _timestamp(ntf_name: str) -> str:
    match = re.search(r"(\d{2}[A-Z]{3}\d{8})-([PM])1BS", ntf_name)
    if not match:
        raise ValueError(f"no acquisition timestamp in {ntf_name}")
    return f"{match[1]}-{match[2]}1BS"


def _metadata(tar_path: Path, stamp: str) -> tuple[str, dict | None]:
    """The scene's .IMD text and Maxar's footprint polygon (GeoJSON) from the metadata bundle."""
    imd, shape_member = "", None
    with tarfile.open(tar_path) as tar:
        for member in tar.getmembers():
            name = member.name.upper()
            if stamp in name and name.endswith(".IMD") and not imd:
                imd = tar.extractfile(member).read().decode("utf-8", "replace")  # type: ignore[union-attr]
            if stamp in name and name.endswith("_PIXEL_SHAPE.SHP") and shape_member is None:
                shape_member = member.name
    footprint = None
    if shape_member:
        out = subprocess.run(
            ["ogr2ogr", "-f", "GeoJSON", "-t_srs", "EPSG:4326", "/vsistdout/", f"/vsitar/{tar_path}/{shape_member}"],
            capture_output=True,
            check=False,
            text=True,
        )
        if out.returncode == 0:
            features = json.loads(out.stdout).get("features", [])
            footprint = features[0]["geometry"] if features else None
    return imd, footprint


def _tolerance(heights: np.ndarray, height_off: float, shift_per_m: float) -> float:
    return float(5.0 + 1.2 * np.max(np.abs(heights - height_off)) * shift_per_m)


def build(out: Path, cache: Path) -> list[Item]:
    items: list[Item] = []
    for scene in WV3_SCENES:
        items += _scene(scene, out, cache)
    return items


def _crop_item(
    variant: str,
    files: list[str],
    expect: str = "footprint",
    *,
    base: str,
    rel: Path,
    truth_wkt: str,
    tolerance_m: float,
    attrs: dict[str, Any],
) -> Item:
    return Item(id=f"{base}-{variant}", group="satellite-rpc", variant=variant, files=[str(rel / f) for f in files],
                expect=expect, truth_wkt=truth_wkt, truth_source="RPC projected onto Copernicus DEM (EGM2008 -> ellipsoid)",
                tolerance_m=tolerance_m, attributes=attrs)  # fmt: skip


EDGE_STRIP_PX = 2048
STRIP_ROWS = 4096


def _valid_extent(ntf: Path) -> tuple[int, int, int, int]:
    """(col0, row0, col1, row1) of the pixels that are not fill, from full-resolution edge strips.

    Deliberately independent of the application's decimated scan: every pixel of a 2048-pixel
    strip along each edge is read. Assumes the fill margins are narrower than the strip.
    """
    with rasterio.open(ntf) as ds:
        w, h = ds.width, ds.height

        def any_valid(col0: int, col1: int, row0: int, row1: int, axis: int) -> np.ndarray:
            hits = np.zeros(col1 - col0 if axis == 1 else row1 - row0, dtype=bool)
            if axis == 1:
                for r in range(row0, row1, STRIP_ROWS):
                    a = ds.read(window=Window(col0, r, col1 - col0, min(STRIP_ROWS, row1 - r)))
                    hits |= (a != 0).any(axis=(0, 1))
            else:
                for c in range(col0, col1, STRIP_ROWS):
                    a = ds.read(window=Window(c, row0, min(STRIP_ROWS, col1 - c), row1 - row0))
                    hits |= (a != 0).any(axis=(0, 2))
            return np.flatnonzero(hits)

        s = EDGE_STRIP_PX
        col0 = int(any_valid(0, s, 0, h, 1)[0])
        col1 = w - s + int(any_valid(w - s, w, 0, h, 1)[-1]) + 1
        row0 = int(any_valid(col0, col1, 0, s, 0)[0])
        row1 = h - s + int(any_valid(col0, col1, h - s, h, 0)[-1]) + 1
    return col0, row0, col1, row1


def _scene(scene: Wv3Scene, out: Path, cache: Path) -> list[Item]:
    ntf = fetch.download(scene.ntf_url, cache / "wv3")
    tar = fetch.download(scene.tar_url, cache / "wv3")
    stamp = _timestamp(ntf.name)
    imd_text, pixel_shape = _metadata(tar, stamp)
    imd = parse_imd(imd_text)
    with rasterio.open(ntf) as ds:
        rpc: RPC = ds.rpcs
        width, height, count = ds.width, ds.height, ds.count
    bounds = (
        rpc.long_off - rpc.long_scale,
        rpc.lat_off - rpc.lat_scale,
        rpc.long_off + rpc.long_scale,
        rpc.lat_off + rpc.lat_scale,
    )
    dem = Dem(ellipsoidal_dem(bounds, cache / "dem"))
    shift_per_m = _metres_per_metre(rpc, width, height)
    acquired = str(imd.get("acquired", ""))
    month = int(acquired[5:7]) if len(acquired) >= 7 else 0
    base_attrs = {
        "site": scene.site, "terrain": scene.terrain, "sensor": "WorldView-3", "band": "PAN" if count == 1 else "MSI",
        "offNadirDeg": imd.get("offNadirDeg"), "cloudCover": imd.get("cloudCover"), "acquired": acquired,
        "month": month, "season": _season(month, rpc.lat_off) if month else None,
        "sunElevationDeg": imd.get("sunElevationDeg"), "heightOffM": rpc.height_off,
        "shiftPer100mM": round(shift_per_m * 100, 1),
    }  # fmt: skip
    items: list[Item] = []

    # the untouched scene, as delivered
    valid = _valid_extent(ntf)
    truth, heights = rpc_truth(rpc, width, height, dem, valid)
    attrs = {**base_attrs, "terrainMinM": float(heights.min()), "terrainMaxM": float(heights.max()),
             "widthPx": width, "heightPx": height, "validWindow": list(valid)}  # fmt: skip
    if pixel_shape:
        maxar = shape(pixel_shape)
        cmp = compare(truth, maxar)
        attrs["vsMaxarOutline"] = {"hausdorffM": round(cmp.hausdorff_m, 1), "iou": round(cmp.iou, 4)}
    items.append(Item(
        id=f"{scene.id}-full", group="satellite-rpc", variant="full-scene-nitf", files=[str(ntf)],
        expect="footprint", truth_wkt=truth.wkt, truth_source="RPC projected onto Copernicus DEM (EGM2008 -> ellipsoid)",
        tolerance_m=_tolerance(heights, rpc.height_off, shift_per_m), attributes=attrs,
    ))  # fmt: skip

    for k, (fx, fy) in enumerate(WINDOWS):
        col0 = int(fx * width - CROP / 2)
        row0 = int(fy * height - CROP / 2)
        bands = [1] if count == 1 else list(MSI_RGB)
        with rasterio.open(ntf) as ds:
            raw = ds.read(bands, window=Window(col0, row0, CROP, CROP))
        pixels = stretch_to_uint8(raw, nodata=0)
        crop_rpc = shifted_rpc(rpc, col0, row0)
        truth, heights = rpc_truth(crop_rpc, CROP, CROP, dem)
        attrs = {**base_attrs, "window": [col0, row0, CROP, CROP], "terrainMinM": float(heights.min()),
                 "terrainMaxM": float(heights.max()), "reliefM": float(heights.max() - heights.min())}  # fmt: skip
        tol = _tolerance(heights, rpc.height_off, shift_per_m)
        base = f"{scene.id}-w{k}"
        folder = out / "satellite-rpc" / base
        folder.mkdir(parents=True, exist_ok=True)
        rel = folder.relative_to(out)

        item = partial(_crop_item, base=base, rel=rel, truth_wkt=truth.wkt, tolerance_m=tol, attrs=attrs)

        write_nitf(folder / "scene.ntf", pixels, crop_rpc)
        items.append(item("nitf-rpc", ["scene.ntf"]))
        write_tiff(folder / "scene_rpc.tif", pixels, rpcs=crop_rpc)
        items.append(item("tiff-rpc", ["scene_rpc.tif"]))
        write_tiff(folder / "scene.tif", pixels)
        (folder / "scene.RPB").write_text(rpb_text(crop_rpc))
        (folder / "scene.IMD").write_text(imd_text)
        items.append(item("tiff+rpb+imd", ["scene.tif", "scene.RPB", "scene.IMD"]))
        write_jpeg(folder / "photo.jpg", pixels)
        (folder / "photo_RPC.TXT").write_text(rpc_txt(crop_rpc))
        items.append(item("jpeg+rpc.txt", ["photo.jpg", "photo_RPC.TXT"]))
        write_jpeg(folder / "stripped.jpg", pixels)
        items.append(item("stripped", ["stripped.jpg"], expect="none"))
        LOG.info("%s: crop %d done (relief %.0f m, tolerance %.1f m)", scene.id, k, attrs["reliefM"], tol)
    return items
