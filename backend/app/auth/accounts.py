"""Who may do what: local accounts, Active Directory accounts and roles granted in the app.

A person's role is the highest of:
* the role of each SIC_GROUP_* Active Directory group they are in, and
* the role granted to them on the Users page (table `user_access`).
Local accounts (table `local_users`, e.g. `administrator`) have their own role.
A local account takes precedence over a directory account with the same username.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.directory import Directory, DirectoryUser, normalize_username
from app.auth.passwords import hash_password, verify_password
from app.auth.user import ROLE_ORDER, User, highest_role
from app.config import get_settings
from app.dbtypes import utcnow
from app.models import LocalUser, UserAccess

LOG = logging.getLogger(__name__)


def group_role(groups: tuple[str, ...] | list[str]) -> str | None:
    by_group = {name.lower(): role for name, role in get_settings().role_groups.items()}
    return highest_role([by_group[g.lower()] for g in groups if g.lower() in by_group])


def granted_role(session: Session, username: str) -> str | None:
    return session.scalar(select(UserAccess.role).where(UserAccess.username == username.lower()))


def directory_account(session: Session, du: DirectoryUser) -> User:
    """The app user for a directory entry, with roles from AD groups and grants."""
    roles = {r for r in (group_role(du.groups), granted_role(session, du.username)) if r}
    top = highest_role(roles)
    return User(
        username=du.username,
        name=du.name,
        email=du.email,
        roles=frozenset(ROLE_ORDER[: ROLE_ORDER.index(top) + 1]) if top else frozenset(),
        source="directory",
    )


def local_account(user: LocalUser) -> User:
    top = user.role if user.role in ROLE_ORDER else None
    return User(
        username=user.username,
        name=user.display_name,
        email=user.email,
        roles=frozenset(ROLE_ORDER[: ROLE_ORDER.index(top) + 1]) if top else frozenset(),
        source="local",
    )


def find_local(session: Session, username: str) -> LocalUser | None:
    return session.scalar(select(LocalUser).where(LocalUser.username == normalize_username(username)))


def login_local(session: Session, username: str, password: str) -> User | None | bool:
    """User if the local password is right; False if a local account exists but the password is
    wrong or it is disabled; None if there is no local account of that name."""
    local = find_local(session, username)
    if local is None:
        return None
    if not local.enabled or not verify_password(password, local.password_hash):
        return False
    return local_account(local)


def current_user(session: Session, directory: Directory | None, user: User) -> User | None:
    """`user` with roles looked up again (session renewal); None if the account is gone or disabled."""
    if user.source == "local":
        local = find_local(session, user.username)
        return local_account(local) if local and local.enabled else None
    if directory is None:
        return None
    du = directory.find(user.username)
    return directory_account(session, du) if du else None


def set_grant(session: Session, du: DirectoryUser, role: str | None, granted_by: str) -> None:
    """Grant, change or remove (role=None) the role given on the Users page. Commits."""
    row = session.scalar(select(UserAccess).where(UserAccess.username == du.username))
    if role is None:
        if row is not None:
            session.delete(row)
    elif row is None:
        session.add(
            UserAccess(username=du.username, display_name=du.name, email=du.email, role=role, granted_by=granted_by)
        )
    else:
        row.role, row.display_name, row.email = role, du.name, du.email
        row.granted_by, row.granted_at = granted_by, utcnow()
    session.commit()


def set_local_password(session: Session, username: str, password: str) -> None:
    local = find_local(session, username)
    if local is None:
        raise LookupError(username)
    local.password_hash = hash_password(password)
    local.password_changed_at = utcnow()
    session.commit()


def ensure_admin(session: Session) -> bool:
    """Create the local administrator from SIC_ADMIN_USERNAME/SIC_ADMIN_PASSWORD if it doesn't
    exist yet. Later changes to the password in .env have no effect (change it in the app)."""
    s = get_settings()
    if not s.sic_admin_password or not s.sic_admin_username:
        return False
    username = normalize_username(s.sic_admin_username)
    if find_local(session, username) is not None:
        return False
    session.add(
        LocalUser(
            username=username,
            display_name="Administrator (local)",
            password_hash=hash_password(s.sic_admin_password),
            role="admin",
        )
    )
    try:
        session.commit()
    except IntegrityError:  # created at the same moment by another process
        session.rollback()
        return False
    LOG.info("Created the local administrator account %r", username)
    return True
