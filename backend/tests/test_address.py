"""Location details: centre point, offline state/country, reverse geocoding, API fields."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import httpx
import pytest
from shapely.geometry import Point, box
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Image, ImageSource, ImageStatus, LocationMethod
from app.schemas.image import to_result
from app.services.address import center_point, describe_location, detail_zoom
from app.services.geocoder import GeocoderError, NominatimGeocoder, ReverseResult
from app.services.pipeline import apply_location

KERALA_LIKE = {
    "road": "Koottala Road", "village": "Pananchery", "county": "Thrissur", "state_district": "Thrissur",
    "state": "Kerala", "ISO3166-2-lvl4": "IN-KL", "postcode": "680652", "country": "India", "country_code": "in",
}


class FakeReverse:
    def __init__(self, result: ReverseResult | None = None, fail: bool = False) -> None:
        self.result, self.fail = result, fail
        self.calls: list[tuple[float, float, int]] = []

    def reverse(self, lat: float, lon: float, zoom: int) -> ReverseResult | None:
        self.calls.append((lat, lon, zoom))
        if self.fail:
            raise GeocoderError("down")
        return self.result


@pytest.fixture
def reverse_on() -> Iterator[None]:
    s = get_settings()
    old = s.geocoder_enabled
    s.geocoder_enabled = True
    yield
    s.geocoder_enabled = old


def test_center_point_and_detail_zoom() -> None:
    square = box(55.0, 25.0, 55.2, 25.2)
    assert center_point(square).x == pytest.approx(55.1)
    assert detail_zoom(LocationMethod.EXIF, Point(55, 25), 0) == 18
    assert detail_zoom(LocationMethod.OCR, square, 1_400) == 14  # approximate OCR area
    assert detail_zoom(LocationMethod.METADATA, square, 1_000) == 17
    assert detail_zoom(LocationMethod.METADATA, square, 20_000) == 10
    assert detail_zoom(LocationMethod.METADATA, square, 500_000) == 5


def test_offline_details_give_country_and_state(session: Session) -> None:
    d = describe_location(session, Point(55.27, 25.20), LocationMethod.EXIF)  # geocoder off in tests
    assert (d.latitude, d.longitude) == (25.2, 55.27)
    assert d.address == {
        "country": "United Arab Emirates", "countryCode": "AE", "state": "Dubai", "stateCode": "AE-DU",
        "stateType": "Emirate", "sources": ["natural_earth"], "detail": "state",
    }
    assert d.place_name == "Dubai, United Arab Emirates"


def test_reverse_geocoding_adds_fine_details(session: Session, reverse_on: None) -> None:
    geo = FakeReverse(ReverseResult("Koottala Road, Pananchery, Thrissur, Kerala, 680652, India", KERALA_LIKE))
    d = describe_location(session, box(55.2, 25.1, 55.21, 25.11), LocationMethod.OCR, geo)
    assert geo.calls[0][2] == 14
    assert d.address["village"] == "Pananchery" and d.address["district"] == "Thrissur"
    assert d.address["state"] == "Kerala" and d.address["countryCode"] == "IN" and d.address["postcode"] == "680652"
    assert d.address["sources"] == ["natural_earth", "nominatim"] and d.address["detail"] == "suburb"
    assert d.place_name.startswith("Koottala Road")


def test_geocoder_outage_keeps_offline_details(session: Session, reverse_on: None) -> None:
    d = describe_location(session, Point(55.27, 25.2), LocationMethod.EXIF, FakeReverse(fail=True))
    assert d.address["state"] == "Dubai" and "nominatim" not in d.address["sources"]


def test_point_at_sea_has_coordinates_only(session: Session) -> None:
    d = describe_location(session, Point(10.0, -40.0), LocationMethod.EXIF)
    assert (d.latitude, d.longitude) == (-40.0, 10.0) and d.address == {} and d.place_name is None


def test_apply_location_stores_details_and_api_returns_them(session: Session) -> None:
    image = Image(
        source=ImageSource.UPLOAD, original_filename="x.jpg", file_hash=uuid.uuid4().hex, file_size=1,
        storage_key="k", mime_type="image/jpeg", status=ImageStatus.PROCESSING,
    )
    session.add(image)
    session.flush()
    apply_location(session, image, Point(55.27, 25.2), LocationMethod.EXIF, 0.95, 0.6, "EXIF GPS position")
    session.commit()
    out = to_result(image).model_dump(by_alias=True)
    assert out["latitude"] == 25.2 and out["longitude"] == 55.27
    assert out["placeName"] == "Dubai, United Arab Emirates"
    assert out["address"]["state"] == "Dubai" and out["address"]["stateCode"] == "AE-DU"
    assert out["address"]["countryCode"] == "AE" and out["address"]["village"] is None


def test_nominatim_reverse_request_and_parsing() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"lat": "10.54", "lon": "76.31", "display_name": "Koottala Road, India",
                                         "address": KERALA_LIKE})

    geo = NominatimGeocoder("http://nominatim.test", "test/1.0", language="en", min_interval=0,
                            client=httpx.Client(transport=httpx.MockTransport(handler)))
    result = geo.reverse(10.54, 76.31, 18)
    assert result is not None and result.address["state"] == "Kerala"
    params = seen[0].url.params
    assert seen[0].url.path == "/reverse"
    assert params["zoom"] == "18" and params["addressdetails"] == "1" and params["accept-language"] == "en"


def test_nominatim_reverse_nothing_found() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"error": "Unable to geocode"})))
    assert NominatimGeocoder("http://n.test", "t", min_interval=0, client=client).reverse(-40, 10, 18) is None
