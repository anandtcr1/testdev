"""The real LDAP client against the development directory (the `openldap` service, dev/ldap/).

Skipped when that server is not reachable (e.g. tests run outside docker compose).
Set TEST_LDAP_URL to point at another copy of the same test data.
"""

from __future__ import annotations

import os
import socket
from urllib.parse import urlparse

import pytest

from app.auth.directory import LdapDirectory
from app.config import Settings

URL = os.environ.get("TEST_LDAP_URL", "ldap://openldap:389")


def _reachable(url: str) -> bool:
    u = urlparse(url)
    try:
        socket.create_connection((u.hostname or "", u.port or 389), timeout=1).close()
        return True
    except OSError:
        return False


pytestmark = pytest.mark.skipif(not _reachable(URL), reason=f"no test LDAP server at {URL}")


@pytest.fixture(scope="module")
def ldap() -> LdapDirectory:
    return LdapDirectory(
        Settings(
            ldap_url=f"ldap://unreachable.invalid:389,{URL}",  # the first server is down: failover
            ldap_vendor="other",
            ldap_bind_dn="cn=admin,dc=corp,dc=example,dc=com",
            ldap_bind_password=os.environ.get("DEV_LDAP_ADMIN_PASSWORD", "dev-ldap-admin"),
            ldap_users_dn="ou=people,dc=corp,dc=example,dc=com",
            ldap_username_attribute="uid",
            ldap_user_object_class="inetOrgPerson",
            ldap_groups_dn="ou=groups,dc=corp,dc=example,dc=com",
            ldap_group_object_class="groupOfNames",
            ldap_timeout_seconds=3,
        )
    )


def test_authenticate(ldap: LdapDirectory) -> None:
    bob = ldap.authenticate("CORP\\Bob", "Passw0rd!")
    assert bob is not None and bob.username == "bob" and bob.name == "Bob Operator"
    assert bob.email == "bob@corp.example.com" and bob.groups == ("SIC-Operators",)
    assert ldap.authenticate("bob", "wrong") is None
    assert ldap.authenticate("bob", "") is None  # never an anonymous bind
    assert ldap.authenticate("nobody", "Passw0rd!") is None


def test_search_and_groups(ldap: LdapDirectory) -> None:
    assert [u.username for u in ldap.search("car")] == ["carol"]
    assert ldap.search("Nogroup")[0].groups == ()
    assert ldap.search("x)(uid=*") == []  # filter characters are escaped
    members = {u.username: u.groups for u in ldap.role_group_members()}
    assert members == {"alice": ("SIC-Admins",), "bob": ("SIC-Operators",), "carol": ("SIC-Viewers",)}
