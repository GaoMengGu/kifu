"""kifu web app and API.

    /            the web app (Aji, Timeline, Sessions, Habits)
    /api/...     JSON API, documented at /docs
Run: kifu serve   (or: uvicorn kifu.api:app --host 127.0.0.1 --port 8765)
"""
import collections
import contextlib
import datetime as dt
import json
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
from fastapi.responses import HTMLResponse, JSONResponse, Response

from . import __version__, auth, config, db, embed, habits, ingest, link, marks, report

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOB_KINDS = ("pull", "scan", "embed", "analyze", "notes", "link", "verify", "run", "drain", "sync_link")

@contextlib.asynccontextmanager
async def _lifespan(_app):
    threading.Thread(target=_queue_watcher, daemon=True, name="kifu-queue").start()
    threading.Thread(target=_schedule_watcher, daemon=True, name="kifu-schedule").start()
    yield


app = FastAPI(title="kifu", version=__version__, lifespan=_lifespan,
              description="Ideas, loose ends and work habits recovered from Claude Code sessions.")

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _hostname(value):
    """Host or Origin value without scheme and port: 'http://[::1]:8765' -> '::1'."""
    value = value.split("://", 1)[-1].split("/", 1)[0]
    if value.startswith("["):
        return value[1:value.find("]")]
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


@app.middleware("http")
async def only_this_machine(request: Request, call_next):
    """Refuse DNS rebinding, cross-site writes, and unauthenticated API access.

    The SPA shell at `/` and auth bootstrap endpoints are public so the browser renders a clean
    management-key login screen (CLIProxyAPI / Magpie style) instead of a native Basic Auth popup.
    """
    allowed = LOOPBACK | {_hostname(h.strip()) for h in config.get().allowed_hosts if h and h.strip()}
    if _hostname(request.headers.get("host", "")) not in allowed:
        return JSONResponse({"detail": "host not allowed"}, status_code=421)
    origin = request.headers.get("origin")
    if request.method not in ("GET", "HEAD", "OPTIONS") and origin and _hostname(origin) not in allowed:
        return JSONResponse({"detail": "cross-origin request refused"}, status_code=403)
    path = request.url.path
    if path not in auth.PUBLIC_PATHS:
        allow_ingest = path.startswith("/api/ingest/")
        if not auth.is_authenticated(request, allow_ingest=allow_ingest):
            return JSONResponse({"detail": "请使用访问密钥登录 Kifu", "code": "auth_required"}, status_code=401)
    return await call_next(request)


def con():
    return db.connect()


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
                             "FROM lines").fetchone())]
    from . import notes
    c.executescript(notes.SCHEMA_SQL)
    parts.append(tuple(c.execute("SELECT COUNT(*), MAX(id) FROM notes").fetchone()))
    if with_marks:
        parts.append(tuple(c.execute("SELECT COUNT(*), MAX(updated), TOTAL(LENGTH(COALESCE(project, ''))) FROM marks").fetchone()))
        parts.append(tuple(c.execute("SELECT COUNT(*), SUM(archived), MAX(updated) FROM projects").fetchone()))
        parts.append(tuple(c.execute("SELECT COUNT(*), MAX(updated) FROM session_projects").fetchone()))
        parts.append(tuple(c.execute("SELECT COUNT(*), MAX(updated) FROM session_marks").fetchone()))
    return repr(parts)


def payload():
    with _cache_lock:
        c = con()
        hkey = _fingerprint(c, with_marks=False)
        if _cache.get("habits_key") != hkey:
            _cache["habits"] = habits.compute(c)
            _cache["habits_key"] = hkey
        key = _fingerprint(c, with_marks=True)
        if _cache.get("key") != key:
            _cache["data"] = report.collect(c, habits_data=_cache["habits"])
            _cache["json"] = json.dumps(_cache["data"], ensure_ascii=False).encode()
            _cache["key"] = key
        return _cache["data"]


def payload_json():
    payload()
    return _cache["json"]


def _invalidate():
    """Drop cached report payload immediately after an explicit API mutation."""
    with _cache_lock:
        _cache.pop("key", None)
        _cache.pop("data", None)
        _cache.pop("json", None)


# ---- web app & auth ----------------------------------------------------------------------------------------

@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index():
    return report.render_html()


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
        samesite="lax",
        path="/",
        max_age=ttl if remember else None,
    )
    return {"ok": True, "remember": remember, "expires_in": ttl}


@app.post("/api/auth/logout", summary="Clear the browser session cookie")
def auth_logout(response: Response):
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
    c = con()
    row = c.execute("SELECT COUNT(*) n, MAX(ended) last FROM sessions").fetchone()
    cfg = config.get()
    parsed = urllib.parse.urlparse(cfg.embed_url) if cfg.embed_url else None
    sched = _load_schedule(c)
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
def get_report():
    return Response(content=payload_json(), media_type="application/json")


@app.get("/api/stats")
def stats():
    return payload()["stats"]


@app.get("/api/overview", summary="Header numbers, habit summary, top open ideas, questions left behind")
def overview(top: int = Query(5, le=50)):
    data = payload()
    open_lines = [l for l in data["lines"] if _open(l)]
    cfg = config.get()
    return {"stats": data["stats"], "summary": data["habits"].get("summary", {}),
            "top": [report.compact(l, data) for l in open_lines[:top]],
            "left_behind": data["habits"].get("questions", {}).get("left_behind", [])[:10],
            "job": _current_job_summary(),
            "config": {"user": cfg.user, "timezone": data["habits"].get("timezone"),
                       "hosts": [s.host for s in cfg.source_list()], "backend": cfg.backend, "demo": cfg.demo}}


@app.get("/api/digest", summary="Open ideas that went quiet, as structured items and as a ready message")
def digest(quiet_days: int = Query(21, ge=0), limit: int = Query(5, le=50)):
    data = payload()
    items = [report.compact(l, data) for l in data["lines"] if _open(l)]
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
          limit: int = Query(50, le=1000), offset: int = 0):
    items = payload()["lines"]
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
        words = q.lower().split()
        def hay(l):
            return " ".join([l["title"], l["summary"], l["verdict"], l["next"], *l["loose"],
                             *[t["quote"] or "" for t in l["threads"]]]).lower()
        items = [l for l in items if all(w in hay(l) for w in words)]
    page = items[offset:offset + limit]
    if compact:
        data = payload()
        page = [report.compact(l, data) for l in page]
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
             limit: int = Query(100, le=1000), offset: int = 0):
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
    c = con()
    s = c.execute("SELECT * FROM sessions WHERE id >= ? AND id < ? LIMIT 2", db.prefix_range(session_id)).fetchall()
    if len(s) != 1:
        raise HTTPException(404 if not s else 409, "no such session" if not s else "ambiguous session prefix")
    s = dict(s[0])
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


@app.get("/api/blame", summary="git blame for intent: the session, prompt and idea behind lines of a file")
def get_blame(file: str, start: int | None = Query(None, ge=1), end: int | None = Query(None, ge=1)):
    from . import blame
    target = f"{file}:{start}-{end or start}" if start else file
    try:
        return blame.blame(con(), target)
    except blame.BlameError as exc:
        raise HTTPException(404, str(exc)) from exc


@app.post("/api/dejavu", summary="Earlier ideas a session's prompt resembles, as context for Claude (the prompt hook)")
def dejavu(prompt: str = Body(...), session_id: str | None = Body(None)):
    from . import dejavu as dv
    return dv.check(con(), prompt, session_id) or {"ideas": [], "context": None}


@app.get("/api/rules", summary="Corrections you keep repeating, as rules: the last answer, without a model call")
def get_rules():
    from . import rules
    c = con()
    c.execute(rules.SCHEMA_SQL)
    row = c.execute("SELECT result, created FROM rule_runs ORDER BY created DESC LIMIT 1").fetchone()
    if not row:
        return {"rules": [], "created": None, "note": "run `kifu rules` once"}
    cands = rules.candidates(c)
    return {"rules": rules._checked(json.loads(row["result"]).get("rules", []), cands, rules.rule_files()),
            "created": row["created"]}


@app.get("/api/decisions", summary="Decisions made in sessions, with their reasons and ideas")
def decisions(q: str | None = None, limit: int = Query(50, le=500)):
    from . import notes
    return notes.search(con(), "decision", q, limit=limit)


@app.get("/api/promises", summary="What the assistant said it would do later; open ones unless all=true")
def promises(q: str | None = None, all: bool = False, limit: int = Query(50, le=500)):
    from . import notes
    return notes.search(con(), "promise", q, open_only=not all, limit=limit)


@app.get("/api/habits/slot", summary="The hour of the week you most often start real work, and its next time")
def habits_slot():
    return habits.best_slot(con()) or {"weekday": None, "hour": None, "next": None,
                                       "reason": "not enough recent sessions to tell"}


@app.get("/api/lines/{anchor}/brief", summary="A brief for picking the idea up again in a new session")
def line_brief(anchor: str):
    from . import brief
    c = con()
    data = brief.collect(c)
    found = next((l for l in data["lines"] if l["anchor"] == anchor), None)
    if not found:
        raise HTTPException(404, "no such idea")
    return {"anchor": anchor, "title": found["title"], "brief": brief.build(c, found, data, with_instruction=False)}


@app.get("/api/memory-check", summary="Memory and CLAUDE.md files that name paths, files or projects which are gone")
def memory_check():
    from . import memcheck
    return memcheck.check(con())


@app.get("/api/habits", summary="Rhythm, focus, reply time, juggling, questions left behind")
def get_habits():
    return payload()["habits"]


# ---- marks -------------------------------------------------------------------------------------------------

@app.put("/api/lines/{anchor}/mark", summary="Mark an idea done, dismissed, or open again")
def mark(anchor: str, state: Literal["done", "dismissed", "open"] = Body(..., embed=True),
         note: str = Body("", embed=True)):
    line_ = _line(anchor)
    marks.set_mark(con(), line_["anchor"], state, note)
    _invalidate()
    return _line(line_["anchor"])


@app.put("/api/lines/{anchor}/title", summary="Rename an idea; an empty title restores the analyzed one")
def rename(anchor: str, title: str = Body(..., embed=True)):
    line_ = _line(anchor)
    marks.set_title(con(), line_["anchor"], title)
    _invalidate()
    return _line(line_["anchor"])


@app.put("/api/lines/{anchor}/project", summary="Reassign an idea to another project; empty restores automatic project")
def set_line_project(anchor: str, project: str = Body(..., embed=True)):
    line_ = _line(anchor)
    marks.set_project(con(), line_["anchor"], project)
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
    c = con()
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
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
    c = con()
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    c.execute("""INSERT INTO projects(name, archived, note, created, updated) VALUES (?,?,'',?,?)
                 ON CONFLICT(name) DO UPDATE SET archived=excluded.archived, updated=excluded.updated""",
              (clean, int(archived), now, now))
    c.commit()
    _invalidate()
    return next((p for p in payload()["projects"] if p["name"] == clean), {"name": clean, "archived": archived})


@app.delete("/api/projects/{name:path}", summary="Delete a manually created project entry")
def delete_project(name: str):
    clean = name.strip().strip("/")
    c = con()
    if not c.execute("DELETE FROM projects WHERE name=?", (clean,)).rowcount:
        raise HTTPException(404, "项目记录不存在")
    c.commit()
    _invalidate()
    return {"deleted": clean}


@app.put("/api/sessions/{session_id}/project", summary="Reassign a session to another project; empty restores automatic project")
def set_session_project(session_id: str, project: str = Body(..., embed=True)):
    c = con()
    s = c.execute("SELECT id FROM sessions WHERE id >= ? AND id < ? LIMIT 2", db.prefix_range(session_id)).fetchall()
    if len(s) != 1:
        raise HTTPException(404 if not s else 409, "no such session" if not s else "ambiguous session prefix")
    sid = s[0]["id"]
    clean = project.strip().strip("/")
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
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
    c = con()
    sid = _resolve_session_id(c, session_id)
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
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
    c = con()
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
    c = con()
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    c.executemany(
        "INSERT OR REPLACE INTO session_marks(session_id, state, note, updated) VALUES (?,'archived','',?)",
        [(sid, now) for sid in targets],
    )
    c.commit()
    _invalidate()
    return {"archived": len(targets)}


# ---- corrections -------------------------------------------------------------------------------------------

def _correct(kind, keys):
    c = con()
    cur = c.execute("INSERT INTO corrections(kind, keys, created) VALUES (?,?,?)",
                    (kind, json.dumps(sorted(set(keys))), dt.datetime.now(dt.UTC).isoformat(timespec="seconds")))
    c.commit()
    job = _start("link")
    return {"correction": cur.lastrowid, "job": {k: job[k] for k in ("id", "kind", "status")} if job else None,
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
    return [dict(r, keys=json.loads(r["keys"])) for r in con().execute("SELECT * FROM corrections ORDER BY id")]


@app.delete("/api/corrections/{correction_id}", summary="Take a correction back")
def delete_correction(correction_id: int):
    c = con()
    if not c.execute("DELETE FROM corrections WHERE id=?", (correction_id,)).rowcount:
        raise HTTPException(404, "no such correction")
    c.commit()
    job = _start("link")
    return {"deleted": correction_id, "job": {k: job[k] for k in ("id", "kind", "status")} if job else None}


# ---- jobs --------------------------------------------------------------------------------------------------

_jobs = collections.OrderedDict()
_jobs_lock = threading.Lock()


def _current_job_summary():
    with _jobs_lock:
        for j in reversed(_jobs.values()):
            if j["status"] == "running":
                return {k: j[k] for k in ("id", "kind", "status", "started")}
    return None


def _run_job(job):
    if job["kind"] == "pull":
        steps = ("pull", "scan")
    elif job["kind"] == "sync_link":
        steps = ("pull", "scan", "embed", "link")
    else:
        steps = (job["kind"],)
    cfg = config.get()
    for step in steps:
        job["log"].append(f"[{step}]")
        cmd = [sys.executable, "-m", "kifu", step]
        if step == "link" and not cfg.analysis_configured():
            cmd += ["--backend", "agent"]
        proc = subprocess.Popen(cmd, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                env={**os.environ, "PYTHONUNBUFFERED": "1"})
        for line_ in proc.stdout:
            if "FutureWarning" in line_ or line_.startswith("  warn("):
                continue
            job["log"].append(line_.rstrip())
            del job["log"][:-2000]
        job["exit_code"] = proc.wait()
        if job["exit_code"]:
            break
    job["status"] = "done" if job["exit_code"] == 0 else "failed"
    job["finished"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    if job.get("trigger") == "schedule":
        try:
            c = con()
            sched = _load_schedule(c, compute=False)
            sched["last_run"] = job["finished"]
            sched["last_status"] = job["status"]
            sched["last_job_id"] = job["id"]
            sched["last_error"] = (job["log"][-1] if job["status"] == "failed" and job["log"] else None)
            _save_schedule(c, sched)
        except Exception:
            pass
    _invalidate()


@app.post("/api/jobs", status_code=202, summary="Start pull, scan, embed, analyze, link, sync_link or run in the background")
def start_job(kind: Literal["pull", "scan", "embed", "analyze", "notes", "link", "verify", "run", "drain", "sync_link"] = Body(..., embed=True)):
    cfg = config.get()
    if kind in {"analyze", "notes", "verify", "run", "drain"} and not cfg.analysis_configured():
        raise HTTPException(503, "请先配置分析模型的 API 密钥，或使用 Agent Skill 自主提炼并提交。")
    if kind in {"embed", "link", "sync_link"} and not cfg.embed_configured():
        raise HTTPException(503, "请先配置自行部署的外部向量化服务地址与模型（[embeddings] 或 KIFU_EMBED_URL）。")
    job = _start(kind)
    if job is None:
        with _jobs_lock:
            running = next(j for j in _jobs.values() if j["status"] == "running")
        raise HTTPException(409, f"job {running['id']} ({running['kind']}) is still running")
    return {k: job[k] for k in ("id", "kind", "status", "started")}


# ---- Agent ingestion & distillation API --------------------------------------------------------------------

@app.get("/api/ingest/status", summary="Overview of agent-ingested sessions, pending analysis and cluster queue")
def ingest_status():
    c = con()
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
        res = ingest.ingest_sessions(
            con(),
            items or [],
            auto_embed=bool(payload.get("auto_embed", True)),
            default_host=(payload.get("host") or "agent"),
            default_tool=(payload.get("tool") or "custom"),
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _invalidate()
    return res


@app.get("/api/ingest/pending", summary="Fetch unanalyzed session digests for an external Agent to distill")
def api_ingest_pending(limit: int = Query(10, ge=1, le=50), tool: str | None = None, session_id: str | None = None):
    return ingest.pending_sessions(con(), limit=limit, tool=tool, session_id=session_id)


@app.post("/api/ingest/analysis", summary="Submit Agent-distilled threads and notes (decisions/promises)")
def api_ingest_analysis(payload: dict = Body(...)):
    try:
        res = ingest.ingest_analysis(
            con(),
            payload,
            auto_embed=bool(payload.get("auto_embed", True)),
            auto_link=bool(payload.get("auto_link", True)),
            link_backend=config.get().backend if payload.get("use_server_llm") else "agent",
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _invalidate()
    return res


@app.get("/api/ingest/pending-links", summary="Fetch multi-session thread clusters for an Agent to consolidate")
def api_ingest_pending_links(limit: int = Query(20, ge=1, le=100)):
    try:
        return link.pending_consolidations(con(), limit=limit)
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@app.post("/api/ingest/links", summary="Submit Agent-consolidated multi-session ideas and rebuild the board")
def api_ingest_links(payload: dict = Body(...)):
    try:
        res = ingest.ingest_links(con(), payload)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    _invalidate()
    return res


@app.post("/api/ingest/bundle", summary="One-shot Agent push: sessions + distilled threads/notes + embed + link")
def api_ingest_bundle(payload: dict = Body(...)):
    try:
        res = ingest.ingest_bundle(con(), payload)
    except ValueError as exc:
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


def _load_schedule(c, compute: bool = True) -> dict:
    with _schedule_lock:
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


def _save_schedule(c, sched: dict):
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    keep = {k: sched.get(k, _DEFAULT_SCHEDULE[k]) for k in _DEFAULT_SCHEDULE}
    keep["updated"] = now
    with _schedule_lock:
        c.execute("INSERT OR REPLACE INTO settings(key, value, updated) VALUES ('schedule', ?, ?)",
                  (json.dumps(keep, ensure_ascii=False), now))
        c.commit()
    return keep


@app.get("/api/schedule", summary="Get automatic scheduled sync/organize policy and status")
def get_schedule():
    return _load_schedule(con())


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
    c = con()
    sched = _load_schedule(c, compute=False)
    sched.update({
        "enabled": bool(enabled),
        "mode": mode,
        "interval_minutes": int(interval_minutes),
        "daily_time": daily_time.strip(),
        "kind": kind,
    })
    _save_schedule(c, sched)
    _schedule_event.set()
    return _load_schedule(c)


@app.post("/api/schedule/run-now", status_code=202, summary="Run the configured scheduled job immediately")
def run_schedule_now():
    c = con()
    sched = _load_schedule(c, compute=False)
    kind = sched.get("kind") or "sync_link"
    cfg = config.get()
    if kind == "run" and not cfg.analysis_configured():
        raise HTTPException(503, "请先配置分析模型密钥，或将定时任务类型切换为「仅同步」/「同步并汇总」。")
    if kind == "sync_link" and not cfg.embed_configured():
        raise HTTPException(503, "请先配置外部向量化服务，或将定时任务类型切换为「仅同步」。")
    job = _start(kind, trigger="schedule")
    if job is None:
        with _jobs_lock:
            running = next(j for j in _jobs.values() if j["status"] == "running")
        raise HTTPException(409, f"job {running['id']} ({running['kind']}) is still running")
    return {k: job[k] for k in ("id", "kind", "status", "started")}


def _schedule_tick(c, now_utc: dt.datetime | None = None):
    """Evaluate due scheduled sync/organize policy once (used by watcher thread and unit tests)."""
    now = now_utc or dt.datetime.now(dt.UTC)
    sched = _load_schedule(c, compute=False)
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
        _save_schedule(c, sched)
        return None
    if kind == "sync_link" and not cfg.embed_configured():
        sched.update({"last_run": now.isoformat(timespec="seconds"), "last_status": "skipped",
                      "last_error": "未配置外部向量化服务"})
        _save_schedule(c, sched)
        return None
    job = _start(kind, trigger="schedule")
    if job is not None:
        sched.update({"last_run": now.isoformat(timespec="seconds"), "last_status": "running",
                      "last_job_id": job["id"], "last_error": None})
        _save_schedule(c, sched)
    return job


def _schedule_watcher():
    """Periodically check whether the configured scheduled sync/organize task is due."""
    while True:
        _schedule_event.wait(timeout=30)
        _schedule_event.clear()
        try:
            with contextlib.closing(con()) as c:
                _schedule_tick(c)
        except Exception:
            pass


# ---- queue from the SessionEnd hook ------------------------------------------------------------------------

_queue_event = threading.Event()


@app.post("/api/queue", summary="A session ended (the SessionEnd hook): analyze queued sessions soon")
def queue():
    from . import drain
    _queue_event.set()
    return {"pending": drain.pending()}


def _queue_watcher():
    """Start a drain job when sessions are queued and nothing else runs; the drain waits for the burst to end."""
    from . import drain
    while True:
        _queue_event.wait(timeout=60)
        _queue_event.clear()
        try:
            if drain.pending():
                _start("drain")
        except Exception:  # the watcher must outlive a bad tick
            pass


@app.get("/api/jobs")
def jobs():
    with _jobs_lock:
        return [{k: j[k] for k in ("id", "kind", "status", "started", "finished", "exit_code")} for j in reversed(_jobs.values())]


@app.get("/api/jobs/{job_id}")
def job(job_id: str, tail: int = Query(200, le=2000)):
    with _jobs_lock:
        j = _jobs.get(job_id)
        if not j:
            raise HTTPException(404, "no such job")
        return {**{k: j[k] for k in ("id", "kind", "status", "started", "finished", "exit_code")}, "log": j["log"][-tail:]}
