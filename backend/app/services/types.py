"""Interface shared by every location step of the pipeline.

Each step receives the image bytes (plus filename/mime hints) and returns zero or more
candidate locations, each with a WGS84 geometry and a confidence in [0, 1].
An empty list means "no result" and the pipeline falls through to the next step.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from shapely.geometry.base import BaseGeometry

from app.models import LocationMethod


@dataclass(frozen=True)
class ImageInput:
    """Input passed to every step."""

    data: bytes
    filename: str
    mime_type: str
    #: Georeferencing files stored with the image, by kind ("world", "rpb", ...; app/ingest/sidecars.py)
    sidecars: Mapping[str, bytes] = field(default_factory=dict)


@dataclass(frozen=True)
class LocationCandidate:
    """A possible location for the image.

    geometry: Point or Polygon in EPSG:4326 (lon/lat order).
    confidence: 0..1, how sure the step is.
    method: which pipeline method produced it.
    label: optional human-readable hint (e.g. a geocoded place name).
    details: free-form diagnostics (source CRS, OCR text, ...).
    """

    geometry: BaseGeometry
    confidence: float
    method: LocationMethod
    label: str | None = None
    details: dict[str, Any] = field(default_factory=dict)


class LocatorStep(Protocol):
    """A pipeline step. Implementations must not raise for "no location found": return []."""

    name: str

    def locate(self, image: ImageInput) -> list[LocationCandidate]: ...
