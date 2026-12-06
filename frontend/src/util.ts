import type { Address, ImageResult, LocationDetails } from "./api/types";

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return "never";
  const seconds = Math.round((Date.now() - new Date(iso).getTime()) / 1000);
  if (seconds < 5) return "just now";
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `${hours} h ago`;
  return new Date(iso).toLocaleDateString();
}

export function formatDate(iso: string | null | undefined): string {
  return iso ? new Date(iso).toLocaleString() : "–";
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(v < 10 ? 1 : 0)} ${units[i]}`;
}

export function pct(x: number | null | undefined): string {
  return x === null || x === undefined ? "–" : `${Math.round(x * 100)}%`;
}

export function label(s: string | null | undefined): string {
  return s ? s.replace(/_/g, " ") : "–";
}

/**
 * Approximate polygons, drawn dashed: the estimated extent of a screenshot located by place names
 * (OCR), and an unconfirmed visual suggestion (the outline of the most similar reference area).
 */
export function isEstimatedExtent(img: ImageResult): boolean {
  if (img.footprint === null || img.footprint.type === "Point") return false;
  if (img.method === "ocr") return true;
  return img.method === "visual" && img.locationDetails?.checked === false;
}

/** 10.54369 -> 10°32'37.3"N */
export function dms(value: number, axis: "lat" | "lon"): string {
  const hemi = axis === "lat" ? (value >= 0 ? "N" : "S") : value >= 0 ? "E" : "W";
  const abs = Math.abs(value);
  const d = Math.floor(abs);
  const m = Math.floor((abs - d) * 60);
  const s = ((abs - d) * 60 - m) * 60;
  return `${d}°${m}'${s.toFixed(1)}"${hemi}`;
}

/** Address rows to display, finest first: [label, value]. */
export const ADDRESS_ROWS: [keyof Address, string][] = [
  ["houseNumber", "House number"],
  ["road", "Road"],
  ["hamlet", "Hamlet"],
  ["neighbourhood", "Neighbourhood"],
  ["quarter", "Quarter"],
  ["suburb", "Suburb"],
  ["cityDistrict", "City district"],
  ["village", "Village"],
  ["town", "Town"],
  ["city", "City"],
  ["municipality", "Municipality"],
  ["county", "County / taluk"],
  ["district", "District"],
  ["region", "Region"],
  ["postcode", "Postcode"],
];

/** Short place for tables: locality, state, country code. */
export function shortPlace(a: Address | null): string {
  if (!a) return "–";
  const locality = a.village ?? a.town ?? a.city ?? a.suburb ?? a.municipality ?? a.district ?? null;
  return [locality, a.state, a.countryCode].filter(Boolean).join(", ") || "–";
}

const GEOREF_LABELS: Record<string, string> = {
  geotransform: "Map coordinates in the file",
  rpc: "Satellite sensor model (RPC)",
  gcps: "Ground control points",
  "world-file": "World file without a coordinate system (WGS84 assumed)",
  "drone-camera": "Drone camera position and angles",
};

/** Readable rows for an image's locationDetails (metadata step particulars). */
/** "20190109" -> "2019-01-09" */
function formatYmd(s: string): string {
  return /^\d{8}$/.test(s) ? `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}` : s;
}

export function describeDetails(d: LocationDetails | null): [string, string][] {
  if (!d) return [];
  const rows: [string, string][] = [];
  if (d.georef) rows.push(["Georeferencing", GEOREF_LABELS[d.georef] ?? d.georef]);
  if (d.sourceCrs) rows.push(["Coordinate system", `${d.sourceCrs}${d.rotated ? " (rotated, not north-up)" : ""}`]);
  if (d.georef === "rpc") {
    rows.push(["Terrain", d.dem ? "Elevation model (METADATA_DEM_PATH)" : `Flat at ${d.heightM ?? "?"} m`]);
    if (d.shiftPer100mM != null) rows.push(["Terrain sensitivity", `~${d.shiftPer100mM} m sideways per 100 m of height`]);
  }
  const s = d.sensor;
  if (s) {
    const parts = [
      s.satellite,
      s.acquired && `acquired ${s.acquired}`,
      s.offNadirDeg != null && `off-nadir ${s.offNadirDeg}°`,
      s.obliquityDeg != null && `obliquity ${s.obliquityDeg}°`,
      s.cloudCover != null && s.cloudCover >= 0 && `cloud ${Math.round(s.cloudCover * 100)}%`,
    ].filter(Boolean);
    if (parts.length) rows.push(["Sensor", parts.join(" · ")]);
  }
  if (d.checked === true && d.reference) {
    const parts = [
      `${d.inliers ?? "?"} matching features with reference ${d.reference.cell} (${formatYmd(d.reference.date)})`,
      d.groundResolutionM != null && `${d.groundResolutionM} m per pixel`,
      d.rotationDeg != null && Math.abs(d.rotationDeg) >= 1 && `rotated ${Math.round(d.rotationDeg)}°`,
    ].filter(Boolean);
    rows.push(["Visual check", parts.join(" · ")]);
  } else if (d.checked === false) {
    rows.push(["Visual check", "Not confirmed: the most similar reference area, for review"]);
  }
  if (d.ambiguousWith) {
    const a = d.ambiguousWith;
    rows.push(["Also similar", `${a.lat.toFixed(4)}, ${a.lon.toFixed(4)} (${a.inliers} matching features)`]);
  }
  if (d.pack) rows.push(["Reference pack", d.pack]);
  const p = d.pose;
  if (p) {
    rows.push([
      "Camera",
      `${p.camera ?? ""} ${p.altitude_m ?? "?"} m above take-off · pitch ${p.pitch_deg ?? "?"}° · yaw ${p.yaw_deg ?? "?"}°`.trim() +
        (d.clipped ? " · view cut off at the horizon" : ""),
    ]);
  }
  return rows;
}
