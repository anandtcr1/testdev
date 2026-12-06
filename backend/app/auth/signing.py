"""Signed links for previews and downloads.

`<img src>` and download links cannot carry an Authorization header, so the API returns
`previewUrl`/`fileUrl` with `exp` and `sig` query parameters: an HMAC-SHA256 (SECRET_KEY) of
the exact path and expiry. A signature is only valid for that path. Expiry is rounded up to whole
periods, so a link stays the same for at least one period and the browser can cache the image.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import time

from app.config import get_settings

PERIOD_S = 3600  # links are valid for 1-2 hours


def _signature(path: str, exp: int, key: str) -> str:
    mac = hmac.new(key.encode(), f"{path}|{exp}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac[:24]).decode().rstrip("=")


def signed_path(path: str, now: float | None = None) -> str:
    """`path?exp=..&sig=..` when authentication is on, else the plain path."""
    s = get_settings()
    if not s.auth_enabled:
        return path
    exp = (int((now or time.time()) // PERIOD_S) + 2) * PERIOD_S
    sep = "&" if "?" in path else "?"
    return f"{path}{sep}exp={exp}&sig={_signature(path.split('?')[0], exp, s.secret_key)}"


def verify_signature(path: str, exp: str | None, sig: str | None, now: float | None = None) -> bool:
    if not exp or not sig or not exp.isdigit():
        return False
    if int(exp) < (now or time.time()):
        return False
    expected = _signature(path, int(exp), get_settings().secret_key)
    return hmac.compare_digest(expected, sig)
