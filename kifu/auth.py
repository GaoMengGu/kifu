"""Access-key authentication (CLIProxyAPI / Magpie style).

Replaces browser-native HTTP Basic Auth popups with a dedicated management-key login flow:
  - Primary secret: KIFU_AUTH_KEY (or KIFU_MANAGEMENT_KEY), with seamless fallback to legacy KIFU_AUTH_PASSWORD.
  - Optional ingest secret: KIFU_INGEST_KEY for remote Agent/Skill push endpoints (defaults to the management key).
  - Accepted credentials on protected API routes:
      1. Authorization: Bearer <key>
      2. X-Management-Key / X-API-Key / X-Kifu-Key: <key>
      3. Signed HttpOnly cookie `kifu_session` issued by POST /api/auth/login
      4. Legacy Authorization: Basic (accepted for old scripts, never prompted via WWW-Authenticate)
"""
from __future__ import annotations

import base64
import collections
import hashlib
import hmac
import os
import secrets
import threading
import time

SESSION_COOKIE = "kifu_session"
SESSION_TTL_REMEMBER = 30 * 86400
SESSION_TTL_EPHEMERAL = 12 * 3600

# Paths reachable before login: the SPA shell itself holds no data; login/status/health bootstrap the UI.
PUBLIC_PATHS = {"/", "/api/health", "/api/auth/status", "/api/auth/login", "/api/auth/logout"}

_FAIL_WINDOW = 300
_MAX_FAILS = 10
_fail_log: dict[str, collections.deque[float]] = {}
_fail_lock = threading.Lock()


def management_key() -> str:
    """The configured management key, or '' when auth is disabled (local-only mode)."""
    for var in ("KIFU_AUTH_KEY", "KIFU_MANAGEMENT_KEY", "KIFU_AUTH_PASSWORD"):
        val = (os.environ.get(var) or "").strip()
        if val:
            return val
    return ""


def ingest_key() -> str:
    """Key accepted on /api/ingest/* routes; falls back to management_key()."""
    return (os.environ.get("KIFU_INGEST_KEY") or "").strip() or management_key()


def auth_required() -> bool:
    return bool(management_key())


def _sign(exp: int, key: str) -> str:
    sig = hmac.new(key.encode(), f"kifu-session:{exp}".encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def issue_session_token(remember: bool = True) -> tuple[str, int]:
    key = management_key()
    ttl = SESSION_TTL_REMEMBER if remember else SESSION_TTL_EPHEMERAL
    exp = int(time.time()) + ttl
    return _sign(exp, key), ttl


def verify_session_token(token: str | None) -> bool:
    key = management_key()
    if not key or not token or "." not in token:
        return False
    exp_s, _, _ = token.partition(".")
    if not exp_s.isdigit():
        return False
    exp = int(exp_s)
    if exp < int(time.time()):
        return False
    expected = _sign(exp, key)
    return secrets.compare_digest(token.encode(), expected.encode())


def verify_key(candidate: str | None, *, allow_ingest: bool = False) -> bool:
    if not candidate:
        return False
    mkey = management_key()
    if mkey and secrets.compare_digest(candidate.encode(), mkey.encode()):
        return True
    if allow_ingest:
        ikey = ingest_key()
        if ikey and secrets.compare_digest(candidate.encode(), ikey.encode()):
            return True
    return False


def _extract_basic(auth_header: str) -> tuple[str, str] | None:
    if not auth_header.lower().startswith("basic "):
        return None
    try:
        raw = base64.b64decode(auth_header[6:].strip()).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    if ":" not in raw:
        return None
    user, _, pwd = raw.partition(":")
    return user, pwd


def is_authenticated(request, *, allow_ingest: bool = False) -> bool:
    if not auth_required():
        return True
    headers = request.headers
    auth = headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        if verify_key(auth[7:].strip(), allow_ingest=allow_ingest):
            return True
    for header in ("x-management-key", "x-api-key", "x-kifu-key"):
        val = headers.get(header)
        if val and verify_key(val.strip(), allow_ingest=allow_ingest):
            return True
    if verify_session_token(request.cookies.get(SESSION_COOKIE)):
        return True
    basic = _extract_basic(auth)
    if basic is not None:
        user, pwd = basic
        expected_user = os.environ.get("KIFU_AUTH_USER", "kifu")
        if secrets.compare_digest(user.encode(), expected_user.encode()) and verify_key(pwd, allow_ingest=allow_ingest):
            return True
    return False


def client_ip(request) -> str:
    return (request.client.host if getattr(request, "client", None) else "") or "unknown"


def rate_limited(ip: str) -> bool:
    now = time.time()
    with _fail_lock:
        q = _fail_log.get(ip)
        if not q:
            return False
        while q and now - q[0] > _FAIL_WINDOW:
            q.popleft()
        return len(q) >= _MAX_FAILS


def record_failure(ip: str) -> None:
    now = time.time()
    with _fail_lock:
        q = _fail_log.setdefault(ip, collections.deque())
        while q and now - q[0] > _FAIL_WINDOW:
            q.popleft()
        q.append(now)


def clear_failures(ip: str) -> None:
    with _fail_lock:
        _fail_log.pop(ip, None)


def reset_rate_limits() -> None:
    with _fail_lock:
        _fail_log.clear()
