"""The subscriber config file (default /config/subscribers.toml, from config/ in the repository).

    [[subscriber]]
    name = "world-map"                      # letters, digits, - and _
    events = ["image.detected", "image.located"]   # or ["*"]
    history = "all"                         # "all": start with the retained history; "new": from now on
    password_env = "SUBSCRIBER_WORLD_MAP_PASSWORD" # env var holding its broker password (optional)

Each subscriber gets its own Redis stream, `<EVENT_STREAM_PREFIX><name>`, with a consumer group
named after it, and (if password_env is set) a broker user that can only read that stream.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from app.events.outbox import EVENT_TYPES

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,62}$")


class SubscriberConfigError(ValueError):
    """The subscriber file is invalid."""


@dataclass(frozen=True)
class Subscriber:
    name: str
    events: frozenset[str]
    history: str = "all"  # "all" | "new"
    password_env: str | None = None

    def wants(self, event_type: str) -> bool:
        return event_type in self.events


def parse_subscribers(text: str) -> list[Subscriber]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise SubscriberConfigError(f"invalid TOML: {exc}") from exc
    result: list[Subscriber] = []
    for i, entry in enumerate(data.get("subscriber", []), start=1):
        name = str(entry.get("name", ""))
        if not NAME_RE.match(name):
            raise SubscriberConfigError(f"subscriber #{i}: invalid name {name!r}")
        if any(s.name == name for s in result):
            raise SubscriberConfigError(f"subscriber {name!r} is listed twice")
        events = [str(e) for e in entry.get("events", ["*"])]
        if "*" in events:
            events = list(EVENT_TYPES)
        unknown = set(events) - set(EVENT_TYPES)
        if unknown or not events:
            raise SubscriberConfigError(
                f"subscriber {name!r}: unknown events {sorted(unknown)}; use {list(EVENT_TYPES)} or '*'"
            )
        history = str(entry.get("history", "all"))
        if history not in ("all", "new"):
            raise SubscriberConfigError(f"subscriber {name!r}: history must be 'all' or 'new'")
        password_env = entry.get("password_env")
        result.append(Subscriber(name, frozenset(events), history, str(password_env) if password_env else None))
    return result


def load_subscribers(path: Path) -> list[Subscriber]:
    """Subscribers from the file; an absent file means no subscribers."""
    if not path.is_file():
        return []
    return parse_subscribers(path.read_text(encoding="utf-8"))
