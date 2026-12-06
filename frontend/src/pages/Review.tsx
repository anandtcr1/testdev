import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/useAuth";
import { FootprintMap } from "../components/FootprintMap";
import { isEstimatedExtent, label, pct, timeAgo } from "../util";

export function Review() {
  const qc = useQueryClient();
  const { can } = useAuth();
  const [params, setParams] = useSearchParams();
  const [picked, setPicked] = useState<{ lat: number; lon: number } | null>(null);
  const list = useQuery({
    queryKey: ["images", { status: "needs_review", pageSize: 100 }],
    queryFn: () => api.listImages({ status: "needs_review", pageSize: 100 }),
    refetchInterval: 5000,
  });
  const items = list.data?.items ?? [];
  const selectedId = params.get("id") ?? items[0]?.imageId ?? null;
  const selected = useQuery({
    queryKey: ["image", selectedId],
    queryFn: () => api.getImage(selectedId!),
    enabled: !!selectedId,
  });

  useEffect(() => setPicked(null), [selectedId]);

  const confirm = useMutation({
    mutationFn: () => api.confirm(selectedId!, { type: "Point", coordinates: [picked!.lon, picked!.lat] }),
    onSuccess: (data) => {
      qc.setQueryData(["image", data.imageId], data);
      qc.invalidateQueries({ queryKey: ["images"] });
      const next = items.find((i) => i.imageId !== data.imageId);
      setParams(next ? { id: next.imageId } : {}, { replace: true });
    },
  });

  const img = selected.data;
  return (
    <>
      <h1>Needs review</h1>
      <p className="muted">
        These images could not be located confidently. Select one, click its location on the map, then confirm.
      </p>
      <div className="review-grid">
        <aside className="card review-list">
          {items.length === 0 && <p className="muted empty">Nothing to review 🎉</p>}
          {items.map((i) => (
            <button
              key={i.imageId}
              className={`review-item ${i.imageId === selectedId ? "active" : ""}`}
              onClick={() => setParams({ id: i.imageId }, { replace: true })}
            >
              <img src={api.previewUrl(i)} alt="" loading="lazy" />
              <span>
                <b>{i.originalFilename}</b>
                <small className="muted">
                  {i.source} · {timeAgo(i.detectedAt)}
                </small>
              </span>
            </button>
          ))}
        </aside>

        {img && (
          <section className="card">
            <div className="title-row">
              <h2>{img.originalFilename}</h2>
              <div className="spacer" />
              <Link to={`/images/${img.imageId}`}>Details →</Link>
            </div>
            <div className="review-work">
              <img className="preview" src={api.previewUrl(img)} alt={img.originalFilename} />
              <div>
                <FootprintMap footprint={img.footprint} estimated={isEstimatedExtent(img)} onPick={(lat, lon) => setPicked({ lat, lon })} picked={picked} height={460} />
                <div className="confirm-bar">
                  {img.method && (
                    <span className="muted">
                      Suggestion: {label(img.method)} ({pct(img.confidence)})
                      {img.locationLabel ? ` from “${img.locationLabel}”` : ""}
                      {img.placeName ? `, near ${img.placeName}` : ""}, shown in orange.
                    </span>
                  )}
                  <span>
                    {picked ? (
                      <>
                        Selected: <code>{picked.lat.toFixed(5)}, {picked.lon.toFixed(5)}</code>
                      </>
                    ) : (
                      "Click the map to set the location."
                    )}
                  </span>
                  <div className="spacer" />
                  {can.operate ? (
                    <button disabled={!picked || confirm.isPending} onClick={() => confirm.mutate()}>
                      {confirm.isPending ? "Saving…" : "Confirm location"}
                    </button>
                  ) : (
                    <span className="muted small">Confirming needs the operator role.</span>
                  )}
                </div>
                {confirm.isError && <p className="error">{String(confirm.error)}</p>}
              </div>
            </div>
          </section>
        )}
      </div>
    </>
  );
}
