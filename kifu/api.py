"""kifu web app and API.

    /            the web app (Aji, Timeline, Sessions, Habits)
    /api/...     JSON API, documented at /docs
Run: kifu serve   (or: uvicorn kifu.api:app --host 127.0.0.1 --port 8765)
"""
import collections
import contextlib
import datetime as dt
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import urllib.parse
import uuid
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, Response

from . import __version__, auth, config, db, embed, habits, ingest, link, marks, report

log = logging.getLogger("kifu")
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOB_KINDS = ("pull", "scan", "embed", "analyze", "notes", "link", "verify", "run", "drain", "sync_link")
MAX_INGEST_BYTES = int(os.environ.get("KIFU_MAX_INGEST_BYTES") or 32 * 1024 * 1024)
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'self'; object-src 'none'",
}


def _with_security_headers(response: Response) -> Response:
    for k, v in SECURITY_HEADERS.items():
        response.headers.setdefault(k, v)
    return response


@contextlib.asynccontextmanager
async def _lifespan(_app):
    stop_event = threading.Event()
    t_queue = threading.Thread(target=_queue_watcher, args=(stop_event,), daemon=True, name="kifu-queue")
    t_sched = threading.Thread(target=_schedule_watcher, args=(stop_event,), daemon=True, name="kifu-schedule")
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


app = FastAPI(title="kifu", version=__version__, lifespan=_lifespan,
              description="Ideas, loose ends and work habits recovered from coding-agent sessions.")
app.add_middleware(GZipMiddleware, minimum_size=1000)

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _hostname(value):
    """Host or Origin value without scheme and port: 'http://[::1]:8765' -> '::1'."""
    value = (value or "").strip().split("://", 1)[-1].split("/", 1)[0]
    if value.startswith("["):
        end = value.find("]")
        return value[1:end].lower() if end != -1 else ""
    host = value.rsplit(":", 1)[0] if value.count(":") == 1 else value
    return host.lower()


@app.middleware("http")
async def only_this_machine(request: Request, call_next):
    """Refuse DNS rebinding, cross-site writes, and unauthenticated API access.

    The SPA shell at `/` and auth bootstrap endpoints are public so the browser renders a clean
    management-key login screen instead of a native Basic Auth popup.
    """
    allowed = LOOPBACK | {_hostname(h.strip()) for h in config.get().allowed_hosts if h and h.strip()}
    if _hostname(request.headers.get("host", "")) not in allowed:
        return _with_security_headers(JSONResponse({"detail": "host not allowed"}, status_code=421))
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD", "OPTIONS") and origin and _hostname(origin) not in allowed:
        return _with_security_headers(JSONResponse({"detail": "cross-origin request refused"}, status_code=403))
    path = request.url.path
    if path.startswith("/api/ingest/"):
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_INGEST_BYTES:
            return _with_security_headers(JSONResponse({"detail": "ingest payload too large"}, status_code=413))
    if path not in auth.PUBLIC_PATHS:
        allow_ingest = path.startswith("/api/ingest/")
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


def con():
    return db.connect()


@contextlib.contextmanager
def _managed_con():
    c = con()
    try:
        yield c
    finally:
        c.close()


# ---- cached report payload -------------------------------------------------------------------------------
# Habits take ~1.5 s and depend only on sessions and threads; the idea list takes ~0.5 s and also on marks.
# Each part is cached under a cheap fingerprint of the data it depends on, and the serialized JSON is kept
# too, because FastAPI's own encoder needs several seconds for the 2 MB payload.

_cache = {}
_cache_lock = threading.Lock()


def _fingerprint(c, with_marks):
    # Content, not just ids: `kifu link` deletes and re-inserts lines, and SQLite reuses their ids.
    parts = [tuple(c.execute("SELECT COUNT(*), MAX(ended), SUM(n_turns) FROM sessions").fetchone()),
             tuple(c.execute("SELECT COUNT(*), MAX(mtime) FROM files").fetchone()),
             tuple(c.execute("SELECT COUNT(*) FROM vectors").fetchone()),
             tuple(c.execute("SELECT COUNT(*), SUM(n_threads) FROM analyzed").fetchone()),
             tuple(c.execute("SELECT COUNT(*), MAX(id), TOTAL(LENGTH(summary)), TOTAL(LENGTH(loose_ends)) "
                             "FROM threads").fetchone()),
             tuple(c.execute("SELECT COUNT(*), TOTAL(score), TOTAL(LENGTH(title) + LENGTH(summary) + "
                             "LENGTH(COALESCE(verdict, '')) + LENGTH(COALESCE(loose_ends, ''))), MAX(last_ts) "
                             "FROM lines").fetchone()),
             tuple(c.execute("SELECT COUNT(*), MAX(id) FROM notes").fetchone())]
    if with_marks:
        parts.append(tuple(c.execute("SELECT COUNT(*), MAX(updated), TOTAL(LENGTH(COALESCE(project, ''))) FROM marks").fetchone()))
        parts.append(tuple(c.execute("SELECT COUNT(*), SUM(archived), MAX(updated) FROM projects").fetchone()))
        parts.append(tuple(c.execute("SELECT COUNT(*), MAX(updated) FROM session_projects").fetchone()))
        parts.append(tuple(c.execute("SELECT COUNT(*), MAX(updated) FROM session_marks").fetchone()))
    return repr(parts)


def _ensure_payload_locked():
    with _managed_con() as c:
        hkey = _fingerprint(c, with_marks=False)
        if _cache.get("habits_key") != hkey:
            _cache["habits"] = habits.compute(c)
            _cache["habits_key"] = hkey
        key = _fingerprint(c, with_marks=True)
        if _cache.get("key") != key or "data" not in _cache or "json" not in _cache:
            data = report.collect(c, habits_data=_cache["habits"])
            raw = json.dumps(data, ensure_ascii=False).encode()
            _cache["data"] = data
            _cache["sessions_by_id"] = {s["id"]: s for s in data["sessions"]}
            _cache["json"] = raw
            _cache["etag"] = f'"{hashlib.sha256(key.encode()).hexdigest()[:16]}"'
            _cache["key"] = key


def payload():
    with _cache_lock:
        _ensure_payload_locked()
        return _cache["data"]


def _payload_with_meta():
    with _cache_lock:
        _ensure_payload_locked()
        return _cache["data"], _cache["sessions_by_id"], _cache["etag"]


def payload_json():
    with _cache_lock:
        _ensure_payload_locked()
        return _cache["json"]


def _payload_json_and_etag():
    with _cache_lock:
        _ensure_payload_locked()
        return _cache["json"], _cache["etag"]


def _invalidate():
    """Drop cached report payload immediately after an explicit API mutation."""
    with _cache_lock:
        _cache.pop("key", None)
        _cache.pop("data", None)
        _cache.pop("sessions_by_id", None)
        _cache.pop("json", None)
        _cache.pop("etag", None)


_html_cache: dict = {}
_html_lock = threading.Lock()


def _cached_index_html() -> tuple[str, str]:
    paths = [os.path.join(report.WEB_DIR, f) for f in ("index.html", "styles.css", "app.js")]
    sig = tuple((p, os.path.getmtime(p)) for p in paths if os.path.exists(p))
    with _html_lock:
        if _html_cache.get("sig") != sig:
            html = report.render_html()
            etag = f'"{hashlib.sha256(html.encode()).hexdigest()[:16]}"'
            _html_cache.update(sig=sig, html=html, etag=etag)
        return _html_cache["html"], _html_cache["etag"]


def _etag_matches(request: Request, etag: str) -> bool:
    inm = request.headers.get("if-none-match")
    if not inm:
        return False
    return any(tok.strip().removeprefix("W/") == etag for tok in inm.split(","))


# ---- web app & auth ----------------------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index(request: Request):
    html, etag = _cached_index_html()
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if _etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return HTMLResponse(content=html, headers=headers)


@app.get("/api/auth/status", summary="Check whether access-key authentication is enabled and active")
def auth_status(request: Request):
    required = auth.auth_required()
    return {
        "auth_required": required,
        "authenticated": auth.is_authenticated(request) if required else True,
        "mode": "key" if required else "none",
    }


@app.post("/api/auth/login", summary="Sign in with the management access key and set an HttpOnly session cookie")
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


@app.post("/api/auth/logout", summary="Clear the browser session cookie and revoke the session token")
def auth_logout(request: Request, response: Response, revoke_all: bool = Body(False, embed=True)):
    auth.revoke_session_token(request.cookies.get(auth.SESSION_COOKIE), revoke_all=revoke_all)
    response.delete_cookie(key=auth.SESSION_COOKIE, path="/")
    return {"ok": True}


# ---- read API ----------------------------------------------------------------------------------------------

@app.get("/api/health")
def health(request: Request):
    required = auth.auth_required()
    authed = auth.is_authenticated(request) if required else True
    out = {"ok": True, "auth_required": required, "authenticated": authed}
    if not authed:
        return out
    with _managed_con() as c:
        row = c.execute("SELECT COUNT(*) n, MAX(ended) last FROM sessions").fetchone()
        sched = _load_schedule(c)
    cfg = config.get()
    parsed = urllib.parse.urlparse(cfg.embed_url) if cfg.embed_url else None
    out.update({
        "sessions": row["n"],
        "latest_session": row["last"],
        "job": _current_job_summary(),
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


@app.post("/api/embeddings/test", summary="Test connectivity to the user-deployed embeddings endpoint")
def test_embeddings():
    try:
        return embed.probe()
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@app.get("/api/report", summary="Everything the web app shows, in one payload")
def get_report(request: Request):
    raw, etag = _payload_json_and_etag()
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if _etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=raw, media_type="application/json", headers=headers)


@app.get("/api/stats")
def stats():
    return payload()["stats"]


@app.get("/api/overview", summary="Header numbers, habit summary, top open ideas, questions left behind")
def overview(request: Request, response: Response, top: int = Query(5, ge=0, le=50)):
    data, sessions_by_id, base_etag = _payload_with_meta()
    job_sum = _current_job_summary()
    etag = f'"{hashlib.sha256(f"{base_etag}:{top}:{job_sum}".encode()).hexdigest()[:16]}"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if _etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    response.headers.update(headers)
    open_lines = [l for l in data["lines"] if _open(l)]
    cfg = config.get()
    return {"stats": data["stats"], "summary": data["habits"].get("summary", {}),
            "top": [report.compact(l, data, sessions_by_id=sessions_by_id) for l in open_lines[:top]],
            "left_behind": data["habits"].get("questions", {}).get("left_behind", [])[:10],
            "job": job_sum,
            "config": {"user": cfg.user, "timezone": data["habits"].get("timezone"),
                       "hosts": [s.host for s in cfg.source_list()], "backend": cfg.backend, "demo": cfg.demo}}


@app.get("/api/digest", summary="Open ideas that went quiet, as structured items and as a ready message")
def digest(quiet_days: int = Query(21, ge=0), limit: int = Query(5, ge=1, le=50)):
    data, sessions_by_id, _ = _payload_with_meta()
    items = [report.compact(l, data, sessions_by_id=sessions_by_id) for l in data["lines"] if _open(l)]
    items = [i for i in items if i["quiet_days"] >= quiet_days
             and not (i["activity"] and i["activity"]["likely_done"])][:limit]
    language = config.get().language.lower()
    chinese = "中文" in language or "chinese" in language or language.startswith("zh")
    if not items:
        text = (f"没有沉寂超过 {quiet_days} 天的待继续想法。" if chinese
                else f"No open idea has been quiet for {quiet_days} days or more.")
        return {"items": [], "text": text}
    lines = ([f"有 {len(items)} 个想法已沉寂至少 {quiet_days} 天："] if chinese
             else [f"{len(items)} idea{'s' if len(items) > 1 else ''} quiet for {quiet_days}+ days:"])
    for i in items:
        if chinese:
            status = {"proposed": "已提出", "started": "已开始", "parked": "暂缓"}.get(i["status"], i["status"])
            lines.append(f"\n• {i['title']}（{i['project']}，{status}，已沉寂 {i['quiet_days']} 天）")
        else:
            lines.append(f"\n• {i['title']} ({i['project']}, {i['status']}, quiet {i['quiet_days']} days)")
        for loose in i["loose_ends"][:2]:
            lines.append(f"  – {loose}")
    return {"items": items, "text": "\n".join(lines)}


def _open(line):
    return line["score"] > 0 and not line["mark"] and not line.get("archived")


@app.get("/api/lines", summary="Ideas followed across sessions")
def lines(status: str | None = Query(None, description="comma separated: shipped,started,proposed,parked,dropped,answered"),
          open_only: bool = Query(False, alias="open", description="only open, unmarked ideas"),
          area: str | None = None, q: str | None = None, marked: bool | None = None, tool: str | None = None,
          personal: bool = Query(False, description="include ideas that are only private conversation"),
          compact: bool = Query(False, description="short items for agents and notifications"),
          limit: int = Query(50, ge=1, le=1000), offset: int = Query(0, ge=0)):
    data, sessions_by_id, _ = _payload_with_meta()
    items = data["lines"]
    if status:
        wanted = set(status.split(","))
        items = [l for l in items if l["status"] in wanted]
    if open_only:
        items = [l for l in items if _open(l)]
    if not personal:
        items = [l for l in items if not l["kinds"] or set(l["kinds"]) != {"personal"}]
    if marked is not None:
        items = [l for l in items if bool(l["mark"]) == marked]
    if area:
        items = [l for l in items if area in l["areas"]]
    if tool:
        items = [l for l in items if tool in l["tools"]]
    if q:
        with _managed_con() as c:
            fts_anchors = db.search_ideas_fts(c, q)
        if fts_anchors is not None:
            items = [l for l in items if l["anchor"] in fts_anchors]
        words = q.lower().split()
        def hay(l):
            return " ".join([l["title"], l["summary"], l["verdict"], l["next"], l["project"], *l["loose"],
                             *[t["quote"] or "" for t in l["threads"]]]).lower()
        items = [l for l in items if all(w in hay(l) for w in words)]
    page = items[offset:offset + limit]
    if compact:
        page = [report.compact(l, data, sessions_by_id=sessions_by_id) for l in page]
    return {"total": len(items), "items": page}


def _line(anchor):
    for l in payload()["lines"]:
        if l["anchor"] == anchor or str(l["id"]) == anchor:
            return l
    raise HTTPException(404, f"no idea with anchor {anchor}")


@app.get("/api/lines/{anchor}", summary="One idea with its trail through sessions")
def line(anchor: str):
    return _line(anchor)


@app.get("/api/sessions")
def sessions(host: str | None = None, project: str | None = None, q: str | None = None,
             limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
    items = list(reversed(payload()["sessions"]))
    if host:
        items = [s for s in items if s["host"] == host]
    if project:
        items = [s for s in items if project in s["project"]]
    if q:
        items = [s for s in items if q.lower() in (s["title"] + " " + s["project"]).lower()]
    return {"total": len(items), "items": items[offset:offset + limit]}


@app.get("/api/sessions/{session_id}", summary="One session: turns, threads, evidence")
def session(session_id: str, turns: bool = True):
    with _managed_con() as c:
        sid = _resolve_session_id(c, session_id)
        s = dict(c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone())
        out = {"session": s,
               "threads": [dict(t, loose_ends=json.loads(t["loose_ends"] or "[]"), keywords=json.loads(t["keywords"] or "[]"))
                           for t in c.execute("""SELECT id, title, summary, kind, status, first_turn, last_turn, first_ts, last_ts,
                                                quote, next_step, keywords, loose_ends, line_id FROM threads
                                                WHERE session_id=? ORDER BY first_ts""", (s["id"],))],
               "evidence": {e["kind"]: e["n"] for e in c.execute(
                   "SELECT kind, COUNT(*) n FROM evidence WHERE session_id=? GROUP BY kind", (s["id"],))}}
        if turns:
            out["turns"] = [dict(t) for t in c.execute(
                "SELECT idx, ts, ended, prompt, reply, n_tools, dup_of FROM turns WHERE session_id=? ORDER BY idx", (s["id"],))]
        return out


def _blame_path_allowed(c, abs_path: str) -> bool:
    real = os.path.realpath(abs_path)
    cfg = config.get()
    blocked = ["/etc", "/proc", "/sys", "/root", os.path.expanduser("~/.ssh"), cfg.data_dir]
    if cfg.path:
        blocked.append(os.path.dirname(cfg.path))
    for b in blocked:
        if not b:
            continue
        rb = os.path.realpath(b)
        if real == rb or real.startswith(rb.rstrip(os.sep) + os.sep):
            return False
    if not auth.auth_required():
        return True
    roots = [os.path.realpath(os.path.expanduser(r)) for r in cfg.project_roots if r]
    roots += [os.path.realpath(r["cwd"]) for r in c.execute("SELECT DISTINCT cwd FROM sessions WHERE cwd IS NOT NULL") if r["cwd"]]
    for root in roots:
        if real == root or real.startswith(root.rstrip(os.sep) + os.sep):
            return True
    return False


@app.get("/api/blame", summary="git blame for intent: the session, prompt and idea behind lines of a file")
def get_blame(file: str, start: int | None = Query(None, ge=1), end: int | None = Query(None, ge=1)):
    from . import blame
    target = f"{file}:{start}-{end or start}" if start else file
    abs_path, _, _ = blame.parse_target(target)
    with _managed_con() as c:
        if not _blame_path_allowed(c, abs_path):
            raise HTTPException(403, "file path is outside configured project roots and recorded session directories")
        try:
            return blame.blame(c, target)
        except blame.BlameError as exc:
            raise HTTPException(404, str(exc)) from exc


@app.post("/api/dejavu", summary="Earlier ideas a session's prompt resembles, as context for Claude (the prompt hook)")
def dejavu(prompt: str = Body(...), session_id: str | None = Body(None)):
    from . import dejavu as dv
    with _managed_con() as c:
        return dv.check(c, prompt, session_id) or {"ideas": [], "context": None}


@app.get("/api/rules", summary="Corrections you keep repeating, as rules: the last answer, without a model call")
def get_rules():
    from . import rules
    with _managed_con() as c:
        if c.execute("PRAGMA user_version").fetchone()[0] == 0:
            c.execute(rules.SCHEMA_SQL)
        row = c.execute("SELECT result, created FROM rule_runs ORDER BY created DESC LIMIT 1").fetchone()
        if not row:
            return {"rules": [], "created": None, "note": "run `kifu rules` once"}
        cands = rules.candidates(c)
        return {"rules": rules._checked(json.loads(row["result"]).get("rules", []), cands, rules.rule_files()),
                "created": row["created"]}


@app.get("/api/decisions", summary="Decisions made in sessions, with their reasons and ideas")
def decisions(q: str | None = None, limit: int = Query(50, ge=1, le=500)):
    from . import notes
    with _managed_con() as c:
        return notes.search(c, "decision", q, limit=limit)


@app.get("/api/promises", summary="What the assistant said it would do later; open ones unless all=true")
def promises(q: str | None = None, all: bool = False, limit: int = Query(50, ge=1, le=500)):
    from . import notes
    with _managed_con() as c:
        return notes.search(c, "promise", q, open_only=not all, limit=limit)


@app.get("/api/habits/slot", summary="The hour of the week you most often start real work, and its next time")
def habits_slot():
    with _managed_con() as c:
        return habits.best_slot(c) or {"weekday": None, "hour": None, "next": None,
                                       "reason": "not enough recent sessions to tell"}


@app.get("/api/lines/{anchor}/brief", summary="A brief for picking the idea up again in a new session")
def line_brief(anchor: str):
    from . import brief
    data = payload()
    found = next((l for l in data["lines"] if l["anchor"] == anchor), None)
    if not found:
        raise HTTPException(404, "no such idea")
    with _managed_con() as c:
        return {"anchor": anchor, "title": found["title"], "brief": brief.build(c, found, data, with_instruction=False)}


@app.get("/api/memory-check", summary="Memory and CLAUDE.md files that name paths, files or projects which are gone")
def memory_check():
    from . import memcheck
    with _managed_con() as c:
        return memcheck.check(c)


@app.get("/api/habits", summary="Rhythm, focus, reply time, juggling, questions left behind")
def get_habits():
    return payload()["habits"]


# ---- marks -------------------------------------------------------------------------------------------------

@app.put("/api/lines/{anchor}/mark", summary="Mark an idea done, dismissed, or open again")
def mark(anchor: str, state: Literal["done", "dismissed", "open"] = Body(..., embed=True),
         note: str = Body("", embed=True)):
    line_ = _line(anchor)
    with _managed_con() as c:
        marks.set_mark(c, line_["anchor"], state, note)
    _invalidate()
    return _line(line_["anchor"])


@app.put("/api/lines/{anchor}/title", summary="Rename an idea; an empty title restores the analyzed one")
def rename(anchor: str, title: str = Body(..., embed=True)):
    line_ = _line(anchor)
    with _managed_con() as c:
        marks.set_title(c, line_["anchor"], title)
    _invalidate()
    return _line(line_["anchor"])


@app.put("/api/lines/{anchor}/project", summary="Reassign an idea to another project; empty restores automatic project")
def set_line_project(anchor: str, project: str = Body(..., embed=True)):
    line_ = _line(anchor)
    with _managed_con() as c:
        marks.set_project(c, line_["anchor"], project)
    _invalidate()
    return _line(line_["anchor"])


# ---- projects ----------------------------------------------------------------------------------------------

@app.get("/api/projects", summary="List all discovered and manually created projects with archive status")
def list_projects():
    return payload()["projects"]


@app.post("/api/projects", status_code=201, summary="Create a project (or update its note)")
def create_project(name: str = Body(..., embed=True), note: str = Body("", embed=True)):
    clean = name.strip().strip("/")
    if not clean:
        raise HTTPException(422, "项目名称不能为空")
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    with _managed_con() as c:
        c.execute("""INSERT INTO projects(name, archived, note, created, updated) VALUES (?,0,?,?,?)
                     ON CONFLICT(name) DO UPDATE SET note=excluded.note, updated=excluded.updated""",
                  (clean, note.strip(), now, now))
        c.commit()
    _invalidate()
    return next((p for p in payload()["projects"] if p["name"] == clean), {"name": clean, "archived": False, "note": note.strip()})


@app.put("/api/projects/{name:path}/archive", summary="Archive or unarchive a project")
def archive_project(name: str, archived: bool = Body(..., embed=True)):
    clean = name.strip().strip("/")
    if not clean:
        raise HTTPException(422, "项目名称不能为空")
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    with _managed_con() as c:
        c.execute("""INSERT INTO projects(name, archived, note, created, updated) VALUES (?,?,'',?,?)
                     ON CONFLICT(name) DO UPDATE SET archived=excluded.archived, updated=excluded.updated""",
                  (clean, int(archived), now, now))
        c.commit()
    _invalidate()
    return next((p for p in payload()["projects"] if p["name"] == clean), {"name": clean, "archived": archived})


@app.delete("/api/projects/{name:path}", summary="Delete a manually created project entry")
def delete_project(name: str):
    clean = name.strip().strip("/")
    with _managed_con() as c:
        if not c.execute("DELETE FROM projects WHERE name=?", (clean,)).rowcount:
            raise HTTPException(404, "项目记录不存在")
        c.commit()
    _invalidate()
    return {"deleted": clean}


@app.put("/api/sessions/{session_id}/project", summary="Reassign a session to another project; empty restores automatic project")
def set_session_project(session_id: str, project: str = Body(..., embed=True)):
    clean = project.strip().strip("/")
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    with _managed_con() as c:
        sid = _resolve_session_id(c, session_id)
        if not clean:
            c.execute("DELETE FROM session_projects WHERE session_id=?", (sid,))
        else:
            c.execute("""INSERT INTO projects(name, archived, note, created, updated) VALUES (?,0,'',?,?)
                         ON CONFLICT(name) DO NOTHING""", (clean, now, now))
            c.execute("INSERT OR REPLACE INTO session_projects(session_id, project, updated) VALUES (?,?,?)", (sid, clean, now))
        c.commit()
    _invalidate()
    return next(x for x in payload()["sessions"] if x["id"] == sid)


def _resolve_session_id(c, session_id: str) -> str:
    s = c.execute("SELECT id FROM sessions WHERE id >= ? AND id < ? LIMIT 2", db.prefix_range(session_id)).fetchall()
    if len(s) != 1:
        raise HTTPException(404 if not s else 409, "no such session" if not s else "ambiguous session prefix")
    return s[0]["id"]


@app.put("/api/sessions/{session_id}/mark", summary="Archive or restore a session (e.g. dismiss a no-thread session)")
def set_session_mark(session_id: str,
                     state: Literal["archived", "open"] = Body(..., embed=True),
                     note: str = Body("", embed=True)):
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    with _managed_con() as c:
        sid = _resolve_session_id(c, session_id)
        if state == "open":
            c.execute("DELETE FROM session_marks WHERE session_id=?", (sid,))
        else:
            c.execute("INSERT OR REPLACE INTO session_marks(session_id, state, note, updated) VALUES (?,?,?,?)",
                      (sid, state, note.strip(), now))
        c.commit()
    _invalidate()
    return next(x for x in payload()["sessions"] if x["id"] == sid)


@app.post("/api/sessions/{session_id}/reanalyze", summary="Reset a session back to pending analysis (for rerun or Agent distillation)")
def reanalyze_session(session_id: str):
    with _managed_con() as c:
        sid = _resolve_session_id(c, session_id)
        c.execute("DELETE FROM analyzed WHERE session_id=?", (sid,))
        c.execute("DELETE FROM session_marks WHERE session_id=?", (sid,))
        c.commit()
    _invalidate()
    return next(x for x in payload()["sessions"] if x["id"] == sid)


@app.post("/api/sessions/archive-no-threads", summary="Batch archive all unarchived no-thread sessions (optionally filtered by session_ids)")
def archive_no_thread_sessions(session_ids: list[str] | None = Body(None, embed=True)):
    data = payload()
    wanted = set(session_ids) if session_ids is not None else None
    targets = [
        s["id"] for s in data["sessions"]
        if s.get("pipeline", {}).get("stage") == "no_threads"
        and (wanted is None or s["id"] in wanted)
    ]
    if not targets:
        return {"archived": 0}
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    with _managed_con() as c:
        c.executemany(
            "INSERT OR REPLACE INTO session_marks(session_id, state, note, updated) VALUES (?,'archived','',?)",
            [(sid, now) for sid in targets],
        )
        c.commit()
    _invalidate()
    return {"archived": len(targets)}


# ---- corrections -------------------------------------------------------------------------------------------

def _correct(kind, keys):
    with _managed_con() as c:
        cur = c.execute("INSERT INTO corrections(kind, keys, created) VALUES (?,?,?)",
                        (kind, json.dumps(sorted(set(keys))), dt.datetime.now(dt.UTC).isoformat(timespec="seconds")))
        c.commit()
        cid = cur.lastrowid
    job = _start("link")
    return {"correction": cid, "job": {k: job[k] for k in ("id", "kind", "status")} if job else None,
            "note": None if job else "another job is running; the correction applies on the next link"}


@app.post("/api/lines/{anchor}/merge", summary="These two ideas are one: keep their threads together")
def merge(anchor: str, into: str = Body(..., embed=True)):
    a, b = _line(anchor), _line(into)
    if a["anchor"] == b["anchor"]:
        raise HTTPException(400, "an idea cannot be merged with itself")
    return _correct("merge", [t["key"] for t in a["threads"] + b["threads"]])


@app.post("/api/lines/{anchor}/detach", summary="This thread is not part of the idea: make it an idea of its own")
def detach(anchor: str, thread: str = Body(..., embed=True, description="the thread's key")):
    line_ = _line(anchor)
    if thread not in {t["key"] for t in line_["threads"]}:
        raise HTTPException(404, "that thread is not part of this idea")
    if len(line_["threads"]) < 2:
        raise HTTPException(400, "an idea with one thread has nothing to detach from")
    return _correct("detach", [thread])


@app.get("/api/corrections")
def corrections():
    with _managed_con() as c:
        return [dict(r, keys=json.loads(r["keys"])) for r in c.execute("SELECT * FROM corrections ORDER BY id")]


@app.delete("/api/corrections/{correction_id}", summary="Take a correction back")
def delete_correction(correction_id: int):
    with _managed_con() as c:
        if not c.execute("DELETE FROM corrections WHERE id=?", (correction_id,)).rowcount:
            raise HTTPException(404, "no such correction")
        c.commit()
    job = _start("link")
    return {"deleted": correction_id, "job": {k: job[k] for k in ("id", "kind", "status")} if job else None}


# ---- jobs --------------------------------------------------------------------------------------------------

_jobs = collections.OrderedDict()
_jobs_lock = threading.Lock()
JOB_TIMEOUT_SECONDS = int(os.environ.get("KIFU_JOB_TIMEOUT") or 3600)


def _current_job_summary():
    with _jobs_lock:
        for j in reversed(_jobs.values()):
            if j["status"] == "running":
                return {k: j[k] for k in ("id", "kind", "status", "started")}
    return None


def _append_job_log(job, text: str):
    with _jobs_lock:
        job["log"].append(text)
        del job["log"][:-2000]


def _kill_proc(proc, timed_out_flag: list[bool]):
    timed_out_flag[0] = True
    kill = getattr(proc, "kill", None)
    if callable(kill):
        try:
            kill()
        except Exception:
            pass


def _run_job(job):
    if job["kind"] == "pull":
        steps = ("pull", "scan")
    elif job["kind"] == "sync_link":
        steps = ("pull", "scan", "embed", "link")
    else:
        steps = (job["kind"],)
    cfg = config.get()
    work_cwd = REPO if os.path.isdir(REPO) and os.access(REPO, os.R_OK) else None
    exit_code = 0
    for step in steps:
        with _jobs_lock:
            if job.get("cancelled"):
                exit_code = -15
                break
        _append_job_log(job, f"[{step}]")
        cmd = [sys.executable, "-m", "kifu", step]
        if step == "link" and not cfg.analysis_configured():
            cmd += ["--backend", "agent"]
        proc = subprocess.Popen(cmd, cwd=work_cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                bufsize=1, env={**os.environ, "PYTHONUNBUFFERED": "1"})
        with _jobs_lock:
            job["_proc"] = proc
        timed_out = [False]
        timer = threading.Timer(JOB_TIMEOUT_SECONDS, _kill_proc, args=(proc, timed_out))
        timer.daemon = True
        timer.start()
        try:
            for line_ in proc.stdout:
                if "FutureWarning" in line_ or line_.startswith("  warn("):
                    continue
                _append_job_log(job, line_.rstrip())
            exit_code = proc.wait()
        finally:
            timer.cancel()
            with _jobs_lock:
                job.pop("_proc", None)
        if timed_out[0]:
            _append_job_log(job, f"ERROR: stage '{step}' timed out after {JOB_TIMEOUT_SECONDS}s")
            exit_code = exit_code or 124
        if exit_code:
            break
    finished = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    with _jobs_lock:
        cancelled = bool(job.get("cancelled"))
        job["exit_code"] = exit_code
        job["status"] = "cancelled" if cancelled else ("done" if exit_code == 0 else "failed")
        job["finished"] = finished
        status_now = job["status"]
        last_err = job["log"][-1] if status_now in ("failed", "cancelled") and job["log"] else None
    if job.get("trigger") == "schedule":
        try:
            with _managed_con() as c, _schedule_lock:
                sched = _load_schedule_unlocked(c, compute=False)
                sched["last_run"] = finished
                sched["last_status"] = status_now
                sched["last_job_id"] = job["id"]
                sched["last_error"] = last_err
                _save_schedule_unlocked(c, sched)
        except Exception:
            log.exception("failed to persist scheduled job result")
    _invalidate()


def _conflict_or_retry_start(kind: str, trigger: str = "manual"):
    job = _start(kind, trigger=trigger)
    if job is not None:
        return job
    with _jobs_lock:
        running = next((j for j in _jobs.values() if j["status"] == "running"), None)
    if running is not None:
        raise HTTPException(409, f"job {running['id']} ({running['kind']}) is still running")
    job = _start(kind, trigger=trigger)
    if job is None:
        raise HTTPException(409, "another job is still running")
    return job


@app.post("/api/jobs", status_code=202, summary="Start pull, scan, embed, analyze, link, sync_link or run in the background")
def start_job(kind: Literal["pull", "scan", "embed", "analyze", "notes", "link", "verify", "run", "drain", "sync_link"] = Body(..., embed=True)):
    cfg = config.get()
    if kind in {"analyze", "notes", "verify", "run", "drain"} and not cfg.analysis_configured():
        raise HTTPException(503, "请先配置分析模型的 API 密钥，或使用 Agent Skill 自主提炼并提交。")
    if kind in {"embed", "link", "sync_link"} and not cfg.embed_configured():
        raise HTTPException(503, "请先配置自行部署的外部向量化服务地址与模型（[embeddings] 或 KIFU_EMBED_URL）。")
    job = _conflict_or_retry_start(kind)
    return {k: job[k] for k in ("id", "kind", "status", "started")}


@app.post("/api/jobs/{job_id}/cancel", summary="Cancel a running background job")
def cancel_job(job_id: str):
    with _jobs_lock:
        j = _jobs.get(job_id)
        if not j:
            raise HTTPException(404, "no such job")
        if j["status"] != "running":
            return {k: j[k] for k in ("id", "kind", "status", "started", "finished", "exit_code")}
        j["cancelled"] = True
        j["log"].append("cancelled by user")
        proc = j.get("_proc")
    kill = getattr(proc, "terminate", None) or getattr(proc, "kill", None)
    if callable(kill):
        try:
            kill()
        except Exception:
            pass
    return {"id": job_id, "status": "cancelling"}


# ---- Agent ingestion & distillation API --------------------------------------------------------------------

@app.get("/api/ingest/status", summary="Overview of agent-ingested sessions, pending analysis and cluster queue")
def ingest_status():
    with _managed_con() as c:
        tools = [
            {"tool": r["tool"], "sessions": r["n"], "latest": r["latest"]}
            for r in c.execute("""SELECT COALESCE(tool, 'claude') AS tool, COUNT(*) n, MAX(ended) latest
                                  FROM sessions WHERE automated=0 GROUP BY COALESCE(tool, 'claude') ORDER BY n DESC""")
        ]
        pend = ingest.pending_sessions(c, limit=1)
    cfg = config.get()
    return {
        "tools": tools,
        "pending_sessions": pend["total_pending"],
        "embed_configured": cfg.embed_configured(),
        "embed_model": cfg.embed_model,
        "analysis_configured": cfg.analysis_configured(),
        "ingest_key_configured": bool(os.environ.get("KIFU_INGEST_KEY")),
        "language": cfg.language,
    }


@app.post("/api/ingest/sessions", summary="Push normalized sessions from any Agent/Skill and optionally embed")
def api_ingest_sessions(payload: dict = Body(...)):
    items = payload.get("sessions")
    if items is None and ("turns" in payload or "messages" in payload):
        items = [payload]
    try:
        with _managed_con() as c:
            res = ingest.ingest_sessions(
                c,
                items or [],
                auto_embed=bool(payload.get("auto_embed", True)),
                default_host=str(payload.get("host") or "agent"),
                default_tool=str(payload.get("tool") or "custom"),
            )
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    _invalidate()
    return res


@app.get("/api/ingest/pending", summary="Fetch unanalyzed session digests for an external Agent to distill")
def api_ingest_pending(limit: int = Query(10, ge=1, le=50), tool: str | None = None, session_id: str | None = None):
    with _managed_con() as c:
        return ingest.pending_sessions(c, limit=limit, tool=tool, session_id=session_id)


@app.post("/api/ingest/analysis", summary="Submit Agent-distilled threads and notes (decisions/promises)")
def api_ingest_analysis(payload: dict = Body(...)):
    try:
        with _managed_con() as c:
            res = ingest.ingest_analysis(
                c,
                payload,
                auto_embed=bool(payload.get("auto_embed", True)),
                auto_link=bool(payload.get("auto_link", True)),
                link_backend=config.get().backend if payload.get("use_server_llm") else "agent",
            )
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    _invalidate()
    return res


@app.get("/api/ingest/pending-links", summary="Fetch multi-session thread clusters for an Agent to consolidate")
def api_ingest_pending_links(limit: int = Query(20, ge=1, le=100)):
    try:
        with _managed_con() as c, ingest._ingest_lock:
            return link.pending_consolidations(c, limit=limit)
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/ingest/links", summary="Submit Agent-consolidated multi-session ideas and rebuild the board")
def api_ingest_links(payload: dict = Body(...)):
    try:
        with _managed_con() as c:
            res = ingest.ingest_links(c, payload)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    _invalidate()
    return res


@app.post("/api/ingest/bundle", summary="One-shot Agent push: sessions + distilled threads/notes + embed + link")
def api_ingest_bundle(payload: dict = Body(...)):
    try:
        with _managed_con() as c:
            res = ingest.ingest_bundle(c, payload)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    _invalidate()
    return res


def _start(kind, trigger="manual"):
    """Start a job unless one is running; returns the job or None."""
    with _jobs_lock:
        if any(j["status"] == "running" for j in _jobs.values()):
            return None
        job = {"id": uuid.uuid4().hex[:12], "kind": kind, "trigger": trigger, "status": "running", "log": [],
               "exit_code": None, "started": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "finished": None}
        _jobs[job["id"]] = job
        while len(_jobs) > 50:
            _jobs.popitem(last=False)
    threading.Thread(target=_run_job, args=(job,), daemon=True).start()
    return job


# ---- scheduled sync & organize -----------------------------------------------------------------------------

_schedule_event = threading.Event()
_schedule_lock = threading.Lock()
_DEFAULT_SCHEDULE = {
    "enabled": False,
    "mode": "interval",
    "interval_minutes": 180,
    "daily_time": "03:00",
    "kind": "sync_link",
    "last_run": None,
    "last_status": None,
    "last_job_id": None,
    "last_error": None,
    "updated": None,
}
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _parse_utc(ts: str | None) -> dt.datetime | None:
    if not ts:
        return None
    try:
        parsed = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return parsed.astimezone(dt.UTC) if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
    except ValueError:
        return None


def _tzinfo():
    tz_name = config.get().timezone or "UTC"
    try:
        return ZoneInfo(tz_name), tz_name
    except Exception:
        return dt.UTC, "UTC"


def _compute_next_run(sched: dict, now_utc: dt.datetime | None = None) -> str | None:
    if not sched.get("enabled"):
        return None
    now = now_utc or dt.datetime.now(dt.UTC)
    mode = sched.get("mode") or "interval"
    if mode == "daily":
        m = _TIME_RE.match(str(sched.get("daily_time") or "03:00"))
        hour, minute = (int(m.group(1)), int(m.group(2))) if m else (3, 0)
        tz, _ = _tzinfo()
        now_local = now.astimezone(tz)
        today_slot = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        last_dt = _parse_utc(sched.get("last_run"))
        upd_dt = _parse_utc(sched.get("updated"))
        last_local = last_dt.astimezone(tz) if last_dt else None
        upd_local = upd_dt.astimezone(tz) if upd_dt else None
        # Due today if today's slot is in the future, OR if today's slot passed after the schedule was saved and hasn't run yet.
        already_ran_today = bool(last_local and last_local >= today_slot)
        configured_after_slot = bool(upd_local and upd_local >= today_slot)
        if now_local < today_slot:
            candidate = today_slot
        elif not already_ran_today and not configured_after_slot:
            candidate = today_slot
        else:
            candidate = today_slot + dt.timedelta(days=1)
        return candidate.astimezone(dt.UTC).isoformat(timespec="seconds")

    minutes = max(15, min(1440, int(sched.get("interval_minutes") or 180)))
    base = _parse_utc(sched.get("last_run")) or _parse_utc(sched.get("updated")) or now
    nxt = base + dt.timedelta(minutes=minutes)
    return nxt.isoformat(timespec="seconds")


def _load_schedule_unlocked(c, compute: bool = True) -> dict:
    row = c.execute("SELECT value, updated FROM settings WHERE key='schedule'").fetchone()
    sched = dict(_DEFAULT_SCHEDULE)
    if row:
        try:
            saved = json.loads(row["value"] or "{}")
            if isinstance(saved, dict):
                sched.update(saved)
        except json.JSONDecodeError:
            pass
        if row["updated"]:
            sched["updated"] = row["updated"]
    if compute:
        cfg = config.get()
        _, tz_name = _tzinfo()
        sched["next_run"] = _compute_next_run(sched)
        sched["timezone"] = tz_name
        sched["analysis_configured"] = cfg.analysis_configured()
        sched["embed_configured"] = cfg.embed_configured()
    return sched


def _load_schedule(c, compute: bool = True) -> dict:
    with _schedule_lock:
        return _load_schedule_unlocked(c, compute=compute)


def _save_schedule_unlocked(c, sched: dict):
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    keep = {k: sched.get(k, _DEFAULT_SCHEDULE[k]) for k in _DEFAULT_SCHEDULE}
    keep["updated"] = now
    c.execute("INSERT OR REPLACE INTO settings(key, value, updated) VALUES ('schedule', ?, ?)",
              (json.dumps(keep, ensure_ascii=False), now))
    c.commit()
    return keep


def _save_schedule(c, sched: dict):
    with _schedule_lock:
        return _save_schedule_unlocked(c, sched)


@app.get("/api/schedule", summary="Get automatic scheduled sync/organize policy and status")
def get_schedule():
    with _managed_con() as c:
        return _load_schedule(c)


@app.put("/api/schedule", summary="Update automatic scheduled sync/organize policy")
def update_schedule(
    enabled: bool = Body(..., embed=True),
    mode: Literal["interval", "daily"] = Body("interval", embed=True),
    interval_minutes: int = Body(180, ge=15, le=1440, embed=True),
    daily_time: str = Body("03:00", embed=True),
    kind: Literal["pull", "sync_link", "run"] = Body("sync_link", embed=True),
):
    if mode == "daily" and not _TIME_RE.match(daily_time.strip()):
        raise HTTPException(422, "每日执行时间格式应为 HH:MM（00:00–23:59）")
    with _managed_con() as c, _schedule_lock:
        sched = _load_schedule_unlocked(c, compute=False)
        sched.update({
            "enabled": bool(enabled),
            "mode": mode,
            "interval_minutes": int(interval_minutes),
            "daily_time": daily_time.strip(),
            "kind": kind,
        })
        _save_schedule_unlocked(c, sched)
        result = _load_schedule_unlocked(c, compute=True)
    _schedule_event.set()
    return result


@app.post("/api/schedule/run-now", status_code=202, summary="Run the configured scheduled job immediately")
def run_schedule_now():
    with _managed_con() as c:
        sched = _load_schedule(c, compute=False)
    kind = sched.get("kind") or "sync_link"
    cfg = config.get()
    if kind == "run" and not cfg.analysis_configured():
        raise HTTPException(503, "请先配置分析模型密钥，或将定时任务类型切换为「仅同步」/「同步并汇总」。")
    if kind == "sync_link" and not cfg.embed_configured():
        raise HTTPException(503, "请先配置外部向量化服务，或将定时任务类型切换为「仅同步」。")
    job = _conflict_or_retry_start(kind, trigger="schedule")
    return {k: job[k] for k in ("id", "kind", "status", "started")}


def _schedule_tick(c, now_utc: dt.datetime | None = None):
    """Evaluate due scheduled sync/organize policy once (used by watcher thread and unit tests)."""
    now = now_utc or dt.datetime.now(dt.UTC)
    with _schedule_lock:
        sched = _load_schedule_unlocked(c, compute=False)
        if not sched.get("enabled"):
            return None
        nxt = _parse_utc(_compute_next_run(sched, now_utc=now))
        if not nxt or now < nxt:
            return None
        kind = sched.get("kind") or "sync_link"
        cfg = config.get()
        if kind == "run" and not cfg.analysis_configured():
            sched.update({"last_run": now.isoformat(timespec="seconds"), "last_status": "skipped",
                          "last_error": "未配置分析模型密钥"})
            _save_schedule_unlocked(c, sched)
            return None
        if kind == "sync_link" and not cfg.embed_configured():
            sched.update({"last_run": now.isoformat(timespec="seconds"), "last_status": "skipped",
                          "last_error": "未配置外部向量化服务"})
            _save_schedule_unlocked(c, sched)
            return None
        job = _start(kind, trigger="schedule")
        if job is not None:
            sched.update({"last_run": now.isoformat(timespec="seconds"), "last_status": "running",
                          "last_job_id": job["id"], "last_error": None})
            _save_schedule_unlocked(c, sched)
        return job


def _schedule_watcher(stop_event: threading.Event | None = None):
    """Periodically check whether the configured scheduled sync/organize task is due."""
    while not (stop_event and stop_event.is_set()):
        _schedule_event.wait(timeout=30)
        _schedule_event.clear()
        if stop_event and stop_event.is_set():
            break
        try:
            with _managed_con() as c:
                _schedule_tick(c)
        except Exception:
            log.exception("schedule watcher tick failed")


# ---- queue from the SessionEnd hook ------------------------------------------------------------------------

_queue_event = threading.Event()


@app.post("/api/queue", summary="A session ended (the SessionEnd hook): analyze queued sessions soon")
def queue():
    from . import drain
    _queue_event.set()
    return {"pending": drain.pending()}


def _queue_watcher(stop_event: threading.Event | None = None):
    """Start a drain job when sessions are queued and nothing else runs; the drain waits for the burst to end."""
    from . import drain
    while not (stop_event and stop_event.is_set()):
        _queue_event.wait(timeout=60)
        _queue_event.clear()
        if stop_event and stop_event.is_set():
            break
        try:
            if drain.pending():
                _start("drain")
        except Exception:  # the watcher must outlive a bad tick
            log.exception("queue watcher tick failed")


@app.get("/api/jobs")
def jobs():
    with _jobs_lock:
        return [{k: j[k] for k in ("id", "kind", "status", "started", "finished", "exit_code")} for j in reversed(_jobs.values())]


@app.get("/api/jobs/{job_id}")
def job(job_id: str, tail: int = Query(200, ge=1, le=2000)):
    with _jobs_lock:
        j = _jobs.get(job_id)
        if not j:
            raise HTTPException(404, "no such job")
        return {**{k: j[k] for k in ("id", "kind", "status", "started", "finished", "exit_code")}, "log": j["log"][-tail:]}
