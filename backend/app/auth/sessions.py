"""Sign-in sessions: a signed token (JWT, HS256 with SECRET_KEY) in an HttpOnly cookie.

The token carries the user's name and effective roles, so most requests need no database or
directory lookup. It expires after SESSION_IDLE_MINUTES without use; while the app is in use it
is renewed (with roles looked up again, so a removed role takes effect within REFRESH_AFTER_S),
up to SESSION_MAX_HOURS after sign-in.

The cookie is SameSite=Lax and the API requires an `X-Requested-With` header on changing
requests made with the cookie, which a cross-site form cannot send (CSRF protection).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import jwt
from fastapi import Request, Response

from app.auth.user import User
from app.config import get_settings

COOKIE_NAME = "sic_session"
REFRESH_AFTER_S = 300
ALGORITHM = "HS256"
AUDIENCE = "sic-session"


class InvalidSession(Exception):
    """Missing, expired, tampered or otherwise unusable session token."""


@dataclass(frozen=True)
class Session:
    user: User
    issued_at: int
    auth_time: int  # when the user signed in (limits renewal)

    @property
    def needs_refresh(self) -> bool:
        return time.time() - self.issued_at > REFRESH_AFTER_S

    @property
    def can_refresh(self) -> bool:
        return time.time() - self.auth_time < get_settings().session_max_hours * 3600


def issue(user: User, auth_time: int | None = None) -> str:
    s = get_settings()
    now = int(time.time())
    auth_time = auth_time or now
    exp = min(now + s.session_idle_minutes * 60, auth_time + s.session_max_hours * 3600)
    claims: dict[str, Any] = {
        "sub": user.username,
        "name": user.name,
        "email": user.email,
        "roles": sorted(user.roles),
        "src": user.source,
        "iat": now,
        "exp": exp,
        "auth_time": auth_time,
        "aud": AUDIENCE,
    }
    return jwt.encode(claims, s.secret_key, algorithm=ALGORITHM)


def verify(token: str) -> Session:
    try:
        c = jwt.decode(
            token,
            get_settings().secret_key,
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            options={"require": ["sub", "exp", "iat", "auth_time"]},
        )
    except jwt.InvalidTokenError as exc:
        raise InvalidSession(str(exc)) from exc
    user = User(
        username=str(c["sub"]),
        name=c.get("name"),
        email=c.get("email"),
        roles=frozenset(c.get("roles") or []),
        source=str(c.get("src") or "directory"),
    )
    return Session(user=user, issued_at=int(c["iat"]), auth_time=int(c["auth_time"]))


def _secure(request: Request) -> bool:
    mode = get_settings().session_cookie_secure
    if mode != "auto":
        return mode == "always"
    proto = request.headers.get("x-forwarded-proto", request.url.scheme)
    return proto.split(",")[0].strip() == "https"


def set_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=get_settings().session_max_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=_secure(request),
        path="/",
    )


def clear_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(COOKIE_NAME, path="/", httponly=True, samesite="lax", secure=_secure(request))
