"""Events: outbox rows, subscriber config, publishing to Redis Streams, history, broker users, API."""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
import redis
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_session_factory
from app.events.outbox import IMAGE_DETECTED, IMAGE_LOCATED
from app.events.publisher import EventPublisher, stream_key
from app.events.subscribers import SubscriberConfigError, parse_subscribers
from app.models import Event
from tests.fixtures import DUBAI, geotiff_bytes, image_with_gps_bytes, plain_image_bytes
from tests.test_api import client, upload  # noqa: F401 - the client fixture

BROKER_URL = "redis://redis:6379/15"  # the internal test Redis, a database of its own


@pytest.fixture
def broker() -> Iterator[redis.Redis]:
    r = redis.Redis.from_url(BROKER_URL, decode_responses=True)
    r.flushdb()
    yield r
    r.flushdb()
    r.close()


def make_publisher(broker: redis.Redis, path: Path) -> EventPublisher:
    return EventPublisher(get_session_factory(), broker, path, prefix="test:events:", retention_days=30)


def write_subscribers(path: Path, *entries: str) -> Path:
    path.write_text("\n".join(entries), encoding="utf-8")
    return path


WORLD_MAP = '[[subscriber]]\nname = "world-map"\nevents = ["image.located"]\n'
AUDIT = '[[subscriber]]\nname = "audit"\nevents = ["*"]\n'


def events(session: Session) -> list[Event]:
    return list(session.scalars(select(Event).order_by(Event.seq)))


# --------------------------------------------------------------------------- config file


def test_parse_subscribers() -> None:
    subs = parse_subscribers(WORLD_MAP + AUDIT + 'history = "new"\npassword_env = "AUDIT_PW"\n')
    assert [s.name for s in subs] == ["world-map", "audit"]
    assert subs[0].events == {IMAGE_LOCATED} and subs[0].history == "all"
    assert subs[1].events == {IMAGE_DETECTED, IMAGE_LOCATED} and subs[1].history == "new"
    assert subs[1].password_env == "AUDIT_PW"


@pytest.mark.parametrize(
    "text, message",
    [
        ('[[subscriber]]\nname = "bad name"\n', "invalid name"),
        ('[[subscriber]]\nname = "a"\nevents = ["image.deleted"]\n', "unknown events"),
        ('[[subscriber]]\nname = "a"\n[[subscriber]]\nname = "a"\n', "twice"),
        ('[[subscriber]]\nname = "a"\nhistory = "some"\n', "history"),
        ("[[subscriber]\n", "invalid TOML"),
    ],
)
def test_invalid_subscribers(text: str, message: str) -> None:
    with pytest.raises(SubscriberConfigError, match=message):
        parse_subscribers(text)


# --------------------------------------------------------------------------- outbox


def test_upload_records_detected_and_located(client: TestClient, session: Session) -> None:  # noqa: F811
    r = upload(client, ("dubai.jpg", image_with_gps_bytes(DUBAI[1], DUBAI[0]), "image/jpeg"))
    image_id = r.json()["items"][0]["imageId"]
    rows = events(session)
    assert [e.type for e in rows] == [IMAGE_DETECTED, IMAGE_LOCATED]
    assert all(str(e.image_id) == image_id for e in rows)
    assert rows[0].payload["status"] == "detected" and rows[0].payload["latitude"] is None
    located = rows[1].payload
    assert located["status"] == "completed" and located["source"] == "upload"
    assert located["latitude"] == pytest.approx(DUBAI[1]) and located["address"]["state"] == "Dubai"


def test_duplicates_and_unlocated_images_record_no_extra_events(client: TestClient, session: Session) -> None:  # noqa: F811
    data = plain_image_bytes(color=(9, 9, 9))
    upload(client, ("a.png", data, "image/png"))
    upload(client, ("copy.png", data, "image/png"))  # duplicate: no event
    assert [e.type for e in events(session)] == [IMAGE_DETECTED]  # needs_review: no located event


def test_confirm_records_located(client: TestClient, session: Session) -> None:  # noqa: F811
    image_id = upload(client, ("x.png", plain_image_bytes(color=(7, 7, 7)), "image/png")).json()["items"][0]["imageId"]
    client.post(f"/api/v1/images/{image_id}/confirm", json={"geometry": {"type": "Point", "coordinates": [55.3, 25.1]}})
    rows = events(session)
    assert [e.type for e in rows] == [IMAGE_DETECTED, IMAGE_LOCATED]
    assert rows[1].payload["method"] == "manual"


# --------------------------------------------------------------------------- publisher


def test_publisher_fans_out_by_subscription(
    client: TestClient, broker: redis.Redis, tmp_path: Path, session: Session  # noqa: F811
) -> None:
    pub = make_publisher(broker, write_subscribers(tmp_path / "s.toml", WORLD_MAP, AUDIT))
    upload(client, ("t.tif", geotiff_bytes((55.0, 25.0, 55.1, 25.1)), "image/tiff"))
    assert pub.tick() == 2
    assert pub.tick() == 0  # nothing left
    assert all(e.published_at is not None for e in events(session))

    world = broker.xrange(stream_key("test:events:", "world-map"))
    audit = broker.xrange(stream_key("test:events:", "audit"))
    assert [m["type"] for _, m in world] == [IMAGE_LOCATED]
    assert [m["type"] for _, m in audit] == [IMAGE_DETECTED, IMAGE_LOCATED]
    data = json.loads(world[0][1]["data"])
    assert data["status"] == "completed" and data["countries"][0]["iso"] == "AE" and data["footprint"]["type"] == "Polygon"
    assert world[0][1]["eventId"] == audit[1][1]["eventId"]

    # a consumer in the subscriber's group reads, acknowledges, and is then caught up
    msgs = broker.xreadgroup("world-map", "map-1", {stream_key("test:events:", "world-map"): ">"}, count=10)
    [(_, [(msg_id, fields)])] = msgs
    assert fields["imageId"] == data["imageId"]
    assert broker.xack(stream_key("test:events:", "world-map"), "world-map", msg_id) == 1
    assert broker.xreadgroup("world-map", "map-1", {stream_key("test:events:", "world-map"): ">"}) == []


def test_new_subscriber_gets_history_or_not(client: TestClient, broker: redis.Redis, tmp_path: Path) -> None:  # noqa: F811
    path = write_subscribers(tmp_path / "s.toml", AUDIT)
    pub = make_publisher(broker, path)
    upload(client, ("g.jpg", image_with_gps_bytes(25.2, 55.27), "image/jpeg"))
    pub.tick()
    # two subscribers join later: one with history, one without
    write_subscribers(path, AUDIT, WORLD_MAP, '[[subscriber]]\nname = "live"\nevents = ["*"]\nhistory = "new"\n')
    pub.sync()
    assert [m["type"] for _, m in broker.xrange("test:events:world-map")] == [IMAGE_LOCATED]
    assert broker.xlen("test:events:live") == 0
    upload(client, ("h.jpg", image_with_gps_bytes(25.3, 55.4), "image/jpeg"))
    pub.tick()
    assert broker.xlen("test:events:live") == 2 and broker.xlen("test:events:world-map") == 2
    # re-syncing never replays history twice
    pub.sync()
    assert broker.xlen("test:events:world-map") == 2


def test_subscriber_broker_user_reads_only_its_stream(
    broker: redis.Redis, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEST_MAP_PW", "s3cret-map")
    path = write_subscribers(tmp_path / "s.toml", WORLD_MAP + 'password_env = "TEST_MAP_PW"\n', AUDIT)
    pub = make_publisher(broker, path)
    try:
        pub.sync()
        user = redis.Redis.from_url("redis://world-map:s3cret-map@redis:6379/15", decode_responses=True)
        assert user.xlen("test:events:world-map") == 0
        with pytest.raises(redis.exceptions.NoPermissionError):
            user.xlen("test:events:audit")
        with pytest.raises(redis.exceptions.NoPermissionError):
            user.set("test:events:world-map", "x")
        # removing the subscriber disables its login
        write_subscribers(path, AUDIT)
        pub.sync()
        with pytest.raises(redis.exceptions.AuthenticationError):
            redis.Redis.from_url("redis://world-map:s3cret-map@redis:6379/15").ping()
    finally:
        broker.execute_command("ACL", "DELUSER", "world-map")


def test_invalid_config_keeps_previous_subscribers(broker: redis.Redis, tmp_path: Path) -> None:
    path = write_subscribers(tmp_path / "s.toml", WORLD_MAP)
    pub = make_publisher(broker, path)
    pub.sync()
    write_subscribers(path, "[[subscriber]\n")
    pub.sync()
    assert [s.name for s in pub.subscribers] == ["world-map"]


# --------------------------------------------------------------------------- API


def test_event_history_api(client: TestClient) -> None:  # noqa: F811
    for i in range(3):
        upload(client, (f"p{i}.jpg", image_with_gps_bytes(25.0 + i / 10, 55.5), "image/jpeg"))
    page = client.get("/api/v1/events", params={"type": IMAGE_LOCATED, "limit": 2}).json()
    assert [e["type"] for e in page["items"]] == [IMAGE_LOCATED] * 2 and page["nextAfter"] is not None
    rest = client.get("/api/v1/events", params={"type": IMAGE_LOCATED, "after": page["nextAfter"]}).json()
    assert len(rest["items"]) == 1 and rest["nextAfter"] is None
    one = client.get(f"/api/v1/events/{rest['items'][0]['seq']}").json()
    assert one["data"]["latitude"] == pytest.approx(25.2)
    assert client.get("/api/v1/events/999999").status_code == 404


def test_event_status_api(client: TestClient, broker: redis.Redis, tmp_path: Path) -> None:  # noqa: F811
    s = get_settings()
    path = write_subscribers(tmp_path / "s.toml", WORLD_MAP)
    old = s.eventbus_url, s.subscribers_file, s.event_stream_prefix
    s.eventbus_url, s.subscribers_file, s.event_stream_prefix = BROKER_URL, str(path), "test:events:"
    try:
        upload(client, ("q.jpg", image_with_gps_bytes(25.1, 55.1), "image/jpeg"))
        before = client.get("/api/v1/events/status").json()
        assert before["unpublished"] == 2 and before["publisherAlive"] is False
        make_publisher(broker, path).tick()
        body = client.get("/api/v1/events/status").json()
    finally:
        s.eventbus_url, s.subscribers_file, s.event_stream_prefix = old
    assert body["brokerReachable"] and body["publisherAlive"] and body["unpublished"] == 0
    [sub] = body["subscribers"]
    assert sub["name"] == "world-map" and sub["retained"] == 1 and sub["lag"] == 1 and sub["pending"] == 0


def test_event_ids_are_unique(client: TestClient, session: Session) -> None:  # noqa: F811
    upload(client, ("u.jpg", image_with_gps_bytes(25.0, 55.0), "image/jpeg"))
    ids = [e.event_id for e in events(session)]
    assert len(set(ids)) == len(ids) and all(isinstance(i, uuid.UUID) for i in ids)
