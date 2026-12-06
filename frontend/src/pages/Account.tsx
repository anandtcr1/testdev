import { useMutation } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { api } from "../api/client";
import { useAuth } from "../auth/useAuth";

const MIN_LENGTH = 8;

/** Your account: who you are, your access, and (local accounts only) changing your password. */
export function Account() {
  const { user } = useAuth();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const change = useMutation({
    mutationFn: () => api.changePassword(current, next),
    onSuccess: () => {
      setCurrent("");
      setNext("");
      setRepeat("");
    },
  });
  const problem =
    next && next.length < MIN_LENGTH
      ? `At least ${MIN_LENGTH} characters`
      : repeat && next !== repeat
        ? "The new passwords differ"
        : null;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!problem && current && next) change.mutate();
  };

  if (!user) return null;
  return (
    <>
      <h1>Your account</h1>
      <section className="card">
        <dl className="grid-dl">
          <dt>Name</dt>
          <dd>{user.name ?? user.username}</dd>
          <dt>Username</dt>
          <dd>{user.username}</dd>
          {user.email && (
            <>
              <dt>E-mail</dt>
              <dd>{user.email}</dd>
            </>
          )}
          <dt>Account</dt>
          <dd>{user.source === "local" ? "Local account (not in Active Directory)" : "Active Directory"}</dd>
          <dt>Access</dt>
          <dd>{user.roles.join(", ")}</dd>
        </dl>
      </section>

      <section className="card">
        <h2>Password</h2>
        {user.source !== "local" ? (
          <p className="muted">You sign in with your Windows password. Change it in Windows (Ctrl+Alt+Del → Change a password).</p>
        ) : (
          <form className="account-form" onSubmit={submit}>
            <label>
              Current password
              <input type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
            </label>
            <label>
              New password
              <input type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
            </label>
            <label>
              Repeat the new password
              <input type="password" autoComplete="new-password" value={repeat} onChange={(e) => setRepeat(e.target.value)} />
            </label>
            {problem && <small className="warning">{problem}</small>}
            {change.isError && <small className="error">{String(change.error.message)}</small>}
            {change.isSuccess && <small className="ok-text">Password changed.</small>}
            <div>
              <button disabled={!!problem || !current || !next || !repeat || change.isPending}>
                {change.isPending ? "Saving…" : "Change password"}
              </button>
            </div>
          </form>
        )}
      </section>
    </>
  );
}
