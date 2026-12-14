"""Zero-dependency single-user OAuth 2.1 + PKCE (S256) + Dynamic Client Registration (DCR).

Enables remote MCP clients (Google Gemini Web & Windows Desktop, Claude.ai Remote MCP, etc.)
to discover, register, authorize with Kifu's management key (`KIFU_AUTH_KEY`), and obtain
short-lived HMAC-signed Bearer tokens without adding any external OAuth/JWT dependency.
"""
from __future__ import annotations

import base64
import collections
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import threading
import time
import urllib.parse

from . import auth

ACCESS_TOKEN_TTL = 3600
REFRESH_TOKEN_TTL = 30 * 86400
AUTH_CODE_TTL = 300
MAX_CLIENTS = 200
MAX_CODES = 256
_DCR_WINDOW = 300
_DCR_MAX_PER_IP = 20
_TOKEN_PREFIX = "kifu_oa1"

_code_lock = threading.Lock()
_auth_codes: collections.OrderedDict[str, dict] = collections.OrderedDict()

_dcr_lock = threading.Lock()
_dcr_log: collections.OrderedDict[str, collections.deque[float]] = collections.OrderedDict()


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode(text + pad)


def _now_iso() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _is_internal_host(hostname: str) -> bool:
    if not hostname or hostname in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        addr = ipaddress.ip_address(hostname)
        return addr.is_loopback or addr.is_private or addr.is_link_local or addr in ipaddress.ip_network("100.64.0.0/10")
    except ValueError:
        return False


def public_origin(request) -> str:
    """Resolve the external origin (scheme + host[:port]) for OAuth metadata & resource URIs.

    Prefers `X-Forwarded-Host` over `Host`. If `KIFU_PUBLIC_URL` is configured, apply it when its
    hostname matches the incoming host (e.g. a reverse proxy that drops a non-standard port) or when
    the request arrived with an internal/private Host (e.g. a proxy that rewrites Host to backend IP);
    otherwise honor the incoming host + X-Forwarded-Proto so multiple public domains work simultaneously.
    """
    scheme = "https" if auth.is_https(request) else (getattr(getattr(request, "url", None), "scheme", "") or "http")
    xf_host = (request.headers.get("x-forwarded-host") or "").split(",", 1)[0].strip()
    host = (xf_host or request.headers.get("host") or getattr(getattr(request, "url", None), "netloc", "") or "127.0.0.1").strip()
    override = (os.environ.get("KIFU_PUBLIC_URL") or "").strip().rstrip("/")
    if override:
        req_hn = (urllib.parse.urlsplit(f"//{host}").hostname or "").lower()
        ov_hn = (urllib.parse.urlsplit(override).hostname or "").lower()
        if _is_internal_host(req_hn) or req_hn == ov_hn:
            return override
    return f"{scheme}://{host}".rstrip("/")


def validate_redirect_uri(uri: str) -> bool:
    """Allow https:// URIs and loopback http:// URIs (RFC 8252 / OAuth 2.1); forbid fragments/userinfo."""
    if not isinstance(uri, str) or not uri or len(uri) > 2048:
        return False
    if any(ch.isspace() or ord(ch) < 32 for ch in uri):
        return False
    try:
        parsed = urllib.parse.urlsplit(uri)
    except ValueError:
        return False
    if parsed.fragment or parsed.username or parsed.password or not parsed.hostname:
        return False
    scheme = (parsed.scheme or "").lower()
    if scheme == "https":
        return True
    if scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1"):
        return True
    return False


def dcr_rate_limited(ip: str) -> bool:
    now = time.time()
    with _dcr_lock:
        q = _dcr_log.get(ip)
        if not q:
            return False
        while q and now - q[0] > _DCR_WINDOW:
            q.popleft()
        if not q:
            _dcr_log.pop(ip, None)
            return False
        return len(q) >= _DCR_MAX_PER_IP


def record_dcr(ip: str) -> None:
    now = time.time()
    with _dcr_lock:
        q = _dcr_log.get(ip)
        if q is None:
            q = collections.deque()
            _dcr_log[ip] = q
        else:
            _dcr_log.move_to_end(ip)
        while q and now - q[0] > _DCR_WINDOW:
            q.popleft()
        q.append(now)
        while len(_dcr_log) > 1024:
            old_ip, _ = next(iter(_dcr_log.items()))
            if old_ip == ip:
                break
            _dcr_log.pop(old_ip, None)


def register_client(con, client_name: str, redirect_uris: list[str], *,
                    token_endpoint_auth_method: str = "none") -> dict:
    """RFC 7591 Dynamic Client Registration persisted in SQLite `oauth_clients`."""
    if not isinstance(redirect_uris, list) or not redirect_uris or len(redirect_uris) > 10:
        raise ValueError("redirect_uris must be a non-empty list of up to 10 valid URIs")
    cleaned_uris: list[str] = []
    for uri in redirect_uris:
        if not validate_redirect_uri(uri):
            raise ValueError(f"invalid redirect_uri: {uri!r}")
        if uri not in cleaned_uris:
            cleaned_uris.append(uri)

    method = (token_endpoint_auth_method or "none").strip()
    if method not in ("none", "client_secret_post", "client_secret_basic"):
        method = "none"

    name = (client_name or "MCP Client").strip()[:120] or "MCP Client"
    client_id = "kifu_" + secrets.token_urlsafe(18)
    client_secret = ("kifu_cs_" + secrets.token_urlsafe(24)) if method != "none" else ""
    now_iso = _now_iso()

    with con:
        con.execute(
            "INSERT INTO oauth_clients(client_id, client_secret, client_name, redirect_uris, created) VALUES (?,?,?,?,?)",
            (client_id, client_secret, name, json.dumps(cleaned_uris), now_iso),
        )
        # Keep the table bounded to prevent unbounded growth from repeated dynamic registrations.
        con.execute(
            """DELETE FROM oauth_clients WHERE client_id NOT IN (
                   SELECT client_id FROM oauth_clients ORDER BY created DESC LIMIT ?
               )""",
            (MAX_CLIENTS,),
        )

    out = {
        "client_id": client_id,
        "client_name": name,
        "redirect_uris": cleaned_uris,
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": method,
        "client_id_issued_at": int(time.time()),
    }
    if client_secret:
        out["client_secret"] = client_secret
        out["client_secret_expires_at"] = 0
    return out


def get_client(con, client_id: str | None) -> dict | None:
    """Resolve an OAuth client from static env config or SQLite `oauth_clients`."""
    cid = (client_id or "").strip()
    if not cid:
        return None
    static_id = (os.environ.get("KIFU_OAUTH_CLIENT_ID") or "").strip()
    if static_id and secrets.compare_digest(cid.encode(), static_id.encode()):
        raw_uris = (os.environ.get("KIFU_OAUTH_REDIRECT_URIS") or "").strip()
        uris = [u.strip() for u in raw_uris.split(",") if u.strip()] if raw_uris else []
        return {
            "client_id": static_id,
            "client_secret": (os.environ.get("KIFU_OAUTH_CLIENT_SECRET") or "").strip(),
            "client_name": "Configured MCP Client",
            "redirect_uris": uris,
            "static": True,
        }
    row = con.execute(
        "SELECT client_id, client_secret, client_name, redirect_uris, created FROM oauth_clients WHERE client_id=?",
        (cid,),
    ).fetchone()
    if not row:
        return None
    try:
        uris = json.loads(row["redirect_uris"] or "[]")
    except ValueError:
        uris = []
    return {
        "client_id": row["client_id"],
        "client_secret": row["client_secret"] or "",
        "client_name": row["client_name"] or "MCP Client",
        "redirect_uris": uris,
        "static": False,
    }


def redirect_uri_allowed(client: dict, redirect_uri: str) -> bool:
    if not validate_redirect_uri(redirect_uri):
        return False
    registered = client.get("redirect_uris") or []
    if registered:
        return redirect_uri in registered
    # Static env client without explicit KIFU_OAUTH_REDIRECT_URIS allows any validated redirect URI.
    return bool(client.get("static"))


def verify_client_secret(client: dict, provided_secret: str | None) -> bool:
    expected = client.get("client_secret") or ""
    if not expected:
        return True
    if not provided_secret:
        return False
    return secrets.compare_digest(provided_secret.encode(), expected.encode())


def normalize_source_label(raw: str | None) -> str:
    """Clean an optional device/account label bound into OAuth tokens or MCP query params."""
    s = " ".join(str(raw or "").split()).strip()
    if not s:
        return ""
    cleaned = "".join(ch for ch in s if ord(ch) >= 32 and ch not in "<>\"'\\")
    return cleaned[:48].strip()


def issue_auth_code(client_id: str, redirect_uri: str, code_challenge: str,
                    *, resource: str = "", scope: str = "mcp", source_label: str = "") -> str:
    """Issue a short-lived single-use authorization code bound to PKCE challenge & redirect URI."""
    now = time.time()
    code = secrets.token_urlsafe(32)
    with _code_lock:
        expired = [k for k, v in _auth_codes.items() if v["exp"] <= now]
        for k in expired:
            _auth_codes.pop(k, None)
        _auth_codes[code] = {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_challenge": code_challenge,
            "resource": resource,
            "scope": scope or "mcp",
            "src": normalize_source_label(source_label),
            "exp": now + AUTH_CODE_TTL,
        }
        while len(_auth_codes) > MAX_CODES:
            _auth_codes.popitem(last=False)
    return code


def verify_pkce_s256(code_verifier: str, code_challenge: str) -> bool:
    if not code_verifier or not code_challenge or len(code_verifier) < 43 or len(code_verifier) > 128:
        return False
    try:
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    except UnicodeEncodeError:
        return False
    computed = _b64u_encode(digest)
    return secrets.compare_digest(computed.encode("ascii"), code_challenge.encode("ascii"))


def consume_auth_code(code: str, client_id: str, redirect_uri: str, code_verifier: str) -> dict:
    """Validate and atomically consume an authorization code with PKCE S256 verification."""
    if not code:
        raise ValueError("missing authorization code")
    with _code_lock:
        rec = _auth_codes.pop(code, None)
    if not rec or rec["exp"] <= time.time():
        raise ValueError("authorization code is invalid or expired")
    if rec["client_id"] != client_id:
        raise ValueError("client_id mismatch")
    if rec["redirect_uri"] != redirect_uri:
        raise ValueError("redirect_uri mismatch")
    if not verify_pkce_s256(code_verifier, rec["code_challenge"]):
        raise ValueError("invalid PKCE code_verifier")
    return rec


def _signing_key() -> bytes:
    mkey = auth.management_key()
    if not mkey:
        raise RuntimeError("KIFU_AUTH_KEY must be set to issue OAuth tokens")
    return f"kifu-oauth:{mkey}".encode()


def _sign_token(payload: dict) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body = _b64u_encode(raw)
    sig = _b64u_encode(hmac.new(_signing_key(), f"{_TOKEN_PREFIX}.{body}".encode("ascii"), hashlib.sha256).digest())
    return f"{_TOKEN_PREFIX}.{body}.{sig}"


def _verify_token(token: str | None, expected_type: str) -> dict | None:
    if not token or not auth.management_key():
        return None
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != _TOKEN_PREFIX:
        return None
    _, body, sig = parts
    expected_sig = _b64u_encode(
        hmac.new(_signing_key(), f"{_TOKEN_PREFIX}.{body}".encode("ascii"), hashlib.sha256).digest()
    )
    if not secrets.compare_digest(sig.encode("ascii"), expected_sig.encode("ascii")):
        return None
    try:
        payload = json.loads(_b64u_decode(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("typ") != expected_type:
        return None
    if payload.get("ep") != auth.current_epoch():
        return None
    exp = payload.get("exp")
    if not isinstance(exp, int) or exp < int(time.time()):
        return None
    return payload


def _audience_matches(aud: str, expected_resource: str) -> bool:
    a = (aud or "").split("?", 1)[0].strip().rstrip("/")
    e = (expected_resource or "").split("?", 1)[0].strip().rstrip("/")
    if not a or not e:
        return True
    return a == e or e.startswith(a + "/") or a.startswith(e + "/")


def issue_tokens(client_id: str, *, resource: str = "", scope: str = "mcp", source_label: str = "") -> dict:
    """Issue a signed OAuth 2.1 access token + refresh token pair."""
    now = int(time.time())
    epoch = auth.current_epoch()
    base = {
        "cid": client_id,
        "aud": resource,
        "scp": scope or "mcp",
        "ep": epoch,
        "iat": now,
    }
    clean_src = normalize_source_label(source_label)
    if clean_src:
        base["src"] = clean_src
    access = _sign_token({**base, "typ": "at", "exp": now + ACCESS_TOKEN_TTL, "jti": secrets.token_hex(6)})
    refresh = _sign_token({**base, "typ": "rt", "exp": now + REFRESH_TOKEN_TTL, "jti": secrets.token_hex(6)})
    return {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": ACCESS_TOKEN_TTL,
        "refresh_token": refresh,
        "scope": scope or "mcp",
    }


def verify_access_token(token: str | None, *, expected_resource: str | None = None) -> dict | None:
    payload = _verify_token(token, "at")
    if payload is None:
        return None
    if expected_resource and not _audience_matches(payload.get("aud") or "", expected_resource):
        return None
    return payload


def verify_refresh_token(token: str | None, *, client_id: str | None = None) -> dict | None:
    payload = _verify_token(token, "rt")
    if payload is None:
        return None
    if client_id and payload.get("cid") != client_id:
        return None
    return payload


def reset_state() -> None:
    """Clear in-memory auth codes and DCR rate-limit state (used in tests)."""
    with _code_lock:
        _auth_codes.clear()
    with _dcr_lock:
        _dcr_log.clear()
