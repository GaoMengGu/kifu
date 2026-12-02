"""Access-key authentication for the web UI and API.

Replaces browser-native HTTP Basic Auth popups with a dedicated management-key login flow:
  - Primary secret: KIFU_AUTH_KEY (or KIFU_MANAGEMENT_KEY).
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
import ipaddress
import os
import secrets
import threading
import time

SESSION_COOKIE = "kifu_session"
SESSION_TTL_REMEMBER = 30 * 86400
SESSION_TTL_EPHEMERAL = 12 * 3600

# Paths reachable before login: the SPA shell, hashed static assets, OAuth discovery/flows, and /mcp (which sends its own RFC 9728 401 challenge).
PUBLIC_PATHS = {
    "/",
    "/api/health",
    "/api/auth/status",
    "/api/auth/login",
    "/api/auth/logout",
    "/mcp",
    "/oauth/register",
    "/oauth/authorize",
    "/oauth/token",
}


def is_public_path(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith("/assets/") or path.startswith("/.well-known/")

_FAIL_WINDOW = 300
_MAX_FAILS = 10
_MAX_TRACKED_IPS = 4096
_fail_log: collections.OrderedDict[str, collections.deque[float]] = collections.OrderedDict()
_fail_lock = threading.Lock()

_session_lock = threading.Lock()
_session_epoch = "1"
_revoked_tokens: collections.OrderedDict[str, int] = collections.OrderedDict()
_MAX_REVOKED = 512


def management_key() -> str:
    """The configured management key, or '' when auth is disabled (local-only mode)."""
    for var in ("KIFU_AUTH_KEY", "KIFU_MANAGEMENT_KEY"):
        val = (os.environ.get(var) or "").strip()
        if val:
            return val
    return ""


def ingest_key() -> str:
    """Key accepted on /api/ingest/* routes; falls back to management_key()."""
    return (os.environ.get("KIFU_INGEST_KEY") or "").strip() or management_key()


def auth_required() -> bool:
    return bool(management_key())


def _sign(exp: int, key: str, nonce: str = "", epoch: str = "1") -> str:
    if nonce or epoch != "1":
        msg = f"kifu-session:{epoch}:{exp}:{nonce}".encode()
        sig = hmac.new(key.encode(), msg, hashlib.sha256).hexdigest()
        return f"{exp}.{nonce}.{sig}"
    sig = hmac.new(key.encode(), f"kifu-session:{exp}".encode(), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def current_epoch() -> str:
    """Current session/token revocation epoch (bumped on revoke_all)."""
    with _session_lock:
        return _session_epoch


def issue_session_token(remember: bool = True) -> tuple[str, int]:
    key = management_key()
    ttl = SESSION_TTL_REMEMBER if remember else SESSION_TTL_EPHEMERAL
    exp = int(time.time()) + ttl
    nonce = secrets.token_hex(6)
    with _session_lock:
        epoch = _session_epoch
    return _sign(exp, key, nonce=nonce, epoch=epoch), ttl


def verify_session_token(token: str | None) -> bool:
    key = management_key()
    if not key or not token or "." not in token:
        return False
    now = int(time.time())
    with _session_lock:
        while _revoked_tokens:
            first_tok, first_exp = next(iter(_revoked_tokens.items()))
            if first_exp >= now:
                break
            _revoked_tokens.pop(first_tok, None)
        if token in _revoked_tokens:
            return False
        epoch = _session_epoch
    parts = token.split(".")
    if len(parts) == 3:
        exp_s, nonce, _ = parts
        if not exp_s.isdigit() or not nonce:
            return False
        exp = int(exp_s)
        if exp < now:
            return False
        expected = _sign(exp, key, nonce=nonce, epoch=epoch)
        return secrets.compare_digest(token.encode(), expected.encode())
    if len(parts) == 2 and epoch == "1":
        exp_s, _ = parts
        if not exp_s.isdigit():
            return False
        exp = int(exp_s)
        if exp < now:
            return False
        expected = _sign(exp, key)
        return secrets.compare_digest(token.encode(), expected.encode())
    return False


def revoke_session_token(token: str | None, *, revoke_all: bool = False) -> None:
    """Invalidate a single session cookie token, or rotate epoch to invalidate all issued cookies."""
    global _session_epoch
    now = int(time.time())
    with _session_lock:
        if revoke_all:
            _session_epoch = str(int(_session_epoch) + 1) if _session_epoch.isdigit() else secrets.token_hex(4)
            _revoked_tokens.clear()
            return
        if token and "." in token:
            exp_s = token.split(".", 1)[0]
            exp = int(exp_s) if exp_s.isdigit() else now + SESSION_TTL_REMEMBER
            if exp >= now:
                _revoked_tokens[token] = exp
                _revoked_tokens.move_to_end(token)
                while len(_revoked_tokens) > _MAX_REVOKED:
                    _revoked_tokens.popitem(last=False)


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


def has_credentials(request) -> bool:
    """Whether the request actually presented a credential (header or session cookie)."""
    headers = request.headers
    if headers.get("authorization"):
        return True
    for header in ("x-management-key", "x-api-key", "x-kifu-key"):
        if headers.get(header):
            return True
    return bool(request.cookies.get(SESSION_COOKIE))


def is_https(request) -> bool:
    if getattr(getattr(request, "url", None), "scheme", "") == "https":
        return True
    proto = (request.headers.get("x-forwarded-proto") or "").split(",", 1)[0].strip().lower()
    return proto == "https"


def _is_trusted_proxy(host: str) -> bool:
    if host in ("127.0.0.1", "::1", "localhost", "testclient"):
        return True
    try:
        addr = ipaddress.ip_address(host)
        return addr.is_loopback or addr.is_private
    except ValueError:
        return False


def client_ip(request) -> str:
    direct = (request.client.host if getattr(request, "client", None) else "") or ""
    if _is_trusted_proxy(direct):
        xff = (request.headers.get("x-forwarded-for") or "").split(",", 1)[0].strip()
        if xff:
            return xff
        real_ip = (request.headers.get("x-real-ip") or "").strip()
        if real_ip:
            return real_ip
    return direct or "unknown"


def rate_limited(ip: str) -> bool:
    now = time.time()
    with _fail_lock:
        q = _fail_log.get(ip)
        if not q:
            return False
        while q and now - q[0] > _FAIL_WINDOW:
            q.popleft()
        if not q:
            _fail_log.pop(ip, None)
            return False
        return len(q) >= _MAX_FAILS


def record_failure(ip: str) -> None:
    now = time.time()
    with _fail_lock:
        q = _fail_log.get(ip)
        if q is None:
            q = collections.deque()
            _fail_log[ip] = q
        else:
            _fail_log.move_to_end(ip)
        while q and now - q[0] > _FAIL_WINDOW:
            q.popleft()
        q.append(now)
        while len(_fail_log) > _MAX_TRACKED_IPS:
            old_ip, old_q = next(iter(_fail_log.items()))
            if old_ip == ip:
                break
            _fail_log.pop(old_ip, None)


def clear_failures(ip: str) -> None:
    with _fail_lock:
        _fail_log.pop(ip, None)


def reset_rate_limits() -> None:
    global _session_epoch
    with _fail_lock:
        _fail_log.clear()
    with _session_lock:
        _revoked_tokens.clear()
        _session_epoch = "1"
