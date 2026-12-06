"""SQLAlchemy engine and session factory.

DATABASE_URL picks the database:
* SQLite (default)   sqlite:////var/lib/sic/sic.db
* SQL Server         mssql+pyodbc://user:pass@host/db?driver=ODBC+Driver+18+for+SQL+Server
* PostgreSQL         postgresql+psycopg://user:pass@host/db

SQLite is shared by the API, worker, watcher and publisher processes, so every connection turns
on WAL mode (readers don't block the writer), waits up to 30 s for a write lock instead of failing
with "database is locked", and enforces foreign keys. The file must be on a local disk of the one
server that runs all backend services: SQLite locking is not safe on network shares.
"""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings

SQLITE_BUSY_TIMEOUT_S = 30


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


def _sqlite_pragmas(dbapi_conn: Any, _record: Any) -> None:
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA synchronous=NORMAL")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_S * 1000}")
    cur.close()


def make_engine(url: str, **kwargs: Any) -> Engine:
    """An engine with the per-database settings above (used by the app, Alembic, scripts, tests)."""
    parsed = make_url(url)
    backend = parsed.get_backend_name()
    if backend == "sqlite":
        if parsed.database and parsed.database != ":memory:":
            Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        kwargs.setdefault("connect_args", {"check_same_thread": False, "timeout": SQLITE_BUSY_TIMEOUT_S})
        engine = create_engine(url, **kwargs)
        event.listen(engine, "connect", _sqlite_pragmas)
        return engine
    if backend == "mssql":
        kwargs.setdefault("fast_executemany", True)
    return create_engine(url, pool_pre_ping=True, **kwargs)


@lru_cache
def get_engine() -> Engine:
    return make_engine(get_settings().database_url)


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def get_session() -> Iterator[Session]:
    """FastAPI dependency yielding a session that is always closed."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
