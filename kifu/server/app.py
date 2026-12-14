"""FastAPI application factory, security middleware, and background watcher lifespan."""
from __future__ import annotations

import contextlib
import os
import threading

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, Response

from .. import __version__, auth, config
from .routers import (
    auth as auth_router,
)
from .routers import (
    ideas as ideas_router,
)
from .routers import (
    ingest as ingest_router,
)
from .routers import (
    jobs as jobs_router,
)
from .routers import (
    mcp_http as mcp_http_router,
)
from .routers import (
    oauth as oauth_router,
)
from .routers import (
    projects as projects_router,
)
from .routers import (
    report as report_router,
)
from .routers import (
    sessions as sessions_router,
)
from .routers import (
    workspace as workspace_router,
)
from .scheduler import _queue_event, _schedule_event, queue_watcher, schedule_watcher

APP_DESCRIPTION = "Kifu（棋谱）· AI 会话归档与想法回顾：找回你在AI会话中遗落的想法、未完成事项、关键决策与工作习惯。"
MAX_INGEST_BYTES = int(os.environ.get("KIFU_MAX_INGEST_BYTES") or 32 * 1024 * 1024)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'; object-src 'none'"
    ),
}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
# Non-cookie endpoints that authenticate via OAuth tokens / PKCE / explicit key in body rather than ambient cookies.
# Note: browsers send `Origin: null` on HTML form POSTs when `Referrer-Policy: no-referrer` is active, so /oauth/authorize
# must be exempt here (it never trusts cookies and always requires KIFU_AUTH_KEY in the POST body).
NON_COOKIE_CSRF_EXEMPT = {"/mcp", "/oauth/register", "/oauth/authorize", "/oauth/token"}


def _with_security_headers(response: Response) -> Response:
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    return response


def _hostname(value: str | None) -> str:
    """Host or Origin value without scheme and port: 'http://[::1]:8765' -> '::1'."""
    value = (value or "").strip().split("://", 1)[-1].split("/", 1)[0]
    if value.startswith("["):
        end = value.find("]")
        return value[1:end].lower() if end != -1 else ""
    host = value.rsplit(":", 1)[0] if value.count(":") == 1 else value
    return host.lower()


@contextlib.asynccontextmanager
async def _lifespan(_app: FastAPI):
    stop_event = threading.Event()
    t_queue = threading.Thread(target=queue_watcher, args=(stop_event,), daemon=True, name="kifu-queue")
    t_sched = threading.Thread(target=schedule_watcher, args=(stop_event,), daemon=True, name="kifu-schedule")
    t_queue.start()
    t_sched.start()
    try:
        yield
    finally:
        stop_event.set()
        _queue_event.set()
        _schedule_event.set()
        t_queue.join(timeout=1.0)
        t_sched.join(timeout=1.0)


def create_app() -> FastAPI:
    application = FastAPI(
        title="kifu",
        version=__version__,
        lifespan=_lifespan,
        description=APP_DESCRIPTION,
    )
    application.add_middleware(GZipMiddleware, minimum_size=1000)

    @application.middleware("http")
    async def only_this_machine(request: Request, call_next):
        """Refuse DNS rebinding, cross-site writes, and unauthenticated API access."""
        allowed = LOOPBACK | {_hostname(h.strip()) for h in config.get().allowed_hosts if h and h.strip()}
        if _hostname(request.headers.get("host", "")) not in allowed:
            return _with_security_headers(JSONResponse({"detail": "host not allowed"}, status_code=421))
        origin = request.headers.get("origin")
        path = request.url.path
        if (
            request.method not in ("GET", "HEAD", "OPTIONS")
            and origin
            and path not in NON_COOKIE_CSRF_EXEMPT
            and _hostname(origin) not in allowed
        ):
            return _with_security_headers(JSONResponse({"detail": "cross-origin request refused"}, status_code=403))
        if path.startswith("/api/ingest/"):
            cl = request.headers.get("content-length")
            if cl and cl.isdigit() and int(cl) > MAX_INGEST_BYTES:
                return _with_security_headers(JSONResponse({"detail": "ingest payload too large"}, status_code=413))
        if not auth.is_public_path(path):
            allow_ingest = path.startswith("/api/ingest/") or (
                request.method == "GET" and path in ("/api/context", "/api/approved-rules/export", "/api/export/markdown")
            )
            if auth.auth_required():
                ip = auth.client_ip(request)
                if auth.rate_limited(ip):
                    return _with_security_headers(
                        JSONResponse({"detail": "尝试次数过多，请稍后再试。", "code": "rate_limited"}, status_code=429)
                    )
                if not auth.is_authenticated(request, allow_ingest=allow_ingest):
                    if auth.has_credentials(request):
                        auth.record_failure(ip)
                    return _with_security_headers(
                        JSONResponse({"detail": "请使用访问密钥登录 Kifu", "code": "auth_required"}, status_code=401)
                    )
        response = await call_next(request)
        return _with_security_headers(response)

    application.include_router(auth_router.router)
    application.include_router(report_router.router)
    application.include_router(ideas_router.router)
    application.include_router(projects_router.router)
    application.include_router(sessions_router.router)
    application.include_router(ingest_router.router)
    application.include_router(jobs_router.router)
    application.include_router(oauth_router.router)
    application.include_router(mcp_http_router.router)
    application.include_router(workspace_router.router)
    return application


app = create_app()
