"""Canonical domain predicates shared across Web API, CLI, MCP, Hooks, Déjà vu, and Verify.

Centralizes the definition of an "open idea" so every interface consistently respects:
  - score > 0 and unmarked (`marks.state IS NULL`)
  - archived projects (`projects.archived = 0`)
  - user project overrides (`COALESCE(marks.project, lines.project)`)
  - personal-only thread filtering
"""
from __future__ import annotations

import json

from .extract import is_project

UNASSIGNED_AREA = "__unassigned__"


def is_personal_only(line: dict) -> bool:
    kinds = line.get("kinds") or ()
    return bool(kinds) and set(kinds) == {"personal"}


def is_unassigned_line(line: dict, known_projects: set[str] | None = None) -> bool:
    areas = line.get("areas") or ()
    if known_projects is not None:
        return not any(a in known_projects for a in areas)
    return not any(is_project(a) for a in areas)


def is_open_idea(line: dict, *, include_personal: bool = False, include_archived: bool = False) -> bool:
    if line.get("score", 0) <= 0 or line.get("mark"):
        return False
    if not include_archived and line.get("archived"):
        return False
    if not include_personal and is_personal_only(line):
        return False
    return True


def filter_lines(
    lines: list[dict],
    *,
    status: set[str] | None = None,
    open_only: bool = False,
    include_personal: bool = False,
    marked: bool | None = None,
    area: str | None = None,
    tool: str | None = None,
    known_projects: set[str] | None = None,
) -> list[dict]:
    items = lines
    if status:
        items = [l for l in items if l["status"] in status]
    if open_only:
        items = [l for l in items if is_open_idea(l, include_personal=include_personal)]
    elif not include_personal:
        items = [l for l in items if not is_personal_only(l)]
    if marked is not None:
        items = [l for l in items if bool(l.get("mark")) == marked]
    if area:
        if area == UNASSIGNED_AREA:
            items = [l for l in items if is_unassigned_line(l, known_projects=known_projects)]
        else:
            items = [l for l in items if area in (l.get("areas") or ()) or l.get("project") == area]
    if tool:
        items = [l for l in items if tool in (l.get("tools") or ())]
    return items


def open_ideas_for_area(con, area: str, top: int = 3) -> list[dict]:
    """SQL query for open, unmarked, non-archived, non-personal-only ideas in a project area."""
    rows = con.execute(
        """SELECT l.id, l.anchor, COALESCE(m.title, l.title) AS title, l.status, l.loose_ends,
                  l.last_ts, l.score, c.settled
           FROM lines l
           LEFT JOIN checks c ON c.anchor = l.anchor
           LEFT JOIN marks m ON m.anchor = l.anchor
           LEFT JOIN projects p ON p.name = COALESCE(m.project, l.project)
           WHERE l.score > 0
             AND m.state IS NULL
             AND COALESCE(p.archived, 0) = 0
             AND (
                 NOT EXISTS (SELECT 1 FROM threads t WHERE t.line_id = l.id)
                 OR EXISTS (SELECT 1 FROM threads t WHERE t.line_id = l.id AND COALESCE(t.kind, '') != 'personal')
             )
             AND (
                 m.project = ?
                 OR (m.project IS NULL AND EXISTS (SELECT 1 FROM json_each(l.areas) WHERE json_each.value = ?))
             )
           ORDER BY l.score DESC""",
        (area, area),
    ).fetchall()
    ideas = []
    for r in rows:
        loose = json.loads(r["loose_ends"] or "[]")
        settled = json.loads(r["settled"] or "[]")
        if loose and len(settled) == len(loose):
            continue
        still_open = [x for i, x in enumerate(loose, 1) if i not in settled]
        ideas.append({
            "anchor": r["anchor"],
            "title": r["title"],
            "status": r["status"],
            "loose": still_open,
            "last": (r["last_ts"] or "")[:10],
        })
        if len(ideas) == top:
            break
    return ideas
