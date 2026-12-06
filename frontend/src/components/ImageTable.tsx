import { useNavigate } from "react-router-dom";
import type { ImageResult } from "../api/types";
import { label, pct, shortPlace, timeAgo } from "../util";
import { Countries, StatusBadge } from "./StatusBadge";

export function ImageTable({ items, empty = "No images yet." }: { items: ImageResult[]; empty?: string }) {
  const navigate = useNavigate();
  if (items.length === 0) return <p className="muted empty">{empty}</p>;
  return (
    <table className="table">
      <thead>
        <tr>
          <th>Source</th>
          <th>File</th>
          <th>Status</th>
          <th>Method</th>
          <th>Confidence</th>
          <th>Countries</th>
          <th>Place</th>
          <th>Detected</th>
        </tr>
      </thead>
      <tbody>
        {items.map((img) => (
          <tr key={img.imageId} onClick={() => navigate(`/images/${img.imageId}`)} className="clickable">
            <td>
              <span className={`source source-${img.source}`}>{img.source}</span>
            </td>
            <td className="file" title={img.sourcePath ?? img.originalFilename}>
              <div>{img.originalFilename}</div>
              {img.sourcePath && <small className="muted">{img.sourcePath}</small>}
            </td>
            <td>
              <StatusBadge status={img.status} />
            </td>
            <td>{label(img.method)}</td>
            <td>{pct(img.confidence)}</td>
            <td>
              <Countries countries={img.countries} />
            </td>
            <td title={img.placeName ?? undefined}>{shortPlace(img.address)}</td>
            <td title={img.detectedAt}>{timeAgo(img.detectedAt)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
