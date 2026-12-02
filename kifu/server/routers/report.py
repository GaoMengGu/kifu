"""Read-only analytics, report, overview, digest, habits, blame, dejavu, rules, notes, and memory-check routes."""
from __future__ import annotations

import hashlib
import json
import os

from fastapi import APIRouter, Body, HTTPException, Query, Request
from fastapi.responses import Response

from ... import auth, config, domain, habits, report
from ..cache import payload, payload_json_and_etag, payload_with_meta
from ..deps import etag_matches, managed_con
from ..jobs import current_job_summary

router = APIRouter()


@router.get("/api/report", summary="Everything the web app shows, in one payload")
def get_report(request: Request):
    raw, etag = payload_json_and_etag()
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    return Response(content=raw, media_type="application/json", headers=headers)


@router.get("/api/stats")
def stats():
    return payload()["stats"]


@router.get("/api/overview", summary="Header numbers, habit summary, top open ideas, questions left behind")
def overview(request: Request, response: Response, top: int = Query(5, ge=0, le=50)):
    data, sessions_by_id, base_etag = payload_with_meta()
    job_sum = current_job_summary()
    etag = f'"{hashlib.sha256(f"{base_etag}:{top}:{job_sum}".encode()).hexdigest()[:16]}"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if etag_matches(request, etag):
        return Response(status_code=304, headers=headers)
    response.headers.update(headers)
    open_lines = [l for l in data["lines"] if domain.is_open_idea(l)]
    cfg = config.get()
    return {
        "stats": data["stats"],
        "summary": data["habits"].get("summary", {}),
        "top": [report.compact(l, data, sessions_by_id=sessions_by_id) for l in open_lines[:top]],
        "left_behind": data["habits"].get("questions", {}).get("left_behind", [])[:10],
        "job": job_sum,
        "config": {
            "user": cfg.user, "timezone": data["habits"].get("timezone"),
            "hosts": [s.host for s in cfg.source_list()], "backend": cfg.backend, "demo": cfg.demo,
        },
    }


@router.get("/api/digest", summary="Open ideas that went quiet, as structured items and as a ready message")
def digest(quiet_days: int = Query(21, ge=0), limit: int = Query(5, ge=1, le=50)):
    data, sessions_by_id, _ = payload_with_meta()
    items = [report.compact(l, data, sessions_by_id=sessions_by_id) for l in data["lines"] if domain.is_open_idea(l)]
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


@router.get("/api/blame", summary="git blame for intent: the session, prompt and idea behind lines of a file")
def get_blame(file: str, start: int | None = Query(None, ge=1), end: int | None = Query(None, ge=1)):
    from ... import blame
    target = f"{file}:{start}-{end or start}" if start else file
    abs_path, _, _ = blame.parse_target(target)
    with managed_con() as c:
        if not _blame_path_allowed(c, abs_path):
            raise HTTPException(403, "file path is outside configured project roots and recorded session directories")
        try:
            return blame.blame(c, target)
        except blame.BlameError as exc:
            raise HTTPException(404, str(exc)) from exc


@router.post("/api/dejavu", summary="Earlier ideas a session's prompt resembles, as context for Claude (the prompt hook)")
def dejavu(prompt: str = Body(...), session_id: str | None = Body(None)):
    from ... import dejavu as dv
    with managed_con() as c:
        return dv.check(c, prompt, session_id) or {"ideas": [], "context": None}


@router.get("/api/rules", summary="Corrections you keep repeating, as rules: the last answer, without a model call")
def get_rules():
    from ... import rules
    with managed_con() as c:
        if c.execute("PRAGMA user_version").fetchone()[0] == 0:
            c.execute(rules.SCHEMA_SQL)
        row = c.execute("SELECT result, created FROM rule_runs ORDER BY created DESC LIMIT 1").fetchone()
        if not row:
            return {"rules": [], "created": None, "note": "run `kifu rules` once"}
        cands = rules.candidates(c)
        return {
            "rules": rules._checked(json.loads(row["result"]).get("rules", []), cands, rules.rule_files()),
            "created": row["created"],
        }


@router.get("/api/decisions", summary="Decisions made in sessions, with their reasons and ideas")
def decisions(q: str | None = None, limit: int = Query(50, ge=1, le=500)):
    from ... import notes
    with managed_con() as c:
        return notes.search(c, "decision", q, limit=limit)


@router.get("/api/promises", summary="What the assistant said it would do later; open ones unless all=true")
def promises(q: str | None = None, all: bool = False, limit: int = Query(50, ge=1, le=500)):
    from ... import notes
    with managed_con() as c:
        return notes.search(c, "promise", q, open_only=not all, limit=limit)


@router.get("/api/habits/slot", summary="The hour of the week you most often start real work, and its next time")
def habits_slot():
    with managed_con() as c:
        return habits.best_slot(c) or {"weekday": None, "hour": None, "next": None,
                                       "reason": "not enough recent sessions to tell"}


@router.get("/api/memory-check", summary="Memory and CLAUDE.md files that name paths, files or projects which are gone")
def memory_check():
    from ... import memcheck
    with managed_con() as c:
        return memcheck.check(c)


@router.get("/api/habits", summary="Rhythm, focus, reply time, juggling, questions left behind")
def get_habits():
    return payload()["habits"]
