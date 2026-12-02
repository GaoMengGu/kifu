"""Session listing, inspection, project reassignment, archiving, and reanalysis routes."""
from __future__ import annotations

import datetime as dt
import json
from typing import Literal

from fastapi import APIRouter, Body, Query

from ..cache import invalidate, payload
from ..deps import managed_con, resolve_session_id

router = APIRouter()


@router.get("/api/sessions")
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


@router.get("/api/sessions/{session_id}", summary="One session: turns, threads, evidence")
def session(session_id: str, turns: bool = True):
    with managed_con() as c:
        sid = resolve_session_id(c, session_id)
        s = dict(c.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone())
        out = {
            "session": s,
            "threads": [
                dict(t, loose_ends=json.loads(t["loose_ends"] or "[]"), keywords=json.loads(t["keywords"] or "[]"))
                for t in c.execute("""SELECT id, title, summary, kind, status, first_turn, last_turn, first_ts, last_ts,
                                     quote, next_step, keywords, loose_ends, line_id FROM threads
                                     WHERE session_id=? ORDER BY first_ts""", (s["id"],))
            ],
            "evidence": {e["kind"]: e["n"] for e in c.execute(
                "SELECT kind, COUNT(*) n FROM evidence WHERE session_id=? GROUP BY kind", (s["id"],))},
        }
        if turns:
            out["turns"] = [dict(t) for t in c.execute(
                "SELECT idx, ts, ended, prompt, reply, n_tools, dup_of FROM turns WHERE session_id=? ORDER BY idx", (s["id"],))]
        return out


@router.put("/api/sessions/{session_id}/project", summary="Reassign a session to another project; empty restores automatic project")
def set_session_project(session_id: str, project: str = Body(..., embed=True)):
    clean = project.strip().strip("/")
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    with managed_con() as c:
        sid = resolve_session_id(c, session_id)
        if not clean:
            c.execute("DELETE FROM session_projects WHERE session_id=?", (sid,))
        else:
            c.execute("""INSERT INTO projects(name, archived, note, created, updated) VALUES (?,0,'',?,?)
                         ON CONFLICT(name) DO NOTHING""", (clean, now, now))
            c.execute("INSERT OR REPLACE INTO session_projects(session_id, project, updated) VALUES (?,?,?)", (sid, clean, now))
        c.commit()
    invalidate()
    return next(x for x in payload()["sessions"] if x["id"] == sid)


@router.put("/api/sessions/{session_id}/mark", summary="Archive or restore a session (e.g. dismiss a no-thread session)")
def set_session_mark(session_id: str,
                     state: Literal["archived", "open"] = Body(..., embed=True),
                     note: str = Body("", embed=True)):
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    with managed_con() as c:
        sid = resolve_session_id(c, session_id)
        if state == "open":
            c.execute("DELETE FROM session_marks WHERE session_id=?", (sid,))
        else:
            c.execute("INSERT OR REPLACE INTO session_marks(session_id, state, note, updated) VALUES (?,?,?,?)",
                      (sid, state, note.strip(), now))
        c.commit()
    invalidate()
    return next(x for x in payload()["sessions"] if x["id"] == sid)


@router.post("/api/sessions/{session_id}/reanalyze", summary="Reset a session back to pending analysis (for rerun or Agent distillation)")
def reanalyze_session(session_id: str):
    with managed_con() as c:
        sid = resolve_session_id(c, session_id)
        c.execute("DELETE FROM analyzed WHERE session_id=?", (sid,))
        c.execute("DELETE FROM session_marks WHERE session_id=?", (sid,))
        c.commit()
    invalidate()
    return next(x for x in payload()["sessions"] if x["id"] == sid)


@router.post("/api/sessions/archive-no-threads", summary="Batch archive all unarchived no-thread sessions (optionally filtered by session_ids)")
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
    with managed_con() as c:
        c.executemany(
            "INSERT OR REPLACE INTO session_marks(session_id, state, note, updated) VALUES (?,'archived','',?)",
            [(sid, now) for sid in targets],
        )
        c.commit()
    invalidate()
    return {"archived": len(targets)}
