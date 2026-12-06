import L from "leaflet";
import type { GeoJsonObject } from "geojson";
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { GeoJSON, MapContainer, Tooltip, useMap, useMapEvents } from "react-leaflet";
import type { ImageResult } from "../api/types";
import { isEstimatedExtent } from "../util";
import { ImageSummary } from "./ImageSummary";
import { BaseLayers, useMapConfig } from "./MapLayers";

const COLOR = "#3d6fd1";
const SELECTED = "#e4572e";

function boundsOf(img: ImageResult): L.LatLngBounds | null {
  if (!img.footprint) return null;
  const b = L.geoJSON(img.footprint as GeoJsonObject).getBounds();
  return b.isValid() ? b : null;
}

/** Where the popup points: the top edge of the border (so the border stays visible below it), or the point. */
function anchorOf(img: ImageResult, bounds: L.LatLngBounds): L.LatLng {
  return img.footprint?.type === "Point" ? bounds.getCenter() : L.latLng(bounds.getNorth(), bounds.getCenter().lng);
}

/** Fit every footprint when the list changes (new filters / page), not on each auto-refresh. */
function FitAll({ items, fitKey, skip }: { items: ImageResult[]; fitKey: string; skip: boolean }) {
  const map = useMap();
  const done = useRef<string | null>(null);
  useEffect(() => {
    if (skip || done.current === fitKey) return;
    const all = items.map(boundsOf).filter((b): b is L.LatLngBounds => b !== null);
    if (all.length === 0) return;
    done.current = fitKey;
    const total = all.reduce((acc, b) => acc.extend(b), L.latLngBounds(all[0].getSouthWest(), all[0].getNorthEast()));
    map.fitBounds(total, { padding: [40, 40], maxZoom: 12 });
  }, [items, fitKey, skip, map]);
  return null;
}

function MapClick({ onClick }: { onClick: () => void }) {
  useMapEvents({ click: onClick });
  return null;
}

/** The selected image: zoom to its border and show every detail in a popup (React content via a portal). */
function SelectedPopup({ image, onClose }: { image: ImageResult; onClose: () => void }) {
  const map = useMap();
  const [container] = useState(() => document.createElement("div"));
  const popupRef = useRef<L.Popup | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  // compare by value: auto-refresh returns a new (equal) footprint object every few seconds
  const footprintKey = JSON.stringify(image.footprint);
  const bounds = useMemo(() => boundsOf(image), [footprintKey]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!bounds) return;
    const size = map.getSize();
    const popupRoom = Math.min(430, size.y * 0.6); // leave space above the border for the popup
    if (image.footprint?.type === "Point") {
      map.setView(bounds.getCenter(), Math.max(map.getZoom(), 15), { animate: false });
    } else {
      map.fitBounds(bounds, {
        paddingTopLeft: [60, popupRoom],
        paddingBottomRight: [60, 40],
        maxZoom: map.getMaxZoom(),
        animate: false,
      });
    }
    const popup = L.popup({
      maxWidth: 400,
      minWidth: 320,
      closeOnClick: false,
      autoPanPadding: L.point(24, 24),
      className: "image-popup",
    })
      .setLatLng(anchorOf(image, bounds))
      .setContent(container)
      .openOn(map);
    popupRef.current = popup;
    const handleClose = () => onCloseRef.current();
    popup.on("remove", handleClose); // the user closed it (×)
    return () => {
      popup.off("remove", handleClose); // we close it: not a user action
      map.closePopup(popup);
      popupRef.current = null;
    };
  }, [image.imageId, bounds, container, map]); // eslint-disable-line react-hooks/exhaustive-deps

  // the content changes size (image loads, auto-refresh): let Leaflet re-measure
  useLayoutEffect(() => {
    popupRef.current?.update();
  });

  if (!bounds) return null;
  return createPortal(<ImageSummary image={image} onImageLoad={() => popupRef.current?.update()} />, container);
}

interface Props {
  items: ImageResult[];
  selected: ImageResult | null;
  onSelect: (id: string | null) => void;
  fitKey: string;
}

export function ResultsMap({ items, selected, onSelect, fitKey }: Props) {
  const config = useMapConfig();
  const located = items.filter((i) => i.footprint && i.imageId !== selected?.imageId);

  if (!config.data) {
    return (
      <div className="results-map map">
        <p className="muted empty">{config.isError ? `Map settings unavailable: ${String(config.error)}` : "Loading map…"}</p>
      </div>
    );
  }
  return (
    <div className="results-map-wrap">
      <MapContainer center={[20, 0]} zoom={2} maxZoom={config.data.maxZoom} className="results-map map" worldCopyJump>
        <BaseLayers config={config.data} />
        {located.map((img) => (
          <GeoJSON
            key={`${img.imageId}-${img.updatedAt}`}
            data={img.footprint as GeoJsonObject}
            style={{ color: COLOR, weight: 2, fillOpacity: 0.08, dashArray: isEstimatedExtent(img) ? "6 5" : undefined }}
            pointToLayer={(_f, latlng) => L.circleMarker(latlng, { radius: 7, color: COLOR, weight: 2, fillOpacity: 0.5 })}
            eventHandlers={{
              click: (e) => {
                L.DomEvent.stopPropagation(e);
                onSelect(img.imageId);
              },
            }}
          >
            <Tooltip sticky>{img.originalFilename}</Tooltip>
          </GeoJSON>
        ))}
        {selected?.footprint && (
          <GeoJSON
            key={`sel-${selected.imageId}-${selected.updatedAt}`}
            data={selected.footprint as GeoJsonObject}
            style={{
              color: SELECTED,
              weight: 4,
              fillOpacity: 0.06,
              dashArray: isEstimatedExtent(selected) ? "10 7" : undefined,
            }}
            pointToLayer={(_f, latlng) =>
              L.circleMarker(latlng, { radius: 10, color: SELECTED, weight: 3, fillOpacity: 0.6 })
            }
            eventHandlers={{ click: (e) => L.DomEvent.stopPropagation(e) }}
          />
        )}
        {selected?.footprint && <SelectedPopup image={selected} onClose={() => onSelect(null)} />}
        <FitAll items={items} fitKey={fitKey} skip={!!selected?.footprint} />
        <MapClick onClick={() => onSelect(null)} />
      </MapContainer>
      {selected && !selected.footprint && (
        <div className="map-overlay card">
          <button className="secondary overlay-close" onClick={() => onSelect(null)} aria-label="Close">
            ×
          </button>
          <p className="warning small">No location yet, so nothing to show on the map.</p>
          <ImageSummary image={selected} />
        </div>
      )}
    </div>
  );
}
