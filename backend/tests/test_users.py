"""Users page API: search Active Directory (a fake directory) and grant access (admin only)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.test_api import client  # noqa: F401 - the client fixture
from tests.test_auth import FakeDirectory, auth_on, directory, sign_in  # noqa: F401 - fixtures


def admin(client: TestClient) -> dict[str, str]:  # noqa: F811
    return sign_in(client, "administrator", "123456")


def test_admin_searches_and_grants(client: TestClient, auth_on: None) -> None:  # noqa: F811
    h = admin(client)
    found = client.get("/api/v1/users/search", params={"q": "dav"}).json()
    assert [u["username"] for u in found] == ["dave"]
    assert found[0]["role"] is None and found[0]["source"] == "active-directory"
    r = client.put("/api/v1/users/dave/access", headers=h, json={"role": "viewer"})
    assert r.status_code == 200 and r.json()["grantedRole"] == "viewer" and r.json()["role"] == "viewer"
    people = {u["username"]: u for u in client.get("/api/v1/users").json()}
    assert people["dave"]["grantedRole"] == "viewer"
    assert people["bob"]["groups"] == ["SIC-Operators"] and people["bob"]["role"] == "operator"
    assert people["administrator"]["source"] == "local" and people["administrator"]["id"] == "local:administrator"
    # dave can now sign in
    client.cookies.clear()
    assert client.post("/api/v1/auth/login", json={"username": "dave", "password": "Passw0rd!"}).status_code == 200


def test_group_access_stays_when_grant_removed(client: TestClient, auth_on: None) -> None:  # noqa: F811
    h = admin(client)
    client.put("/api/v1/users/carol/access", headers=h, json={"role": "operator"})
    r = client.put("/api/v1/users/carol/access", headers=h, json={"role": None})
    assert r.json()["grantedRole"] is None and r.json()["role"] == "viewer"  # from SIC-Viewers


def test_only_admins_manage_users(client: TestClient, auth_on: None) -> None:  # noqa: F811
    h = sign_in(client, "bob")
    assert client.get("/api/v1/users/search", params={"q": "dave"}).status_code == 403
    assert client.get("/api/v1/users").status_code == 403
    assert client.put("/api/v1/users/dave/access", headers=h, json={"role": "admin"}).status_code == 403


def test_validation_and_errors(client: TestClient, auth_on: None, directory: FakeDirectory) -> None:  # noqa: F811
    h = admin(client)
    assert client.get("/api/v1/users/search", params={"q": "d"}).status_code == 422  # at least 2 letters
    assert client.put("/api/v1/users/dave/access", headers=h, json={"role": "owner"}).status_code == 422
    assert client.put("/api/v1/users/ghost/access", headers=h, json={"role": "viewer"}).status_code == 404
    assert client.put("/api/v1/users/local:administrator/access", headers=h, json={"role": "viewer"}).status_code == 400
    directory.fail = True
    r = client.get("/api/v1/users/search", params={"q": "dave"})
    assert r.status_code == 503 and "Active Directory unavailable" in r.json()["detail"]


def test_grant_of_someone_who_left_can_be_removed(client: TestClient, auth_on: None, directory: FakeDirectory) -> None:  # noqa: F811
    h = admin(client)
    client.put("/api/v1/users/dave/access", headers=h, json={"role": "viewer"})
    del directory.users["dave"]  # left the organisation
    assert client.put("/api/v1/users/dave/access", headers=h, json={"role": "operator"}).status_code == 404
    assert client.put("/api/v1/users/dave/access", headers=h, json={"role": None}).status_code == 200
    assert "dave" not in {u["username"] for u in client.get("/api/v1/users").json()}


def test_cannot_change_own_access(client: TestClient, auth_on: None) -> None:  # noqa: F811
    from tests.test_auth import grant

    grant("alice", "admin")
    h = sign_in(client, "alice")
    r = client.put("/api/v1/users/alice/access", headers=h, json={"role": None})
    assert r.status_code == 400 and "own access" in r.json()["detail"]
