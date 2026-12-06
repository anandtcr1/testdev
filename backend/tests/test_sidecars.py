"""Sidecar files: matching, storage at ingest, the watcher (copy + move), uploads, the pipeline."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pyproj import CRS
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ingest.service import ingest_file
from app.ingest.sidecars import Sidecar, find_sidecars, match_sidecars, renamed_for, sidecar_kind
from app.models import Image, ImageSource, ImageStatus
from app.services.pipeline import load_input, run_pipeline
from tests.conftest import EnqueueRecorder
from tests.fixtures import InMemoryStorage, plain_image_bytes, write
from tests.test_api import client  # noqa: F401 - fixture

# 160 m square near Dubai in UTM 40N
WORLD = b"10.0\n0\n0\n-10.0\n322005.0\n2792995.0\n"
PRJ = CRS.from_epsg(32640).to_wkt().encode()


@pytest.mark.parametrize(
    "other,kind",
    [
        ("scene.tfw", "world"), ("SCENE.TFW", "world"), ("scene.wld", "world"), ("scene.tifw", "world"),
        ("scene.tif.aux.xml", "aux"), ("scene.aux.xml", "aux"), ("scene.prj", "prj"),
        ("scene.RPB", "rpb"), ("scene_RPC.TXT", "rpc"), ("scene_rpc.txt", "rpc"), ("scene.IMD", "imd"),
        ("scene.XML", "xml"), ("scene.tif", None), ("other.tfw", None), ("scene2.tfw", None),
        ("scene.txt", None), ("scene.jpg", None),
    ],
)  # fmt: skip
def test_sidecar_kind(other: str, kind: str | None) -> None:
    assert sidecar_kind("scene.tif", other) == kind


def test_match_sidecars_one_per_kind() -> None:
    found = match_sidecars("a.jpg", ["a.jgw", "a.wld", "a.prj", "b.prj", "a.jpg"])
    assert found == {"world": "a.jgw", "prj": "a.prj"}


def test_find_sidecars_on_disk(tmp_path: Path) -> None:
    img = write(tmp_path / "scene.png", plain_image_bytes("PNG"))
    write(tmp_path / "scene.PGW", WORLD)
    write(tmp_path / "scene.prj", PRJ)
    write(tmp_path / "unrelated.prj", PRJ)
    assert [(s.kind, s.path.name) for s in find_sidecars(img)] == [("world", "scene.PGW"), ("prj", "scene.prj")]


def test_renamed_for() -> None:
    assert renamed_for("scene.TFW", "scene.tif", "scene_1.tif") == "scene_1.TFW"
    assert renamed_for("scene.tif.aux.xml", "scene.tif", "scene_1.tif") == "scene_1.tif.aux.xml"
    assert renamed_for("scene_RPC.TXT", "scene.tif", "scene_1.tif") == "scene_1_RPC.TXT"


def test_ingest_stores_sidecars_and_pipeline_uses_them(
    tmp_path: Path, session: Session, storage: InMemoryStorage, enqueued: EnqueueRecorder
) -> None:
    img = write(tmp_path / "scene.png", plain_image_bytes("PNG"))
    sidecars = [Sidecar("world", write(tmp_path / "scene.pgw", WORLD)), Sidecar("prj", write(tmp_path / "scene.prj", PRJ))]
    result = ingest_file(
        session, storage, local_path=img, original_filename="scene.png", source=ImageSource.UPLOAD,
        enqueue=enqueued, sidecars=sidecars,
    )  # fmt: skip
    image = session.get(Image, result.image_id)
    assert image is not None and [s["kind"] for s in image.sidecars or []] == ["world", "prj"]
    assert all(storage.exists(s["key"]) for s in image.sidecars or [])
    assert set(load_input(storage, image).sidecars) == {"world", "prj"}

    assert run_pipeline(session, storage, result.image_id) is ImageStatus.COMPLETED
    session.refresh(image)
    assert image.method is not None and image.method.value == "metadata"
    assert image.location_details and image.location_details["crsFrom"] == "prj"


# --------------------------------------------------------------------------- watcher

def test_watcher_ingests_and_moves_sidecars(
    tmp_path: Path, session: Session, storage: InMemoryStorage, enqueued: EnqueueRecorder
) -> None:
    from tests.test_watcher import FakeClock, make_service, run

    root = tmp_path / "share"
    write(root / "sub" / "scene.png", plain_image_bytes("PNG"))
    write(root / "sub" / "scene.pgw", WORLD)
    write(root / "sub" / "scene.prj", PRJ)
    # an older file of the same name already sits in the processed folder -> moved as scene_1.png
    write(root / "_processed" / "sub" / "scene.png", b"old")
    clock = FakeClock()
    svc = make_service(root, storage, enqueued, clock, post_process_action="move")
    run(svc, clock, seconds=15)

    image = session.scalars(select(Image)).one()
    assert [s["name"] for s in image.sidecars or []] == ["scene.pgw", "scene.prj"]
    assert run_pipeline(session, storage, image.id) is ImageStatus.COMPLETED

    run(svc, clock, seconds=2)
    moved = root / "_processed" / "sub"
    assert sorted(p.name for p in moved.iterdir()) == ["scene.png", "scene_1.pgw", "scene_1.png", "scene_1.prj"]
    assert not (root / "sub" / "scene.pgw").exists()


# --------------------------------------------------------------------------- uploads

def test_upload_attaches_sidecars_and_rejects_lone_ones(client: TestClient) -> None:  # noqa: F811 (pytest fixture imported from test_api)
    files = [
        ("files", ("scene.png", plain_image_bytes("PNG", (5, 6, 7)), "image/png")),
        ("files", ("scene.pgw", WORLD, "application/octet-stream")),
        ("files", ("scene.prj", PRJ, "application/octet-stream")),
        ("files", ("orphan.tfw", WORLD, "application/octet-stream")),
    ]
    r = client.post("/api/v1/images", files=files)
    assert r.status_code == 201, r.text
    items = {i["filename"]: i for i in r.json()["items"]}
    assert items["scene.png"]["accepted"]
    assert items["scene.pgw"]["imageId"] == items["scene.png"]["imageId"]
    assert items["scene.prj"]["accepted"]
    assert not items["orphan.tfw"]["accepted"] and "not allowed" in items["orphan.tfw"]["error"]

    body = client.get(f"/api/v1/images/{items['scene.png']['imageId']}").json()
    assert body["sidecars"] == ["scene.pgw", "scene.prj"]
    assert body["method"] == "metadata" and body["locationDetails"]["sourceCrs"] == "EPSG:32640"
