"""Web UI entry, access-key auth, health, and external embeddings probe routes."""
from __future__ import annotations

import urllib.parse

from fastapi import APIRouter, Body, HTTPException, Request
from fastapi.responses import HTMLResponse, Response

from ... import auth, config, embed
from ..cache import cached_index_html, cached_web_bundle
from ..deps import etag_matches, managed_con
from ..jobs import current_job_summary
from ..scheduler import load_schedule

router = APIRouter()


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request):
    html, etag = cached_index_html()
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return HTMLResponse(content=html, headers=headers)


@router.get("/assets/styles.{digest}.css", include_in_schema=False)
def asset_css(digest: str, request: Request):
    bundle = cached_web_bundle()
    if digest != bundle["css_hash"]:
        raise HTTPException(404, "asset not found")
    etag = f'"{digest}"'
    headers = {"ETag": etag, "Cache-Control": "public, max-age=31536000, immutable"}
    if etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=bundle["css"], media_type="text/css; charset=utf-8", headers=headers)


@router.get("/assets/app.{digest}.js", include_in_schema=False)
def asset_js(digest: str, request: Request):
    bundle = cached_web_bundle()
    if digest != bundle["js_hash"]:
        raise HTTPException(404, "asset not found")
    etag = f'"{digest}"'
    headers = {"ETag": etag, "Cache-Control": "public, max-age=31536000, immutable"}
    if etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=bundle["js"], media_type="application/javascript; charset=utf-8", headers=headers)


@router.get("/api/auth/status", summary="Check whether access-key authentication is enabled and active")
def auth_status(request: Request):
    required = auth.auth_required()
    return {
        "auth_required": required,
        "authenticated": auth.is_authenticated(request) if required else True,
        "mode": "key" if required else "none",
    }


@router.post("/api/auth/login", summary="Sign in with the management access key and set an HttpOnly session cookie")
def auth_login(request: Request, response: Response, key: str = Body("", embed=True),
               remember: bool = Body(True, embed=True)):
    if not auth.auth_required():
        return {"ok": True, "auth_required": False}
    ip = auth.client_ip(request)
    if auth.rate_limited(ip):
        raise HTTPException(429, "尝试次数过多，请稍后再试。")
    if not auth.verify_key(key.strip()):
        auth.record_failure(ip)
        raise HTTPException(401, "访问密钥不正确，请检查后重试。")
    auth.clear_failures(ip)
    token, ttl = auth.issue_session_token(remember=remember)
    response.set_cookie(
        key=auth.SESSION_COOKIE,
        value=token,
        httponly=True,
        secure=auth.is_https(request),
        samesite="lax",
        path="/",
        max_age=ttl if remember else None,
    )
    return {"ok": True, "remember": remember, "expires_in": ttl}


@router.post("/api/auth/logout", summary="Clear the browser session cookie and revoke the session token")
def auth_logout(request: Request, response: Response, revoke_all: bool = Body(False, embed=True)):
    auth.revoke_session_token(request.cookies.get(auth.SESSION_COOKIE), revoke_all=revoke_all)
    response.delete_cookie(key=auth.SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/api/health")
def health(request: Request):
    required = auth.auth_required()
    authed = auth.is_authenticated(request) if required else True
    ingest_authed = authed or (auth.is_authenticated(request, allow_ingest=True) if required else True)
    out = {
        "ok": True,
        "auth_required": required,
        "authenticated": authed,
        "ingest_authenticated": ingest_authed,
    }
    if not authed:
        return out
    with managed_con() as c:
        row = c.execute("SELECT COUNT(*) n, MAX(ended) last FROM sessions").fetchone()
        sched = load_schedule(c)
    cfg = config.get()
    parsed = urllib.parse.urlparse(cfg.embed_url) if cfg.embed_url else None
    out.update({
        "sessions": row["n"],
        "latest_session": row["last"],
        "job": current_job_summary(),
        "analysis_configured": cfg.analysis_configured(),
        "embed_configured": cfg.embed_configured(),
        "embed_model": cfg.embed_model,
        "embed_endpoint": f"{parsed.scheme}://{parsed.netloc}{parsed.path}" if parsed and parsed.netloc else cfg.embed_url,
        "backend": cfg.backend,
        "schedule_enabled": bool(sched.get("enabled")),
        "schedule_next_run": sched.get("next_run"),
        "schedule_kind": sched.get("kind"),
    })
    return out


@router.post("/api/embeddings/test", summary="Test connectivity to the user-deployed embeddings endpoint")
def test_embeddings():
    try:
        return embed.probe()
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc
