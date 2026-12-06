"""Shared FastAPI dependencies: authentication, roles, storage, queue."""

from __future__ import annotations

import logging
from collections.abc import Callable

from fastapi import Depends, HTTPException, Request, Response, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer

from app.auth import sessions
from app.auth.accounts import current_user
from app.auth.api_keys import user_for_key
from app.auth.directory import Directory, DirectoryError, get_directory
from app.auth.signing import verify_signature
from app.auth.user import ANONYMOUS_ADMIN, ROLE_ORDER, User
from app.config import get_settings
from app.db import get_session_factory
from app.ingest.service import Enqueue, enqueue_processing
from app.storage import ObjectStorage
from app.storage import get_storage as _get_storage

LOG = logging.getLogger(__name__)
# Declared for OpenAPI, so /docs gets an "Authorize" button; checking is done below.
_api_key = APIKeyHeader(name="X-API-Key", auto_error=False, description="API key of an application")
_bearer = HTTPBearer(auto_error=False, description="API key (or a session token)")
SIGNED_LINK_USER = User(username="signed-link", roles=frozenset({"viewer"}), source="signed-link")
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER = "X-Requested-With"


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status.HTTP_401_UNAUTHORIZED, detail, headers={"WWW-Authenticate": "Bearer"})


def optional_directory() -> Directory | None:
    try:
        return get_directory()
    except DirectoryError:
        return None


def _from_session(
    request: Request, response: Response, token: str, from_cookie: bool, directory: Directory | None
) -> User:
    try:
        sess = sessions.verify(token)
    except sessions.InvalidSession as exc:
        if from_cookie:
            sessions.clear_cookie(response, request)
        raise _unauthorized("Your session has ended: sign in again") from exc
    if from_cookie and request.method not in SAFE_METHODS and not request.headers.get(CSRF_HEADER):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"Missing {CSRF_HEADER} header")
    user = sess.user
    if from_cookie and sess.needs_refresh and sess.can_refresh:
        # renew the cookie, with roles looked up again (a removed role or account takes effect)
        try:
            with get_session_factory()() as db:
                fresh = current_user(db, directory, user)
        except DirectoryError as exc:
            LOG.warning("Session of %s not renewed, directory unavailable: %s", user.username, exc)
            fresh = user
        if fresh is None:
            sessions.clear_cookie(response, request)
            raise _unauthorized("Your account is no longer available")
        sessions.set_cookie(response, request, sessions.issue(fresh, sess.auth_time))
        user = fresh
    return user


def require_auth(
    request: Request,
    response: Response,
    _key: str | None = Depends(_api_key),
    _credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),  # noqa: B008
    directory: Directory | None = Depends(optional_directory),  # noqa: B008 - for session renewal
) -> User:
    """Applied to every /api/v1 router except /health and the login endpoints.

    Accepts, in this order: an API key (`X-API-Key`, or `Authorization: Bearer <key>`), the
    session cookie set by /auth/login or /auth/sso, or a valid signed link (`exp` + `sig` for
    this exact path, see app/auth/signing.py) for GETs such as previews. The user needs at least
    the viewer role. With AUTH_ENABLED=false every request is allowed.
    """
    if not get_settings().auth_enabled:
        request.state.user = ANONYMOUS_ADMIN
        return ANONYMOUS_ADMIN

    user: User | None = None
    header = request.headers.get("Authorization", "")
    bearer = header[7:].strip() if header.lower().startswith("bearer ") else None
    key = request.headers.get("X-API-Key") or (bearer if bearer and bearer.count(".") != 2 else None)
    if key:
        user = user_for_key(key)
        if user is None:
            raise _unauthorized("Invalid API key")
    elif bearer:
        user = _from_session(request, response, bearer, from_cookie=False, directory=directory)
    elif token := request.cookies.get(sessions.COOKIE_NAME):
        user = _from_session(request, response, token, from_cookie=True, directory=directory)
    elif request.method == "GET" and verify_signature(
        request.url.path, request.query_params.get("exp"), request.query_params.get("sig")
    ):
        user = SIGNED_LINK_USER
    if user is None:
        raise _unauthorized("Sign-in required")
    if user.level < 0:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"No access: your account has none of the roles {', '.join(ROLE_ORDER)}. "
            "Ask the administrator for access.",
        )
    request.state.user = user
    return user


def require_role(role: str) -> Callable[..., User]:
    """Dependency: the user must hold `role` or a higher one (viewer < operator < admin)."""

    def check(user: User = Depends(require_auth)) -> User:  # noqa: B008
        if not user.has_role(role):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"This needs the {role} role")
        return user

    return check


def get_storage() -> ObjectStorage:
    return _get_storage()


def get_enqueue() -> Enqueue:
    return enqueue_processing
