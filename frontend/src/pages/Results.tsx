import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { useEffect, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import { api } from "../api/client";
import { Filters, type FilterValues } from "../components/Filters";
import { ResultsMap } from "../components/ResultsMap";
import { StatusBadge } from "../components/StatusBadge";
import { shortPlace } from "../util";

const KEYS: (keyof FilterValues)[] = ["status", "method", "source", "country", "dateFrom", "dateTo", "q"];
const PAGE_SIZE = 60;

/** Images: thumbnails on the left (3/12), every footprint on a map on the right (9/12). */
export function Results() {
  const [params, setParams] = useSearchParams();
  const values = Object.fromEntries(KEYS.map((k) => [k, params.get(k) ?? ""])) as FilterValues;
  const page = Number(params.get("page") ?? "1");
  const selectedId = params.get("selected");

  const filters = {
    ...values,
    country: values.country.length >= 2 ? values.country : "",
    // date inputs give a local YYYY-MM-DD; send UTC instants, "to" inclusive of the whole day
    dateFrom: values.dateFrom ? new Date(`${values.dateFrom}T00:00:00`).toISOString() : "",
    dateTo: values.dateTo ? new Date(`${values.dateTo}T23:59:59.999`).toISOString() : "",
    page,
    pageSize: PAGE_SIZE,
  };
  const list = useQuery({
    queryKey: ["images", filters],
    queryFn: () => api.listImages(filters),
    refetchInterval: 5000,
    placeholderData: keepPreviousData,
  });
  const items = list.data?.items ?? [];
  const inList = items.find((i) => i.imageId === selectedId);
  // a selected image that is not on this page (e.g. a shared link) is fetched on its own
  const single = useQuery({
    queryKey: ["image", selectedId],
    queryFn: () => api.getImage(selectedId!),
    enabled: !!selectedId && !inList,
  });
  const selected = inList ?? (selectedId ? single.data ?? null : null);

  const update = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    if (key !== "page" && key !== "selected") next.delete("page");
    setParams(next, { replace: true });
  };
  const select = (id: string | null) => update("selected", id ?? "");

  // keep the selected thumbnail in view when it is picked on the map
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!selectedId) return;
    listRef.current?.querySelector(`[data-id="${selectedId}"]`)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }, [selectedId]);

  const total = list.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const fitKey = JSON.stringify({ ...values, page });

  return (
    <div className="results-page">
      <div className="results-top">
        <h1>Images</h1>
        <Filters
          values={values}
          onChange={update}
          onReset={() => setParams(selectedId ? { selected: selectedId } : {}, { replace: true })}
        />
      </div>
      {list.isError && <p className="error">{String(list.error)}</p>}

      <div className="results-layout">
        <aside className="card results-list">
          <div className="results-list-head">
            <span className="muted small">
              {total} image{total === 1 ? "" : "s"} · auto-refreshing
            </span>
          </div>
          <div className="thumbs" ref={listRef}>
            {items.length === 0 && !list.isLoading && <p className="muted empty">No images match these filters.</p>}
            {items.map((img) => (
              <button
                key={img.imageId}
                data-id={img.imageId}
                className={`thumb ${img.imageId === selectedId ? "active" : ""}`}
                onClick={() => select(img.imageId === selectedId ? null : img.imageId)}
                title={img.placeName ?? img.originalFilename}
              >
                <span className="thumb-img">
                  <img src={api.previewUrl(img)} alt="" loading="lazy" />
                  {!img.footprint && <span className="thumb-flag">no location</span>}
                </span>
                <span className="thumb-name">{img.originalFilename}</span>
                <span className="thumb-meta">
                  <StatusBadge status={img.status} />
                  <span className="muted small">{shortPlace(img.address)}</span>
                </span>
              </button>
            ))}
          </div>
          {pages > 1 && (
            <div className="pager results-pager">
              <button className="secondary" disabled={page <= 1} onClick={() => update("page", String(page - 1))}>
                ←
              </button>
              <span className="small">
                Page {page} / {pages}
              </span>
              <button className="secondary" disabled={page >= pages} onClick={() => update("page", String(page + 1))}>
                →
              </button>
            </div>
          )}
        </aside>

        <section className="results-map-col">
          <ResultsMap items={items} selected={selected} onSelect={select} fitKey={fitKey} />
        </section>
      </div>
    </div>
  );
}
