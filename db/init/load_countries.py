"""Load Natural Earth boundaries (1:10m) into the database: countries and states/provinces.

* admin-0 countries -> `countries` (required: the migrate job fails without it)
* admin-1 states, provinces, emirates, ... -> `admin_regions` (optional: on failure a warning is
  logged and state names come only from the reverse geocoder, if one is configured)

Runs from the `migrate` service after `alembic upgrade head` (see backend/entrypoint.sh).
It is idempotent: a table that already has rows is left alone (use --force to reload).

Data source (public domain): https://www.naturalearthdata.com/
For machines without internet, put ne_10m_admin_0_countries.zip and
ne_10m_admin_1_states_provinces.zip in db/init/data/ (mounted at /app/db_init/data); they are
used instead of downloading.

ISO codes: Natural Earth sets ISO_A2/ISO_A3 to "-99" for a few countries (e.g. France, Norway,
Kosovo). We fall back to the ISO_A2_EH / ISO_A3_EH ("export helper") columns in that case.

Geometries are repaired (make_valid), reduced to their polygon parts and stored as WKB
MultiPolygons, so this works the same on SQLite, SQL Server and PostgreSQL.
Outside Docker:  DATABASE_URL=... python db/init/load_countries.py
"""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from osgeo import ogr
import shapely
from shapely.geometry import MultiPolygon
from sqlalchemy import TextClause, create_engine, text
from sqlalchemy.engine import Engine

LOG = logging.getLogger("load_countries")
ogr.UseExceptions()

NE_BASE_URL = os.getenv("NATURAL_EARTH_BASE_URL", "https://naciscdn.org/naturalearth/10m/cultural")
NE_ZIP_NAME = "ne_10m_admin_0_countries.zip"
NE_ADMIN1_ZIP_NAME = "ne_10m_admin_1_states_provinces.zip"
LOCAL_DATA_DIR = Path(os.getenv("NATURAL_EARTH_DIR", str(Path(__file__).resolve().parent / "data")))

INSERT_SQL = text("INSERT INTO countries (iso_a2, iso_a3, name, geom) VALUES (:iso_a2, :iso_a3, :name, :wkb)")

INSERT_ADMIN1_SQL = text(
    """
    INSERT INTO admin_regions (iso_a2, iso_3166_2, name, region_type, country_name, geom)
    VALUES (:iso_a2, :iso_3166_2, :name, :region_type, :country_name, :wkb)
    """
)
INSERT_BATCH = 200


def clean_multipolygon(wkb: bytes) -> bytes | None:
    """Valid MultiPolygon WKB from any (possibly invalid) polygon geometry; None if nothing is left."""
    geom = shapely.make_valid(shapely.from_wkb(wkb))
    parts = [g for g in getattr(geom, "geoms", [geom]) if g.geom_type in ("Polygon", "MultiPolygon")]
    polygons = [p for g in parts for p in getattr(g, "geoms", [g]) if not p.is_empty]
    if not polygons:
        return None
    return shapely.to_wkb(MultiPolygon(polygons))


def _insert(engine: Engine, table: str, sql: TextClause, rows: list[dict[str, object]]) -> None:
    with engine.begin() as conn:
        conn.execute(text(f"DELETE FROM {table}"))
        for start in range(0, len(rows), INSERT_BATCH):
            conn.execute(sql, rows[start : start + INSERT_BATCH])
        if engine.dialect.name in ("sqlite", "postgresql"):
            conn.execute(text(f"ANALYZE {table}"))


def _clean_code(*candidates: str | None, length: int) -> str | None:
    for code in candidates:
        if code and code != "-99" and len(code.strip()) == length:
            return code.strip().upper()
    return None


def _field(feature: ogr.Feature, name: str) -> str | None:
    idx = feature.GetFieldIndex(name)
    if idx < 0 or not feature.IsFieldSet(idx):
        return None
    return feature.GetFieldAsString(idx)


def _obtain_zip(workdir: Path, name: str = NE_ZIP_NAME) -> Path:
    local = LOCAL_DATA_DIR / name
    if local.is_file():
        LOG.info("Using local Natural Earth archive %s", local)
        return local
    target = workdir / name
    url = f"{NE_BASE_URL}/{name}"
    last_exc: Exception | None = None
    for attempt in range(1, 4):
        try:
            LOG.info("Downloading %s (attempt %d)", url, attempt)
            req = urllib.request.Request(url, headers={"User-Agent": "satellite-image-classifier/1.0"})
            with urllib.request.urlopen(req, timeout=120) as resp, target.open("wb") as fh:
                shutil.copyfileobj(resp, fh)
            return target
        except Exception as exc:  # noqa: BLE001 - retry any network error
            last_exc = exc
            LOG.warning("Download failed: %s", exc)
            time.sleep(3 * attempt)
    raise RuntimeError(
        f"Could not download Natural Earth data ({last_exc}). "
        f"Place {name} in db/init/data/ and restart the migrate service."
    )


def load(database_url: str, force: bool = False) -> int:
    engine = create_engine(database_url)
    with engine.begin() as conn:
        existing = conn.execute(text("SELECT count(*) FROM countries")).scalar_one()
        if existing and not force:
            LOG.info("countries table already has %d rows; skipping load", existing)
            return 0

    with tempfile.TemporaryDirectory() as tmp:
        zip_path = _obtain_zip(Path(tmp))
        try:
            ds = ogr.Open(f"/vsizip/{zip_path}")
        except RuntimeError as exc:
            raise RuntimeError(f"Cannot open {zip_path} as a shapefile archive: {exc}") from exc
        layer = ds.GetLayer(0)
        rows = []
        for feature in layer:
            geom = feature.GetGeometryRef()
            if geom is None:
                continue
            rows.append(
                {
                    "iso_a2": _clean_code(_field(feature, "ISO_A2"), _field(feature, "ISO_A2_EH"), length=2),
                    "iso_a3": _clean_code(
                        _field(feature, "ISO_A3"), _field(feature, "ISO_A3_EH"), _field(feature, "ADM0_A3"), length=3
                    ),
                    "name": _field(feature, "ADMIN") or _field(feature, "NAME") or "Unknown",
                    "wkb": clean_multipolygon(bytes(geom.ExportToWkb())),
                }
            )
    rows = [r for r in rows if r["wkb"] is not None]
    _insert(engine, "countries", INSERT_SQL, rows)
    LOG.info("Loaded %d countries", len(rows))
    return len(rows)


def load_admin1(database_url: str, force: bool = False) -> int:
    """States/provinces into admin_regions. Returns the number of rows loaded (0 if skipped)."""
    engine = create_engine(database_url)
    with engine.begin() as conn:
        existing = conn.execute(text("SELECT count(*) FROM admin_regions")).scalar_one()
        if existing and not force:
            LOG.info("admin_regions table already has %d rows; skipping load", existing)
            return 0

    with tempfile.TemporaryDirectory() as tmp:
        zip_path = _obtain_zip(Path(tmp), NE_ADMIN1_ZIP_NAME)
        ds = ogr.Open(f"/vsizip/{zip_path}")
        layer = ds.GetLayer(0)
        rows = []
        for feature in layer:
            geom = feature.GetGeometryRef()
            name = _field(feature, "name") or _field(feature, "name_en")
            if geom is None or not name:
                continue
            iso_3166_2 = _field(feature, "iso_3166_2")
            rows.append(
                {
                    "iso_a2": _clean_code(_field(feature, "iso_a2"), length=2),
                    "iso_3166_2": iso_3166_2 if iso_3166_2 and "-99" not in iso_3166_2 else None,
                    "name": name,
                    "region_type": _field(feature, "type_en") or _field(feature, "type"),
                    "country_name": _field(feature, "admin"),
                    "wkb": clean_multipolygon(bytes(geom.ExportToWkb())),
                }
            )
    rows = [r for r in rows if r["wkb"] is not None]
    _insert(engine, "admin_regions", INSERT_ADMIN1_SQL, rows)
    LOG.info("Loaded %d states/provinces", len(rows))
    return len(rows)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--force", action="store_true", help="reload even if the table is not empty")
    args = parser.parse_args()
    url = os.environ.get("DATABASE_URL")
    if not url:
        LOG.error("DATABASE_URL is not set")
        return 2
    load(url, force=args.force)
    try:
        load_admin1(url, force=args.force)
    except Exception as exc:  # noqa: BLE001 - optional data; the service works without it
        LOG.warning("States/provinces not loaded (%s). Place %s in db/init/data/ and restart migrate.", exc, NE_ADMIN1_ZIP_NAME)
    return 0


if __name__ == "__main__":
    sys.exit(main())
