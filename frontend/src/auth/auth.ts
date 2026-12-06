/**
 * Sign-in state. The API keeps the session in an HttpOnly cookie (JavaScript never sees it):
 * POST /auth/login sets it, /auth/logout clears it, /auth/me tells who is signed in.
 * With automatic Windows sign-in configured (/auth/config → sso), the app first tries /auth/sso,
 * except right after the user signed out.
 */

export interface AuthUser {
  username: string;
  name: string | null;
  email: string | null;
  roles: string[]; // effective roles: viewer < operator < admin
  source: "directory" | "local" | "api-key" | "anonymous";
}

export interface AuthConfig {
  enabled: boolean;
  sso: boolean;
}

export type AuthState =
  | { status: "open" } // login switched off (AUTH_ENABLED=false)
  | { status: "signed-in"; user: AuthUser }
  | { status: "signed-out"; message?: string };

const BASE = (import.meta.env.VITE_API_BASE_URL as string | undefined) ?? "";
const AUTH = `${BASE}/api/v1/auth`;
const SIGNED_OUT_KEY = "sic-signed-out";
/** Sent with every API request: the API refuses changes made with the cookie but without it (CSRF). */
export const CSRF_HEADER = { "X-Requested-With": "sic-web" };

let config: AuthConfig = { enabled: false, sso: false };
const listeners = new Set<(state: AuthState) => void>();

async function errorText(res: Response): Promise<string> {
  try {
    const body = await res.json();
    return typeof body.detail === "string" ? body.detail : res.statusText;
  } catch {
    return res.statusText;
  }
}

async function get(path: string): Promise<Response> {
  return fetch(`${AUTH}${path}`, { credentials: "include", headers: { Accept: "application/json", ...CSRF_HEADER } });
}

/** Work out the starting state: open, already signed in, signed in by Windows, or signed out. */
export async function initAuth(): Promise<AuthState> {
  const res = await fetch(`${AUTH}/config`, { credentials: "include" });
  if (!res.ok) throw new Error(`Cannot load login settings (${res.status})`);
  config = (await res.json()) as AuthConfig;
  if (!config.enabled) return { status: "open" };

  const me = await get("/me");
  if (me.ok) return { status: "signed-in", user: (await me.json()) as AuthUser };
  if (me.status === 403) return { status: "signed-out", message: await errorText(me) };
  if (config.sso && !sessionStorage.getItem(SIGNED_OUT_KEY)) {
    const sso = await trySso();
    if (sso.status === "signed-in") return sso;
  }
  return { status: "signed-out" };
}

export async function trySso(): Promise<AuthState> {
  const res = await get("/sso");
  if (res.ok) return { status: "signed-in", user: (await res.json()) as AuthUser };
  return { status: "signed-out", message: res.status === 404 ? undefined : await errorText(res) };
}

export async function login(username: string, password: string): Promise<AuthState> {
  const res = await fetch(`${AUTH}/login`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json", Accept: "application/json", ...CSRF_HEADER },
    body: JSON.stringify({ username, password }),
  });
  if (!res.ok) return { status: "signed-out", message: await errorText(res) };
  sessionStorage.removeItem(SIGNED_OUT_KEY);
  return { status: "signed-in", user: (await res.json()) as AuthUser };
}

export async function logout(): Promise<void> {
  sessionStorage.setItem(SIGNED_OUT_KEY, "1"); // don't sign straight back in with Windows
  await fetch(`${AUTH}/logout`, { method: "POST", credentials: "include", headers: CSRF_HEADER }).catch(() => undefined);
  notify({ status: "signed-out", message: "You have signed out." });
}

/** The API answered 401: the session ended (expired, or signed out in another tab). */
export function sessionEnded(): void {
  if (config.enabled) notify({ status: "signed-out", message: "Your session has ended. Please sign in again." });
}

export function onAuthChange(listener: (state: AuthState) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function notify(state: AuthState): void {
  listeners.forEach((l) => l(state));
}

export function authConfig(): AuthConfig {
  return config;
}

export function authEnabled(): boolean {
  return config.enabled;
}
