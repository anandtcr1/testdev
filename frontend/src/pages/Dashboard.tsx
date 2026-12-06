import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/useAuth";
import { STATUSES } from "../api/types";
import { ImageTable } from "../components/ImageTable";
import { Dot } from "../components/StatusBadge";
import { formatDate, label, timeAgo } from "../util";

export function Dashboard() {
  const qc = useQueryClient();
  const status = useQuery({ queryKey: ["watcher"], queryFn: api.watcherStatus, refetchInterval: 5000 });
  const recent = useQuery({
    queryKey: ["images", { pageSize: 10 }],
    queryFn: () => api.listImages({ pageSize: 10 }),
    refetchInterval: 5000,
  });
  const { can } = useAuth();
  const rescan = useMutation({
    mutationFn: api.rescan,
    onSuccess: () => qc.invalidateQueries({ queryKey: ["watcher"] }),
  });
  const w = status.data;

  return (
    <>
      <h1>Dashboard</h1>
      <section className="card">
        <div className="card-head">
          <h2>Folder watcher</h2>
          {can.operate && (
            <button onClick={() => rescan.mutate()} disabled={rescan.isPending}>
              {rescan.isPending ? "Requesting…" : "Rescan now"}
            </button>
          )}
        </div>
        {status.isError && <p className="error">Cannot reach the API: {String(status.error)}</p>}
        {w && (
          <>
            <dl className="grid-dl">
              <dt>Watched folder</dt>
              <dd>
                <code>{w.watchFolder}</code>
              </dd>
              <dt>Watcher</dt>
              <dd>
                <Dot ok={w.running} okText="running" badText="not running" />
                {w.heartbeatAt && <small className="muted"> · heartbeat {timeAgo(w.heartbeatAt)}</small>}
              </dd>
              <dt>Folder</dt>
              <dd>
                <Dot ok={w.available} okText="online" badText="offline / unreachable" />
              </dd>
              <dt>Mode</dt>
              <dd>
                {w.mode} · after processing: {w.postProcessAction}
              </dd>
              <dt>Last full scan</dt>
              <dd title={formatDate(w.lastScanAt)}>{timeAgo(w.lastScanAt)}</dd>
              <dt>Files</dt>
              <dd>
                {w.filesSeen} in folder · {w.filesPending} waiting to be stable · {w.filesQueued} queued in total
              </dd>
              {w.lastError && (
                <>
                  <dt>Last error</dt>
                  <dd className="error">
                    {w.lastError} <small className="muted">({timeAgo(w.lastErrorAt)})</small>
                  </dd>
                </>
              )}
            </dl>
            {rescan.isSuccess && <p className="muted">Rescan requested – the watcher picks it up within a second or two.</p>}
          </>
        )}
      </section>

      {w && (
        <section className="tiles">
          {STATUSES.map((s) => (
            <Link key={s} to={`/images?status=${s}`} className={`tile tile-${s}`}>
              <div className="tile-n">{w.counts[s] ?? 0}</div>
              <div className="tile-l">{label(s)}</div>
            </Link>
          ))}
        </section>
      )}
      <p className="muted small">Counts above are for images from the shared folder.</p>

      <section className="card">
        <div className="card-head">
          <h2>Latest images</h2>
          <Link to="/images">All results →</Link>
        </div>
        <ImageTable items={recent.data?.items ?? []} />
      </section>
    </>
  );
}
