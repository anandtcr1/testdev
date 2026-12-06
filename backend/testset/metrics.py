"""Footprint comparison in metres (local azimuthal-equidistant projection around the truth)."""

from __future__ import annotations

from dataclasses import dataclass

from pyproj import CRS, Transformer
from shapely.geometry.base import BaseGeometry
from shapely.ops import transform


@dataclass(frozen=True)
class Comparison:
    hausdorff_m: float  # largest distance from either outline to the other
    centroid_m: float  # distance between centroids
    iou: float  # intersection over union of the areas
    area_ratio: float  # found area / true area


def local_metres(reference: BaseGeometry) -> Transformer:
    c = reference.centroid
    aeqd = CRS.from_proj4(f"+proj=aeqd +lat_0={c.y} +lon_0={c.x} +datum=WGS84 +units=m")
    return Transformer.from_crs("EPSG:4326", aeqd, always_xy=True)


def compare(found: BaseGeometry, truth: BaseGeometry) -> Comparison:
    tr = local_metres(truth)
    f = transform(tr.transform, found)
    t = transform(tr.transform, truth)
    union = f.union(t).area
    return Comparison(
        hausdorff_m=float(f.hausdorff_distance(t)),
        centroid_m=float(f.centroid.distance(t.centroid)),
        iou=float(f.intersection(t).area / union) if union > 0 else 0.0,
        area_ratio=float(f.area / t.area) if t.area > 0 else 0.0,
    )


def distance_m(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    from pyproj import Geod

    return float(Geod(ellps="WGS84").inv(lon1, lat1, lon2, lat2)[2])
