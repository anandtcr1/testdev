"""Publisher service: copies events from the database outbox to the message broker.

Broker: Redis Streams on the dedicated, persistent `eventbus` Redis. Each subscriber in the
config file gets:

* its own stream `<EVENT_STREAM_PREFIX><name>` holding only the event types it asked for,
  trimmed to EVENT_RETENTION_DAYS (that is the replayable history),
* a consumer group named after it (created at the start of the stream), so it can read with
  XREADGROUP, acknowledge with XACK, and resume where it stopped after a restart,
* optionally a broker user (`name` / the password in `password_env`) allowed to read only its
  own stream.

Delivery is at-least-once: if the publisher stops between XADD and marking the row published,
the event is sent again on restart. Subscribers de-duplicate on `eventId`.

Loop: every EVENT_POLL_SECONDS publish unpublished rows (in `seq` order). Re-apply the
subscriber config when the file changes, every SYNC_INTERVAL_S (to recover from a broker restart,
which loses runtime ACL users), and after any broker error. Trim streams every TRIM_INTERVAL_S.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import redis
from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.events.subscribers import Subscriber, SubscriberConfigError, load_subscribers
from app.models import Event

LOG = logging.getLogger(__name__)

BATCH = 200
SYNC_INTERVAL_S = 60
TRIM_INTERVAL_S = 3600
HEARTBEAT_TTL_S = 120
# What a subscriber's broker user may do: connect, read and acknowledge its stream, manage its groups.
SUBSCRIBER_COMMANDS = (
    "-@all", "+@connection", "+xread", "+xreadgroup", "+xack", "+xpending", "+xclaim", "+xautoclaim",
    "+xinfo", "+xrange", "+xrevrange", "+xlen", "+xgroup|create", "+xgroup|createconsumer",
    "+xgroup|delconsumer", "+xgroup|setid",
)


def stream_key(prefix: str, name: str) -> str:
    return f"{prefix}{name}"


def stream_fields(event: Event) -> dict[str, str]:
    """The message as stored in the stream: flat string fields, the image result as JSON in `data`."""
    return {
        "eventId": str(event.event_id),
        "type": event.type,
        "seq": str(event.seq),
        "imageId": str(event.image_id),
        "occurredAt": event.occurred_at.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "data": json.dumps(event.payload, separators=(",", ":")),
    }


class EventPublisher:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        broker: redis.Redis,
        subscribers_file: Path,
        *,
        prefix: str = "sic:events:",
        retention_days: int = 30,
        poll_seconds: float = 0.5,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.session_factory = session_factory
        self.broker = broker
        self.subscribers_file = subscribers_file
        self.prefix = prefix
        self.retention = timedelta(days=retention_days)
        self.poll_seconds = poll_seconds
        self.clock = clock
        self.subscribers: list[Subscriber] = []
        self._config_mtime: float | None = None
        self._last_sync = 0.0
        self._last_trim = 0.0

    # ------------------------------------------------------------------ keys

    @property
    def meta_key(self) -> str:
        # names must start with a letter or digit, so "_..." keys never clash with a subscriber
        return f"{self.prefix}_subscribers"

    @property
    def heartbeat_key(self) -> str:
        return f"{self.prefix}_publisher"

    def _cutoff_id(self) -> str:
        return f"{int((self.clock() - self.retention.total_seconds()) * 1000)}-0"

    # ------------------------------------------------------------------ subscriber sync

    def _config_changed(self) -> bool:
        try:
            mtime: float | None = self.subscribers_file.stat().st_mtime
        except OSError:
            mtime = None
        return mtime != self._config_mtime

    def sync(self) -> None:
        """Apply the config file: streams, groups and users for every subscriber; disable removed users."""
        try:
            self._config_mtime = self.subscribers_file.stat().st_mtime
        except OSError:
            self._config_mtime = None
        try:
            subscribers = load_subscribers(self.subscribers_file)
        except SubscriberConfigError as exc:
            LOG.error("Subscriber file %s is invalid, keeping the previous config: %s", self.subscribers_file, exc)
            self._last_sync = self.clock()
            return
        for sub in subscribers:
            self._ensure_subscriber(sub)
        configured = {s.name for s in subscribers}
        for raw in self.broker.hkeys(self.meta_key):
            name = raw.decode() if isinstance(raw, bytes) else str(raw)
            if name not in configured:
                self._disable_user(name)
        self.subscribers = subscribers
        self._last_sync = self.clock()
        LOG.info("Subscribers: %s", ", ".join(f"{s.name} {sorted(s.events)}" for s in subscribers) or "none")

    def _ensure_subscriber(self, sub: Subscriber) -> None:
        key = stream_key(self.prefix, sub.name)
        first_time = not self.broker.hexists(self.meta_key, sub.name)
        if first_time and sub.history == "all":
            count = self._backfill(sub)
            LOG.info("New subscriber %s: replayed %d retained event(s)", sub.name, count)
        try:
            self.broker.xgroup_create(key, sub.name, id="0", mkstream=True)
        except redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise
        if first_time:
            self.broker.hset(self.meta_key, sub.name, datetime.now(UTC).isoformat())
        self._apply_user(sub, key)

    def _backfill(self, sub: Subscriber) -> int:
        """Copy already-published events from the database history into a new subscriber's stream."""
        key = stream_key(self.prefix, sub.name)
        since = datetime.fromtimestamp(self.clock(), UTC) - self.retention
        count = 0
        with self.session_factory() as session:
            query = (
                select(Event)
                .where(Event.published_at.is_not(None), Event.occurred_at >= since, Event.type.in_(sub.events))
                .order_by(Event.seq)
                .execution_options(yield_per=500)
            )
            pipe = self.broker.pipeline(transaction=False)
            for event in session.scalars(query):
                pipe.xadd(key, stream_fields(event))  # type: ignore[arg-type]
                count += 1
                if count % 500 == 0:
                    pipe.execute()
            pipe.execute()
        return count

    def _apply_user(self, sub: Subscriber, key: str) -> None:
        if not sub.password_env:
            return
        password = os.environ.get(sub.password_env)
        if not password:
            LOG.warning("Subscriber %s: %s is not set; no broker user created", sub.name, sub.password_env)
            return
        self.broker.execute_command(
            "ACL", "SETUSER", sub.name, "reset", "on", f">{password}", f"~{key}", "resetchannels",
            *SUBSCRIBER_COMMANDS,
        )

    def _disable_user(self, name: str) -> None:
        """A subscriber removed from the file can no longer log in; its stream is kept until retention."""
        if name in (u.decode() if isinstance(u, bytes) else u for u in self.broker.execute_command("ACL", "USERS")):
            self.broker.execute_command("ACL", "SETUSER", name, "off")
            LOG.info("Subscriber %s removed from the config: broker user disabled", name)

    # ------------------------------------------------------------------ publishing

    def publish_pending(self) -> int:
        """Publish one batch of unpublished events, oldest first. Returns how many were handled."""
        with self.session_factory() as session:
            events = session.scalars(
                select(Event)
                .where(Event.published_at.is_(None))
                .order_by(Event.seq)
                .limit(BATCH)
                .with_for_update(skip_locked=True)
            ).all()
            if not events:
                return 0
            cutoff = self._cutoff_id()
            pipe = self.broker.pipeline(transaction=False)
            for event in events:
                fields = stream_fields(event)
                for sub in self.subscribers:
                    if sub.wants(event.type):
                        pipe.xadd(
                            stream_key(self.prefix, sub.name), fields,  # type: ignore[arg-type]
                            minid=cutoff, approximate=True,
                        )
            pipe.execute()
            session.execute(
                update(Event).where(Event.seq.in_([e.seq for e in events])).values(published_at=datetime.now(UTC))
            )
            session.commit()
            LOG.info("Published %d event(s) (up to seq %d)", len(events), events[-1].seq)
            return len(events)

    def trim(self) -> None:
        cutoff = self._cutoff_id()
        for sub in self.subscribers:
            self.broker.xtrim(stream_key(self.prefix, sub.name), minid=cutoff, approximate=True)
        self._last_trim = self.clock()

    def heartbeat(self) -> None:
        state = {"at": datetime.now(UTC).isoformat(), "subscribers": [s.name for s in self.subscribers]}
        self.broker.set(self.heartbeat_key, json.dumps(state), ex=HEARTBEAT_TTL_S)

    # ------------------------------------------------------------------ loop

    def tick(self) -> int:
        """One iteration: sync if due, publish a batch, trim and heartbeat if due."""
        now = self.clock()
        if self._config_changed() or now - self._last_sync >= SYNC_INTERVAL_S:
            self.sync()
            self.heartbeat()
        handled = self.publish_pending()
        if now - self._last_trim >= TRIM_INTERVAL_S:
            self.trim()
        return handled

    def run_forever(self, stop: threading.Event) -> None:
        delay = 1.0
        while not stop.is_set():
            try:
                handled = self.tick()
                delay = 1.0
                if handled < BATCH:
                    stop.wait(self.poll_seconds)
            except (redis.RedisError, OSError) as exc:
                LOG.warning("Broker unavailable (%s); retrying in %.0fs", exc, delay)
                self._last_sync = 0.0  # re-apply streams/users once it is back
                stop.wait(delay)
                delay = min(delay * 2, 30)
            except Exception:  # noqa: BLE001 - e.g. database restart; keep the service alive
                LOG.exception("Publisher error; retrying in %.0fs", delay)
                stop.wait(delay)
                delay = min(delay * 2, 30)
