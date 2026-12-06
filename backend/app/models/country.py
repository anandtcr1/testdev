"""Country (admin-0) and state/province (admin-1) boundaries from Natural Earth 1:10m.

Both are loaded by db_init/load_countries.py.
"""

from __future__ import annotations

from sqlalchemy import Integer, String, UnicodeText
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.dbtypes import Geometry


class Country(Base):
    __tablename__ = "countries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    iso_a2: Mapped[str | None] = mapped_column(String(2), index=True)
    iso_a3: Mapped[str | None] = mapped_column(String(3), index=True)
    name: Mapped[str] = mapped_column(UnicodeText, nullable=False)
    geom = mapped_column(Geometry, nullable=False)


class AdminRegion(Base):
    """A first-level subdivision: state, province, emirate, region, ..."""

    __tablename__ = "admin_regions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    iso_a2: Mapped[str | None] = mapped_column(String(2), index=True)
    iso_3166_2: Mapped[str | None] = mapped_column(String(10))  # e.g. "IN-KL"
    name: Mapped[str] = mapped_column(UnicodeText, nullable=False)
    region_type: Mapped[str | None] = mapped_column(UnicodeText)  # e.g. "State", "Province", "Emirate"
    country_name: Mapped[str | None] = mapped_column(UnicodeText)
    geom = mapped_column(Geometry, nullable=False)
