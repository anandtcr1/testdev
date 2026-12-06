"""Sentinel-2 L2A crops in every map-georeferencing form, including non-north-up rasters.

Six sites x four scenes: three clear ones from different seasons, one 30-70 % cloudy. Each 10 km
crop is written as the north-up GeoTIFF it came as, as one non-north-up variant (taking turns):
  rotated-geotiff        geotransform with rotation terms
  rotated-gcps           nine GCPs, no geotransform
  rotated-jpeg+jgw+prj   JPEG + world file (rotation terms) + .prj
  rotated-png+aux        PNG + .aux.xml (coordinate system + rotated geotransform)
  jpeg+wld-wgs84         JPEG + world file in degrees, no coordinate system (expect review)
and as a stripped JPEG (expect nothing). Truth: the exact georeferencing each file was written with.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import numpy as np
import rasterio
from pyproj import CRS, Transformer
from rasterio.transform import Affine, array_bounds
from rasterio.warp import Resampling, calculate_default_transform, reproject
from rasterio.windows import Window

from testset import fetch
from testset.geo import outline_wgs84
from testset.manifest import Item
from testset.sources import EARTH_SEARCH, S2_CROP_PX, S2_SITES, S2_YEAR, Site
from testset.writers import aux_xml, gcps_for, rotate_raster, world_file, write_jpeg, write_png, write_tiff

LOG = logging.getLogger(__name__)
VARIANTS = ("rotated-geotiff", "rotated-gcps", "rotated-jpeg+jgw+prj", "rotated-png+aux", "jpeg+wld-wgs84")
ANGLES = (17.0, 90.0, 143.0, 211.0, 305.0)
SEASON_MONTHS = ((12, 1, 2), (3, 4, 5), (6, 7, 8), (9, 10, 11))


def write_variants(
    folder: Path, root: Path, base: str, arr: np.ndarray, transform: Affine, crs: CRS, k: int, attrs: dict[str, Any]
) -> list[Item]:
    """North-up GeoTIFF + variant number k (cycling) + stripped JPEG, for one crop."""
    folder.mkdir(parents=True, exist_ok=True)
    rel = folder.relative_to(root)
    _, height, width = arr.shape
    items: list[Item] = []

    def item(variant: str, files: list[str], truth_wkt: str, expect: str, tol: float, extra: dict[str, Any]) -> None:
        items.append(Item(id=f"{base}-{variant}", group="satellite-ortho", variant=variant,
                          files=[str(rel / f) for f in files], expect=expect, truth_wkt=truth_wkt,
                          truth_source="georeferencing the file was written with", tolerance_m=tol,
                          attributes={**attrs, **extra}))  # fmt: skip

    gsd = abs(transform.a)
    truth = outline_wgs84(transform, crs, width, height)
    write_tiff(folder / "north_up.tif", arr, crs=crs, transform=transform)
    item("geotiff", ["north_up.tif"], truth.wkt, "footprint", gsd, {"rotationDeg": 0.0})

    variant, angle = VARIANTS[k % len(VARIANTS)], ANGLES[k % len(ANGLES)]
    if variant == "jpeg+wld-wgs84":
        dst_t, w, h = calculate_default_transform(
            crs, "EPSG:4326", width, height, *array_bounds(height, width, transform)
        )
        out = np.zeros((arr.shape[0], h, w), dtype=arr.dtype)
        reproject(arr, out, src_transform=transform, src_crs=crs, dst_transform=dst_t, dst_crs="EPSG:4326",
                  resampling=Resampling.bilinear)  # fmt: skip
        write_jpeg(folder / "wgs84.jpg", out)
        (folder / "wgs84.wld").write_text(world_file(dst_t))
        wgs = outline_wgs84(dst_t, CRS.from_epsg(4326), w, h)
        item(variant, ["wgs84.jpg", "wgs84.wld"], wgs.wkt, "review", gsd, {"rotationDeg": 0.0})
    else:
        rot, rot_t = rotate_raster(arr, transform, crs, angle)
        _, rh, rw = rot.shape
        truth_r = outline_wgs84(rot_t, crs, rw, rh).wkt
        extra = {"rotationDeg": angle}
        if variant == "rotated-geotiff":
            write_tiff(folder / "rotated.tif", rot, crs=crs, transform=rot_t)
            item(variant, ["rotated.tif"], truth_r, "footprint", gsd, extra)
        elif variant == "rotated-gcps":
            write_tiff(folder / "gcps.tif", rot, gcps=(gcps_for(rot_t, rw, rh), crs))
            item(variant, ["gcps.tif"], truth_r, "footprint", gsd, extra)
        elif variant == "rotated-jpeg+jgw+prj":
            write_jpeg(folder / "rotated.jpg", rot)
            (folder / "rotated.jgw").write_text(world_file(rot_t))
            (folder / "rotated.prj").write_text(crs.to_wkt("WKT1_ESRI"))
            item(variant, ["rotated.jpg", "rotated.jgw", "rotated.prj"], truth_r, "footprint", gsd, extra)
        else:
            write_png(folder / "rotated.png", rot)
            (folder / "rotated.png.aux.xml").write_text(aux_xml(rot_t, crs))
            item(variant, ["rotated.png", "rotated.png.aux.xml"], truth_r, "footprint", gsd, extra)

    write_jpeg(folder / "stripped.jpg", arr)
    item("stripped", ["stripped.jpg"], truth.wkt, "none", gsd, {"rotationDeg": 0.0})
    return items


# ----------------------------------------------------------------------------- Sentinel-2


def _search(site: Site, cloud: tuple[float, float]) -> list[dict[str, Any]]:
    body = {
        "collections": ["sentinel-2-l2a"],
        "intersects": {"type": "Point", "coordinates": [site.lon, site.lat]},
        "datetime": f"{S2_YEAR}-01-01T00:00:00Z/{S2_YEAR}-12-31T23:59:59Z",
        "query": {"eo:cloud_cover": {"gte": cloud[0], "lte": cloud[1]}},
        "limit": 200,
    }
    result = fetch.get_json(EARTH_SEARCH, method="POST", json=body)
    return list(result.get("features", []))  # type: ignore[union-attr,attr-defined]


def _season_of(feature: dict[str, Any]) -> int:
    month = int(feature["properties"]["datetime"][5:7])
    return next(i for i, months in enumerate(SEASON_MONTHS) if month in months)


def _candidates(site: Site) -> list[tuple[str, list[dict[str, Any]]]]:
    """Up to three clear seasons and one cloudy slot, each with scenes to try in order.

    "Clear" relaxes from 5 % to 20 % to 30 % cloud for places that are rarely clear.
    """
    slots: list[tuple[str, list[dict[str, Any]]]] = []
    for limit in (5, 20, 30):
        by_season: dict[int, list[dict[str, Any]]] = {}
        for feature in sorted(_search(site, (0, limit)), key=lambda f: f["properties"]["eo:cloud_cover"]):
            by_season.setdefault(_season_of(feature), []).append(feature)
        if len(by_season) >= 3 or limit == 30:
            slots += [("clear", by_season[season]) for season in sorted(by_season)[:3]]
            break
    cloudy = _search(site, (30, 70))
    if cloudy:
        slots.append(("cloudy", cloudy[len(cloudy) // 2 :] + cloudy[: len(cloudy) // 2]))
    return slots


def _crop(feature: dict[str, Any], site: Site) -> tuple[np.ndarray, Affine, CRS] | None:
    """A crop centred on the site, or None if the site is outside the scene or the crop has gaps."""
    href = feature["assets"]["visual"]["href"]
    with rasterio.open(f"/vsicurl/{href}") as ds:
        x, y = Transformer.from_crs("EPSG:4326", ds.crs, always_xy=True).transform(site.lon, site.lat)
        row, col = ds.index(x, y)
        if not (0 <= row < ds.height and 0 <= col < ds.width):
            return None
        col0 = int(np.clip(col - S2_CROP_PX // 2, 0, ds.width - S2_CROP_PX))
        row0 = int(np.clip(row - S2_CROP_PX // 2, 0, ds.height - S2_CROP_PX))
        window = Window(col0, row0, S2_CROP_PX, S2_CROP_PX)
        arr = ds.read([1, 2, 3], window=window)
        if (arr.max(axis=0) > 0).mean() < 0.98:  # part of the crop outside the swath
            return None
        return arr, ds.window_transform(window), CRS.from_wkt(ds.crs.to_wkt())


def build(out: Path, cache: Path) -> list[Item]:
    items: list[Item] = []
    k = 0
    for site in S2_SITES:
        for sky, scenes in _candidates(site):
            found = next(((f, c) for f in scenes[:8] if (c := _crop(f, site)) is not None), None)
            if found is None:
                LOG.warning("%s: no complete %s crop", site.id, sky)
                continue
            feature, (arr, transform, crs) = found
            props = feature["properties"]
            month = int(props["datetime"][5:7])
            attrs = {
                "site": site.id, "note": site.note, "sensor": "Sentinel-2 L2A", "scene": feature["id"],
                "acquired": props["datetime"], "month": month, "cloudCover": props["eo:cloud_cover"], "sky": sky,
                "season": ("winter", "spring", "summer", "autumn")[
                    next(i for i, m in enumerate(SEASON_MONTHS) if month in m)
                ] if site.lat >= 0 else ("summer", "autumn", "winter", "spring")[
                    next(i for i, m in enumerate(SEASON_MONTHS) if month in m)
                ],
                "gsdM": abs(transform.a), "crs": crs.to_string(),
            }  # fmt: skip
            base = f"s2-{site.id}-{props['datetime'][:7]}-{sky}"
            items += write_variants(out / "satellite-ortho" / base, out, base, arr, transform, crs, k, attrs)
            LOG.info("%s: %s, cloud %.0f%%", base, VARIANTS[k % len(VARIANTS)], props["eo:cloud_cover"])
            k += 1
    return items
