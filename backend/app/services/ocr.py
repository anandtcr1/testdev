"""Step 2 – OCR on screenshots, then geocode coordinates or place names.

1. Read text with Tesseract (app/services/ocr_engine.py).
2. If the text contains coordinates (e.g. a Google Earth status bar), use them directly.
3. Otherwise clean the text lines into place-name queries (road names first, since roads are well
   mapped in OpenStreetMap), geocode them (app/services/geocoder.py) and look for **consensus**:
   the location where results from several *different* labels fall within CLUSTER_RADIUS_KM.

Confidence from consensus (the review threshold defaults to 0.6):
  * >= 3 independent labels agree ........ 0.85  -> completed
  * >= 2 ................................. 0.75  -> completed
  * one label plus a partial match ....... 0.55  -> needs_review, with the suggestion on the map
  * one label, unambiguous ............... 0.45  -> needs_review
  * one label, several possible places ... 0.30  -> needs_review
Each OCR label counts once: 1 if the label itself was found, 0.5 if only its shortened form was
(e.g. "Koottala" for the label "Koottala Rd").

Footprint: a screenshot shows an area, not a point, so a place-name result is stored as the
screenshot's *estimated* extent (estimate_extent): the image size times the ground resolution of a
web map at OCR_SCREENSHOT_ZOOM, placed so the matched labels sit where they appear in the image.
It is approximate: the scale is assumed (no scale bar is read) and the position is only as good as
the geocoded places, typically within a kilometre or two.
"""

from __future__ import annotations

import io
import logging
import math
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import lru_cache

from PIL import Image as PILImage
from shapely.geometry import Point, box
from shapely.geometry.base import BaseGeometry

from app.config import get_settings
from app.models import LocationMethod
from app.services.coordinates import find_coordinates
from app.services.geocoder import Geocoder, GeocoderError, GeocodeResult, NominatimGeocoder
from app.services.ocr_engine import TesseractEngine, TextLine
from app.services.types import ImageInput, LocationCandidate

LOG = logging.getLogger(__name__)

CLUSTER_RADIUS_KM = 5.0
EARTH_CIRCUMFERENCE_M = 40_075_016.686
METERS_PER_DEGREE_LAT = 111_320.0
FULL_WEIGHT = 1.0
VARIANT_WEIGHT = 0.5

ROAD_SUFFIXES = {
    "rd", "road", "st", "street", "ave", "avenue", "hwy", "highway", "ln", "lane", "blvd",
    "boulevard", "dr", "drive", "way", "marg", "salai", "nagar", "bypass",
}
GENERIC_WORDS = {
    "society", "enterprises", "enterprise", "stationary", "stationery", "granite", "granites",
    "store", "stores", "shop", "traders", "trading", "bakery", "hotel", "restaurant", "cafe",
    "home", "house", "bank", "clinic", "hospital", "school", "college", "office", "agency",
    "agencies", "motors", "textiles", "milk", "co-operative", "cooperative", "by", "the", "and",
    "pvt", "ltd", "limited", "llc", "company", "co", "centre", "center", "mart", "supermarket",
}
# Text from map/Earth user interfaces, never a place.
UI_NOISE = {
    "google", "google maps", "google earth", "maps", "layers", "map data", "imagery", "terms",
    "report a map error", "satellite", "labels", "street view", "keyboard shortcuts", "privacy",
    "send feedback", "explore", "directions", "nearby", "saved", "recents", "search", "copyright",
    "openstreetmap", "esri", "bing", "apple maps", "here", "mapbox", "leaflet", "earthstar",
}
_OCR_ROAD_FIXES = {"ra": "Rd", "rcl": "Rd", "rd.": "Rd", "r d": "Rd"}


# ----------------------------------------------------------------------------- phrases

@dataclass(frozen=True)
class Query:
    text: str
    weight: float
    source: str  # the OCR line it came from
    x: float = 0.0  # where that line is in the image (original pixels)
    y: float = 0.0


def clean_phrase(raw: str) -> str | None:
    """Normalise one OCR line into a searchable phrase, or None if it is noise."""
    text = re.sub(r"\([^)]*\)?", " ", raw)  # drop bracketed parts, e.g. "(Saji's Home)"
    text = re.sub(r"[^\w\s'&.-]", " ", text, flags=re.UNICODE)
    text = re.sub(r"\s+-\s+|\s+", " ", text).strip(" .-'&")
    words = text.split()
    # common OCR slips on road labels: "Edapalam Ra" -> "Edapalam Rd", "TKRRd" -> "TKR Rd"
    if len(words) >= 2 and words[-1].lower() in _OCR_ROAD_FIXES:
        words[-1] = _OCR_ROAD_FIXES[words[-1].lower()]
    if words and re.fullmatch(r"[A-Z]{2,}Rd", words[-1]):
        words[-1:] = [words[-1][:-2], "Rd"]
    text = " ".join(words)

    letters = sum(ch.isalpha() for ch in text)
    if letters < 4 or letters / max(len(text.replace(" ", "")), 1) < 0.75:
        return None
    if not any(len(w) >= 3 and w[0].isupper() for w in words):
        return None  # map labels are capitalised; this filters most OCR garbage
    if text.lower() in UI_NOISE or text.lower().startswith(("google", "©")):
        return None
    if all(w.lower() in GENERIC_WORDS or w.lower() in ROAD_SUFFIXES for w in words):
        return None  # e.g. "Home", "Rd"
    return text


def is_road(phrase: str) -> bool:
    return phrase.split()[-1].lower().rstrip(".") in ROAD_SUFFIXES and len(phrase.split()) >= 2


def shortened(phrase: str) -> str | None:
    """A shorter variant: the road/place name without the suffix or generic business words."""
    words = phrase.split()
    if is_road(phrase):
        words = words[:-1]
    kept = [w for w in words if w.lower() not in GENERIC_WORDS and w.lower() not in ROAD_SUFFIXES]
    variant = " ".join(kept)
    if variant == phrase or sum(ch.isalpha() for ch in variant) < 4:
        return None
    return variant


def build_queries(lines: Iterable[TextLine], max_queries: int) -> list[Query]:
    """Ordered queries: road names, their short forms, other labels, their short forms."""
    roads: list[Query] = []
    road_short: list[Query] = []
    others: list[Query] = []
    other_short: list[Query] = []
    phrases: dict[str, TextLine] = {}  # phrase -> the (most confident) line it was read from
    for line in sorted(lines, key=lambda line: -line.confidence):
        phrase = clean_phrase(line.text)
        if phrase is not None and phrase.lower() not in (p.lower() for p in phrases):
            phrases[phrase] = line
    # A partial read of a label from another rotation pass ("Palam Rd" vs "Edapalam Rd") is dropped.
    phrases = {p: ln for p, ln in phrases.items() if not any(p.lower() in o.lower() and p != o for o in phrases)}
    for phrase, line in phrases.items():
        (roads if is_road(phrase) else others).append(Query(phrase, FULL_WEIGHT, phrase, line.x, line.y))
        variant = shortened(phrase)
        if variant:
            target = road_short if is_road(phrase) else other_short
            target.append(Query(variant, VARIANT_WEIGHT, phrase, line.x, line.y))
    seen: set[str] = set()
    ordered: list[Query] = []
    for q in [*roads, *road_short, *others, *other_short]:
        if q.text.lower() not in seen:
            seen.add(q.text.lower())
            ordered.append(q)
    return ordered[:max_queries]


# ----------------------------------------------------------------------------- consensus

def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(a))


@dataclass
class Consensus:
    lat: float
    lon: float
    support: float
    confidence: float
    matches: list[dict[str, object]] = field(default_factory=list)


def confidence_for(support: float, ambiguous: bool) -> float:
    if support >= 3:
        return 0.85
    if support >= 2:
        return 0.75
    if support >= 1.5:
        return 0.55
    if support >= 1:
        return 0.30 if ambiguous else 0.45
    return 0.20


def find_consensus(hits: Sequence[tuple[Query, GeocodeResult]]) -> Consensus | None:
    """Best-supported location: each distinct query contributes its weight once."""
    if not hits:
        return None
    results_per_query: dict[str, int] = {}
    for q, _ in hits:
        results_per_query[q.text] = results_per_query.get(q.text, 0) + 1

    best: tuple[float, float, tuple[Query, GeocodeResult], dict[str, tuple[Query, GeocodeResult]]] | None = None
    for anchor in hits:
        _, a = anchor
        nearest: dict[str, tuple[Query, GeocodeResult]] = {}
        for q, r in hits:
            if haversine_km(a.lat, a.lon, r.lat, r.lon) <= CLUSTER_RADIUS_KM:
                prev = nearest.get(q.text)
                if prev is None or haversine_km(a.lat, a.lon, r.lat, r.lon) < haversine_km(
                    a.lat, a.lon, prev[1].lat, prev[1].lon
                ):
                    nearest[q.text] = (q, r)
        per_label: dict[str, float] = {}
        for q, _ in nearest.values():
            per_label[q.source] = max(per_label.get(q.source, 0.0), q.weight)
        support = sum(per_label.values())
        key = (support, a.importance)
        if best is None or key > (best[0], best[1]):
            best = (support, a.importance, anchor, nearest)

    assert best is not None
    support, _, anchor, nearest = best
    members = list(nearest.values())
    lat = sum(r.lat for _, r in members) / len(members)
    lon = sum(r.lon for _, r in members) / len(members)
    ambiguous = len(members) == 1 and results_per_query[anchor[0].text] > 1
    return Consensus(
        lat=lat,
        lon=lon,
        support=support,
        confidence=confidence_for(support, ambiguous),
        matches=[
            {"query": q.text, "label": q.source, "place": r.name, "lat": r.lat, "lon": r.lon, "x": q.x, "y": q.y}
            for q, r in members
        ],
    )


# ----------------------------------------------------------------------------- extent

def meters_per_pixel(lat: float, zoom: float) -> float:
    """Ground resolution of a 256-px-tile web map (Google, OSM, ...) at this latitude and zoom."""
    return EARTH_CIRCUMFERENCE_M * math.cos(math.radians(lat)) / (256 * 2**zoom)


def image_size(data: bytes) -> tuple[int, int] | None:
    try:
        with PILImage.open(io.BytesIO(data)) as img:
            return img.size
    except Exception:  # noqa: BLE001
        return None


def estimate_extent(consensus: Consensus, size: tuple[int, int], zoom: float) -> BaseGeometry:
    """Estimated ground rectangle covered by a north-up map screenshot.

    The consensus point is where the matched labels are, so it is anchored at the labels' mean
    pixel position (not the image centre); the rectangle is the image size times the ground
    resolution at `zoom`. Labels without a position (x = y = 0) anchor at the image centre.
    """
    width, height = size
    positioned = [m for m in consensus.matches if m.get("x") or m.get("y")]
    if positioned:
        ax = sum(float(m["x"]) for m in positioned) / len(positioned)  # type: ignore[arg-type]
        ay = sum(float(m["y"]) for m in positioned) / len(positioned)  # type: ignore[arg-type]
    else:
        ax, ay = width / 2, height / 2
    mpp = meters_per_pixel(consensus.lat, zoom)
    m_per_deg_lon = METERS_PER_DEGREE_LAT * math.cos(math.radians(consensus.lat))
    west = consensus.lon - ax * mpp / m_per_deg_lon
    east = consensus.lon + (width - ax) * mpp / m_per_deg_lon
    north = consensus.lat + ay * mpp / METERS_PER_DEGREE_LAT
    south = consensus.lat - (height - ay) * mpp / METERS_PER_DEGREE_LAT
    return box(west, south, east, north)


# ----------------------------------------------------------------------------- step

@lru_cache
def _default_engine() -> TesseractEngine:
    s = get_settings()
    rotations = tuple(int(r) for r in s.ocr_rotations.split(",") if r.strip())
    return TesseractEngine(s.ocr_languages, rotations, s.ocr_min_word_confidence)


@lru_cache
def _default_geocoder() -> NominatimGeocoder:
    s = get_settings()
    return NominatimGeocoder(
        s.geocoder_url,
        s.geocoder_user_agent,
        email=s.geocoder_email,
        country_codes=s.geocoder_country_codes,
        language=s.geocoder_language,
        min_interval=s.geocoder_min_interval_seconds,
        timeout=s.geocoder_timeout_seconds,
        cache_days=s.geocoder_cache_days,
        redis_url=s.redis_url,
    )


class OcrStep:
    """Pipeline step 2: coordinates or place names read from the image."""

    name = "ocr"

    def __init__(self, engine: TesseractEngine | None = None, geocoder: Geocoder | None = None) -> None:
        self._engine = engine
        self._geocoder = geocoder

    def locate(self, image: ImageInput) -> list[LocationCandidate]:
        settings = get_settings()
        if not settings.ocr_enabled:
            return []
        try:
            lines = (self._engine or _default_engine()).read(image.data)
        except Exception as exc:  # noqa: BLE001 - unreadable image / tesseract problem = no result
            LOG.warning("OCR failed for %s: %s", image.filename, exc)
            return []
        if not lines:
            return []
        text = "\n".join(line.text for line in lines)
        LOG.info("OCR read %d line(s) from %s", len(lines), image.filename)

        coords = find_coordinates(text) or find_coordinates(" ".join(line.text for line in lines))
        if coords:
            return [
                LocationCandidate(
                    Point(c.lon, c.lat),
                    c.confidence,
                    LocationMethod.OCR,
                    label=f"coordinates in image: {c.text}",
                    details={"kind": "coordinates", "text": c.text},
                )
                for c in coords
            ]

        if not settings.geocoder_enabled:
            return []
        queries = build_queries(lines, settings.geocoder_max_queries)
        hits: list[tuple[Query, GeocodeResult]] = []
        geocoder = self._geocoder or _default_geocoder()
        for q in queries:
            try:
                results = geocoder.search(q.text)
            except GeocoderError as exc:
                LOG.warning("Geocoding stopped for %s: %s", image.filename, exc)
                break
            hits.extend((q, r) for r in results)
            early = find_consensus(hits)
            if early is not None and early.support >= 3:
                break  # confident enough; spare the rate-limited geocoder
        consensus = find_consensus(hits)
        LOG.info(
            "OCR geocoding for %s: %d queries, %d results, support %s",
            image.filename,
            len(queries),
            len(hits),
            consensus.support if consensus else 0,
        )
        if consensus is None:
            return []
        geometry: BaseGeometry = Point(consensus.lon, consensus.lat)
        details: dict[str, object] = {}
        size = image_size(image.data) if settings.ocr_screenshot_zoom > 0 else None
        if size is not None:
            geometry = estimate_extent(consensus, size, settings.ocr_screenshot_zoom)
            details["extent"] = {
                "estimated": True,
                "zoom": settings.ocr_screenshot_zoom,
                "metersPerPixel": round(meters_per_pixel(consensus.lat, settings.ocr_screenshot_zoom), 3),
                "point": [consensus.lon, consensus.lat],
            }
        return [
            LocationCandidate(
                geometry,
                consensus.confidence,
                LocationMethod.OCR,
                label=", ".join(dict.fromkeys(str(m["label"]) for m in consensus.matches)),
                details={
                    "kind": "place_names",
                    "support": consensus.support,
                    "matches": consensus.matches,
                    "queries": [q.text for q in queries],
                    **details,
                },
            )
        ]
