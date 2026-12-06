import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { BrowserRouter } from "react-router-dom";
import "leaflet/dist/leaflet.css";
import { App } from "./App";
import { initAuth, onAuthChange, type AuthState } from "./auth/auth";
import { Login } from "./pages/Login";
import "./styles.css";

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: true, staleTime: 2000 } },
});

/** Shows the login screen until someone is signed in (or login is switched off), then the app. */
function Root() {
  const [state, setState] = useState<AuthState | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    initAuth()
      .then(setState)
      .catch((err: unknown) => setError(err instanceof Error ? err.message : String(err)));
    return onAuthChange((next) => {
      queryClient.clear(); // nothing from the previous user stays on screen
      setState(next);
    });
  }, []);

  if (error) {
    return (
      <div className="main">
        <h1>Cannot reach the service</h1>
        <p className="error">{error}</p>
        <p className="muted">The server may be restarting. Try again in a minute, or contact the administrator.</p>
        <button onClick={() => window.location.reload()}>Retry</button>
      </div>
    );
  }
  if (!state) return <div className="boot muted">Loading…</div>;
  if (state.status === "signed-out") return <Login message={state.message} onSignedIn={setState} />;
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
);
