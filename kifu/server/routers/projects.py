"""Project registry, creation, archival, and deletion routes."""
from __future__ import annotations

import datetime as dt

from fastapi import APIRouter, Body, HTTPException

from ..cache import invalidate, payload
from ..deps import managed_con

router = APIRouter()


@router.get("/api/projects", summary="List all discovered and manually created projects with archive status")
def list_projects():
    return payload()["projects"]


@router.post("/api/projects", status_code=201, summary="Create a project (or update its note)")
def create_project(name: str = Body(..., embed=True), note: str = Body("", embed=True)):
    clean = name.strip().strip("/")
    if not clean:
        raise HTTPException(422, "项目名称不能为空")
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    with managed_con() as c:
        c.execute("""INSERT INTO projects(name, archived, note, created, updated) VALUES (?,0,?,?,?)
                     ON CONFLICT(name) DO UPDATE SET note=excluded.note, updated=excluded.updated""",
                  (clean, note.strip(), now, now))
        c.commit()
    invalidate()
    return next((p for p in payload()["projects"] if p["name"] == clean), {"name": clean, "archived": False, "note": note.strip()})


@router.put("/api/projects/{name:path}/archive", summary="Archive or unarchive a project")
def archive_project(name: str, archived: bool = Body(..., embed=True)):
    clean = name.strip().strip("/")
    if not clean:
        raise HTTPException(422, "项目名称不能为空")
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    with managed_con() as c:
        c.execute("""INSERT INTO projects(name, archived, note, created, updated) VALUES (?,?,'',?,?)
                     ON CONFLICT(name) DO UPDATE SET archived=excluded.archived, updated=excluded.updated""",
                  (clean, int(archived), now, now))
        c.commit()
    invalidate()
    return next((p for p in payload()["projects"] if p["name"] == clean), {"name": clean, "archived": archived})


@router.delete("/api/projects/{name:path}", summary="Delete a manually created project entry")
def delete_project(name: str):
    clean = name.strip().strip("/")
    with managed_con() as c:
        if not c.execute("DELETE FROM projects WHERE name=?", (clean,)).rowcount:
            raise HTTPException(404, "项目记录不存在")
        c.commit()
    invalidate()
    return {"deleted": clean}
