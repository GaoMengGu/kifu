"""OAuth 2.1 + PKCE (S256) + Dynamic Client Registration endpoints for Remote MCP."""
from __future__ import annotations

import base64
import html
import logging
import urllib.parse

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from ... import auth, oauth
from ..deps import managed_con

router = APIRouter()
logger = logging.getLogger("uvicorn.error")


def _oauth_error(error: str, description: str, status_code: int = 400) -> JSONResponse:
    return JSONResponse(
        {"error": error, "error_description": description},
        status_code=status_code,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


def _append_query(uri: str, params: dict[str, str]) -> str:
    parsed = urllib.parse.urlsplit(uri)
    existing = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    for k, v in params.items():
        if v:
            existing.append((k, v))
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(existing), ""))


def _source_from_resource(resource: str) -> str:
    if not resource:
        return ""
    try:
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(resource).query)
    except ValueError:
        return ""
    raw = (qs.get("source") or qs.get("host") or [""])[0]
    return oauth.normalize_source_label(raw)


def _render_consent_page(
    *,
    client_name: str,
    redirect_uri: str,
    client_id: str,
    code_challenge: str,
    code_challenge_method: str,
    state: str,
    resource: str,
    scope: str,
    source_label: str = "",
    error: str = "",
    status_code: int = 200,
) -> HTMLResponse:
    target_host = urllib.parse.urlsplit(redirect_uri).netloc or redirect_uri
    err_html = f'<div class="err">{html.escape(error)}</div>' if error else ""
    body = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>授权连接 Kifu MCP</title>
<style>
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:#f7f5f0; color:#1f1d1a; display:flex; min-height:100vh; align-items:center; justify-content:center; padding:20px; }}
  .card {{ width:100%; max-width:420px; background:#fff; border:1px solid #e4dfd4; border-radius:14px; padding:26px; box-shadow:0 10px 30px rgba(31,29,26,.08); }}
  h1 {{ margin:0 0 8px; font-size:20px; }}
  p {{ margin:0 0 14px; font-size:13px; color:#5a554c; line-height:1.55; }}
  .meta {{ background:#f7f5f0; border:1px solid #ebe6dc; border-radius:10px; padding:12px 14px; margin-bottom:16px; font-size:12.5px; line-height:1.6; }}
  .meta strong {{ color:#1f1d1a; }}
  .err {{ background:#fef2f2; border:1px solid #fecaca; color:#b91c1c; border-radius:8px; padding:10px 12px; font-size:12.5px; margin-bottom:14px; }}
  label {{ display:block; font-size:12.5px; font-weight:600; margin-bottom:6px; }}
  input[type=password], input[type=text] {{ width:100%; box-sizing:border-box; padding:10px 12px; border:1px solid #d5cfc2; border-radius:8px; font-size:14px; margin-bottom:14px; }}
  .hint {{ margin:-10px 0 14px; font-size:11.5px; color:#777064; line-height:1.45; }}
  .actions {{ display:flex; flex-direction:row-reverse; gap:10px; }}
  button {{ flex:1; padding:10px 14px; border-radius:8px; font-size:14px; font-weight:600; cursor:pointer; border:1px solid #d5cfc2; background:#fff; color:#4b463e; }}
  button.primary {{ background:#1f1d1a; border-color:#1f1d1a; color:#fff; }}
</style>
</head>
<body>
  <div class="card">
    <h1>授权外部 AI 连接 Kifu</h1>
    <p>验证访问密钥后，该客户端将通过 MCP 协议读取想法与待分析会话，并提交提炼与汇总结果。</p>
    <div class="meta">
      <div><strong>客户端：</strong>{html.escape(client_name)}</div>
      <div><strong>回调域：</strong>{html.escape(target_host)}</div>
      <div><strong>权限范围：</strong>{html.escape(scope or "mcp")}</div>
    </div>
    {err_html}
    <form method="post" action="/oauth/authorize">
      <input type="hidden" name="response_type" value="code">
      <input type="hidden" name="client_id" value="{html.escape(client_id)}">
      <input type="hidden" name="redirect_uri" value="{html.escape(redirect_uri)}">
      <input type="hidden" name="code_challenge" value="{html.escape(code_challenge)}">
      <input type="hidden" name="code_challenge_method" value="{html.escape(code_challenge_method)}">
      <input type="hidden" name="state" value="{html.escape(state)}">
      <input type="hidden" name="resource" value="{html.escape(resource)}">
      <input type="hidden" name="scope" value="{html.escape(scope)}">
      <label for="key">Kifu 访问密钥（KIFU_AUTH_KEY）</label>
      <input id="key" name="key" type="password" autocomplete="current-password" autofocus required placeholder="输入你的访问密钥">
      <label for="source_label">设备 / 账号标签（可选）</label>
      <input id="source_label" name="source_label" type="text" maxlength="48" value="{html.escape(source_label)}" placeholder="如 gemini-个人、gemini-工作、win-office">
      <div class="hint">填写后会签入本次授权令牌（续期自动保留），后续该账号归档的会话将自动打上此来源标签，便于多账号筛选区分。</div>
      <div class="actions">
        <button class="primary" type="submit" name="action" value="approve">授权连接</button>
        <button type="submit" name="action" value="deny" formnovalidate>拒绝</button>
      </div>
    </form>
  </div>
</body>
</html>"""
    return HTMLResponse(body, status_code=status_code, headers={"Cache-Control": "no-store"})


@router.get("/.well-known/oauth-protected-resource", include_in_schema=False)
@router.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
def oauth_protected_resource(request: Request):
    origin = oauth.public_origin(request)
    return {
        "resource": f"{origin}/mcp",
        "authorization_servers": [origin],
        "scopes_supported": ["mcp"],
        "bearer_methods_supported": ["header"],
    }


@router.get("/.well-known/oauth-authorization-server", include_in_schema=False)
@router.get("/.well-known/oauth-authorization-server/mcp", include_in_schema=False)
@router.get("/.well-known/openid-configuration", include_in_schema=False)
@router.get("/.well-known/openid-configuration/mcp", include_in_schema=False)
def oauth_authorization_server(request: Request):
    origin = oauth.public_origin(request)
    return {
        "issuer": origin,
        "authorization_endpoint": f"{origin}/oauth/authorize",
        "token_endpoint": f"{origin}/oauth/token",
        "registration_endpoint": f"{origin}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "authorization_response_iss_parameter_supported": True,
        "scopes_supported": ["mcp"],
    }


@router.post("/oauth/register", include_in_schema=False)
async def oauth_register(request: Request):
    ip = auth.client_ip(request)
    if oauth.dcr_rate_limited(ip):
        return _oauth_error("too_many_requests", "dynamic client registration rate limited", status_code=429)
    try:
        payload = await request.json()
    except ValueError:
        return _oauth_error("invalid_client_metadata", "request body must be valid JSON")
    if not isinstance(payload, dict):
        return _oauth_error("invalid_client_metadata", "request body must be a JSON object")
    try:
        with managed_con() as con:
            client = oauth.register_client(
                con,
                str(payload.get("client_name") or "MCP Client"),
                payload.get("redirect_uris") or [],
                token_endpoint_auth_method=str(payload.get("token_endpoint_auth_method") or "none"),
            )
    except ValueError as exc:
        return _oauth_error("invalid_redirect_uri", str(exc))
    oauth.record_dcr(ip)
    logger.info(
        "oauth register client=%s auth_method=%s uris=%d",
        client["client_id"][:12],
        client.get("token_endpoint_auth_method"),
        len(client.get("redirect_uris") or []),
    )
    return JSONResponse(client, status_code=201, headers={"Cache-Control": "no-store"})


def _validate_authorize_params(con, params: dict) -> tuple[dict | None, str | None]:
    if (params.get("response_type") or "") != "code":
        return None, "response_type must be 'code'"
    client_id = (params.get("client_id") or "").strip()
    redirect_uri = (params.get("redirect_uri") or "").strip()
    code_challenge = (params.get("code_challenge") or "").strip()
    code_challenge_method = (params.get("code_challenge_method") or "").strip()
    if not client_id or not redirect_uri:
        return None, "missing client_id or redirect_uri"
    client = oauth.get_client(con, client_id)
    if not client:
        return None, "unknown client_id"
    if not oauth.redirect_uri_allowed(client, redirect_uri):
        return None, "redirect_uri not allowed for this client"
    if not code_challenge or code_challenge_method != "S256":
        return None, "PKCE code_challenge with code_challenge_method=S256 is required"
    return client, None


@router.get("/oauth/authorize", include_in_schema=False)
def oauth_authorize_get(request: Request):
    params = dict(request.query_params)
    with managed_con() as con:
        client, err = _validate_authorize_params(con, params)
    if err or client is None:
        logger.warning("oauth authorize_get rejected reason=%s", err)
        return _oauth_error("invalid_request", err or "invalid authorization request")
    if not auth.auth_required():
        return HTMLResponse(
            "<h1>Kifu 未启用访问密钥</h1><p>请先配置 <code>KIFU_AUTH_KEY</code> 后再通过 OAuth 授权远程 MCP 客户端。</p>",
            status_code=503,
        )
    prefill_src = oauth.normalize_source_label(params.get("source") or params.get("source_label")) or _source_from_resource(params.get("resource") or "")
    return _render_consent_page(
        client_name=client["client_name"],
        redirect_uri=params["redirect_uri"],
        client_id=client["client_id"],
        code_challenge=params["code_challenge"],
        code_challenge_method=params.get("code_challenge_method") or "S256",
        state=params.get("state") or "",
        resource=params.get("resource") or "",
        scope=params.get("scope") or "mcp",
        source_label=prefill_src,
    )


@router.post("/oauth/authorize", include_in_schema=False)
async def oauth_authorize_post(request: Request):
    raw_body = (await request.body()).decode("utf-8", errors="replace")
    parsed = urllib.parse.parse_qs(raw_body, keep_blank_values=True)
    params = {k: (v[0] if v else "") for k, v in parsed.items()}

    with managed_con() as con:
        client, err = _validate_authorize_params(con, params)
    if err or client is None:
        logger.warning("oauth authorize_get rejected reason=%s", err)
        return _oauth_error("invalid_request", err or "invalid authorization request")
    if not auth.auth_required():
        return _oauth_error("server_error", "KIFU_AUTH_KEY is not configured", status_code=503)

    redirect_uri = params["redirect_uri"]
    state = params.get("state") or ""
    resource = params.get("resource") or ""
    scope = params.get("scope") or "mcp"
    source_label = oauth.normalize_source_label(params.get("source_label")) or _source_from_resource(resource)

    origin = oauth.public_origin(request)
    if params.get("action") == "deny":
        logger.info("oauth authorize denied by user client=%s", client["client_id"][:12])
        return RedirectResponse(
            _append_query(redirect_uri, {"error": "access_denied", "state": state, "iss": origin}),
            status_code=302,
        )

    ip = auth.client_ip(request)
    if auth.rate_limited(ip):
        return _render_consent_page(
            client_name=client["client_name"],
            redirect_uri=redirect_uri,
            client_id=client["client_id"],
            code_challenge=params["code_challenge"],
            code_challenge_method=params.get("code_challenge_method") or "S256",
            state=state,
            resource=resource,
            scope=scope,
            source_label=source_label,
            error="尝试次数过多，请稍后再试。",
            status_code=429,
        )

    key = (params.get("key") or "").strip()
    if not auth.verify_key(key, allow_ingest=False):
        auth.record_failure(ip)
        return _render_consent_page(
            client_name=client["client_name"],
            redirect_uri=redirect_uri,
            client_id=client["client_id"],
            code_challenge=params["code_challenge"],
            code_challenge_method=params.get("code_challenge_method") or "S256",
            state=state,
            resource=resource,
            scope=scope,
            source_label=source_label,
            error="访问密钥不正确，请重试。",
            status_code=401,
        )

    auth.clear_failures(ip)
    code = oauth.issue_auth_code(
        client["client_id"],
        redirect_uri,
        params["code_challenge"],
        resource=resource or f"{origin}/mcp",
        scope=scope,
        source_label=source_label,
    )
    logger.info("oauth authorize approved client=%s iss=%s", client["client_id"][:12], origin)
    return RedirectResponse(_append_query(redirect_uri, {"code": code, "state": state, "iss": origin}), status_code=302)


def _extract_basic_client(request: Request) -> tuple[str | None, str | None]:
    header = request.headers.get("authorization") or ""
    if not header.lower().startswith("basic "):
        return None, None
    try:
        decoded = base64.b64decode(header[6:].strip()).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None, None
    if ":" not in decoded:
        return None, None
    cid, _, secret = decoded.partition(":")
    return urllib.parse.unquote_plus(cid), urllib.parse.unquote_plus(secret)


async def _parse_token_params(request: Request) -> dict[str, str]:
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            body = await request.json()
            if isinstance(body, dict):
                return {str(k): ("" if v is None else str(v)) for k, v in body.items()}
        except ValueError:
            return {}
        return {}
    raw = (await request.body()).decode("utf-8", errors="replace")
    parsed = urllib.parse.parse_qs(raw, keep_blank_values=True)
    return {k: (v[0] if v else "") for k, v in parsed.items()}


@router.post("/oauth/token", include_in_schema=False)
async def oauth_token(request: Request):
    if not auth.auth_required():
        return _oauth_error("server_error", "KIFU_AUTH_KEY is not configured", status_code=503)

    params = await _parse_token_params(request)
    basic_id, basic_secret = _extract_basic_client(request)
    client_id = (params.get("client_id") or basic_id or "").strip()
    client_secret = (params.get("client_secret") or basic_secret or "").strip()
    grant_type = (params.get("grant_type") or "").strip()

    with managed_con() as con:
        client = oauth.get_client(con, client_id) if client_id else None

    if grant_type == "authorization_code":
        if not client:
            logger.warning("oauth token failed: unknown client_id")
            return _oauth_error("invalid_client", "unknown client_id", status_code=401)
        if not oauth.verify_client_secret(client, client_secret):
            logger.warning("oauth token failed: invalid client_secret client=%s", client["client_id"][:12])
            return _oauth_error("invalid_client", "invalid client_secret", status_code=401)
        try:
            rec = oauth.consume_auth_code(
                (params.get("code") or "").strip(),
                client["client_id"],
                (params.get("redirect_uri") or "").strip(),
                (params.get("code_verifier") or "").strip(),
            )
        except ValueError as exc:
            logger.warning("oauth token invalid_grant client=%s reason=%s", client["client_id"][:12], exc)
            return _oauth_error("invalid_grant", str(exc))
        resource = (params.get("resource") or "").strip() or rec.get("resource") or f"{oauth.public_origin(request)}/mcp"
        tokens = oauth.issue_tokens(
            client["client_id"],
            resource=resource,
            scope=rec.get("scope") or "mcp",
            source_label=str(rec.get("src") or ""),
        )
        logger.info("oauth token issued grant=authorization_code client=%s", client["client_id"][:12])
        return JSONResponse(tokens, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    if grant_type == "refresh_token":
        rt = (params.get("refresh_token") or "").strip()
        payload = oauth.verify_refresh_token(rt, client_id=client_id or None)
        if not payload:
            return _oauth_error("invalid_grant", "refresh_token is invalid or expired")
        resolved_cid = client_id or str(payload.get("cid") or "")
        if client and not oauth.verify_client_secret(client, client_secret):
            return _oauth_error("invalid_client", "invalid client_secret", status_code=401)
        resource = (params.get("resource") or "").strip() or str(payload.get("aud") or f"{oauth.public_origin(request)}/mcp")
        tokens = oauth.issue_tokens(
            resolved_cid,
            resource=resource,
            scope=str(payload.get("scp") or "mcp"),
            source_label=str(payload.get("src") or ""),
        )
        return JSONResponse(tokens, headers={"Cache-Control": "no-store", "Pragma": "no-cache"})

    return _oauth_error("unsupported_grant_type", f"unsupported grant_type: {grant_type!r}")
