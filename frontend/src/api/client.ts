import { CSRF_HEADER, sessionEnded, type AuthUser } from "../auth/auth";
import type { DirectoryUser, GeoJSONGeometry, ImageFilters, Role, ImageList, ImageResult, MapConfig, UploadItem, WatcherStatus } from "./types";

// Same origin by default: Vite proxies /api in dev, Nginx in production.
const BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "";
const API = `${BASE}/api/v1`;

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API}${path}`, {
    ...init,
    credentials: "include", // the session cookie (also when the API is on another address)
    headers: {
      Accept: "application/json",
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
      ...CSRF_HEADER,
      ...init?.headers,
    },
  });
  if (res.status === 401) sessionEnded();
  if (!res.ok) {
    let message = res.statusText;
    try {
      const body = await res.json();
      message = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message);
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

function query(params: ImageFilters): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  }
  const s = qs.toString();
  return s ? `?${s}` : "";
}

export const api = {
  listImages: (filters: ImageFilters) => request<ImageList>(`/images${query(filters)}`),
  getImage: (id: string) => request<ImageResult>(`/images/${id}`),
  reprocess: (id: string) => request<ImageResult>(`/images/${id}/reprocess`, { method: "POST" }),
  confirm: (id: string, geometry: GeoJSONGeometry) =>
    request<ImageResult>(`/images/${id}/confirm`, { method: "POST", body: JSON.stringify({ geometry }) }),
  watcherStatus: () => request<WatcherStatus>("/watcher/status"),
  mapConfig: () => request<MapConfig>("/config/map"),
  rescan: () => request<{ requestedAt: string }>("/watcher/rescan", { method: "POST" }),
  me: () => request<AuthUser>("/auth/me"),
  changePassword: (currentPassword: string, newPassword: string) =>
    request<void>("/auth/password", { method: "POST", body: JSON.stringify({ currentPassword, newPassword }) }),
  searchUsers: (q: string) => request<DirectoryUser[]>(`/users/search?q=${encodeURIComponent(q)}`),
  listUsers: () => request<DirectoryUser[]>("/users"),
  setAccess: (id: string, role: Role | null) =>
    request<DirectoryUser>(`/users/${id}/access`, { method: "PUT", body: JSON.stringify({ role }) }),
  /** Preview / download links come from the API, signed when login is on (they work without the cookie). */
  previewUrl: (img: ImageResult) => `${BASE}${img.previewUrl}`,
  fileUrl: (img: ImageResult, download = false) =>
    `${BASE}${img.fileUrl}${download ? `${img.fileUrl.includes("?") ? "&" : "?"}download=true` : ""}`,

  /** Upload an image, plus any georeferencing files for it, with progress (XHR: fetch has no upload progress).
   * Resolves to the image's result item. */
  async uploadFile(file: File, onProgress: (fraction: number) => void, sidecars: File[] = []): Promise<UploadItem> {
    return new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${API}/images`);
      xhr.withCredentials = true;
      for (const [k, v] of Object.entries(CSRF_HEADER)) xhr.setRequestHeader(k, v);
      xhr.responseType = "json";
      xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
      xhr.onload = () => {
        const items = (xhr.response?.items ?? []) as UploadItem[];
        const item = items.find((i) => i.filename === file.name) ?? items[0];
        if (item) resolve(item);
        else reject(new ApiError(xhr.status, xhr.response?.detail ?? xhr.statusText ?? "Upload failed"));
      };
      xhr.onerror = () => reject(new ApiError(0, "Network error"));
      const form = new FormData();
      form.append("files", file, file.name);
      for (const extra of sidecars) form.append("files", extra, extra.name);
      xhr.send(form);
    });
  },
};
