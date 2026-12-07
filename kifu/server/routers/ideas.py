"""Ideas (lines), marks, renames, project reassignment, briefs, and clustering corrections routes."""
from __future__ import annotations

import datetime as dt
import json
from typing import Literal

from fastapi import APIRouter, Body, HTTPException, Query

from ... import db, domain, marks, report
from ..cache import invalidate, payload, payload_with_meta
from ..deps import managed_con
from ..jobs import start_job_bg

router = APIRouter()


def _line(anchor: str) -> dict:
    for l in payload()["lines"]:
        if l["anchor"] == anchor or str(l["id"]) == anchor:
            return l
    raise HTTPException(404, f"no idea with anchor {anchor}")


@router.get("/api/lines", summary="Ideas followed across sessions")
def lines(
    status: str | None = Query(None, description="comma separated: shipped,started,proposed,parked,dropped,answered"),
    open_only: bool = Query(False, alias="open", description="only open, unmarked ideas"),
    area: str | None = None,
    q: str | None = None,
    marked: bool | None = None,
    tool: str | None = None,
    personal: bool = Query(False, description="include ideas that are only private conversation"),
    compact: bool = Query(False, description="short items for agents and notifications"),
    limit: int = Query(50, ge=1, le=1000),
    offset: int = Query(0, ge=0),
):
    data, sessions_by_id, _ = payload_with_meta()
    known_projects = {p["name"] for p in data.get("projects") or []}
    items = domain.filter_lines(
        data["lines"],
        status=set(status.split(",")) if status else None,
        open_only=open_only,
        include_personal=personal,
        marked=marked,
        area=area,
        tool=tool,
        known_projects=known_projects,
    )
    if q:
        with managed_con() as c:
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


@router.get("/api/lines/{anchor}", summary="One idea with its trail through sessions")
def line(anchor: str):
    return _line(anchor)


@router.get("/api/lines/{anchor}/brief", summary="A brief for picking the idea up again in a new session")
def line_brief(anchor: str):
    from ... import brief
    data = payload()
    found = next((l for l in data["lines"] if l["anchor"] == anchor), None)
    if not found:
        raise HTTPException(404, "no such idea")
    with managed_con() as c:
        return {"anchor": anchor, "title": found["title"], "brief": brief.build(c, found, data, with_instruction=False)}


@router.put("/api/lines/{anchor}/mark", summary="Mark an idea done, parked, dismissed, or open again")
def mark(anchor: str, state: Literal["done", "parked", "dismissed", "open"] = Body(..., embed=True),
         note: str = Body("", embed=True)):
    line_ = _line(anchor)
    with managed_con() as c:
        marks.set_mark(c, line_["anchor"], state, note)
    invalidate()
    return _line(line_["anchor"])


@router.put("/api/lines/{anchor}/title", summary="Rename an idea; an empty title restores the analyzed one")
def rename(anchor: str, title: str = Body(..., embed=True)):
    line_ = _line(anchor)
    with managed_con() as c:
        marks.set_title(c, line_["anchor"], title)
    invalidate()
    return _line(line_["anchor"])


@router.put("/api/lines/{anchor}/project", summary="Reassign an idea to another project; empty restores automatic project")
def set_line_project(anchor: str, project: str = Body(..., embed=True)):
    line_ = _line(anchor)
    with managed_con() as c:
        marks.set_project(c, line_["anchor"], project)
    invalidate()
    return _line(line_["anchor"])


def _correct(kind: str, keys: list[str]) -> dict:
    with managed_con() as c:
        cur = c.execute(
            "INSERT INTO corrections(kind, keys, created) VALUES (?,?,?)",
            (kind, json.dumps(sorted(set(keys))), dt.datetime.now(dt.UTC).isoformat(timespec="seconds")),
        )
        c.commit()
        cid = cur.lastrowid
    job = start_job_bg("link")
    return {
        "correction": cid,
        "job": {k: job[k] for k in ("id", "kind", "status")} if job else None,
        "note": None if job else "another job is running; the correction applies on the next link",
    }


@router.post("/api/lines/{anchor}/merge", summary="These two ideas are one: keep their threads together")
def merge(anchor: str, into: str = Body(..., embed=True)):
    a, b = _line(anchor), _line(into)
    if a["anchor"] == b["anchor"]:
        raise HTTPException(400, "an idea cannot be merged with itself")
    return _correct("merge", [t["key"] for t in a["threads"] + b["threads"]])


@router.post("/api/lines/{anchor}/detach", summary="This thread is not part of the idea: make it an idea of its own")
def detach(anchor: str, thread: str = Body(..., embed=True, description="the thread's key")):
    line_ = _line(anchor)
    if thread not in {t["key"] for t in line_["threads"]}:
        raise HTTPException(404, "that thread is not part of this idea")
    if len(line_["threads"]) < 2:
        raise HTTPException(400, "an idea with one thread has nothing to detach from")
    return _correct("detach", [thread])


@router.get("/api/corrections")
def corrections():
    with managed_con() as c:
        return [dict(r, keys=json.loads(r["keys"])) for r in c.execute("SELECT * FROM corrections ORDER BY id")]


@router.delete("/api/corrections/{correction_id}", summary="Take a correction back")
def delete_correction(correction_id: int):
    with managed_con() as c:
        if not c.execute("DELETE FROM corrections WHERE id=?", (correction_id,)).rowcount:
            raise HTTPException(404, "no such correction")
        c.commit()
    job = start_job_bg("link")
    return {"deleted": correction_id, "job": {k: job[k] for k in ("id", "kind", "status")} if job else None}
