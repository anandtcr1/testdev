"""/api/v1/events – permanent event history (catch-up) and message-broker status."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

import redis
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import require_role
from app.auth.user import User
from app.config import get_settings
from app.db import get_session
from app.events.outbox import EVENT_TYPES
from app.events.publisher import stream_key
from app.events.subscribers import SubscriberConfigError, load_subscribers
from app.models import Event
from app.schemas.common import CamelModel

router = APIRouter(prefix="/events", tags=["events"])
SessionDep = Annotated[Session, Depends(get_session)]


class EventOut(CamelModel):
    seq: int
    event_id: uuid.UUID
    type: str
    image_id: uuid.UUID
    occurred_at: datetime
    data: dict[str, Any]


class EventPage(CamelModel):
    items: list[EventOut]
    next_after: int | None  # pass as ?after= to get the following page; null when caught up


class SubscriberStatus(CamelModel):
    name: str
    events: list[str]
    stream: str
    retained: int | None  # messages in its stream
    pending: int | None  # delivered to the group but not acknowledged
    lag: int | None  # not yet delivered to the group
    last_delivered_id: str | None


class EventBusStatus(CamelModel):
    broker_reachable: bool
    publisher_alive: bool
    publisher_heartbeat_at: str | None
    unpublished: int
    retention_days: int
    subscribers: list[SubscriberStatus]
    config_error: str | None = None


@router.get("", response_model=EventPage, summary="Event history, oldest first (catch-up feed)")
def list_events(
    session: SessionDep,
    after: Annotated[int, Query(ge=0, description="Return events with seq greater than this")] = 0,
    type: Annotated[list[str] | None, Query(description=f"Filter by type: {', '.join(EVENT_TYPES)}")] = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> EventPage:
    query = select(Event).where(Event.seq > after)
    if type:
        query = query.where(Event.type.in_(type))
    rows = session.scalars(query.order_by(Event.seq).limit(limit)).all()
    items = [
        EventOut(seq=e.seq, event_id=e.event_id, type=e.type, image_id=e.image_id, occurred_at=e.occurred_at, data=e.payload)
        for e in rows
    ]
    return EventPage(items=items, next_after=rows[-1].seq if len(rows) == limit else None)


@router.get("/status", response_model=EventBusStatus, summary="Broker, publisher and per-subscriber status (admin)")
def event_bus_status(session: SessionDep, _user: Annotated[User, Depends(require_role("admin"))]) -> EventBusStatus:
    s = get_settings()
    unpublished = session.scalar(select(func.count()).select_from(Event).where(Event.published_at.is_(None))) or 0
    config_error = None
    try:
        subscribers = load_subscribers(Path(s.subscribers_file))
    except SubscriberConfigError as exc:
        subscribers, config_error = [], str(exc)
    broker = redis.Redis.from_url(s.eventbus_url, socket_connect_timeout=2, socket_timeout=3, decode_responses=True)
    result = EventBusStatus(
        broker_reachable=False, publisher_alive=False, publisher_heartbeat_at=None, unpublished=unpublished,
        retention_days=s.event_retention_days, subscribers=[], config_error=config_error,
    )
    try:
        heartbeat = broker.get(f"{s.event_stream_prefix}_publisher")
        result.broker_reachable = True
    except redis.RedisError:
        heartbeat = None
    if heartbeat:
        result.publisher_alive = True
        result.publisher_heartbeat_at = json.loads(heartbeat).get("at")
    for sub in subscribers:
        key = stream_key(s.event_stream_prefix, sub.name)
        entry = SubscriberStatus(name=sub.name, events=sorted(sub.events), stream=key, retained=None, pending=None,
                                 lag=None, last_delivered_id=None)
        if result.broker_reachable:
            try:
                entry.retained = broker.xlen(key)
                for group in broker.xinfo_groups(key):
                    if group["name"] == sub.name:
                        entry.pending = group.get("pending")
                        entry.lag = group.get("lag")
                        entry.last_delivered_id = group.get("last-delivered-id")
            except redis.ResponseError:
                pass  # stream not created yet (publisher not started)
        result.subscribers.append(entry)
    return result


@router.get("/{seq}", response_model=EventOut, summary="One event by its sequence number")
def get_event(seq: int, session: SessionDep) -> EventOut:
    e = session.get(Event, seq)
    if e is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event not found")
    return EventOut(seq=e.seq, event_id=e.event_id, type=e.type, image_id=e.image_id, occurred_at=e.occurred_at, data=e.payload)
