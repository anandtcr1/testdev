import { useQuery } from "@tanstack/react-query";
import { ApiError, api } from "../api/client";
import { authEnabled, type AuthUser } from "./auth";

/** The signed-in user (from /api/v1/auth/me) and role checks for the UI. */
export function useAuth() {
  const me = useQuery({ queryKey: ["me"], queryFn: api.me, staleTime: 5 * 60_000 });
  const user: AuthUser | undefined = me.data;
  const has = (role: "viewer" | "operator" | "admin") => !!user?.roles.includes(role);
  const denied = me.error instanceof ApiError && me.error.status === 403 ? me.error.message : null;
  return { user, denied, enabled: authEnabled(), can: { operate: has("operator"), administer: has("admin") } };
}
