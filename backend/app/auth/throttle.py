"""Protection against password guessing: after LOGIN_MAX_FAILURES wrong passwords for a username,
it is locked for LOGIN_LOCK_MINUTES (counted per username, shared by all API processes in Redis).

If Redis is unreachable, a per-process counter is used instead. Locking here happens before the
directory is asked, so it also keeps the AD account itself from being locked out by guessing.
"""

from __future__ import annotations

import logging
import threading
import time
from functools import lru_cache

import redis

from app.config import get_settings

LOG = logging.getLogger(__name__)
PREFIX = "sic:login-failures:"


@lru_cache
def _redis() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url, socket_timeout=2, socket_connect_timeout=2)


_local: dict[str, tuple[int, float]] = {}
_local_lock = threading.Lock()


def _window_s() -> int:
    return get_settings().login_lock_minutes * 60


def failures(username: str) -> int:
    try:
        value = _redis().get(PREFIX + username)
        return int(value or 0)
    except redis.RedisError:
        with _local_lock:
            count, until = _local.get(username, (0, 0.0))
            return count if until > time.time() else 0


def is_locked(username: str) -> bool:
    return failures(username) >= get_settings().login_max_failures


def record_failure(username: str) -> None:
    try:
        pipe = _redis().pipeline()
        pipe.incr(PREFIX + username)
        pipe.expire(PREFIX + username, _window_s())
        pipe.execute()
    except redis.RedisError as exc:
        LOG.warning("Login throttling falls back to this process (Redis: %s)", exc)
        with _local_lock:
            count, until = _local.get(username, (0, 0.0))
            count = count + 1 if until > time.time() else 1
            _local[username] = (count, time.time() + _window_s())


def reset(username: str) -> None:
    try:
        _redis().delete(PREFIX + username)
    except redis.RedisError:
        pass
    with _local_lock:
        _local.pop(username, None)
