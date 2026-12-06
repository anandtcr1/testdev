"""/api/v1/users – find people in Active Directory and grant them access (admin only).

Access comes from two places:
* AD groups (SIC_GROUP_VIEWERS / _OPERATORS / _ADMINS), managed in Active Directory, and
* roles granted here, stored in this application's database (table `user_access`).
This API only adds, changes or removes grants; AD group membership is read-only.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import optional_directory, require_role
from app.auth.accounts import group_role, set_grant
from app.auth.directory import Directory, DirectoryError, DirectoryUser, normalize_username
from app.auth.user import User, highest_role
from app.db import get_session
from app.models import LocalUser, UserAccess
from app.schemas.common import CamelModel

router = APIRouter(prefix="/users", tags=["users"])
AdminDep = Annotated[User, Depends(require_role("admin"))]
SessionDep = Annotated[Session, Depends(get_session)]
DirectoryDep = Annotated[Directory | None, Depends(optional_directory)]
Role = Literal["viewer", "operator", "admin"]


class UserOut(CamelModel):
    id: str  # the username; local accounts: "local:<username>"
    username: str
    name: str | None
    email: str | None
    enabled: bool
    source: str  # active-directory | local
    role: Role | None  # effective access
    granted_role: Role | None  # granted on this page (removable here)
    groups: list[str]  # AD groups giving access (managed in Active Directory)


class AccessUpdate(CamelModel):
    role: Role | None  # null removes the role granted here


def _grants(db: Session) -> dict[str, UserAccess]:
    return {g.username: g for g in db.scalars(select(UserAccess))}


def _directory_out(du: DirectoryUser, grant: UserAccess | None) -> UserOut:
    granted = grant.role if grant else None
    return UserOut(
        id=du.username,
        username=du.username,
        name=du.name,
        email=du.email,
        enabled=True,
        source="active-directory",
        role=highest_role([r for r in (group_role(du.groups), granted) if r]),  # type: ignore[arg-type]
        granted_role=granted,  # type: ignore[arg-type]
        groups=list(du.groups),
    )


def _local_out(u: LocalUser) -> UserOut:
    return UserOut(
        id=f"local:{u.username}",
        username=u.username,
        name=u.display_name,
        email=u.email,
        enabled=u.enabled,
        source="local",
        role=u.role,  # type: ignore[arg-type]
        granted_role=None,
        groups=[],
    )


def _need(directory: Directory | None) -> Directory:
    if directory is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Active Directory is not configured (LDAP_URL)")
    return directory


def _unavailable(exc: DirectoryError) -> HTTPException:
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, f"Active Directory unavailable: {exc}")


@router.get("/search", response_model=list[UserOut], summary="Search Active Directory (admin)")
def search_users(
    _admin: AdminDep,
    db: SessionDep,
    directory: DirectoryDep,
    q: Annotated[str, Query(min_length=2, description="Name, username or e-mail")],
) -> list[UserOut]:
    term = q.strip().lower()
    locals_ = [u for u in db.scalars(select(LocalUser)) if term in u.username or term in (u.display_name or "").lower()]
    try:
        found = _need(directory).search(q)
    except DirectoryError as exc:
        raise _unavailable(exc) from exc
    grants = _grants(db)
    local_names = {u.username for u in locals_}
    return [_local_out(u) for u in locals_] + [
        _directory_out(du, grants.get(du.username)) for du in found if du.username not in local_names
    ]


@router.get("", response_model=list[UserOut], summary="People who have access (admin)")
def list_users(_admin: AdminDep, db: SessionDep, directory: DirectoryDep) -> list[UserOut]:
    grants = _grants(db)
    out = {u.username: _local_out(u) for u in db.scalars(select(LocalUser))}
    try:
        members = directory.role_group_members() if directory else []
    except DirectoryError as exc:
        raise _unavailable(exc) from exc
    for du in members:
        out.setdefault(du.username, _directory_out(du, grants.get(du.username)))
    for name, grant in grants.items():  # granted here, not in a role group
        if name not in out:
            du = DirectoryUser(dn="", username=name, name=grant.display_name, email=grant.email)
            out[name] = _directory_out(du, grant)
    return sorted(out.values(), key=lambda u: (u.source != "local", (u.name or u.username).lower()))


@router.put("/{user_id}/access", response_model=UserOut, summary="Grant, change or remove access (admin)")
def set_access(user_id: str, body: AccessUpdate, admin: AdminDep, db: SessionDep, directory: DirectoryDep) -> UserOut:
    if user_id.startswith("local:"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Local accounts keep their own role")
    username = normalize_username(user_id)
    if username == admin.username:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "You cannot change your own access")
    grant = _grants(db).get(username)
    try:
        du = _need(directory).find(username)
    except DirectoryError as exc:
        if body.role is not None or grant is None:
            raise _unavailable(exc) from exc
        du = None
    if du is None:
        if body.role is not None or grant is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "User not found in Active Directory")
        # removing a grant of someone no longer in (or not reachable in) the directory
        du = DirectoryUser(dn="", username=username, name=grant.display_name, email=grant.email)
    set_grant(db, du, body.role, granted_by=admin.username)
    return _directory_out(du, _grants(db).get(du.username))
