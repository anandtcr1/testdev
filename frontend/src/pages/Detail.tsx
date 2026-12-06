import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Fragment, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../api/client";
import { useAuth } from "../auth/useAuth";
import { FootprintMap } from "../components/FootprintMap";
import { StatusBadge } from "../components/StatusBadge";
import { ADDRESS_ROWS, describeDetails, dms, formatBytes, formatDate, isEstimatedExtent, label, pct } from "../util";

export function Detail() {
  const { id = "" } = useParams();
  const qc = useQueryClient();
  const [previewFailed, setPreviewFailed] = useState(false);
  const image = useQuery({
    queryKey: ["image", id],
    queryFn: () => api.getImage(id),
    refetchInterval: (q) => (q.state.data && ["detected", "processing"].includes(q.state.data.status) ? 2000 : 15000),
  });
  const { can } = useAuth();
  const reprocess = useMutation({
    mutationFn: () => api.reprocess(id),
    onSuccess: (data) => {
      qc.setQueryData(["image", id], data);
      qc.invalidateQueries({ queryKey: ["images"] });
    },
  });

  if (image.isLoading) return <p className="muted">Loading…</p>;
  if (image.isError || !image.data) return <p className="error">Image not found. {String(image.error ?? "")}</p>;
  const img = image.data;

  return (
    <>
      <p>
        <Link to="/images">← Results</Link>
      </p>
      <div className="title-row">
        <h1>{img.originalFilename}</h1>
        <StatusBadge status={img.status} />
        <div className="spacer" />
        {img.status === "needs_review" && (
          <Link className="button" to={`/review?id=${img.imageId}`}>
            Set location on map
          </Link>
        )}
        {can.operate && (
          <button onClick={() => reprocess.mutate()} disabled={reprocess.isPending || img.status === "duplicate"}>
            {reprocess.isPending ? "Queuing…" : "Reprocess"}
          </button>
        )}
      </div>
      {reprocess.isError && <p className="error">{String(reprocess.error)}</p>}
      {img.errorMessage && <p className={img.status === "failed" ? "error" : "warning"}>{img.errorMessage}</p>}
      {img.duplicateOf && (
        <p className="warning">
          Same content as an earlier image: <Link to={`/images/${img.duplicateOf}`}>open original</Link>
        </p>
      )}

      <div className="detail-grid">
        <section className="card">
          <h2>Preview</h2>
          {previewFailed ? (
            <p className="muted">No preview available.</p>
          ) : (
            <img className="preview" src={api.previewUrl(img)} alt={img.originalFilename} onError={() => setPreviewFailed(true)} />
          )}
          <p>
            <a href={api.fileUrl(img, true)}>Download original ({formatBytes(img.fileSize)})</a>
          </p>
        </section>
        <section className="card">
          <h2>Footprint</h2>
          {img.footprint ? (
            <>
              <FootprintMap footprint={img.footprint} estimated={isEstimatedExtent(img)} />
              {isEstimatedExtent(img) && (
                <p className="muted">
                  Dashed outline: the area the screenshot is estimated to show, from the place names read in it.
                  Scale and position are approximate.
                </p>
              )}
            </>
          ) : (
            <p className="muted">No location yet.</p>
          )}
        </section>
      </div>

      {img.latitude !== null && img.longitude !== null && (
        <section className="card">
          <h2>Location</h2>
          <dl className="grid-dl">
            <dt>Place</dt>
            <dd>
              <b>{img.placeName ?? "–"}</b>
            </dd>
            <dt>Latitude, longitude</dt>
            <dd>
              <code>
                {img.latitude.toFixed(6)}, {img.longitude.toFixed(6)}
              </code>{" "}
              <button className="link" onClick={() => navigator.clipboard?.writeText(`${img.latitude}, ${img.longitude}`)}>
                Copy
              </button>
              <div className="muted">
                {dms(img.latitude, "lat")} {dms(img.longitude, "lon")}
                {img.footprint && img.footprint.type !== "Point" ? " · centre of the footprint" : ""}
              </div>
            </dd>
            {img.address && (
              <>
                {ADDRESS_ROWS.filter(([key]) => img.address?.[key]).map(([key, title]) => (
                  <Fragment key={key}>
                    <dt>{title}</dt>
                    <dd>{img.address?.[key] as string}</dd>
                  </Fragment>
                ))}
                {img.address.state && (
                  <>
                    <dt>{img.address.stateType ?? "State / province"}</dt>
                    <dd>
                      {img.address.state}
                      {img.address.stateCode && <span className="muted"> ({img.address.stateCode})</span>}
                    </dd>
                  </>
                )}
                {img.address.country && (
                  <>
                    <dt>Country</dt>
                    <dd>
                      {img.address.country}
                      {img.address.countryCode && <span className="muted"> ({img.address.countryCode})</span>}
                    </dd>
                  </>
                )}
                <dt>Detail level</dt>
                <dd className="muted">
                  {img.address.detail ?? "–"}
                  {img.address.sources.length > 0 && ` · from ${img.address.sources.map(label).join(" + ")}`}
                  {isEstimatedExtent(img) && " · approximate (located from place names in the image)"}
                </dd>
              </>
            )}
          </dl>
        </section>
      )}

      <section className="card">
        <h2>Result</h2>
        <dl className="grid-dl">
          <dt>Method</dt>
          <dd>{label(img.method)}</dd>
          <dt>Confidence</dt>
          <dd>{pct(img.confidence)}</dd>
          <dt>Based on</dt>
          <dd>{img.locationLabel ?? "–"}</dd>
          {describeDetails(img.locationDetails).map(([term, value]) => (
            <Fragment key={term}>
              <dt>{term}</dt>
              <dd>{value}</dd>
            </Fragment>
          ))}
          {img.sidecars.length > 0 && (
            <>
              <dt>Metadata files</dt>
              <dd>{img.sidecars.join(", ")}</dd>
            </>
          )}
          <dt>Countries</dt>
          <dd>
            {img.countries.length === 0
              ? "–"
              : img.countries.map((c) => (
                  <div key={`${c.iso}-${c.name}`}>
                    <b>{c.iso}</b> / {c.iso3} – {c.name}: {pct(c.coverage)} of the image
                  </div>
                ))}
          </dd>
          <dt>Source</dt>
          <dd>
            {img.source}
            {img.sourcePath && (
              <>
                {" · "}
                <code>{img.sourcePath}</code>
              </>
            )}
          </dd>
          <dt>Type</dt>
          <dd>{img.mimeType}</dd>
          <dt>SHA-256</dt>
          <dd>
            <code className="small">{img.fileHash}</code>
          </dd>
          <dt>Detected</dt>
          <dd>{formatDate(img.detectedAt)}</dd>
          <dt>Processed</dt>
          <dd>{formatDate(img.processedAt)}</dd>
          <dt>Image ID</dt>
          <dd>
            <code className="small">{img.imageId}</code>
          </dd>
        </dl>
      </section>
    </>
  );
}
