"""Login: local administrator, Active Directory (a fake directory), sessions, roles, API keys,
automatic Windows sign-in, signed media links."""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from app.api.deps import optional_directory
from app.auth import sessions, throttle
from app.auth.accounts import ensure_admin
from app.auth.directory import DirectoryError, DirectoryUser, normalize_username
from app.auth.passwords import hash_password, verify_password
from app.auth.signing import signed_path, verify_signature
from app.auth.user import User
from app.config import get_settings
from app.db import get_session_factory
from app.main import app
from app.models import UserAccess
from tests.fixtures import image_with_gps_bytes
from tests.test_api import client, upload  # noqa: F401 - the client fixture

PASSWORD = "Passw0rd!"
CSRF = {"X-Requested-With": "test"}


class FakeDirectory:
    """Stands in for Active Directory: bob is in SIC-Operators, carol in SIC-Viewers, dave in none."""

    def __init__(self) -> None:
        self.users = {
            "alice": DirectoryUser("uid=alice", "alice", "Alice Admin", "alice@corp", ("SIC-Admins",)),
            "bob": DirectoryUser("uid=bob", "bob", "Bob Operator", "bob@corp", ("SIC-Operators",)),
            "carol": DirectoryUser("uid=carol", "carol", "Carol Viewer", None, ("SIC-Viewers",)),
            "dave": DirectoryUser("uid=dave", "dave", "Dave Nogroup", "dave@corp"),
        }
        self.fail = False
        self.binds: list[str] = []

    def _check(self) -> None:
        if self.fail:
            raise DirectoryError("connection refused")

    def find(self, username: str) -> DirectoryUser | None:
        self._check()
        return self.users.get(normalize_username(username))

    def authenticate(self, username: str, password: str) -> DirectoryUser | None:
        user = self.find(username)
        self.binds.append(normalize_username(username))
        return user if user and password == PASSWORD else None

    def search(self, text: str, limit: int = 25) -> list[DirectoryUser]:
        self._check()
        t = text.lower()
        return [u for u in self.users.values() if t in u.username or t in (u.name or "").lower()][:limit]

    def role_group_members(self) -> list[DirectoryUser]:
        self._check()
        return [u for u in self.users.values() if u.groups]


@pytest.fixture
def directory() -> Iterator[FakeDirectory]:
    fake = FakeDirectory()
    app.dependency_overrides[optional_directory] = lambda: fake
    yield fake
    app.dependency_overrides.pop(optional_directory, None)


@pytest.fixture
def auth_on(directory: FakeDirectory) -> Iterator[None]:
    s = get_settings()
    old = (s.auth_enabled, s.sic_admin_password, s.sso_trusted_proxies)
    s.auth_enabled, s.sic_admin_password = True, "123456"
    with get_session_factory()() as db:
        ensure_admin(db)
    for name in ("administrator", "bob", "carol", "dave", "alice", "nobody"):
        throttle.reset(name)
    yield
    s.auth_enabled, s.sic_admin_password, s.sso_trusted_proxies = old


def sign_in(client: TestClient, username: str, password: str = PASSWORD) -> dict[str, str]:  # noqa: F811
    r = client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return CSRF


def grant(username: str, role: str) -> None:
    with get_session_factory()() as db:
        db.add(UserAccess(username=username, role=role, granted_by="test"))
        db.commit()


# --------------------------------------------------------------------------- building blocks


def test_password_hashes() -> None:
    stored = hash_password("123456")
    assert stored.startswith("scrypt$") and "123456" not in stored
    assert verify_password("123456", stored)
    assert not verify_password("1234567", stored)
    assert hash_password("123456") != stored  # salted
    assert not verify_password("x", "garbage")


@pytest.mark.parametrize("raw", ["bob", " BOB ", "CORP\\bob", "bob@corp.example.com"])
def test_usernames_are_normalized(raw: str) -> None:
    assert normalize_username(raw) == "bob"


def test_session_tokens() -> None:
    user = User("bob", "Bob", None, frozenset({"viewer", "operator"}), "directory")
    sess = sessions.verify(sessions.issue(user))
    assert sess.user == user and not sess.needs_refresh and sess.can_refresh
    forged = jwt.encode({"sub": "bob", "roles": ["admin"], "iat": 1, "exp": 2**31, "auth_time": 1, "aud": "sic-session"}, "other-key")
    with pytest.raises(sessions.InvalidSession):
        sessions.verify(forged)
    old = int(time.time()) - 10 * 3600
    expired = jwt.encode(
        {"sub": "bob", "iat": old, "exp": old + 60, "auth_time": old, "aud": "sic-session"}, get_settings().secret_key
    )
    with pytest.raises(sessions.InvalidSession):
        sessions.verify(expired)


def test_role_hierarchy() -> None:
    assert User("x", roles=frozenset({"admin"})).effective_roles == ["viewer", "operator", "admin"]
    assert User("x", roles=frozenset({"something-else"})).level == -1


# --------------------------------------------------------------------------- signing in


def test_api_requires_sign_in(client: TestClient, auth_on: None) -> None:  # noqa: F811
    r = client.get("/api/v1/images")
    assert r.status_code == 401 and r.headers["WWW-Authenticate"] == "Bearer"
    assert client.get("/api/v1/health").status_code in (200, 503)  # open for health checks
    assert client.get("/api/v1/auth/config").json() == {"enabled": True, "sso": False}


def test_local_administrator(client: TestClient, auth_on: None, directory: FakeDirectory) -> None:  # noqa: F811
    r = client.post("/api/v1/auth/login", json={"username": "Administrator", "password": "123456"})
    assert r.status_code == 200
    assert r.json() == {
        "username": "administrator", "name": "Administrator (local)", "email": None,
        "roles": ["viewer", "operator", "admin"], "source": "local",
    }
    cookie = r.headers["set-cookie"]
    assert "sic_session=" in cookie and "HttpOnly" in cookie and "samesite=lax" in cookie.lower()
    assert client.get("/api/v1/events/status").status_code == 200  # admin only
    assert directory.binds == []  # the local account never asks the directory
    client.cookies.clear()
    r = client.post("/api/v1/auth/login", json={"username": "administrator", "password": "wrong"})
    assert r.status_code == 401 and r.json()["detail"] == "Wrong username or password"


def test_directory_users_get_roles_from_groups_and_grants(client: TestClient, auth_on: None) -> None:  # noqa: F811
    assert client.post("/api/v1/auth/login", json={"username": "CORP\\bob", "password": PASSWORD}).json()["roles"] == [
        "viewer", "operator",
    ]
    assert client.post("/api/v1/auth/login", json={"username": "bob", "password": "nope"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"username": "nobody", "password": PASSWORD}).status_code == 401
    r = client.post("/api/v1/auth/login", json={"username": "dave", "password": PASSWORD})
    assert r.status_code == 403 and "no access" in r.json()["detail"]  # in AD, but no group and no grant
    grant("dave", "viewer")
    assert client.post("/api/v1/auth/login", json={"username": "dave", "password": PASSWORD}).json()["roles"] == ["viewer"]
    grant("carol", "admin")  # a grant above the group's role: the higher one counts
    assert client.post("/api/v1/auth/login", json={"username": "carol", "password": PASSWORD}).json()["roles"][-1] == "admin"


def test_repeated_wrong_passwords_lock_the_username(client: TestClient, auth_on: None, directory: FakeDirectory) -> None:  # noqa: F811
    for _ in range(get_settings().login_max_failures):
        assert client.post("/api/v1/auth/login", json={"username": "bob", "password": "guess"}).status_code == 401
    binds = len(directory.binds)
    r = client.post("/api/v1/auth/login", json={"username": "bob", "password": PASSWORD})
    assert r.status_code == 429 and "Too many" in r.json()["detail"]
    assert len(directory.binds) == binds  # locked before AD is asked: the AD account is not locked out
    throttle.reset("bob")
    assert client.post("/api/v1/auth/login", json={"username": "bob", "password": PASSWORD}).status_code == 200


def test_directory_down(client: TestClient, auth_on: None, directory: FakeDirectory) -> None:  # noqa: F811
    directory.fail = True
    r = client.post("/api/v1/auth/login", json={"username": "bob", "password": PASSWORD})
    assert r.status_code == 503 and "cannot be reached" in r.json()["detail"]
    sign_in(client, "administrator", "123456")  # the local administrator still works


def test_logout(client: TestClient, auth_on: None) -> None:  # noqa: F811
    sign_in(client, "carol")
    assert client.get("/api/v1/auth/me").status_code == 200
    assert client.post("/api/v1/auth/logout").status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401


# --------------------------------------------------------------------------- roles in the API


def test_viewer_can_read_but_not_change(client: TestClient, auth_on: None) -> None:  # noqa: F811
    h = sign_in(client, "carol")
    assert client.get("/api/v1/images").status_code == 200
    assert client.get("/api/v1/auth/me").json()["roles"] == ["viewer"]
    r = client.post("/api/v1/images", headers=h, files=[("files", ("a.jpg", image_with_gps_bytes(25.2, 55.3), "image/jpeg"))])
    assert r.status_code == 403
    assert client.post("/api/v1/watcher/rescan", headers=h).status_code == 403
    assert client.get("/api/v1/events/status").status_code == 403


def test_operator_uploads_and_confirm_records_the_user(client: TestClient, auth_on: None) -> None:  # noqa: F811
    h = sign_in(client, "bob")
    files = [("files", ("a.jpg", image_with_gps_bytes(25.2, 55.3), "image/jpeg"))]
    assert client.post("/api/v1/images", files=files).status_code == 403  # no X-Requested-With: CSRF guard
    r = client.post("/api/v1/images", headers=h, files=files)
    assert r.status_code == 201
    image_id = r.json()["items"][0]["imageId"]
    body = {"geometry": {"type": "Point", "coordinates": [55.31, 25.21]}}
    result = client.post(f"/api/v1/images/{image_id}/confirm", headers=h, json=body).json()
    assert result["locationLabel"] == "Confirmed by Bob Operator (bob)"
    assert client.get("/api/v1/events/status").status_code == 403  # admin only


def test_session_renewal_picks_up_role_changes(client: TestClient, auth_on: None) -> None:  # noqa: F811
    grant("dave", "operator")
    sign_in(client, "dave")
    with get_session_factory()() as db:
        db.query(UserAccess).filter_by(username="dave").update({"role": "viewer"})
        db.commit()
    assert client.get("/api/v1/auth/me").json()["roles"] == ["viewer", "operator"]  # still the signed-in roles
    # five minutes later the session is renewed, with the roles looked up again
    old = int(time.time()) - sessions.REFRESH_AFTER_S - 10
    user = User("dave", "Dave Nogroup", None, frozenset({"viewer", "operator"}), "directory")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sessions.time, "time", lambda: old)
        client.cookies.set(sessions.COOKIE_NAME, sessions.issue(user))
    r = client.get("/api/v1/auth/me")
    assert r.json()["roles"] == ["viewer"] and "sic_session=" in r.headers["set-cookie"]
    # access removed entirely: the next renewal ends the session
    with get_session_factory()() as db:
        db.query(UserAccess).filter_by(username="dave").delete()
        db.commit()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(sessions.time, "time", lambda: old)
        client.cookies.set(sessions.COOKIE_NAME, sessions.issue(user))
    assert client.get("/api/v1/auth/me").status_code == 403


def test_change_own_password(client: TestClient, auth_on: None) -> None:  # noqa: F811
    h = sign_in(client, "administrator", "123456")
    url = "/api/v1/auth/password"
    assert client.post(url, headers=h, json={"currentPassword": "123456", "newPassword": "short"}).status_code == 422
    assert client.post(url, headers=h, json={"currentPassword": "bad", "newPassword": "a-much-longer-one"}).status_code == 400
    assert client.post(url, headers=h, json={"currentPassword": "123456", "newPassword": "a-much-longer-one"}).status_code == 204
    client.cookies.clear()
    assert client.post("/api/v1/auth/login", json={"username": "administrator", "password": "123456"}).status_code == 401
    sign_in(client, "administrator", "a-much-longer-one")
    h = sign_in(client, "bob")
    r = client.post(url, headers=h, json={"currentPassword": PASSWORD, "newPassword": "a-much-longer-one"})
    assert r.status_code == 400 and "Windows" in r.json()["detail"]


# --------------------------------------------------------------------------- API keys


def test_api_keys(client: TestClient, auth_on: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    key = "k" * 40
    monkeypatch.setenv("TEST_WORLD_MAP_KEY", key)
    monkeypatch.setenv("TEST_SHORT_KEY", "short")
    path = tmp_path / "api_clients.toml"
    path.write_text(
        '[[client]]\nname = "world-map"\nrole = "viewer"\nkey_env = "TEST_WORLD_MAP_KEY"\n\n'
        '[[client]]\nname = "weak"\nrole = "admin"\nkey_env = "TEST_SHORT_KEY"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(get_settings(), "api_clients_file", str(path))
    assert client.get("/api/v1/images", headers={"X-API-Key": key}).status_code == 200
    assert client.get("/api/v1/images", headers={"Authorization": f"Bearer {key}"}).status_code == 200
    assert client.get("/api/v1/auth/me", headers={"X-API-Key": key}).json()["username"] == "api:world-map"
    assert client.get("/api/v1/images", headers={"X-API-Key": "x" * 40}).status_code == 401
    assert client.get("/api/v1/images", headers={"X-API-Key": "short"}).status_code == 401  # too short: disabled
    assert client.get("/api/v1/events/status", headers={"X-API-Key": key}).status_code == 403  # viewer only


# --------------------------------------------------------------------------- automatic Windows sign-in


def test_windows_sign_in_through_a_trusted_proxy(client: TestClient, auth_on: None) -> None:  # noqa: F811
    s = get_settings()
    assert client.get("/api/v1/auth/sso").status_code == 404  # not configured
    s.sso_trusted_proxies = "10.1.2.0/24"
    assert client.get("/api/v1/auth/config").json()["sso"] is True
    with TestClient(app, client=("10.1.2.7", 50000)) as proxy:
        r = proxy.get("/api/v1/auth/sso", headers={"X-Remote-User": "CORP\\bob"})
        assert r.status_code == 200 and r.json()["username"] == "bob" and "sic_session=" in r.headers["set-cookie"]
        assert proxy.get("/api/v1/auth/sso").status_code == 401  # proxy sent no user
        assert proxy.get("/api/v1/auth/sso", headers={"X-Remote-User": "ghost"}).status_code == 401
    with TestClient(app, client=("192.168.9.9", 50000)) as direct:  # not the proxy: header ignored
        r = direct.get("/api/v1/auth/sso", headers={"X-Remote-User": "CORP\\alice"})
        assert r.status_code == 401 and "sic_session" not in r.headers.get("set-cookie", "")


# --------------------------------------------------------------------------- signed links


def test_signed_preview_links(client: TestClient, auth_on: None) -> None:  # noqa: F811
    h = sign_in(client, "bob")
    r = client.post("/api/v1/images", headers=h, files=[("files", ("b.jpg", image_with_gps_bytes(25.0, 55.0), "image/jpeg"))])
    image_id = r.json()["items"][0]["imageId"]
    image = client.get(f"/api/v1/images/{image_id}").json()
    assert "sig=" in image["previewUrl"] and "sig=" in image["fileUrl"]
    client.cookies.clear()
    assert client.get(image["previewUrl"]).status_code == 200  # no cookie: e.g. another application's <img>
    assert client.get(image["fileUrl"]).status_code == 200
    assert client.get(f"/api/v1/images/{image_id}/preview").status_code == 401  # unsigned
    # a signature is bound to its path: it does not open other endpoints
    query = image["previewUrl"].split("?", 1)[1]
    assert client.get(f"/api/v1/images/{image_id}?{query}").status_code == 401
    assert client.get(f"/api/v1/images?{query}").status_code == 401


def test_signature_expiry_and_tampering(auth_on: None) -> None:
    path = "/api/v1/images/x/preview"
    link = signed_path(path, now=1_000_000)
    params = dict(p.split("=") for p in link.split("?")[1].split("&"))
    assert verify_signature(path, params["exp"], params["sig"], now=1_000_000 + 3600)
    assert not verify_signature(path, params["exp"], params["sig"], now=int(params["exp"]) + 1)  # expired
    assert not verify_signature("/api/v1/images/y/preview", params["exp"], params["sig"], now=1_000_000)
    assert not verify_signature(path, str(int(params["exp"]) + 3600), params["sig"], now=1_000_000)
    # stable within a period, so browsers can cache previews
    assert signed_path(path, now=1_000_000) == signed_path(path, now=1_000_000 + 100)


def test_auth_disabled_keeps_everything_open(client: TestClient) -> None:  # noqa: F811
    assert client.get("/api/v1/images").status_code == 200
    image = upload(client, ("c.jpg", image_with_gps_bytes(25.0, 55.1), "image/jpeg")).json()["items"][0]
    detail = client.get(f"/api/v1/images/{image['imageId']}").json()
    assert detail["previewUrl"] == f"/api/v1/images/{image['imageId']}/preview"
