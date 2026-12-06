"""Active Directory (or any LDAP directory): check passwords, find people, read role groups.

* Find:          the read-only service account (LDAP_BIND_DN) searches LDAP_USERS_DN.
* Authenticate:  find the user's entry, then bind as that entry with the typed password. The
                 password is only sent to the directory, never stored. Use ldaps:// so it is
                 encrypted on the wire.
* Role groups:   the groups named SIC_GROUP_* under LDAP_GROUPS_DN. With LDAP_VENDOR=ad, nested
                 groups count too (AD's LDAP_MATCHING_RULE_IN_CHAIN).

Users may type `jdoe`, `CORP\\jdoe` or `jdoe@corp.example.com`; all mean `jdoe`.
"""

from __future__ import annotations

import logging
import math
import ssl
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Protocol

from ldap3 import BASE, FIRST, SUBTREE, Connection, Server, ServerPool, Tls
from ldap3.core.exceptions import LDAPBindError, LDAPException
from ldap3.utils.conv import escape_filter_chars

from app.config import Settings, get_settings

LOG = logging.getLogger(__name__)
IN_CHAIN = "1.2.840.113556.1.4.1941"  # AD: membership through nested groups
SEARCH_LIMIT = 25


class DirectoryError(Exception):
    """The directory could not be reached or refused the service account."""


@dataclass(frozen=True)
class DirectoryUser:
    dn: str
    username: str  # lower-case
    name: str | None
    email: str | None
    groups: tuple[str, ...] = field(default_factory=tuple)  # role groups (SIC_GROUP_*) the user is in


class Directory(Protocol):
    def authenticate(self, username: str, password: str) -> DirectoryUser | None: ...
    def find(self, username: str) -> DirectoryUser | None: ...
    def search(self, text: str, limit: int = SEARCH_LIMIT) -> list[DirectoryUser]: ...
    def role_group_members(self) -> list[DirectoryUser]: ...


def normalize_username(raw: str) -> str:
    """`CORP\\jdoe`, `jdoe@corp.example.com` and ` JDoe ` all become `jdoe`."""
    name = raw.strip()
    if "\\" in name:
        name = name.split("\\", 1)[1]
    if "@" in name:
        name = name.split("@", 1)[0]
    return name.lower()


def _first(entry: dict[str, list[object]], attr: str) -> str | None:
    for key, values in entry.items():
        if key.lower() == attr.lower() and values:
            return str(values[0])
    return None


class LdapDirectory:
    def __init__(self, settings: Settings) -> None:
        self.s = settings
        self.timeout = max(1, math.ceil(settings.ldap_timeout_seconds))  # ldap3 needs whole seconds
        urls = [u.strip() for u in settings.ldap_url.split(",") if u.strip()]
        if not urls:
            raise DirectoryError("LDAP_URL is not set")
        tls = Tls(validate=ssl.CERT_REQUIRED, ca_certs_file=settings.ldap_ca_file or None)
        servers = [
            Server(u, use_ssl=u.lower().startswith("ldaps://"), tls=tls, connect_timeout=self.timeout)
            for u in urls
        ]
        self.pool = ServerPool(servers, FIRST, active=1, exhaust=60)
        self.uattr = settings.ldap_username_attribute
        self.group_names = list(settings.role_groups)

    # ------------------------------------------------------------------ plumbing

    def _connect(self, user: str, password: str) -> Connection:
        return Connection(
            self.pool,
            user=user,
            password=password,
            receive_timeout=self.timeout,
            auto_bind=True,  # a wrong password raises LDAPBindError
            raise_exceptions=False,  # searches: "size limit exceeded" etc. still return the entries found
            read_only=True,
        )

    def _service(self) -> Connection:
        try:
            return self._connect(self.s.ldap_bind_dn, self.s.ldap_bind_password)
        except LDAPException as exc:
            raise DirectoryError(f"cannot connect as the service account: {exc}") from exc

    def _user_filter(self, inner: str) -> str:
        extra = self.s.ldap_user_filter.strip()
        if extra and not extra.startswith("("):
            extra = f"({extra})"
        return f"(&(objectClass={self.s.ldap_user_object_class}){extra}{inner})"

    def _attrs(self) -> list[str]:
        return [self.uattr, "cn", "displayName", "givenName", "sn", "mail"]

    def _to_user(self, dn: str, attrs: dict[str, list[object]], groups: tuple[str, ...] = ()) -> DirectoryUser | None:
        username = _first(attrs, self.uattr)
        if not username:
            return None
        given, sn = _first(attrs, "givenName"), _first(attrs, "sn")
        name = _first(attrs, "displayName") or (f"{given} {sn}" if given and sn else None) or _first(attrs, "cn")
        return DirectoryUser(dn=dn, username=username.lower(), name=name, email=_first(attrs, "mail"), groups=groups)

    def _search_users(self, conn: Connection, ldap_filter: str, limit: int) -> list[DirectoryUser]:
        conn.search(
            self.s.ldap_users_dn, ldap_filter, SUBTREE, attributes=self._attrs(), size_limit=limit, paged_size=None
        )
        users = []
        for e in conn.response or []:
            if e.get("type") != "searchResEntry":
                continue  # referrals
            user = self._to_user(e["dn"], e["attributes"])
            if user:
                users.append(user)
        return users

    def _groups_of(self, conn: Connection, dn: str) -> tuple[str, ...]:
        if not self.s.ldap_groups_dn:
            return ()
        rule = f":{IN_CHAIN}:" if self.s.ldap_vendor == "ad" else ""
        names = "".join(f"(cn={escape_filter_chars(n)})" for n in self.group_names)
        conn.search(
            self.s.ldap_groups_dn,
            f"(&(objectClass={self.s.ldap_group_object_class})(|{names})(member{rule}={escape_filter_chars(dn)}))",
            SUBTREE,
            attributes=["cn"],
        )
        found = {(_first(e["attributes"], "cn") or "").lower() for e in conn.response or [] if e.get("type") == "searchResEntry"}
        return tuple(n for n in self.group_names if n.lower() in found)

    def _with_groups(self, conn: Connection, user: DirectoryUser) -> DirectoryUser:
        return DirectoryUser(user.dn, user.username, user.name, user.email, self._groups_of(conn, user.dn))

    # ------------------------------------------------------------------ public

    def find(self, username: str) -> DirectoryUser | None:
        name = normalize_username(username)
        if not name:
            return None
        conn = self._service()
        try:
            users = self._search_users(conn, self._user_filter(f"({self.uattr}={escape_filter_chars(name)})"), 2)
            if len(users) != 1:
                return None
            return self._with_groups(conn, users[0])
        except LDAPException as exc:
            raise DirectoryError(str(exc)) from exc
        finally:
            conn.unbind()

    def authenticate(self, username: str, password: str) -> DirectoryUser | None:
        if not password:  # an empty password would be an anonymous bind, which "succeeds"
            return None
        user = self.find(username)
        if user is None:
            return None
        try:
            self._connect(user.dn, password).unbind()
        except LDAPBindError:
            return None
        except LDAPException as exc:
            raise DirectoryError(str(exc)) from exc
        return user

    def search(self, text: str, limit: int = SEARCH_LIMIT) -> list[DirectoryUser]:
        term = escape_filter_chars(normalize_username(text) if "\\" in text else text.strip())
        inner = f"(|({self.uattr}={term}*)(cn=*{term}*)(displayName=*{term}*)(mail={term}*)(sn={term}*)(givenName={term}*))"
        conn = self._service()
        try:
            users = self._search_users(conn, self._user_filter(inner), limit)
            return [self._with_groups(conn, u) for u in users]
        except LDAPException as exc:
            raise DirectoryError(str(exc)) from exc
        finally:
            conn.unbind()

    def role_group_members(self) -> list[DirectoryUser]:
        """Everyone in at least one role group, with the role groups they are in."""
        if not self.s.ldap_groups_dn:
            return []
        conn = self._service()
        try:
            members: dict[str, DirectoryUser] = {}
            names = "".join(f"(cn={escape_filter_chars(n)})" for n in self.group_names)
            conn.search(
                self.s.ldap_groups_dn,
                f"(&(objectClass={self.s.ldap_group_object_class})(|{names}))",
                SUBTREE,
                attributes=["cn"],
            )
            groups = [(e["dn"], _first(e["attributes"], "cn") or "") for e in conn.response or [] if e.get("type") == "searchResEntry"]
            for group_dn, _ in groups:
                if self.s.ldap_vendor == "ad":
                    found = self._search_users(
                        conn, self._user_filter(f"(memberOf:{IN_CHAIN}:={escape_filter_chars(group_dn)})"), 1000
                    )
                else:
                    conn.search(group_dn, "(objectClass=*)", BASE, attributes=["member"])
                    dns = [str(d) for e in conn.response or [] for d in e.get("attributes", {}).get("member", [])]
                    found = []
                    for dn in dns:
                        conn.search(dn, self._user_filter(""), BASE, attributes=self._attrs())
                        found += [u for e in conn.response or [] if (u := self._to_user(e["dn"], e["attributes"]))]
                for user in found:
                    members.setdefault(user.username, user)
            return sorted(
                (self._with_groups(conn, u) for u in members.values()), key=lambda u: (u.name or u.username).lower()
            )
        except LDAPException as exc:
            raise DirectoryError(str(exc)) from exc
        finally:
            conn.unbind()


@lru_cache
def get_directory() -> Directory:
    """The configured directory (FastAPI dependency; tests override it)."""
    return LdapDirectory(get_settings())
