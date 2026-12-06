import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { DirectoryUser, Role } from "../api/types";
import { useAuth } from "../auth/useAuth";

const ROLES: { value: Role | ""; label: string }[] = [
  { value: "", label: "No access" },
  { value: "viewer", label: "Viewer – view only" },
  { value: "operator", label: "Operator – upload, review, reprocess" },
  { value: "admin", label: "Admin – also manage users" },
];

function useDebounced<T>(value: T, ms: number): T {
  const [v, setV] = useState(value);
  useEffect(() => {
    const t = setTimeout(() => setV(value), ms);
    return () => clearTimeout(t);
  }, [value, ms]);
  return v;
}

function AccessBadge({ user }: { user: DirectoryUser }) {
  if (!user.role)
    return <span className="badge badge-duplicate">No access</span>;
  return (
    <span className="access">
      <span className={`badge role-${user.role}`}>{user.role}</span>
      <small className="muted">
        {[
          user.grantedRole && "granted here",
          user.groups.length > 0 && `AD group ${user.groups.join(", ")}`,
        ]
          .filter(Boolean)
          .join(" · ")}
      </small>
    </span>
  );
}

function UserRow({ user, self }: { user: DirectoryUser; self: boolean }) {
  const qc = useQueryClient();
  const [role, setRole] = useState<Role | "">(user.grantedRole ?? "");
  useEffect(() => setRole(user.grantedRole ?? ""), [user.grantedRole]);
  const save = useMutation({
    mutationFn: () => api.setAccess(user.id, role || null),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["users"] });
    },
  });
  const changed = role !== (user.grantedRole ?? "");
  return (
    <tr>
      <td>
        <div className="user-cell">
          <span className="avatar">
            {(user.name ?? user.username).slice(0, 1).toUpperCase()}
          </span>
          <span>
            <b>{user.name ?? user.username}</b>
            <small className="muted">
              {user.username}
              {user.email ? ` · ${user.email}` : ""}
            </small>
          </span>
        </div>
      </td>
      <td>
        <span
          className={`source ${user.source === "local" ? "" : "source-folder"}`}
        >
          {user.source === "local" ? "local account" : "Active Directory"}
        </span>
        {!user.enabled && <small className="warning"> disabled</small>}
      </td>
      <td>
        <AccessBadge user={user} />
      </td>
      <td>
        <div className="grant">
          {self ? (
            <span className="muted small">This is you</span>
          ) : user.source === "local" ? (
            <span className="muted small">Local account</span>
          ) : (
            <>
              <select
                value={role}
                onChange={(e) => setRole(e.target.value as Role | "")}
                aria-label={`Access for ${user.username}`}
              >
                {ROLES.map((r) => (
                  <option key={r.value} value={r.value}>
                    {r.value === "" && user.groups.length > 0
                      ? "Nothing extra (AD group access only)"
                      : r.label}
                  </option>
                ))}
              </select>
              <button
                disabled={!changed || save.isPending}
                onClick={() => save.mutate()}
              >
                {save.isPending
                  ? "Saving…"
                  : user.grantedRole
                    ? "Update"
                    : "Grant"}
              </button>
              {save.isError && (
                <small className="error">{String(save.error)}</small>
              )}
              {save.isSuccess && !changed && (
                <small className="ok-text">Saved</small>
              )}
            </>
          )}
        </div>
      </td>
    </tr>
  );
}

function UserTable({
  users,
  me,
  empty,
}: {
  users: DirectoryUser[];
  me?: string;
  empty: string;
}) {
  if (users.length === 0) return <p className="muted empty">{empty}</p>;
  return (
    <table className="table users-table">
      <thead>
        <tr>
          <th>Person</th>
          <th>Account</th>
          <th>Access</th>
          <th>Grant access here</th>
        </tr>
      </thead>
      <tbody>
        {users.map((u) => (
          <UserRow key={u.id} user={u} self={u.username === me} />
        ))}
      </tbody>
    </table>
  );
}

/** Admin page: find people in Active Directory and give them access. */
export function Users() {
  const { user, can } = useAuth();
  const [query, setQuery] = useState("");
  const q = useDebounced(query.trim(), 350);
  const search = useQuery({
    queryKey: ["users", "search", q],
    queryFn: () => api.searchUsers(q),
    enabled: can.administer && q.length >= 2,
  });
  const withAccess = useQuery({
    queryKey: ["users", "access"],
    queryFn: api.listUsers,
    enabled: can.administer,
  });

  if (user && !can.administer) {
    return (
      <>
        <h1>Users</h1>
        <p className="muted">Managing users needs the admin role.</p>
      </>
    );
  }
  return (
    <>
      <h1>Users</h1>
      <p className="muted">
        Search Active Directory and grant access. People in the AD groups for
        viewers, operators or admins also have access; that is managed in Active
        Directory.
      </p>

      <section className="card">
        <h2>Add people</h2>
        <input
          className="user-search"
          type="search"
          placeholder="Search by name, Windows username or e-mail (at least 2 letters)"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          autoFocus
        />
        {search.isFetching && (
          <p className="muted small">Searching Active Directory…</p>
        )}
        {search.isError && <p className="error">{String(search.error)}</p>}
        {q.length >= 2 && search.data && (
          <UserTable
            users={search.data}
            me={user?.username}
            empty={`Nobody found for “${q}”.`}
          />
        )}
      </section>

      <section className="card">
        <div className="card-head">
          <h2>People with access</h2>
          <span className="muted small">
            {withAccess.data?.length ?? 0} people
          </span>
        </div>
        {withAccess.isError && (
          <p className="error">{String(withAccess.error)}</p>
        )}
        {withAccess.data && (
          <UserTable
            users={withAccess.data}
            me={user?.username}
            empty="Nobody has access yet."
          />
        )}
      </section>
    </>
  );
}
