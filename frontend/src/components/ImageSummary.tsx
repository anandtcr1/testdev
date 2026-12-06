import { Fragment } from "react";
import { Link } from "react-router-dom";
import { api } from "../api/client";
import type { ImageResult } from "../api/types";
import { ADDRESS_ROWS, dms, formatDate, isEstimatedExtent, label, pct } from "../util";
import { StatusBadge } from "./StatusBadge";

/** Every detail of an image, compact enough for a map popup. */
export function ImageSummary({ image, onImageLoad }: { image: ImageResult; onImageLoad?: () => void }) {
  const a = image.address;
  const hasPoint = image.latitude !== null && image.longitude !== null;
  return (
    <div className="summary">
      <div className="summary-head">
        <img src={api.previewUrl(image)} alt="" onLoad={onImageLoad} onError={onImageLoad} />
        <div>
          <b title={image.originalFilename}>{image.originalFilename}</b>
          <div className="summary-badges">
            <StatusBadge status={image.status} />
            <span className={`source source-${image.source}`}>{image.source}</span>
          </div>
          {image.placeName && <div className="summary-place">{image.placeName}</div>}
        </div>
      </div>

      <dl className="summary-dl">
        {hasPoint && (
          <>
            <dt>Lat, lon</dt>
            <dd>
              <code>
                {image.latitude!.toFixed(6)}, {image.longitude!.toFixed(6)}
              </code>{" "}
              <button
                className="link"
                onClick={() => navigator.clipboard?.writeText(`${image.latitude}, ${image.longitude}`)}
              >
                Copy
              </button>
              <div className="muted small">
                {dms(image.latitude!, "lat")} {dms(image.longitude!, "lon")}
              </div>
            </dd>
          </>
        )}
        {a &&
          ADDRESS_ROWS.filter(([key]) => a[key]).map(([key, title]) => (
            <Fragment key={key}>
              <dt>{title}</dt>
              <dd>{a[key] as string}</dd>
            </Fragment>
          ))}
        {a?.state && (
          <>
            <dt>{a.stateType ?? "State"}</dt>
            <dd>
              {a.state}
              {a.stateCode && <span className="muted"> ({a.stateCode})</span>}
            </dd>
          </>
        )}
        {a?.country && (
          <>
            <dt>Country</dt>
            <dd>
              {a.country}
              {a.countryCode && <span className="muted"> ({a.countryCode})</span>}
            </dd>
          </>
        )}
        {image.countries.length > 0 && (
          <>
            <dt>Covers</dt>
            <dd>
              {image.countries.map((c) => (
                <div key={`${c.iso}-${c.name}`}>
                  {c.name} <span className="muted">{pct(c.coverage)}</span>
                </div>
              ))}
            </dd>
          </>
        )}
        <dt>Method</dt>
        <dd>
          {label(image.method)} · {pct(image.confidence)}
          {a?.detail && <span className="muted"> · detail: {a.detail}</span>}
        </dd>
        {image.locationLabel && (
          <>
            <dt>Based on</dt>
            <dd>{image.locationLabel}</dd>
          </>
        )}
        {isEstimatedExtent(image) && (
          <>
            <dt>Border</dt>
            <dd className="muted">
              {image.method === "visual"
                ? "Most similar reference area (dashed): not confirmed by the visual check."
                : "Estimated area of the screenshot (dashed): scale and position are approximate."}
            </dd>
          </>
        )}
        {image.sourcePath && (
          <>
            <dt>Path</dt>
            <dd>
              <code className="small">{image.sourcePath}</code>
            </dd>
          </>
        )}
        <dt>Detected</dt>
        <dd>{formatDate(image.detectedAt)}</dd>
        <dt>Processed</dt>
        <dd>{formatDate(image.processedAt)}</dd>
        {image.errorMessage && (
          <>
            <dt>Note</dt>
            <dd className="warning">{image.errorMessage}</dd>
          </>
        )}
      </dl>

      <div className="summary-actions">
        <Link to={`/images/${image.imageId}`}>Open details →</Link>
        <a href={api.fileUrl(image, true)}>Download original</a>
      </div>
    </div>
  );
}
