"""Accounts and access, stored in the application's database.

* LocalUser   accounts that are not in Active Directory, such as `administrator`.
              Password stored as a salted scrypt hash.
* UserAccess  roles granted on the Users page to Active Directory accounts (by username),
              in addition to the roles their AD groups give.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, Integer, String, Unicode, true
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.dbtypes import UTCDateTime, utcnow


class LocalUser(Base):
    __tablename__ = "local_users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(Unicode(255), unique=True, nullable=False)  # stored lower-case
    display_name: Mapped[str | None] = mapped_column(Unicode(255))
    email: Mapped[str | None] = mapped_column(Unicode(255))
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    password_changed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)


class UserAccess(Base):
    __tablename__ = "user_access"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(Unicode(255), unique=True, nullable=False)  # AD username, lower-case
    display_name: Mapped[str | None] = mapped_column(Unicode(255))
    email: Mapped[str | None] = mapped_column(Unicode(255))
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    granted_by: Mapped[str | None] = mapped_column(Unicode(255))
    granted_at: Mapped[datetime] = mapped_column(UTCDateTime, nullable=False, default=utcnow)
