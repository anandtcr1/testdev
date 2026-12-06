"""Cached downloads (the test set is rebuilt without downloading again)."""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import urlparse

import httpx

LOG = logging.getLogger(__name__)
USER_AGENT = "satellite-image-classifier-testset/1.0"


def download(url: str, folder: Path, name: str | None = None) -> Path:
    """Download url into folder (once); returns the local path."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name or Path(urlparse(url).path).name)
    if path.exists() and path.stat().st_size > 0:
        return path
    part = path.with_name(path.name + ".part")
    LOG.info("Downloading %s", url)
    with httpx.stream("GET", url, timeout=120, follow_redirects=True, headers={"User-Agent": USER_AGENT}) as r:
        r.raise_for_status()
        with part.open("wb") as fh:
            for chunk in r.iter_bytes(1 << 20):
                fh.write(chunk)
    part.rename(path)
    return path


def get_json(url: str, **kwargs: object) -> object:
    r = httpx.request(str(kwargs.pop("method", "GET")), url, timeout=60, headers={"User-Agent": USER_AGENT}, **kwargs)  # type: ignore[arg-type]
    r.raise_for_status()
    return r.json()


def get_text(url: str) -> str:
    r = httpx.get(url, timeout=60, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    return r.text
