"""Place-name geocoding (Nominatim / OpenStreetMap by default).

Nominatim's public service allows at most 1 request per second and requires an identifying
User-Agent. Both are enforced here:
* a throttle shared by all worker processes (through Redis, falling back to per-process),
* a Redis cache of results (GEOCODER_CACHE_DAYS), so a name is looked up only once.
For heavy use, run your own Nominatim and set GEOCODER_URL (then GEOCODER_MIN_INTERVAL_SECONDS can be 0).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Protocol

import httpx
import redis

LOG = logging.getLogger(__name__)


class GeocoderError(Exception):
    """The geocoding service could not be reached or returned an error."""


@dataclass(frozen=True)
class GeocodeResult:
    lat: float
    lon: float
    name: str
    importance: float = 0.0
    kind: str = ""  # e.g. "highway/residential", "boundary/administrative"


@dataclass(frozen=True)
class ReverseResult:
    """What is at a coordinate: Nominatim's display name plus its address components."""

    display_name: str
    address: dict[str, str] = field(default_factory=dict)  # e.g. {"village": ..., "state": ...}
    lat: float | None = None
    lon: float | None = None


class Geocoder(Protocol):
    def search(self, query: str) -> list[GeocodeResult]: ...


class ReverseGeocoder(Protocol):
    def reverse(self, lat: float, lon: float, zoom: int) -> ReverseResult | None: ...


class _LocalThrottle:
    def __init__(self, interval: float) -> None:
        self.interval = interval
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self) -> None:
        with self._lock:
            delay = self._last + self.interval - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            self._last = time.monotonic()


class _RedisThrottle:
    """At most one request per `interval` across every process sharing this Redis."""

    KEY = "geocoder:throttle"

    def __init__(self, client: redis.Redis, interval: float) -> None:
        self.client = client
        self.interval_ms = max(1, int(interval * 1000))

    def wait(self) -> None:
        deadline = time.monotonic() + 60
        while not self.client.set(self.KEY, "1", nx=True, px=self.interval_ms):
            if time.monotonic() > deadline:
                raise GeocoderError("timed out waiting for the geocoder rate limit")
            time.sleep(0.1)


class NominatimGeocoder:
    def __init__(
        self,
        base_url: str,
        user_agent: str,
        *,
        email: str | None = None,
        country_codes: str = "",
        language: str = "",
        min_interval: float = 1.0,
        timeout: float = 10.0,
        limit: int = 5,
        cache_days: int = 30,
        redis_url: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.email = email
        self.country_codes = country_codes.replace(" ", "").lower()
        self.language = language.strip()
        self.limit = limit
        self.cache_ttl = cache_days * 86400
        self.client = client or httpx.Client(timeout=timeout, headers={"User-Agent": user_agent})
        self._redis: redis.Redis | None = None
        if redis_url:
            try:
                self._redis = redis.Redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2)
                self._redis.ping()
            except Exception as exc:  # noqa: BLE001 - work without cache / shared throttle
                LOG.warning("Geocoder cache unavailable (%s); using per-process throttle", exc)
                self._redis = None
        self.throttle: _LocalThrottle | _RedisThrottle = (
            _RedisThrottle(self._redis, min_interval) if self._redis and min_interval > 0 else _LocalThrottle(min_interval)
        )

    def _cache_key(self, query: str) -> str:
        raw = f"{self.base_url}|{self.country_codes}|{self.limit}|{self.language}|{query.lower()}"
        return "geocode:" + hashlib.sha1(raw.encode()).hexdigest()

    def _get(self, path: str, params: dict[str, str | int]) -> object:
        """One rate-limited request; GeocoderError on any failure."""
        if self.email:
            params["email"] = self.email
        if self.language:
            params["accept-language"] = self.language
        self.throttle.wait()
        try:
            resp = self.client.get(f"{self.base_url}/{path}", params=params)
            resp.raise_for_status()
            return resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise GeocoderError(f"geocoder request failed: {exc}") from exc

    def reverse(self, lat: float, lon: float, zoom: int = 18) -> ReverseResult | None:
        """Address at a coordinate; `zoom` sets the detail (18 building, 14 suburb, 10 city, 5 state)."""
        raw_key = f"rev|{self.base_url}|{self.language}|{zoom}|{lat:.5f}|{lon:.5f}"
        key = "geocode:" + hashlib.sha1(raw_key.encode()).hexdigest()
        if self._redis is not None:
            try:
                cached = self._redis.get(key)
                if cached is not None:
                    data = json.loads(cached)
                    return None if data is None else ReverseResult(**data)
            except redis.RedisError:
                pass
        payload = self._get(
            "reverse", {"lat": f"{lat:.6f}", "lon": f"{lon:.6f}", "zoom": zoom, "format": "jsonv2", "addressdetails": 1}
        )
        result: ReverseResult | None = None
        if isinstance(payload, dict) and "error" not in payload and payload.get("display_name"):
            address = payload.get("address") or {}
            result = ReverseResult(
                display_name=str(payload["display_name"]),
                address={str(k): str(v) for k, v in address.items()},
                lat=float(payload["lat"]) if payload.get("lat") else None,
                lon=float(payload["lon"]) if payload.get("lon") else None,
            )
        if self._redis is not None:
            try:
                self._redis.set(key, json.dumps(None if result is None else asdict(result)), ex=self.cache_ttl)
            except redis.RedisError:
                pass
        return result

    def _cache_get(self, query: str) -> list[GeocodeResult] | None:
        if self._redis is None:
            return None
        try:
            raw = self._redis.get(self._cache_key(query))
        except redis.RedisError:
            return None
        return None if raw is None else [GeocodeResult(**r) for r in json.loads(raw)]

    def _cache_set(self, query: str, results: list[GeocodeResult]) -> None:
        if self._redis is None:
            return
        try:
            self._redis.set(self._cache_key(query), json.dumps([asdict(r) for r in results]), ex=self.cache_ttl)
        except redis.RedisError:
            pass

    def search(self, query: str) -> list[GeocodeResult]:
        cached = self._cache_get(query)
        if cached is not None:
            return cached
        params: dict[str, str | int] = {"q": query, "format": "jsonv2", "limit": self.limit}
        if self.country_codes:
            params["countrycodes"] = self.country_codes
        payload = self._get("search", params)
        if not isinstance(payload, list):
            raise GeocoderError("unexpected geocoder response")
        results = [
            GeocodeResult(
                lat=float(r["lat"]),
                lon=float(r["lon"]),
                name=str(r.get("display_name", "")),
                importance=float(r.get("importance") or 0.0),
                kind=f"{r.get('category', '')}/{r.get('type', '')}",
            )
            for r in payload
        ]
        self._cache_set(query, results)
        return results
