"""kifu dashboard backend, mounted at /api/plugins/kifu/ by the Hermes dashboard.

It holds no data: every route forwards to the kifu service, so the browser only ever talks to the dashboard
(and its authentication), and kifu can stay bound to 127.0.0.1.
"""
# No `from __future__ import annotations`: the dashboard loads this file by path, outside sys.modules, and
# pydantic could not resolve the request models from string annotations.
import importlib.util
import urllib.parse
from pathlib import Path
from typing import Literal

try:
    from fastapi import APIRouter, HTTPException
    from pydantic import BaseModel
except Exception:  # importable without FastAPI, for standalone checks
    class APIRouter:  # type: ignore
        def __getattr__(self, _name):
            return lambda *_a, **_k: (lambda fn: fn)

    class HTTPException(Exception):  # type: ignore
        def __init__(self, status_code=500, detail=""):
            super().__init__(detail)
            self.status_code, self.detail = status_code, detail

    class BaseModel:  # type: ignore
        pass

# The dashboard loads this file by path, not as a package; the plugin directory may be a symlink.
_spec = importlib.util.spec_from_file_location("_kifu_client", Path(__file__).resolve().parent.parent / "kifu_client.py")
client = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(client)  # type: ignore[union-attr]

router = APIRouter()


def _call(method, path, params=None, body=None):
    try:
        status, data = client.request(method, path, params=params, body=body)
    except client.KifuUnavailable as exc:
        raise HTTPException(502, str(exc)) from exc
    if status >= 400:
        detail = data.get("detail") if isinstance(data, dict) else data
        raise HTTPException(status, detail or f"kifu answered {status}")
    return data


class Mark(BaseModel):
    state: Literal["done", "dismissed", "open"]
    note: str = ""


class Job(BaseModel):
    kind: Literal["pull", "sync_link", "link", "run"]


# ── projects: effort per project, from ~/.hermes/scripts/project_time.py ──────────────────
# Not kifu's own data model: the script reads kifu's turn timestamps, Hermes' project store and the
# kanban runs, and answers "when was work done on this, and how long". kifu owns the timestamps and
# this tab already promises "how you work", so the view lives here until Growbox has its own tab.
PROJECT_TIME = Path.home() / ".hermes" / "scripts" / "project_time.py"


def _project_time(args: list) -> dict:
    import json as _json
    import subprocess
    import sys as _sys
    if not PROJECT_TIME.exists():
        raise HTTPException(501, f"{PROJECT_TIME} is not installed")
    run = subprocess.run([_sys.executable, str(PROJECT_TIME)] + args + ["--json"],
                         capture_output=True, text=True, timeout=300)
    if run.returncode != 0:
        raise HTTPException(500, (run.stderr or run.stdout or "project_time failed").strip()[:400])
    try:
        return _json.loads(run.stdout)
    except ValueError as exc:
        raise HTTPException(500, f"project_time did not return JSON: {exc}") from exc


@router.get("/projects")
def projects():
    """Every measurable project: the Hermes projects, plus overlay-only ones."""
    import sqlite3
    import sys as _sys
    parent_dir = str(PROJECT_TIME.parent)
    if parent_dir not in _sys.path:
        _sys.path.insert(0, parent_dir)
    try:
        import project_time as pt
    except Exception as exc:  # the script is optional
        raise HTTPException(501, f"project_time.py not importable: {exc}") from exc
    try:
        known = pt.hermes_projects()
        overlay = pt.load_overlay()
    except (sqlite3.Error, OSError) as exc:
        raise HTTPException(500, str(exc)) from exc
    out = []
    for key in sorted(set(known) | set(overlay)):
        base = known.get(key, {})
        over = overlay.get(key, {})
        out.append({"key": key, "label": base.get("label") or over.get("label") or key,
                    "board": base.get("board"), "hermes": key in known,
                    "keywords": over.get("keywords") or []})
    return {"projects": out}


@router.get("/projects/{key}")
def project_time(key: str, weeks: int = 26, done_since: str = "30d"):
    if not key or key.startswith("-"):
        raise HTTPException(422, "invalid project key")
    if done_since.startswith("-"):
        raise HTTPException(422, "invalid done_since filter")
    data = _project_time(["--project", key, "--done-since", done_since])
    days = data.get("days") or {}
    minutes = sum(days.values())
    agent = sum(c.get("run_minutes", 0) for c in data.get("cards") or [])
    commits = sum(t.get("commits", 0) for _d, t in (data.get("repos") or {}).values())
    return {"project": data.get("project"), "days": days, "weeks": weeks,
            "totals": {"minutes": round(minutes, 1), "days_worked": len(days),
                       "agent_minutes": round(agent, 1), "commits": commits,
                       "first": min(days) if days else None, "last": max(days) if days else None},
            "sessions": data.get("sessions") or {}, "cards": data.get("cards") or [],
            "done": data.get("done") or {"cards": [], "other_on_board": 0, "since": None}}


@router.get("/overview")
def overview():
    data = _call("GET", "/api/overview", params={"top": 5})
    data["kifu_url"] = client.base_url()
    return data


@router.get("/lines")
def lines(q: str = "", area: str = "", tool: str = "", marked: str = "", limit: int = 50, offset: int = 0):
    params = {"compact": "true", "q": q, "area": area, "tool": tool, "limit": limit, "offset": offset}
    if marked == "true":
        params["marked"] = "true"
    else:
        params["open"] = "true"
    return _call("GET", "/api/lines", params=params)


@router.get("/lines/{anchor}")
def line(anchor: str):
    return _call("GET", f"/api/lines/{urllib.parse.quote(anchor, safe='')}")


@router.put("/lines/{anchor}/mark")
def mark(anchor: str, body: Mark):
    return _call("PUT", f"/api/lines/{urllib.parse.quote(anchor, safe='')}/mark", body={"state": body.state, "note": body.note})


@router.post("/jobs")
def start_job(body: Job):
    return _call("POST", "/api/jobs", body={"kind": body.kind})


@router.get("/jobs/{job_id}")
def job(job_id: str):
    return _call("GET", f"/api/jobs/{job_id}", params={"tail": 1})
