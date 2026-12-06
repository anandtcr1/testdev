"""Find latitude/longitude written as text (OCR output).

Handles what shows up in screenshots, for example:
* Google Earth status bar:  25°11'52.34"N 55°16'26.12"E
* decimal pairs:            25.197877, 55.274376   /   25.1978° N, 55.2744° E
* map URLs:                 .../@10.5341,76.3054,17z
OCR often misreads the degree sign, so "o", "*" and "º" are accepted in its place.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_DEG = r"\s*[°º*o]?\s*"
_DMS_PART = r"(\d{1,3})\s*[°º*o]\s*(\d{1,2})\s*['′’]\s*(\d{1,2}(?:[.,]\d+)?)\s*(?:[\"″”]|'')?\s*"

DMS_RE = re.compile(_DMS_PART + r"([NS])[\s,;]*" + _DMS_PART + r"([EW])", re.IGNORECASE)
DECIMAL_HEMI_RE = re.compile(
    r"(\d{1,2}\.\d{3,})" + _DEG + r"([NS])[\s,;]+(\d{1,3}\.\d{3,})" + _DEG + r"([EW])", re.IGNORECASE
)
DECIMAL_RE = re.compile(r"(?<![\d.])(-?\d{1,2}\.\d{4,})\s*[,;]\s*(-?\d{1,3}\.\d{4,})(?![\d.])")

CONFIDENCE_DMS = 0.9
CONFIDENCE_DECIMAL_HEMI = 0.9
CONFIDENCE_DECIMAL = 0.8


@dataclass(frozen=True)
class FoundCoordinate:
    lat: float
    lon: float
    confidence: float
    text: str


def _valid(lat: float, lon: float) -> bool:
    return -90 <= lat <= 90 and -180 <= lon <= 180 and not (lat == 0 and lon == 0)


def _dms(d: str, m: str, s: str, hemi: str) -> float:
    value = float(d) + float(m) / 60 + float(s.replace(",", ".")) / 3600
    return -value if hemi.upper() in "SW" else value


def find_coordinates(text: str) -> list[FoundCoordinate]:
    """All coordinate pairs in `text`, most specific formats first, duplicates removed."""
    found: list[FoundCoordinate] = []
    for m in DMS_RE.finditer(text):
        lat = _dms(m[1], m[2], m[3], m[4])
        lon = _dms(m[5], m[6], m[7], m[8])
        if int(m[2]) < 60 and int(m[6]) < 60 and _valid(lat, lon):
            found.append(FoundCoordinate(lat, lon, CONFIDENCE_DMS, m[0].strip()))
    for m in DECIMAL_HEMI_RE.finditer(text):
        lat = float(m[1]) * (-1 if m[2].upper() == "S" else 1)
        lon = float(m[3]) * (-1 if m[4].upper() == "W" else 1)
        if _valid(lat, lon):
            found.append(FoundCoordinate(lat, lon, CONFIDENCE_DECIMAL_HEMI, m[0].strip()))
    for m in DECIMAL_RE.finditer(text):
        lat, lon = float(m[1]), float(m[2])
        if _valid(lat, lon):
            found.append(FoundCoordinate(lat, lon, CONFIDENCE_DECIMAL, m[0].strip()))

    unique: list[FoundCoordinate] = []
    for c in found:
        if not any(abs(c.lat - u.lat) < 1e-4 and abs(c.lon - u.lon) < 1e-4 for u in unique):
            unique.append(c)
    return unique
