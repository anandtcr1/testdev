"""Test setup: a fresh database migrated with Alembic, with synthetic country boxes.

Run inside the backend container:  docker compose run --rm --no-deps backend test
Default database: a temporary SQLite file. TEST_DATABASE_URL runs the suite on another one, e.g.
  TEST_DATABASE_URL="mssql+pyodbc://sa:<pw>@mssql/sic_test?driver=ODBC+Driver+18+for+SQL+Server&TrustServerCertificate=yes"
  TEST_DATABASE_URL=postgresql+psycopg://sic:sic@db:5432/sic_test
(SQL Server / PostgreSQL: the database is created if missing; its tables are dropped and rebuilt.)
"""

from __future__ import annotations

import os
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path

# ---- configure the environment BEFORE any app module reads settings -------------------------
_TMP = tempfile.mkdtemp(prefix="sic-test-")
TEST_DB_URL = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_TMP}/test.db"
os.environ["DATABASE_URL"] = TEST_DB_URL
os.environ["S3_INIT_ON_STARTUP"] = "false"
os.environ["REVIEW_CONFIDENCE_THRESHOLD"] = "0.6"
os.environ["GEOCODER_ENABLED"] = "false"  # never call the real geocoder from tests
os.environ["VISUAL_PACK_PATH"] = ""  # no reference pack (test_visual_step.py sets its own)
os.environ["AUTH_ENABLED"] = "false"  # test_auth.py switches it on where needed
os.environ["REDIS_URL"] = os.environ.get("TEST_REDIS_URL", "redis://redis:6379/14")  # login throttling
os.environ["API_CLIENTS_FILE"] = "/nonexistent/api_clients.toml"

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from shapely import wkt  # noqa: E402
from shapely.geometry import MultiPolygon  # noqa: E402
from sqlalchemy import delete, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db import Base, get_engine, get_session_factory, make_engine  # noqa: E402
from app.models import AdminRegion, Country  # noqa: E402
from app.services.borders import clear_cache  # noqa: E402
from tests.fixtures import TEST_COUNTRIES, TEST_REGIONS, InMemoryStorage  # noqa: E402

BACKEND_DIR = Path(__file__).resolve().parents[1]
# Emptied before every test, children first.
PER_TEST_TABLES = ("image_countries", "images", "watcher_state", "events", "local_users", "user_access")


def _prepare_server_database() -> None:
    """SQL Server / PostgreSQL: create the test database if needed and drop any old tables."""
    url = make_url(TEST_DB_URL)
    backend = url.get_backend_name()
    if backend == "sqlite":
        return
    server_db = {"mssql": "master", "postgresql": "postgres"}[backend]
    admin = make_engine(url.set(database=server_db).render_as_string(hide_password=False), isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        if backend == "mssql":
            conn.execute(text(f"IF DB_ID('{url.database}') IS NULL CREATE DATABASE [{url.database}]"))
        elif not conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": url.database}).scalar():
            conn.execute(text(f'CREATE DATABASE "{url.database}"'))
    admin.dispose()
    engine = make_engine(TEST_DB_URL)
    with engine.begin() as conn:
        Base.metadata.drop_all(conn)
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    engine.dispose()


def _multi(geometry_wkt: str) -> MultiPolygon:
    return MultiPolygon([wkt.loads(geometry_wkt)])


@pytest.fixture(scope="session", autouse=True)
def _database() -> Iterator[None]:
    _prepare_server_database()
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", TEST_DB_URL.replace("%", "%%"))
    command.upgrade(cfg, "head")
    with get_session_factory()() as session:
        session.execute(delete(Country))
        session.execute(delete(AdminRegion))
        session.add_all(Country(iso_a2=a2, iso_a3=a3, name=n, geom=_multi(w)) for a2, a3, n, w in TEST_COUNTRIES)
        session.add_all(
            AdminRegion(iso_a2=a2, iso_3166_2=c, name=n, region_type=t, country_name=cn, geom=_multi(w))
            for a2, c, n, t, cn, w in TEST_REGIONS
        )
        session.commit()
    clear_cache()
    yield
    get_engine().dispose()


@pytest.fixture(autouse=True)
def _clean_tables() -> Iterator[None]:
    with get_session_factory()() as session:
        for table in PER_TEST_TABLES:
            session.execute(Base.metadata.tables[table].delete())
        session.commit()
    yield


@pytest.fixture
def session() -> Iterator[Session]:
    s = get_session_factory()()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def storage() -> InMemoryStorage:
    return InMemoryStorage()


class EnqueueRecorder:
    def __init__(self) -> None:
        self.ids: list[uuid.UUID] = []

    def __call__(self, image_id: uuid.UUID) -> None:
        self.ids.append(image_id)


@pytest.fixture
def enqueued() -> EnqueueRecorder:
    return EnqueueRecorder()
