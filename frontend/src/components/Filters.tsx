import { METHODS, SOURCES, STATUSES } from "../api/types";
import { label } from "../util";

export type FilterValues = Record<"status" | "method" | "source" | "country" | "dateFrom" | "dateTo" | "q", string>;

interface Props {
  values: FilterValues;
  onChange: (key: keyof FilterValues, value: string) => void;
  onReset: () => void;
}

function Select({ value, options, onChange, all }: { value: string; options: string[]; onChange: (v: string) => void; all: string }) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)}>
      <option value="">{all}</option>
      {options.map((o) => (
        <option key={o} value={o}>
          {label(o)}
        </option>
      ))}
    </select>
  );
}

export function Filters({ values, onChange, onReset }: Props) {
  return (
    <div className="filters">
      <input placeholder="Search filename / path" value={values.q} onChange={(e) => onChange("q", e.target.value)} />
      <Select value={values.status} options={STATUSES} onChange={(v) => onChange("status", v)} all="All statuses" />
      <Select value={values.method} options={METHODS} onChange={(v) => onChange("method", v)} all="All methods" />
      <Select value={values.source} options={SOURCES} onChange={(v) => onChange("source", v)} all="All sources" />
      <input
        placeholder="Country (AE / ARE)"
        maxLength={3}
        size={10}
        value={values.country}
        onChange={(e) => onChange("country", e.target.value.toUpperCase())}
      />
      <label>
        From <input type="date" value={values.dateFrom} onChange={(e) => onChange("dateFrom", e.target.value)} />
      </label>
      <label>
        To <input type="date" value={values.dateTo} onChange={(e) => onChange("dateTo", e.target.value)} />
      </label>
      <button className="secondary" onClick={onReset}>
        Reset
      </button>
    </div>
  );
}
