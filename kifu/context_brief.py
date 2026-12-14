"""Ultra-compact (<300 token) startup context brief for any coding agent or hook across devices."""
from __future__ import annotations

import json

from . import domain, knowledge
from .extract import area_of, project_name


def resolve_area(*, project: str | None = None, cwd: str | None = None) -> str | None:
    if project and project.strip() and project.strip() not in ("?", "~"):
        return area_of(project.strip())
    if cwd and cwd.strip():
        proj = project_name(cwd.strip())
        if proj and proj not in ("?", "~") and not proj.startswith("/"):
            return area_of(proj)
    return None


def _global_open_ideas(con, top: int = 2) -> list[dict]:
    rows = con.execute(
        """SELECT l.id, l.anchor, COALESCE(m.title, l.title) AS title, l.status, l.loose_ends,
                  l.last_ts, COALESCE(m.project, l.project) AS project, c.settled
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
           ORDER BY l.score DESC, l.last_ts DESC
           LIMIT ?""",
        (max(1, top * 3),),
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
            "project": r["project"],
            "status": r["status"],
            "loose": still_open,
            "last": (r["last_ts"] or "")[:10],
        })
        if len(ideas) == top:
            break
    return ideas


def _recent_notes(con, kind: str, area: str | None, limit: int) -> list[dict]:
    sql = """SELECT n.ts, n.text, n.because, COALESCE(sp.project, s.project) AS project
             FROM notes n JOIN sessions s ON s.id = n.session_id
             LEFT JOIN session_projects sp ON sp.session_id = s.id
             WHERE n.kind = ?"""
    params: list = [kind]
    if area:
        sql += " AND (COALESCE(sp.project, s.project) = ? OR COALESCE(sp.project, s.project) LIKE ?)"
        params.extend([area, f"{area}/%"])
    sql += " ORDER BY n.ts DESC LIMIT ?"
    params.append(max(1, limit))
    return [
        {"ts": (r["ts"] or "")[:10], "text": r["text"], "because": r["because"] or "", "project": r["project"]}
        for r in con.execute(sql, params).fetchall()
    ]


def build_context(
    con,
    *,
    project: str | None = None,
    cwd: str | None = None,
    limit_ideas: int = 2,
    limit_promises: int = 1,
    limit_decisions: int = 2,
    limit_rules: int = 4,
) -> dict:
    """Build a compact startup context brief (<300 tokens) for hooks, CLI, and remote agents."""
    area = resolve_area(project=project, cwd=cwd)
    if area:
        ideas = domain.open_ideas_for_area(con, area, top=max(1, limit_ideas))
    else:
        ideas = _global_open_ideas(con, top=max(1, limit_ideas))

    promises = _recent_notes(con, "promise", area, limit_promises)
    decisions = _recent_notes(con, "decision", area, limit_decisions)
    approved_rules = knowledge.list_rules(con, status="approved", scope=area, check_paths=False)[: max(0, limit_rules)]

    header = f"Kifu 上下文简报 · {area}" if area else "Kifu 全局上下文简报"
    lines = [f"## {header}"]
    if ideas:
        lines.append("**待继续想法**")
        for i in ideas:
            nxt = f" → {i['loose'][0][:70]}" if i.get("loose") else ""
            lines.append(f"- [{i['status']}] {i['title'][:64]} (`{i['anchor']}`){nxt}")
    if promises:
        lines.append("**未兑现承诺**")
        for p in promises:
            lines.append(f"- ({p['ts']}) {p['text'][:90]}")
    if decisions:
        lines.append("**关键历史决策**")
        for d in decisions:
            why = f"（{d['because'][:50]}）" if d["because"] else ""
            lines.append(f"- {d['text'][:80]}{why}")
    if approved_rules:
        lines.append("**已批准规则**")
        for r in approved_rules:
            lines.append(f"- {r['rule'][:90]}")
    if len(lines) == 1:
        lines.append("（当前项目暂无待继续想法、未兑现承诺或已批准规则）")

    text = "\n".join(lines) + "\n"
    return {
        "area": area,
        "ideas": ideas,
        "promises": promises,
        "decisions": decisions,
        "rules": [{"id": r["id"], "rule": r["rule"], "scope": r["scope"]} for r in approved_rules],
        "text": text,
        "approx_tokens": max(1, int(len(text) / 3.0)),
    }
