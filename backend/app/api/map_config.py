"""/api/v1/config/map – tile layers for the web UI, read from settings at runtime.

Served by the API (not baked into the frontend build) so an air-gapped install can switch to an
internal tile server by editing .env and restarting the backend, without rebuilding the UI.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.config import get_settings
from app.schemas.common import CamelModel

router = APIRouter(tags=["config"])


class TileLayer(CamelModel):
    name: str
    url: str
    attribution: str


class MapConfig(CamelModel):
    layers: list[TileLayer]  # first one is the default base map
    max_zoom: int


@router.get("/config/map", response_model=MapConfig, summary="Map tile layers for the web UI")
def map_config() -> MapConfig:
    s = get_settings()
    layers = [TileLayer(name="Map", url=s.map_tile_url, attribution=s.map_tile_attribution)]
    if s.map_satellite_url.strip():
        layers.append(TileLayer(name="Satellite", url=s.map_satellite_url, attribution=s.map_satellite_attribution))
    return MapConfig(layers=layers, max_zoom=s.map_max_zoom)
