"""Step 2: OCR text extraction, coordinate parsing, place-name consensus, geocoder client."""

from __future__ import annotations

import io
import uuid
from collections.abc import Iterator

import httpx
import pytest
from PIL import Image as PILImage
from PIL import ImageDraw, ImageFont
from shapely.geometry import Point
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Image, ImageSource, ImageStatus, LocationMethod
from app.services.coordinates import find_coordinates
from app.services.geocoder import GeocoderError, GeocodeResult, NominatimGeocoder
from app.services.metadata import MetadataStep
from app.services.ocr import (
    Consensus,
    OcrStep,
    Query,
    build_queries,
    clean_phrase,
    estimate_extent,
    find_consensus,
    haversine_km,
    meters_per_pixel,
    shortened,
)
from app.services.ocr_engine import TesseractEngine, TextLine, unrotate
from app.services.pipeline import run_pipeline
from app.services.types import ImageInput
from app.storage import image_key
from tests.fixtures import InMemoryStorage

# Places used by the fake geocoder (lat, lon). Koottala/Edapalam are ~2 km apart in Kerala.
KOOTTALA_RD = GeocodeResult(10.5368, 76.3061, "Koottala Road, Thrissur, Kerala, India", 0.05, "highway/unclassified")
KOOTTALA = GeocodeResult(10.5382, 76.3221, "Koottala, Thrissur, Kerala, India", 0.07, "boundary/local_authority")
EDAPALAM_RD = GeocodeResult(10.5524, 76.3262, "Edapalam Road, Thrissur, Kerala, India", 0.05, "highway/residential")
FAR_AWAY = GeocodeResult(51.5, -0.12, "Somewhere in London", 0.3, "place/city")


@pytest.fixture
def geocoding_on() -> Iterator[None]:
    settings = get_settings()
    old = settings.geocoder_enabled
    settings.geocoder_enabled = True
    yield
    settings.geocoder_enabled = old


class FakeGeocoder:
    def __init__(self, table: dict[str, list[GeocodeResult]], fail: bool = False) -> None:
        self.table = {k.lower(): v for k, v in table.items()}
        self.calls: list[str] = []
        self.fail = fail

    def search(self, query: str) -> list[GeocodeResult]:
        self.calls.append(query)
        if self.fail:
            raise GeocoderError("service down")
        return self.table.get(query.lower(), [])


class FakeEngine:
    def __init__(self, *texts: str | TextLine) -> None:
        self.lines = [t if isinstance(t, TextLine) else TextLine(t, 90.0, 0) for t in texts]

    def read(self, data: bytes) -> list[TextLine]:
        return self.lines


def lines(*texts: str) -> list[TextLine]:
    return [TextLine(t, 90.0, 0) for t in texts]


def text_image(*rows: str, size: int = 34) -> bytes:
    """A light 'map screenshot' with dark labels, rendered with Pillow's built-in font."""
    font = ImageFont.load_default(size=size)
    img = PILImage.new("RGB", (900, 120 + 80 * len(rows)), (245, 245, 240))
    draw = ImageDraw.Draw(img)
    for i, row in enumerate(rows):
        draw.text((40, 50 + 80 * i), row, fill=(40, 40, 40), font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# --------------------------------------------------------------------------- coordinates


@pytest.mark.parametrize(
    "text,lat,lon",
    [
        ("25°11'52.34\"N 55°16'26.12\"E", 25.197872, 55.273922),
        ("25o11'52.34\"N 55o16'26.12\"E", 25.197872, 55.273922),  # OCR read ° as o
        ("33°51'24.5\"S 70°38'53.9\"W", -33.856806, -70.648306),
        ("25.1979° N, 55.2744° E", 25.1979, 55.2744),
        ("Lat/Lon: 10.534130, 76.305450", 10.53413, 76.30545),
        ("https://www.google.com/maps/@10.5341,76.3054,17z", 10.5341, 76.3054),
        ("-33.8568, -70.6483", -33.8568, -70.6483),
    ],
)
def test_find_coordinates(text: str, lat: float, lon: float) -> None:
    found = find_coordinates(text)
    assert found, text
    assert found[0].lat == pytest.approx(lat, abs=1e-5)
    assert found[0].lon == pytest.approx(lon, abs=1e-5)


@pytest.mark.parametrize("text", ["Scale 1:25000", "95.12345, 200.54321", "Version 3.14", "0.0000, 0.0000", "12, 45"])
def test_no_false_coordinates(text: str) -> None:
    assert find_coordinates(text) == []


# --------------------------------------------------------------------------- phrases


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Koottala Milk Society", "Koottala Milk Society"),
        ("Edapalam Ra", "Edapalam Rd"),  # OCR slip
        ("TKRRd", "TKR Rd"),
        ("@ IMMANUEL", "IMMANUEL"),
        ("Anikattil Kadesh (Saji's Home)", "Anikattil Kadesh"),
        ("Koottala - Edapalam Rd", "Koottala Edapalam Rd"),
        ("Google Maps", None),
        ("Layers", None),
        ("Home)", None),
        ("cncodqyos", None),  # lower-case OCR garbage
        ("%,", None),
        ("4s", None),
    ],
)
def test_clean_phrase(raw: str, expected: str | None) -> None:
    assert clean_phrase(raw) == expected


def test_shortened_variants() -> None:
    assert shortened("Koottala Rd") == "Koottala"
    assert shortened("Koottala Milk Society") == "Koottala"
    assert shortened("KSK Enterprises") is None  # too short to be useful
    assert shortened("Fourstar") is None


def test_build_queries_order_and_fragments() -> None:
    qs = build_queries(
        lines("Fourstar Granite", "Koottala Rd", "Edapalam Rd", "Palam Rd", "Google Maps", "Koottala Milk Society"),
        max_queries=20,
    )
    texts = [q.text for q in qs]
    assert texts[:2] == ["Koottala Rd", "Edapalam Rd"]  # roads first
    assert "Palam Rd" not in texts  # fragment of "Edapalam Rd"
    assert "Google Maps" not in texts
    assert texts.index("Koottala") < texts.index("Fourstar Granite")  # short road names before businesses
    assert texts.count("Koottala") == 1
    assert len(build_queries(lines(*[f"Place{i} Rd" for i in range(30)]), max_queries=5)) == 5


# --------------------------------------------------------------------------- consensus


def q(text: str, weight: float = 1.0, source: str | None = None) -> Query:
    return Query(text, weight, source or text)


def test_two_independent_labels_agree() -> None:
    c = find_consensus([(q("Koottala Rd"), KOOTTALA_RD), (q("Edapalam Rd"), EDAPALAM_RD), (q("Fourstar"), FAR_AWAY)])
    assert c is not None
    assert c.support == 2.0 and c.confidence == 0.75
    assert 10.53 < c.lat < 10.56 and 76.30 < c.lon < 76.33


def test_label_and_its_own_short_form_count_once() -> None:
    c = find_consensus([(q("Koottala Rd"), KOOTTALA_RD), (q("Koottala", 0.5, "Koottala Rd"), KOOTTALA)])
    assert c is not None and c.support == 1.0 and c.confidence < 0.6


def test_label_plus_partial_match_needs_review() -> None:
    c = find_consensus([(q("Koottala Rd"), KOOTTALA_RD), (q("Edapalam", 0.5, "Edapalam Rd"), EDAPALAM_RD)])
    assert c is not None and c.support == 1.5 and c.confidence == 0.55


def test_single_ambiguous_label_is_low_confidence() -> None:
    c = find_consensus([(q("Koottala"), KOOTTALA), (q("Koottala"), FAR_AWAY)])
    assert c is not None and c.support == 1.0 and c.confidence == 0.30
    assert find_consensus([]) is None


# --------------------------------------------------------------------------- step


def test_step_uses_coordinates_without_geocoding(geocoding_on: None) -> None:
    geo = FakeGeocoder({})
    step = OcrStep(FakeEngine("Google Earth", "25°11'52.34\"N 55°16'26.12\"E  elev 5 m"), geo)
    [cand] = step.locate(ImageInput(b"x", "earth.png", "image/png"))
    assert cand.method is LocationMethod.OCR and cand.confidence == 0.9
    assert cand.geometry.y == pytest.approx(25.19787, abs=1e-4)
    assert geo.calls == []


def test_step_place_name_consensus(geocoding_on: None) -> None:
    geo = FakeGeocoder({"Koottala Rd": [KOOTTALA_RD], "Edapalam Rd": [EDAPALAM_RD], "Koottala": [KOOTTALA]})
    step = OcrStep(FakeEngine("Koottala Rd", "Edapalam Ra", "Koottala Milk Society", "Layers"), geo)
    [cand] = step.locate(ImageInput(b"x", "map.png", "image/png"))
    assert cand.confidence == 0.75
    assert cand.details["support"] == 2.0
    assert "Koottala Rd" in (cand.label or "") and "Edapalam Rd" in (cand.label or "")
    assert geo.calls[:2] == ["Koottala Rd", "Edapalam Rd"]


def test_step_survives_geocoder_outage(geocoding_on: None) -> None:
    step = OcrStep(FakeEngine("Koottala Rd"), FakeGeocoder({}, fail=True))
    assert step.locate(ImageInput(b"x", "map.png", "image/png")) == []


def test_step_respects_disabled_geocoder() -> None:
    assert get_settings().geocoder_enabled is False  # tests run with GEOCODER_ENABLED=false
    geo = FakeGeocoder({"Koottala Rd": [KOOTTALA_RD]})
    assert OcrStep(FakeEngine("Koottala Rd"), geo).locate(ImageInput(b"x", "m.png", "image/png")) == []
    assert geo.calls == []


# --------------------------------------------------------------------------- estimated extent


def blank_png(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    PILImage.new("RGB", (width, height), "white").save(buf, format="PNG")
    return buf.getvalue()


def test_meters_per_pixel_matches_web_map_scale() -> None:
    assert meters_per_pixel(0.0, 17) == pytest.approx(1.194, abs=1e-3)
    assert meters_per_pixel(60.0, 17) == pytest.approx(0.597, abs=1e-3)
    assert meters_per_pixel(0.0, 18) == pytest.approx(meters_per_pixel(0.0, 17) / 2)


def test_extent_is_image_size_times_resolution_anchored_at_labels() -> None:
    consensus = Consensus(lat=10.54, lon=76.32, support=2, confidence=0.75,
                          matches=[{"x": 100.0, "y": 50.0}, {"x": 300.0, "y": 150.0}])
    rect = estimate_extent(consensus, (1000, 500), 17)
    west, south, east, north = rect.bounds
    mpp = meters_per_pixel(10.54, 17)
    assert haversine_km(south, west, south, east) * 1000 == pytest.approx(1000 * mpp, rel=0.01)
    assert haversine_km(south, west, north, west) * 1000 == pytest.approx(500 * mpp, rel=0.01)
    # labels average at pixel (200, 100): 1/5 from the left and top edges
    assert (76.32 - west) / (east - west) == pytest.approx(0.2)
    assert (north - 10.54) / (north - south) == pytest.approx(0.2)


def test_extent_without_label_positions_is_centred() -> None:
    consensus = Consensus(lat=10.54, lon=76.32, support=2, confidence=0.75, matches=[{"x": 0.0, "y": 0.0}])
    centre = estimate_extent(consensus, (800, 600), 17).centroid
    assert (centre.x, centre.y) == (pytest.approx(76.32), pytest.approx(10.54))


def test_step_returns_estimated_extent_for_screenshots(geocoding_on: None) -> None:
    geo = FakeGeocoder({"Koottala Rd": [KOOTTALA_RD], "Edapalam Rd": [EDAPALAM_RD]})
    engine = FakeEngine(TextLine("Koottala Rd", 90, 90, 550, 280), TextLine("Edapalam Ra", 90, 0, 1000, 24))
    [cand] = OcrStep(engine, geo).locate(ImageInput(blank_png(1172, 544), "map.png", "image/png"))
    assert cand.geometry.geom_type == "Polygon"
    assert cand.details["extent"]["estimated"] is True
    lon, lat = cand.details["extent"]["point"]
    assert cand.geometry.contains(Point(lon, lat))
    assert cand.confidence == 0.75


def test_step_keeps_a_point_when_extent_disabled(geocoding_on: None) -> None:
    settings = get_settings()
    old, settings.ocr_screenshot_zoom = settings.ocr_screenshot_zoom, 0
    try:
        geo = FakeGeocoder({"Koottala Rd": [KOOTTALA_RD], "Edapalam Rd": [EDAPALAM_RD]})
        [cand] = OcrStep(FakeEngine("Koottala Rd", "Edapalam Rd"), geo).locate(
            ImageInput(blank_png(800, 600), "map.png", "image/png")
        )
    finally:
        settings.ocr_screenshot_zoom = old
    assert cand.geometry.geom_type == "Point"


# --------------------------------------------------------------------------- real Tesseract


@pytest.mark.parametrize("rotation", [90, -90, 180])
def test_unrotate_inverts_pil_rotation(rotation: int) -> None:
    img = PILImage.new("L", (300, 200), 255)
    img.putpixel((40, 30), 0)
    rotated = img.rotate(rotation, expand=True, fillcolor=255)
    [(x, y)] = [(x, y) for x in range(rotated.width) for y in range(rotated.height) if rotated.getpixel((x, y)) == 0]
    ox, oy = unrotate(x + 0.5, y + 0.5, rotation, 300, 200)
    assert (ox, oy) == (pytest.approx(40.5), pytest.approx(30.5))


def test_tesseract_reports_label_positions_in_original_pixels() -> None:
    data = text_image("Koottala Rd", "Edapalam Rd")
    found = {line.text: line for line in TesseractEngine().read(data)}
    first, second = found["Koottala Rd"], found["Edapalam Rd"]
    assert 60 < first.y < 140 and 140 < second.y < 220  # rows are drawn 80 px apart
    assert 50 < first.x < 450


def test_tesseract_reads_rendered_labels() -> None:
    texts = {line.text for line in TesseractEngine().read(text_image("Koottala Rd", "Edapalam Rd"))}
    assert {"Koottala Rd", "Edapalam Rd"} <= texts


def test_tesseract_reads_rotated_road_label() -> None:
    img = PILImage.open(io.BytesIO(text_image("Koottala Rd"))).rotate(90, expand=True, fillcolor=(245, 245, 240))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    texts = {line.text for line in TesseractEngine().read(buf.getvalue())}
    assert "Koottala Rd" in texts


def test_pipeline_screenshot_with_coordinates_completes(session: Session, storage: InMemoryStorage) -> None:
    data = text_image("Imagery 2026", "25.197877, 55.274376")
    key = image_key(uuid.uuid4().hex, ".png")
    storage.put_bytes(data, key, "image/png")
    image = Image(
        source=ImageSource.UPLOAD,
        original_filename="earth_screenshot.png",
        file_hash=uuid.uuid4().hex,
        file_size=len(data),
        storage_key=key,
        mime_type="image/png",
        status=ImageStatus.DETECTED,
    )
    session.add(image)
    session.commit()
    status = run_pipeline(session, storage, image.id, steps=[MetadataStep(), OcrStep(geocoder=FakeGeocoder({}))])
    assert status is ImageStatus.COMPLETED
    session.refresh(image)
    assert image.method is LocationMethod.OCR
    assert [c.iso_a2 for c in image.countries] == ["AE"]
    assert image.location_label == "coordinates in image: 25.197877, 55.274376"


# --------------------------------------------------------------------------- geocoder client


def test_nominatim_client_request_and_parsing() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json=[{"lat": "10.5368", "lon": "76.3061", "display_name": "Koottala Road", "importance": 0.05,
                   "category": "highway", "type": "unclassified"}],
        )

    client = httpx.Client(transport=httpx.MockTransport(handler), headers={"User-Agent": "satellite-image-classifier/1.0"})
    geo = NominatimGeocoder("https://geo.test/", "ignored", country_codes="IN, AE", min_interval=0, client=client)
    [r] = geo.search("Koottala Rd")
    assert (r.lat, r.lon, r.kind) == (10.5368, 76.3061, "highway/unclassified")
    req = seen[0]
    assert req.url.path == "/search"
    assert req.url.params["q"] == "Koottala Rd" and req.url.params["countrycodes"] == "in,ae"
    assert req.headers["User-Agent"] == "satellite-image-classifier/1.0"


def test_nominatim_client_errors() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    geo = NominatimGeocoder("https://geo.test", "ua", min_interval=0, client=client)
    with pytest.raises(GeocoderError):
        geo.search("anything")
