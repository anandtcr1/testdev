import type { ImageStatus } from "../api/types";
import { label } from "../util";

export function StatusBadge({ status }: { status: ImageStatus }) {
  return <span className={`badge badge-${status}`}>{label(status)}</span>;
}

export function Dot({ ok, okText, badText }: { ok: boolean; okText: string; badText: string }) {
  return (
    <span className={`dot ${ok ? "dot-ok" : "dot-bad"}`}>
      <i />
      {ok ? okText : badText}
    </span>
  );
}

export function Countries({ countries }: { countries: { iso: string | null; name: string; coverage: number }[] }) {
  if (countries.length === 0) return <span className="muted">–</span>;
  return (
    <span className="countries">
      {countries.map((c) => (
        <span key={`${c.iso}-${c.name}`} className="country" title={`${c.name}: ${Math.round(c.coverage * 100)}%`}>
          {c.iso ?? c.name}
          {countries.length > 1 && <small> {Math.round(c.coverage * 100)}%</small>}
        </span>
      ))}
    </span>
  );
}
