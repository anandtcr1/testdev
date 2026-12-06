import { useQuery } from "@tanstack/react-query";
import { LayersControl, TileLayer } from "react-leaflet";
import { api } from "../api/client";
import type { MapConfig } from "../api/types";

/** Tile layers from the API (MAP_TILE_URL, MAP_SATELLITE_URL), fetched once. */
export function useMapConfig() {
  return useQuery({ queryKey: ["map-config"], queryFn: api.mapConfig, staleTime: Infinity });
}

/** Base layers; a layer switch only when there are several. */
export function BaseLayers({ config }: { config: MapConfig }) {
  const [first, ...rest] = config.layers;
  if (!first) return null;
  if (rest.length === 0) return <TileLayer url={first.url} attribution={first.attribution} maxZoom={config.maxZoom} />;
  return (
    <LayersControl position="topright">
      {config.layers.map((layer, i) => (
        <LayersControl.BaseLayer key={layer.name} checked={i === 0} name={layer.name}>
          <TileLayer url={layer.url} attribution={layer.attribution} maxZoom={config.maxZoom} />
        </LayersControl.BaseLayer>
      ))}
    </LayersControl>
  );
}
