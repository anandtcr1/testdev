"""API keys for other applications (servers) calling the API, e.g. the World Map application.

Clients are listed in API_CLIENTS_FILE (config/api_clients.toml); each key comes from an
environment variable, so the file holds no secrets:

    [[client]]
    name = "world-map"
    role = "viewer"                    # viewer | operator | admin
    key_env = "WORLD_MAP_API_KEY"

Requests send the key as `X-API-Key: <key>` (or `Authorization: Bearer <key>`). The file is
re-read when it changes.
"""

from __future__ import annotations

import hmac
import logging
import os
import threading
import tomllib
from dataclasses import dataclass
from pathlib import Path

from app.auth.user import ROLE_ORDER, User
from app.config import get_settings

LOG = logging.getLogger(__name__)
MIN_KEY_LENGTH = 24


@dataclass(frozen=True)
class ApiClient:
    name: str
    role: str
    key: str


def parse_clients(text: str, environ: dict[str, str] | os._Environ[str] = os.environ) -> list[ApiClient]:
    clients = []
    for entry in tomllib.loads(text).get("client", []):
        name, role, env = entry.get("name"), entry.get("role", "viewer"), entry.get("key_env")
        if not name or role not in ROLE_ORDER or not env:
            LOG.warning("API client %r ignored: needs name, role (%s) and key_env", name, "/".join(ROLE_ORDER))
            continue
        key = environ.get(env, "")
        if len(key) < MIN_KEY_LENGTH:
            LOG.warning("API client %r disabled: %s is missing or shorter than %d characters", name, env, MIN_KEY_LENGTH)
            continue
        clients.append(ApiClient(name, role, key))
    return clients


class _Registry:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.path: str | None = None
        self.mtime: float | None = None
        self.clients: list[ApiClient] = []

    def load(self) -> list[ApiClient]:
        path = get_settings().api_clients_file
        try:
            mtime = Path(path).stat().st_mtime
        except OSError:
            return []
        with self.lock:
            if path != self.path or mtime != self.mtime:
                self.clients = parse_clients(Path(path).read_text(encoding="utf-8"))
                self.path, self.mtime = path, mtime
            return self.clients


_REGISTRY = _Registry()


def user_for_key(key: str) -> User | None:
    """The API client user for a key, or None."""
    for client in _REGISTRY.load():
        if hmac.compare_digest(client.key.encode(), key.encode()):
            return User(
                username=f"api:{client.name}",
                name=client.name,
                roles=frozenset(ROLE_ORDER[: ROLE_ORDER.index(client.role) + 1]),
                source="api-key",
            )
    return None
