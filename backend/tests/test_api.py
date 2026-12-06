"""API endpoint tests (TestClient, real test database, in-memory storage, inline pipeline)."""

from __future__ import annotations

import io
import uuid
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from PIL import Image as PILImage

from app.api.deps import get_enqueue, get_storage
from app.db import get_session_factory
from app.main import app
from app.services.pipeline import run_pipeline
from tests.fixtures import DUBAI, InMemoryStorage, geotiff_bytes, image_with_gps_bytes, plain_image_bytes

BORDER_TIF = geotiff_bytes((55.5, 24.0, 56.5, 25.0))


@pytest.fixture
def client(storage: InMemoryStorage) -> Iterator[TestClient]:
    queued: list[uuid.UUID] = []

    def run_inline(image_id: uuid.UUID) -> None:
        """Stand-in for Celery: run the real pipeline synchronously."""
        queued.append(image_id)
        with get_session_factory()() as s:
            run_pipeline(s, storage, image_id)

    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_enqueue] = lambda: run_inline
    with TestClient(app) as c:
        c.queued = queued  # type: ignore[attr-defined]
        yield c
    app.dependency_overrides.clear()


def upload(client: TestClient, *files: tuple[str, bytes, str]):  # type: ignore[no-untyped-def]
    return client.post("/api/v1/images", files=[("files", (n, d, m)) for n, d, m in files])


def test_health(client: TestClient) -> None:
    r = client.get("/api/v1/health")
    body = r.json()
    assert body["checks"]["database"] == "ok"
    assert body["checks"]["storage"] == "ok"
    assert r.status_code in (200, 503)  # queue may be absent when tests run standalone


def test_map_config_follows_settings(client: TestClient) -> None:
    from app.config import get_settings

    body = client.get("/api/v1/config/map").json()
    assert [layer["name"] for layer in body["layers"]] == ["Map", "Satellite"]
    settings = get_settings()
    old = settings.map_tile_url, settings.map_satellite_url
    settings.map_tile_url, settings.map_satellite_url = "http://osm.internal/{z}/{x}/{y}.png", ""
    try:
        body = client.get("/api/v1/config/map").json()
    finally:
        settings.map_tile_url, settings.map_satellite_url = old
    assert body == {
        "layers": [{"name": "Map", "url": "http://osm.internal/{z}/{x}/{y}.png",
                    "attribution": "&copy; OpenStreetMap contributors"}],
        "maxZoom": 19,
    }


def test_upload_geotiff_full_result(client: TestClient) -> None:
    r = upload(client, ("dubai_border.tif", BORDER_TIF, "image/tiff"))
    assert r.status_code == 201, r.text
    [item] = r.json()["items"]
    assert item["accepted"] is True and item["status"] == "detected"

    r = client.get(f"/api/v1/images/{item['imageId']}")
    assert r.status_code == 200
    body = r.json()
    assert body["imageId"] == item["imageId"]
    assert body["source"] == "upload" and body["sourcePath"] is None
    assert body["status"] == "completed"
    assert body["method"] == "metadata"
    assert body["confidence"] == pytest.approx(0.97)
    assert {c["iso"] for c in body["countries"]} == {"AE", "OM"}
    assert {c["iso3"] for c in body["countries"]} == {"ARE", "OMN"}
    assert body["footprint"]["type"] == "Polygon"
    assert body["detectedAt"] and body["processedAt"]
    assert "image_id" not in body  # camelCase only


def test_upload_multiple_with_duplicate_and_invalid(client: TestClient) -> None:
    r = upload(
        client,
        ("a.tif", BORDER_TIF, "image/tiff"),
        ("a_copy.tif", BORDER_TIF, "image/tiff"),
        ("photo.jpg", image_with_gps_bytes(DUBAI[1], DUBAI[0]), "image/jpeg"),
        ("notes.txt", b"hello", "text/plain"),
        ("fake.png", b"not really a png", "image/png"),
    )
    assert r.status_code == 201
    items = {i["filename"]: i for i in r.json()["items"]}
    assert items["a.tif"]["accepted"] and items["a.tif"]["status"] == "detected"
    assert items["a_copy.tif"]["status"] == "duplicate"
    assert items["a_copy.tif"]["duplicateOf"] == items["a.tif"]["imageId"]
    assert items["photo.jpg"]["accepted"]
    assert not items["notes.txt"]["accepted"] and "not allowed" in items["notes.txt"]["error"]
    assert not items["fake.png"]["accepted"]
    assert len(client.queued) == 2  # type: ignore[attr-defined]

    photo = client.get(f"/api/v1/images/{items['photo.jpg']['imageId']}").json()
    assert photo["method"] == "exif" and photo["footprint"]["type"] == "Point"
    assert photo["countries"] == [{"iso": "AE", "iso3": "ARE", "name": "United Arab Emirates", "coverage": 1.0}]


def test_upload_rejects_all_invalid(client: TestClient) -> None:
    r = upload(client, ("x.exe", b"MZ", "application/octet-stream"))
    assert r.status_code == 422
    assert r.json()["items"][0]["accepted"] is False


def test_list_filters_and_pagination(client: TestClient) -> None:
    upload(client, ("border.tif", BORDER_TIF, "image/tiff"))
    upload(client, ("photo.jpg", image_with_gps_bytes(DUBAI[1], DUBAI[0]), "image/jpeg"))
    upload(client, ("screenshot.png", plain_image_bytes("PNG"), "image/png"))

    all_ = client.get("/api/v1/images").json()
    assert all_["total"] == 3 and all_["page"] == 1 and all_["pageSize"] == 50

    def names(**params: object) -> set[str]:
        return {i["originalFilename"] for i in client.get("/api/v1/images", params=params).json()["items"]}

    assert names(country="AE") == {"border.tif", "photo.jpg"}
    assert names(country="OMN") == {"border.tif"}
    assert names(status="needs_review") == {"screenshot.png"}
    assert names(status=["completed", "needs_review"]) == {"border.tif", "photo.jpg", "screenshot.png"}
    assert names(method="exif") == {"photo.jpg"}
    assert names(source="folder") == set()
    assert names(q="border") == {"border.tif"}
    assert names(dateFrom="2000-01-01T00:00:00Z", dateTo="2100-01-01T00:00:00Z") == {
        "border.tif",
        "photo.jpg",
        "screenshot.png",
    }
    assert names(dateFrom="2100-01-01T00:00:00Z") == set()
    assert len(names(updatedSince="2000-01-01T00:00:00Z")) == 3
    assert names(updatedSince="2100-01-01T00:00:00Z") == set()

    page = client.get("/api/v1/images", params={"pageSize": 2, "page": 2}).json()
    assert page["total"] == 3 and len(page["items"]) == 1
    assert client.get("/api/v1/images", params={"status": "bogus"}).status_code == 422


def test_get_unknown_image_404(client: TestClient) -> None:
    assert client.get(f"/api/v1/images/{uuid.uuid4()}").status_code == 404


def test_file_and_preview(client: TestClient) -> None:
    image_id = upload(client, ("border.tif", BORDER_TIF, "image/tiff")).json()["items"][0]["imageId"]
    r = client.get(f"/api/v1/images/{image_id}/file")
    assert r.status_code == 200 and r.content == BORDER_TIF
    assert r.headers["content-type"] == "image/tiff"

    r = client.get(f"/api/v1/images/{image_id}/file", params={"redirect": True}, follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"].startswith("http://storage.test/images/")

    r = client.get(f"/api/v1/images/{image_id}/preview")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert PILImage.open(io.BytesIO(r.content)).size == (64, 64)


def test_confirm_sets_manual_location(client: TestClient) -> None:
    image_id = upload(client, ("screenshot.png", plain_image_bytes("PNG"), "image/png")).json()["items"][0]["imageId"]
    assert client.get(f"/api/v1/images/{image_id}").json()["status"] == "needs_review"

    r = client.post(
        f"/api/v1/images/{image_id}/confirm", json={"geometry": {"type": "Point", "coordinates": [57.0, 24.5]}}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "completed" and body["method"] == "manual" and body["confidence"] == 1.0
    assert body["locationLabel"] == "Confirmed by a user"
    assert body["countries"][0]["iso"] == "OM"

    poly = {"type": "Polygon", "coordinates": [[[55.5, 24], [56.5, 24], [56.5, 25], [55.5, 25], [55.5, 24]]]}
    body = client.post(f"/api/v1/images/{image_id}/confirm", json={"geometry": poly}).json()
    assert {c["iso"] for c in body["countries"]} == {"AE", "OM"}


@pytest.mark.parametrize(
    "geometry",
    [
        {"type": "LineString", "coordinates": [[0, 0], [1, 1]]},
        {"type": "Point", "coordinates": [500, 25]},
        {"type": "Point"},
    ],
)
def test_confirm_rejects_bad_geometry(client: TestClient, geometry: dict) -> None:
    image_id = upload(client, ("s.png", plain_image_bytes("PNG"), "image/png")).json()["items"][0]["imageId"]
    assert client.post(f"/api/v1/images/{image_id}/confirm", json={"geometry": geometry}).status_code == 422


def test_reprocess(client: TestClient) -> None:
    items = upload(client, ("a.tif", BORDER_TIF, "image/tiff"), ("b.tif", BORDER_TIF, "image/tiff")).json()["items"]
    r = client.post(f"/api/v1/images/{items[0]['imageId']}/reprocess")
    assert r.status_code == 202
    assert client.queued.count(uuid.UUID(items[0]["imageId"])) == 2  # type: ignore[attr-defined]
    assert client.get(f"/api/v1/images/{items[0]['imageId']}").json()["status"] == "completed"
    assert client.post(f"/api/v1/images/{items[1]['imageId']}/reprocess").status_code == 409  # duplicate


def test_country_feature_collection(client: TestClient) -> None:
    image_id = upload(client, ("border.tif", BORDER_TIF, "image/tiff")).json()["items"][0]["imageId"]
    fc = client.get("/api/v1/countries/OM/images").json()
    assert fc["type"] == "FeatureCollection"
    [feature] = fc["features"]
    assert feature["type"] == "Feature" and feature["id"] == image_id
    assert feature["geometry"]["type"] == "Polygon"
    assert feature["properties"]["coverage"] == pytest.approx(0.5, abs=0.01)
    assert feature["properties"]["status"] == "completed"
    assert client.get("/api/v1/countries/ARE/images").json()["features"][0]["id"] == image_id
    assert client.get("/api/v1/countries/ZZ/images").status_code == 404

    summary = client.get("/api/v1/countries").json()
    assert {c["iso"]: c["imageCount"] for c in summary} == {"AE": 1, "OM": 1}


def test_watcher_status_and_rescan(client: TestClient) -> None:
    status = client.get("/api/v1/watcher/status").json()
    assert status["running"] is False and status["available"] is False
    assert set(status["counts"]) >= {"detected", "completed", "needs_review", "failed", "duplicate"}

    r = client.post("/api/v1/watcher/rescan")
    assert r.status_code == 202
    assert client.get("/api/v1/watcher/status").json()["rescanRequestedAt"] is not None


def test_openapi_docs_available(client: TestClient) -> None:
    assert client.get("/docs").status_code == 200
    paths = client.get("/openapi.json").json()["paths"]
    for p in [
        "/api/v1/images",
        "/api/v1/images/{image_id}",
        "/api/v1/images/{image_id}/file",
        "/api/v1/images/{image_id}/confirm",
        "/api/v1/images/{image_id}/reprocess",
        "/api/v1/countries/{iso}/images",
        "/api/v1/watcher/status",
        "/api/v1/watcher/rescan",
        "/api/v1/health",
    ]:
        assert p in paths, p
