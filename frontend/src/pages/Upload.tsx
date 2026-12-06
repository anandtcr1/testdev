import { useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/useAuth";
import type { UploadItem } from "../api/types";
import { StatusBadge } from "../components/StatusBadge";
import { groupUploads, IMAGE_EXTENSIONS, SIDECAR_ACCEPT } from "../sidecars";
import { formatBytes } from "../util";

const ACCEPT = [...IMAGE_EXTENSIONS, ...SIDECAR_ACCEPT].join(",");

interface Entry {
  key: string;
  file: File;
  sidecars: File[];
  progress: number;
  state: "queued" | "uploading" | "done" | "error";
  result?: UploadItem;
  error?: string;
}

const PARALLEL = 3;
let nextKey = 0;

export function Upload() {
  const qc = useQueryClient();
  const { user, can } = useAuth();
  const [entries, setEntries] = useState<Entry[]>([]);
  const [dragging, setDragging] = useState(false);
  const input = useRef<HTMLInputElement>(null);

  const patch = (key: string, p: Partial<Entry>) => setEntries((es) => es.map((e) => (e.key === key ? { ...e, ...p } : e)));

  async function uploadAll(files: File[]) {
    const { groups, orphans } = groupUploads(files);
    const fresh: Entry[] = groups.map(({ image, sidecars }) => ({
      key: `${image.name}-${nextKey++}`,
      file: image,
      sidecars,
      progress: 0,
      state: "queued",
    }));
    const rejected: Entry[] = orphans.map((file) => ({
      key: `${file.name}-${nextKey++}`,
      file,
      sidecars: [],
      progress: 0,
      state: "error",
      error: "Not an image. Georeferencing files must be uploaded together with the image of the same name.",
    }));
    setEntries((es) => [...fresh, ...rejected, ...es]);
    const queue = [...fresh];
    const workerFn = async () => {
      for (let e = queue.shift(); e; e = queue.shift()) {
        patch(e.key, { state: "uploading" });
        try {
          const key = e.key;
          const result = await api.uploadFile(e.file, (f) => patch(key, { progress: f }), e.sidecars);
          patch(e.key, { state: result.accepted ? "done" : "error", progress: 1, result, error: result.error ?? undefined });
        } catch (err) {
          patch(e.key, { state: "error", error: String(err) });
        }
      }
    };
    await Promise.all(Array.from({ length: Math.min(PARALLEL, fresh.length) }, workerFn));
    qc.invalidateQueries({ queryKey: ["images"] });
  }

  const onFiles = (list: FileList | null) => {
    if (list && list.length) void uploadAll(Array.from(list));
  };

  if (user && !can.operate) {
    return (
      <>
        <h1>Upload</h1>
        <p className="muted">Uploading needs the operator role. Ask to be added to the operators AD group.</p>
      </>
    );
  }
  return (
    <>
      <h1>Upload</h1>
      <p className="muted">
        The usual way in is the shared folder: files copied there are processed automatically. Use this page for one-off
        uploads. Both go through the same pipeline.
      </p>
      <div
        className={`dropzone ${dragging ? "dragging" : ""}`}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          onFiles(e.dataTransfer.files);
        }}
        onClick={() => input.current?.click()}
      >
        <div className="dz-icon">⬆</div>
        <div>
          <b>Drop images here</b> or click to choose
        </div>
        <small className="muted">
          GeoTIFF, JP2, NITF, JPEG, PNG · several files at once · include metadata files of the same name (.tfw, .prj,
          .aux.xml, .RPB, _RPC.TXT, .IMD)
        </small>
        <input ref={input} type="file" multiple accept={ACCEPT} hidden onChange={(e) => onFiles(e.target.files)} />
      </div>

      {entries.length > 0 && (
        <section className="card">
          <table className="table">
            <thead>
              <tr>
                <th>File</th>
                <th>Size</th>
                <th style={{ width: "35%" }}>Progress</th>
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((e) => (
                <tr key={e.key}>
                  <td>
                    {e.file.name}
                    {e.sidecars.length > 0 && (
                      <div className="muted small">with {e.sidecars.map((f) => f.name).join(", ")}</div>
                    )}
                  </td>
                  <td>{formatBytes(e.file.size + e.sidecars.reduce((n, f) => n + f.size, 0))}</td>
                  <td>
                    <div className="progress">
                      <div className={`bar bar-${e.state}`} style={{ width: `${Math.round(e.progress * 100)}%` }} />
                    </div>
                  </td>
                  <td>
                    {e.state === "queued" && <span className="muted">waiting…</span>}
                    {e.state === "uploading" && <span className="muted">{Math.round(e.progress * 100)}%</span>}
                    {e.state === "done" && e.result?.imageId && (
                      <Link to={`/images/${e.result.imageId}`}>
                        {e.result.status && <StatusBadge status={e.result.status} />} open →
                      </Link>
                    )}
                    {e.state === "error" && <span className="error">{e.error}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </>
  );
}
