import { useQuery } from "@tanstack/react-query";
import { Link, NavLink, Outlet } from "react-router-dom";
import { api } from "../api/client";
import { logout } from "../auth/auth";
import { useAuth } from "../auth/useAuth";

export function Layout() {
  const review = useQuery({
    queryKey: ["images", { status: "needs_review", pageSize: 1 }],
    queryFn: () => api.listImages({ status: "needs_review", pageSize: 1 }),
    refetchInterval: 10_000,
  });
  const reviewCount = review.data?.total ?? 0;
  const { user, denied, enabled, can } = useAuth();
  if (denied) {
    return (
      <main className="main">
        <h1>No access</h1>
        <p>{denied}</p>
        <button className="secondary" onClick={logout}>
          Sign out
        </button>
      </main>
    );
  }
  const topRole = user?.roles[user.roles.length - 1];
  return (
    <div className="app">
      <header className="header">
        <div className="brand">🛰️ SatelliteImageClassifier</div>
        <nav>
          <NavLink to="/" end>
            Dashboard
          </NavLink>
          <NavLink to="/images">Results</NavLink>
          <NavLink to="/review">
            Needs review {reviewCount > 0 && <span className="pill">{reviewCount}</span>}
          </NavLink>
          {can.operate && <NavLink to="/upload">Upload</NavLink>}
          {enabled && can.administer && <NavLink to="/users">Users</NavLink>}
          <a href="/docs" target="_blank" rel="noreferrer">
            API docs ↗
          </a>
        </nav>
        <div className="spacer" />
        {enabled && user && (
          <div className="user-box">
            <Link to="/account" title={user.email ?? "Your account"}>
              {user.name ?? user.username} <small>· {topRole}</small>
            </Link>
            <button className="secondary small" onClick={logout}>
              Sign out
            </button>
          </div>
        )}
      </header>
      <main className="main">
        <Outlet />
      </main>
    </div>
  );
}
