"""Areas a pack covers, from command-line specs.

bbox:W,S,E,N           a box in degrees
point:LON,LAT,KM       a circle of KM kilometres around a point
path/to/areas.geojson  polygons (FeatureCollection, Feature or bare geometry); each feature's
                       "name" property labels it
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from pyproj import CRS, Transformer
from shapely import ops
from shapely.geometry import Point, box, shape
from shapely.geometry.base import BaseGeometry


@dataclass(frozen=True)
class Area:
    name: str
    geometry: BaseGeometry  # WGS84 lon/lat

    def to_json(self) -> dict[str, object]:
        return {"name": self.name, "wkt": self.geometry.wkt}


def circle(lon: float, lat: float, km: float) -> BaseGeometry:
    """A circle of km kilometres around (lon, lat), drawn in a local equidistant projection."""
    local = CRS.from_proj4(f"+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m")
    back = Transformer.from_crs(local, "EPSG:4326", always_xy=True).transform
    return ops.transform(back, Point(0, 0).buffer(km * 1000, quad_segs=32))


def parse(spec: str) -> list[Area]:
    kind, _, rest = spec.partition(":")
    if kind == "bbox":
        w, s, e, n = (float(v) for v in rest.split(","))
        if not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
            raise ValueError(f"bad box {spec!r}: expected W,S,E,N with W<E and S<N")
        return [Area(spec, box(w, s, e, n))]
    if kind == "point":
        lon, lat, km = (float(v) for v in rest.split(","))
        return [Area(spec, circle(lon, lat, km))]
    path = Path(spec)
    if not path.is_file():
        raise ValueError(f"area {spec!r}: expected bbox:W,S,E,N, point:LON,LAT,KM or a GeoJSON file")
    data = json.loads(path.read_text())
    features = data["features"] if data.get("type") == "FeatureCollection" else [data]
    areas = []
    for i, f in enumerate(features):
        geom = shape(f["geometry"] if f.get("type") == "Feature" else f)
        name = (f.get("properties") or {}).get("name") or f"{path.name}#{i}"
        areas.append(Area(str(name), geom))
    return areas
