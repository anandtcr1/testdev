import { useEffect } from "react";
import L from "leaflet";
import { CircleMarker, GeoJSON, MapContainer, useMap, useMapEvents } from "react-leaflet";
import type { GeoJsonObject } from "geojson";
import type { GeoJSONGeometry } from "../api/types";
import { BaseLayers, useMapConfig } from "./MapLayers";

function FitTo({ geometry }: { geometry: GeoJSONGeometry | null }) {
  const map = useMap();
  useEffect(() => {
    if (!geometry) return;
    const bounds = L.geoJSON(geometry as GeoJsonObject).getBounds();
    if (!bounds.isValid()) return;
    // Zoom to the footprint itself, so the map shows the same area as the image.
    if (geometry.type === "Point") map.setView(bounds.getCenter(), 15);
    else map.fitBounds(bounds, { padding: [12, 12], maxZoom: map.getMaxZoom() });
  }, [geometry, map]);
  return null;
}

function ClickHandler({ onClick }: { onClick: (lat: number, lon: number) => void }) {
  useMapEvents({ click: (e) => onClick(e.latlng.lat, e.latlng.lng) });
  return null;
}

interface Props {
  footprint: GeoJSONGeometry | null;
  /** When given, clicking the map reports the position (review mode). */
  onPick?: (lat: number, lon: number) => void;
  picked?: { lat: number; lon: number } | null;
  height?: number;
  /** Footprint is an estimate (OCR screenshot extent): drawn dashed. */
  estimated?: boolean;
}

export function FootprintMap({ footprint, onPick, picked, height = 420, estimated = false }: Props) {
  const config = useMapConfig();
  if (!config.data) {
    return (
      <div className="map" style={{ height }}>
        <p className="muted empty">{config.isError ? `Map settings unavailable: ${String(config.error)}` : "Loading map…"}</p>
      </div>
    );
  }
  return (
    <MapContainer
      center={[20, 0]}
      zoom={2}
      maxZoom={config.data.maxZoom}
      style={{ height, cursor: onPick ? "crosshair" : undefined }}
      className="map"
      worldCopyJump
    >
      <BaseLayers config={config.data} />
      {footprint && (
        <GeoJSON
          key={JSON.stringify(footprint) + estimated}
          data={footprint as GeoJsonObject}
          style={{ color: "#e4572e", weight: 3, fillOpacity: estimated ? 0.04 : 0.12, dashArray: estimated ? "8 6" : undefined }}
          pointToLayer={(_f, latlng) => L.circleMarker(latlng, { radius: 8, color: "#e4572e", weight: 2, fillOpacity: 0.5 })}
        />
      )}
      {picked && (
        <CircleMarker center={[picked.lat, picked.lon]} radius={9} pathOptions={{ color: "#1f7a4d", weight: 3, fillOpacity: 0.6 }} />
      )}
      <FitTo geometry={footprint} />
      {onPick && <ClickHandler onClick={onPick} />}
    </MapContainer>
  );
}
