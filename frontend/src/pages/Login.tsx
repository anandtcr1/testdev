import { useState, type FormEvent } from "react";
import { authConfig, login, trySso, type AuthState } from "../auth/auth";

/** The sign-in screen: Windows (Active Directory) username and password, or the local administrator. */
export function Login({ message, onSignedIn }: { message?: string; onSignedIn: (state: AuthState) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | undefined>(undefined);
  const notice = error ?? message;
  const isError = !!error || (!!message && !message.startsWith("You have signed out"));

  const finish = (state: AuthState) => {
    if (state.status !== "signed-out") onSignedIn(state);
    else {
      setError(state.message ?? "Sign-in failed");
      setPassword("");
    }
  };

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!username.trim() || !password) return;
    setBusy(true);
    setError(undefined);
    try {
      finish(await login(username.trim(), password));
    } catch {
      setError("The service cannot be reached. Try again in a minute.");
    } finally {
      setBusy(false);
    }
  };

  const windows = async () => {
    setBusy(true);
    setError(undefined);
    try {
      finish(await trySso());
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="login-page">
      <div className="login-shell">
        <header className="login-brand">
          <div className="login-title">
            <span className="login-logo" aria-hidden>
              🛰️
            </span>
            Satellite Image Classifier
          </div>
          <div className="login-tagline">Locate every satellite image, by country, state and place</div>
        </header>

        <form className="login-card" onSubmit={submit}>
          <h1>Sign in</h1>
          {notice && (
            <p className={isError ? "login-alert" : "login-info"} role={isError ? "alert" : "status"}>
              {notice}
            </p>
          )}
          <label>
            Windows username
            <input
              name="username"
              autoComplete="username"
              autoFocus
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="e.g. jdoe"
              disabled={busy}
            />
          </label>
          <label>
            Password
            <input
              name="password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              disabled={busy}
            />
          </label>
          <button type="submit" className="login-submit" disabled={busy || !username.trim() || !password}>
            {busy ? "Signing in…" : "Sign in"}
          </button>
          {authConfig().sso && (
            <button type="button" className="secondary login-windows" onClick={windows} disabled={busy}>
              Sign in automatically with Windows
            </button>
          )}
          <p className="login-help">
            Use your Windows (Active Directory) account. Ask your administrator if you need access.
          </p>
        </form>
      </div>
    </div>
  );
}
