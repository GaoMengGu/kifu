"""Streamable HTTP MCP endpoint (`/mcp`) for remote AI clients (Gemini, Claude, Cursor, Antigravity)."""
from __future__ import annotations

import json
import logging
import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from ... import auth, mcp, oauth

router = APIRouter()
logger = logging.getLogger("uvicorn.error")

MAX_MCP_BYTES = int(os.environ.get("KIFU_MAX_MCP_BYTES") or 4 * 1024 * 1024)


def _mcp_bearer_or_header_authenticated(request: Request, origin: str) -> tuple[bool, bool, str]:
    """Check non-cookie MCP credentials (OAuth Bearer token or direct management/ingest key).

    Returns (is_authenticated, presented_any_credential, bound_source_label). Cookies are intentionally ignored on `/mcp`.
    """
    headers = request.headers
    presented = False
    auth_header = (headers.get("authorization") or "").strip()
    if auth_header:
        presented = True
        if auth_header.lower().startswith("bearer "):
            token = auth_header[7:].strip()
            oa_payload = oauth.verify_access_token(token, expected_resource=f"{origin}/mcp")
            if oa_payload is not None:
                return True, True, oauth.normalize_source_label(oa_payload.get("src"))
            if auth.verify_key(token, allow_ingest=True):
                return True, True, ""
    for header in ("x-management-key", "x-api-key", "x-kifu-key"):
        val = (headers.get(header) or "").strip()
        if val:
            presented = True
            if auth.verify_key(val, allow_ingest=True):
                return True, True, ""
    return False, presented, ""


def _challenge_401(origin: str) -> JSONResponse:
    return JSONResponse(
        {"detail": "请先通过 OAuth 2.1 或 Bearer 密钥认证后再调用 Kifu MCP", "code": "auth_required"},
        status_code=401,
        headers={
            "WWW-Authenticate": f'Bearer resource_metadata="{origin}/.well-known/oauth-protected-resource", scope="mcp"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/mcp", include_in_schema=False)
def mcp_get():
    return Response(status_code=405, headers={"Allow": "POST, DELETE, OPTIONS"})


@router.delete("/mcp", include_in_schema=False)
def mcp_delete():
    return Response(status_code=204)


@router.options("/mcp", include_in_schema=False)
def mcp_options():
    return Response(status_code=204, headers={"Allow": "POST, DELETE, OPTIONS"})


@router.post("/mcp", include_in_schema=False)
async def mcp_post(request: Request):
    origin = oauth.public_origin(request)
    token_source = ""
    if auth.auth_required():
        ip = auth.client_ip(request)
        if auth.rate_limited(ip):
            return JSONResponse({"detail": "尝试次数过多，请稍后再试。", "code": "rate_limited"}, status_code=429)
        ok, presented, token_source = _mcp_bearer_or_header_authenticated(request, origin)
        if not ok:
            if presented:
                auth.record_failure(ip)
                logger.warning("mcp auth failed origin=%s has_auth=%s", origin, bool(request.headers.get("authorization")))
            return _challenge_401(origin)

    cl = request.headers.get("content-length")
    if cl and cl.isdigit() and int(cl) > MAX_MCP_BYTES:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "payload too large"}}, status_code=413)

    raw = await request.body()
    if len(raw) > MAX_MCP_BYTES:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "payload too large"}}, status_code=413)

    try:
        msg = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}, status_code=400)

    mode = (request.query_params.get("mode") or "all").strip().lower()
    if mode not in mcp.MODES:
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32602, "message": f"invalid mode {mode!r}; expected one of {', '.join(mcp.MODES)}"}},
            status_code=400,
        )

    query_source = oauth.normalize_source_label(request.query_params.get("source") or request.query_params.get("host"))
    default_host = token_source or query_source

    if isinstance(msg, list):
        if not msg:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "empty batch"}}, status_code=400)
        responses = []
        for item in msg:
            resp = mcp.handle(item, remote=True, mode=mode, default_host=default_host)
            if resp is not None:
                responses.append(resp)
        if not responses:
            return Response(status_code=202)
        return JSONResponse(responses, headers={"Cache-Control": "no-store"})

    if not isinstance(msg, dict):
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}, status_code=400)

    method = msg.get("method")
    proto_hdr = request.headers.get("mcp-protocol-version") or ""
    accept_hdr = request.headers.get("accept") or ""
    resp = mcp.handle(msg, remote=True, mode=mode, default_host=default_host)
    if resp is None:
        logger.info("mcp rpc method=%s notif=true proto=%s accept=%s -> 202", method, proto_hdr, accept_hdr)
        return Response(status_code=202)
    err = resp.get("error")
    if err:
        logger.warning("mcp rpc method=%s proto=%s error=%s", method, proto_hdr, err)
    else:
        res_keys = list((resp.get("result") or {}).keys()) if isinstance(resp.get("result"), dict) else []
        logger.info("mcp rpc method=%s proto=%s accept=%s ok keys=%s", method, proto_hdr, accept_hdr, res_keys)
    return JSONResponse(resp, headers={"Cache-Control": "no-store"})
