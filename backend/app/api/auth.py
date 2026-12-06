"""/api/v1/auth – sign in and out, automatic Windows sign-in, the signed-in user, own password.

* POST /auth/login     username + password: a local account (e.g. administrator) or Active
                       Directory. Sets the session cookie.
* GET  /auth/sso       automatic Windows sign-in: a reverse proxy with Windows Authentication has
                       put the user in SSO_HEADER. Accepted only from SSO_TRUSTED_PROXIES.
* POST /auth/logout    ends the session (clears the cookie).
"""

from __future__ import annotations

import ipaddress
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import Field
from sqlalchemy.orm import Session

from app.api.deps import optional_directory, require_auth
from app.auth import sessions, throttle
from app.auth.accounts import directory_account, find_local, login_local, set_local_password
from app.auth.directory import Directory, DirectoryError, normalize_username
from app.auth.passwords import MIN_LENGTH, verify_password
from app.auth.user import User
from app.config import get_settings
from app.db import get_session
from app.schemas.common import CamelModel

LOG = logging.getLogger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])
SessionDep = Annotated[Session, Depends(get_session)]
DirectoryDep = Annotated[Directory | None, Depends(optional_directory)]
WRONG = "Wrong username or password"


class AuthConfig(CamelModel):
    enabled: bool
    sso: bool  # automatic Windows sign-in is configured


class Me(CamelModel):
    username: str
    name: str | None
    email: str | None
    roles: list[str]  # effective roles, e.g. ["viewer", "operator"]
    source: str  # directory | local | api-key | anonymous


class LoginRequest(CamelModel):
    username: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=1024)


class PasswordChange(CamelModel):
    current_password: str
    new_password: str = Field(min_length=MIN_LENGTH, max_length=1024)


def _me(user: User) -> Me:
    return Me(username=user.username, name=user.name, email=user.email, roles=user.effective_roles, source=user.source)


def _start_session(request: Request, response: Response, user: User) -> Me:
    if user.level < 0:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            f"Your account ({user.username}) has no access to this application. Ask the administrator for access.",
        )
    sessions.set_cookie(response, request, sessions.issue(user))
    LOG.info("%s signed in (%s, %s)", user.username, user.source, ",".join(user.effective_roles))
    return _me(user)


def _trusted_proxy(host: str | None) -> bool:
    if not host:
        return False
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    for item in get_settings().sso_trusted_proxies.split(","):
        item = item.strip()
        if item:
            try:
                if addr in ipaddress.ip_network(item, strict=False):
                    return True
            except ValueError:
                LOG.warning("SSO_TRUSTED_PROXIES: %r is not an IP address or network", item)
    return False


@router.get("/config", response_model=AuthConfig, summary="Login settings for the web app (public)")
def auth_config() -> AuthConfig:
    s = get_settings()
    return AuthConfig(enabled=s.auth_enabled, sso=s.auth_enabled and bool(s.sso_trusted_proxies.strip()))


@router.post("/login", response_model=Me, summary="Sign in with a username and password (public)")
def login(body: LoginRequest, request: Request, response: Response, db: SessionDep, directory: DirectoryDep) -> Me:
    if not get_settings().auth_enabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Login is switched off (AUTH_ENABLED=false)")
    username = normalize_username(body.username)
    if throttle.is_locked(username):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Too many wrong passwords. Try again in {get_settings().login_lock_minutes} minutes.",
        )
    local = login_local(db, username, body.password)
    if local is False:
        throttle.record_failure(username)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, WRONG)
    if isinstance(local, User):
        throttle.reset(username)
        return _start_session(request, response, local)
    if directory is None:
        throttle.record_failure(username)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, WRONG)
    try:
        du = directory.authenticate(username, body.password)
    except DirectoryError as exc:
        LOG.error("Directory unavailable during sign-in of %s: %s", username, exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Active Directory cannot be reached. Try again in a minute."
        ) from exc
    if du is None:
        throttle.record_failure(username)
        LOG.info("Failed sign-in for %s", username)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, WRONG)
    throttle.reset(username)
    return _start_session(request, response, directory_account(db, du))


@router.get("/sso", response_model=Me, summary="Automatic Windows sign-in through the reverse proxy")
def sso(request: Request, response: Response, db: SessionDep, directory: DirectoryDep) -> Me:
    s = get_settings()
    if not s.auth_enabled or not s.sso_trusted_proxies.strip():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Automatic Windows sign-in is not configured")
    peer = request.client.host if request.client else None
    remote_user = request.headers.get(s.sso_header, "").strip()
    if not _trusted_proxy(peer):
        LOG.warning("Ignored %s from untrusted address %s", s.sso_header, peer)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Automatic sign-in is not available here")
    if not remote_user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Windows did not identify you: sign in with your password")
    if directory is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Active Directory is not configured")
    try:
        du = directory.find(remote_user)
    except DirectoryError as exc:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Active Directory cannot be reached") from exc
    if du is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, f"{normalize_username(remote_user)} is not in the directory")
    return _start_session(request, response, directory_account(db, du))


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Sign out")
def logout(request: Request) -> Response:
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    sessions.clear_cookie(response, request)
    return response


@router.get("/me", response_model=Me, summary="The signed-in user and their roles")
def me(user: Annotated[User, Depends(require_auth)]) -> Me:
    return _me(user)


@router.post(
    "/password", status_code=status.HTTP_204_NO_CONTENT, summary="Change your own password (local accounts only)"
)
def change_password(body: PasswordChange, user: Annotated[User, Depends(require_auth)], db: SessionDep) -> Response:
    if user.source != "local":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "Your password is your Windows password: change it in Windows."
        )
    local = find_local(db, user.username)
    if local is None or not verify_password(body.current_password, local.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The current password is wrong")
    set_local_password(db, user.username, body.new_password)
    LOG.info("%s changed their password", user.username)
    return Response(status_code=status.HTTP_204_NO_CONTENT)

