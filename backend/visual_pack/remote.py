"""Sparse local copies of remote Parquet files: only the footer and the column chunks asked for.

Major TOM's files are large (an embeddings file is about 5 GB in two row groups; an imagery file
holds 500 cells, one per row group). A ``SparseParquet`` creates a local file of the remote size
without allocating it, downloads the footer, then on request the byte ranges of the column chunks
of the row groups needed, in parallel HTTP range requests. pyarrow reads it like the original as
long as only downloaded column chunks are read. Downloaded ranges are recorded next to the file,
so an interrupted build continues where it stopped.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

import httpx
import pyarrow as pa
import pyarrow.parquet as pq

LOG = logging.getLogger(__name__)
USER_AGENT = "satellite-image-classifier-visual-pack/1.0"
PART_BYTES = 32 << 20
GAP_BYTES = 4 << 20  # ranges closer than this are fetched as one (fewer requests, a little extra data)
SAVE_SECONDS = 1.0
RETRIES = 6

Range = tuple[int, int]  # [start, end)


def merge(ranges: Iterable[Range], gap: int = 0) -> list[Range]:
    """Sorted, non-overlapping ranges; ranges at most gap bytes apart are joined."""
    out: list[Range] = []
    for s, e in sorted(ranges):
        if out and s <= out[-1][1] + gap:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def subtract(want: Sequence[Range], have: Sequence[Range]) -> list[Range]:
    """Parts of want not covered by have (both merged)."""
    out: list[Range] = []
    for s, e in want:
        cur = s
        for hs, he in have:
            if he <= cur or hs >= e:
                continue
            if hs > cur:
                out.append((cur, hs))
            cur = max(cur, he)
        if cur < e:
            out.append((cur, e))
    return out


class Http:
    """Range requests with retries; one client shared by threads."""

    def __init__(self, workers: int = 8) -> None:
        self.workers = workers
        self.client = httpx.Client(
            follow_redirects=True, timeout=httpx.Timeout(60, read=300), headers={"User-Agent": USER_AGENT},
            limits=httpx.Limits(max_connections=workers * 2),
        )  # fmt: skip

    def size(self, url: str) -> int:
        r = self._get(url, (0, 1))
        total = r.headers.get("content-range", "").rpartition("/")[2]
        if not total.isdigit():
            raise RuntimeError(f"{url}: no range support")
        return int(total)

    def get(self, url: str, rng: Range) -> bytes:
        return self._get(url, rng).content

    def _get(self, url: str, rng: Range) -> httpx.Response:
        for attempt in range(RETRIES):
            try:
                r = self.client.get(url, headers={"Range": f"bytes={rng[0]}-{rng[1] - 1}"})
                r.raise_for_status()
                if r.status_code != 206 or len(r.content) != rng[1] - rng[0]:
                    raise RuntimeError(f"short or non-range response {r.status_code} ({len(r.content)} bytes)")
                return r
            except (httpx.HTTPError, RuntimeError) as exc:
                if attempt == RETRIES - 1:
                    raise
                wait = 2**attempt
                LOG.warning("%s bytes %d-%d: %s; retrying in %d s", url, rng[0], rng[1], exc, wait)
                time.sleep(wait)
        raise AssertionError("unreachable")


class SparseParquet:
    """A remote Parquet file, downloaded piecemeal into cache_dir."""

    def __init__(self, url: str, cache_dir: Path, http: Http) -> None:
        parsed = urlparse(url)
        self.url = url
        self.http = http
        self.path = cache_dir / parsed.netloc / parsed.path.lstrip("/")
        self.state_path = self.path.with_name(self.path.name + ".ranges.json")
        self._lock = threading.Lock()
        self._have: list[Range] = []
        self._size = 0
        self._meta: pq.FileMetaData | None = None

    # ------------------------------------------------------------------ download bookkeeping

    def _open(self) -> None:
        if self._size:
            return
        if self.state_path.exists() and self.path.exists():
            state = json.loads(self.state_path.read_text())
            self._size, self._have = state["size"], [tuple(r) for r in state["have"]]  # type: ignore[misc]
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._size = self.http.size(self.url)
        with self.path.open("wb") as fh:
            fh.truncate(self._size)  # sparse: no disk used until written
        self._have = []
        self._save()

    def _save(self) -> None:
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        tmp.write_text(json.dumps({"url": self.url, "size": self._size, "have": self._have}))
        tmp.replace(self.state_path)

    def fetch(self, ranges: Iterable[Range]) -> int:
        """Download the given byte ranges (skipping what is already here); returns bytes downloaded."""
        self._open()
        todo = merge(subtract(merge(ranges), self._have), GAP_BYTES)
        parts = [(p, min(p + PART_BYTES, e)) for s, e in todo for p in range(s, e, PART_BYTES)]
        if not parts:
            return 0
        fd = os.open(self.path, os.O_WRONLY)
        last_save = [time.monotonic()]
        try:

            def one(part: Range) -> int:
                data = self.http.get(self.url, part)
                os.pwrite(fd, data, part[0])
                with self._lock:
                    self._have = merge([*self._have, part])
                    if time.monotonic() - last_save[0] > SAVE_SECONDS:
                        os.fsync(fd)  # the record must never claim bytes that are not on disk
                        self._save()
                        last_save[0] = time.monotonic()
                return len(data)

            if len(parts) == 1:
                return one(parts[0])
            with ThreadPoolExecutor(self.http.workers) as pool:
                return sum(pool.map(one, parts))
        finally:
            os.fsync(fd)
            os.close(fd)
            with self._lock:
                self._save()

    # ------------------------------------------------------------------ parquet access

    def metadata(self) -> pq.FileMetaData:
        if self._meta is None:
            self._open()
            self.fetch([(0, 4), (self._size - 8, self._size)])
            with self.path.open("rb") as fh:
                fh.seek(self._size - 8)
                footer_len = int.from_bytes(fh.read(4), "little")
            self.fetch([(self._size - 8 - footer_len, self._size)])
            self._meta = pq.read_metadata(self.path)
        return self._meta

    def column_ranges(self, group: int, columns: Sequence[str]) -> list[Range]:
        rg = self.metadata().row_group(group)
        out = []
        for i in range(rg.num_columns):
            col = rg.column(i)
            if col.path_in_schema.split(".")[0] not in columns:
                continue
            start = col.data_page_offset
            if col.has_dictionary_page and col.dictionary_page_offset is not None:
                start = min(start, col.dictionary_page_offset)
            out.append((start, start + col.total_compressed_size))
        return out

    def ensure(self, groups: Iterable[int], columns: Sequence[str]) -> int:
        return self.fetch([r for g in groups for r in self.column_ranges(g, columns)])

    def read(self, group: int, columns: Sequence[str]) -> pa.Table:
        self.ensure([group], columns)
        return pq.ParquetFile(self.path).read_row_group(group, columns=list(columns))

    def iter_batches(self, group: int, columns: Sequence[str], batch_size: int) -> Iterable[pa.RecordBatch]:
        self.ensure([group], columns)
        yield from pq.ParquetFile(self.path).iter_batches(batch_size, row_groups=[group], columns=list(columns))

    def read_all(self, columns: Sequence[str]) -> pa.Table:
        meta = self.metadata()
        groups = range(meta.num_row_groups)
        self.ensure(groups, columns)
        return pq.ParquetFile(self.path).read(columns=list(columns))
