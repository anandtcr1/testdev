"""Image and per-image country coverage models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Unicode,
    UnicodeText,
    Uuid,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base
from app.dbtypes import Geometry, UTCDateTime, utcnow
from app.models.enums import ImageSource, ImageStatus, LocationMethod

ORIGINAL_WHERE = "status <> 'duplicate'"


def _enum(cls: type, name: str) -> Enum:
    # Stored as VARCHAR + CHECK constraint: easier to evolve than native PG enums.
    return Enum(cls, name=name, native_enum=False, length=20, values_callable=lambda e: [m.value for m in e])


class Image(Base):
    __tablename__ = "images"
    __table_args__ = (
        CheckConstraint("confidence IS NULL OR (confidence >= 0 AND confidence <= 1)", name="ck_images_confidence"),
        # One original per content: a second ingest of the same file fails here and becomes a duplicate.
        # (Filtered unique index: supported by SQLite, SQL Server and PostgreSQL.)
        Index(
            "uq_images_original_hash",
            "file_hash",
            unique=True,
            sqlite_where=text(ORIGINAL_WHERE),
            mssql_where=text(ORIGINAL_WHERE),
            postgresql_where=text(ORIGINAL_WHERE),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    source: Mapped[ImageSource] = mapped_column(_enum(ImageSource, "image_source"), nullable=False)
    source_path: Mapped[str | None] = mapped_column(Unicode(800), index=True)  # indexable on SQL Server
    original_filename: Mapped[str] = mapped_column(UnicodeText, nullable=False)
    file_hash: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    file_mtime: Mapped[float | None] = mapped_column(Float)  # source file mtime (folder ingest only)
    storage_key: Mapped[str] = mapped_column(UnicodeText, nullable=False)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[ImageStatus] = mapped_column(
        _enum(ImageStatus, "image_status"), nullable=False, default=ImageStatus.DETECTED, index=True
    )
    method: Mapped[LocationMethod | None] = mapped_column(_enum(LocationMethod, "location_method"), index=True)
    confidence: Mapped[float | None] = mapped_column(Float)
    footprint = mapped_column(Geometry, nullable=True)
    duplicate_of: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("images.id"), index=True  # no ON DELETE: SQL Server forbids it on self-references
    )
    error_message: Mapped[str | None] = mapped_column(UnicodeText)
    location_label: Mapped[str | None] = mapped_column(UnicodeText)  # basis of the location, e.g. matched OCR labels
    # Centre of the footprint and what is there (app/services/address.py)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    place_name: Mapped[str | None] = mapped_column(UnicodeText)
    address: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # How the location was worked out (georeferencing type, source CRS, off-nadir angle, ...)
    location_details: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Georeferencing files stored with the image: [{"kind", "name", "key", "size"}]
    # (app/ingest/sidecars.py)
    sidecars: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    # Folder ingest bookkeeping for POST_PROCESS_ACTION=move
    post_action_done: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=false())
    post_action_path: Mapped[str | None] = mapped_column(UnicodeText)

    detected_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, default=utcnow, onupdate=utcnow
    )

    countries: Mapped[list[ImageCountry]] = relationship(
        back_populates="image",
        cascade="all, delete-orphan",
        order_by="desc(ImageCountry.coverage)",
        lazy="selectin",
    )


class ImageCountry(Base):
    __tablename__ = "image_countries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    image_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("images.id", ondelete="CASCADE"), index=True, nullable=False
    )
    iso_a2: Mapped[str | None] = mapped_column(String(2), index=True)
    iso_a3: Mapped[str | None] = mapped_column(String(3), index=True)
    country_name: Mapped[str] = mapped_column(UnicodeText, nullable=False)
    coverage: Mapped[float] = mapped_column(Float, nullable=False)

    image: Mapped[Image] = relationship(back_populates="countries")
