// Mirrors the backend's /api/v1 response schemas (camelCase JSON).

export type ImageStatus = "detected" | "processing" | "completed" | "needs_review" | "failed" | "duplicate";
export type LocationMethod = "metadata" | "exif" | "ocr" | "visual" | "manual";
export type ImageSource = "folder" | "upload";

export const STATUSES: ImageStatus[] = ["detected", "processing", "completed", "needs_review", "failed", "duplicate"];
export const METHODS: LocationMethod[] = ["metadata", "exif", "ocr", "visual", "manual"];
export const SOURCES: ImageSource[] = ["folder", "upload"];

export type GeoJSONGeometry =
  | { type: "Point"; coordinates: [number, number] }
  | { type: "Polygon"; coordinates: number[][][] }
  | { type: "MultiPolygon"; coordinates: number[][][][] }
  | { type: string; coordinates: unknown };

export interface CountryCoverage {
  iso: string | null;
  iso3: string | null;
  name: string;
  coverage: number;
}

/** Address of the footprint's centre, finest parts first; every part is optional. */
export interface Address {
  houseNumber: string | null;
  road: string | null;
  hamlet: string | null;
  neighbourhood: string | null;
  quarter: string | null;
  suburb: string | null;
  cityDistrict: string | null;
  village: string | null;
  town: string | null;
  city: string | null;
  municipality: string | null;
  county: string | null;
  district: string | null;
  state: string | null;
  stateCode: string | null;
  stateType: string | null;
  region: string | null;
  postcode: string | null;
  country: string | null;
  countryCode: string | null;
  detail: string | null;
  sources: string[];
}

export interface LocationDetails {
  georef?: string;
  sourceCrs?: string;
  rotated?: boolean;
  assumedCrs?: boolean;
  shiftPer100mM?: number;
  heightM?: number | null;
  dem?: boolean;
  clipped?: boolean;
  groundSampleM?: number;
  sensor?: { offNadirDeg?: number; cloudCover?: number; acquired?: string; satellite?: string; obliquityDeg?: number };
  pose?: { altitude_m?: number; pitch_deg?: number; yaw_deg?: number; roll_deg?: number; camera?: string };
  /** Visual step: whether a geometric check passed, and against which reference */
  checked?: boolean;
  pack?: string;
  inliers?: number;
  groundResolutionM?: number;
  rotationDeg?: number;
  reference?: { cell: string; product: string; date: string };
  ambiguousWith?: { lat: number; lon: number; inliers: number };
  shortlist?: { cell: string; lat: number; lon: number; votes: number; referenceDate: string }[];
  [key: string]: unknown;
}

export interface ImageResult {
  imageId: string;
  source: ImageSource;
  sourcePath: string | null;
  originalFilename: string;
  status: ImageStatus;
  method: LocationMethod | null;
  confidence: number | null;
  locationLabel: string | null;
  /** How the location was worked out: georef type, sourceCrs, sensor (offNadirDeg, cloudCover, acquired), pose, ... */
  locationDetails: LocationDetails | null;
  latitude: number | null;
  longitude: number | null;
  placeName: string | null;
  address: Address | null;
  countries: CountryCoverage[];
  footprint: GeoJSONGeometry | null;
  duplicateOf: string | null;
  errorMessage: string | null;
  previewUrl: string;
  fileUrl: string;
  fileHash: string;
  fileSize: number;
  mimeType: string;
  /** Georeferencing files stored with the image (world file, .prj, .RPB, ...) */
  sidecars: string[];
  detectedAt: string;
  processedAt: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface ImageList {
  items: ImageResult[];
  total: number;
  page: number;
  pageSize: number;
}

export interface ImageFilters {
  status?: string;
  method?: string;
  source?: string;
  country?: string;
  dateFrom?: string;
  dateTo?: string;
  q?: string;
  page?: number;
  pageSize?: number;
}

export interface UploadItem {
  filename: string;
  accepted: boolean;
  imageId: string | null;
  status: ImageStatus | null;
  duplicateOf: string | null;
  error: string | null;
}

export interface WatcherStatus {
  watchFolder: string | null;
  mode: string | null;
  postProcessAction: string | null;
  running: boolean;
  available: boolean;
  lastScanAt: string | null;
  lastError: string | null;
  lastErrorAt: string | null;
  filesSeen: number;
  filesQueued: number;
  filesPending: number;
  rescanRequestedAt: string | null;
  startedAt: string | null;
  heartbeatAt: string | null;
  counts: Record<ImageStatus, number>;
}

export interface TileLayer {
  name: string;
  url: string;
  attribution: string;
}

export interface MapConfig {
  layers: TileLayer[];
  maxZoom: number;
}

export type Role = "viewer" | "operator" | "admin";

/** A person in Active Directory, or a local account, and their access. */
export interface DirectoryUser {
  id: string;
  username: string;
  name: string | null;
  email: string | null;
  enabled: boolean;
  source: "active-directory" | "local";
  role: Role | null; // effective access
  grantedRole: Role | null; // granted on the Users page
  groups: string[]; // AD groups giving access
}
