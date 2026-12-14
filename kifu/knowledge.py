"""Rule approval pool, stale-path inspection, and AGENTS.md / SKILL.md / Obsidian Markdown export."""
from __future__ import annotations

import datetime as dt
import io
import json
import re
import zipfile

from . import domain, memcheck, report
from .extract import area_of

VALID_RULE_STATUSES = ("candidate", "approved", "dismissed", "stale")
FENCE_START = "<!-- kifu:rules:start -->"
FENCE_END = "<!-- kifu:rules:end -->"


def _now_iso() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _ensure_table(con) -> None:
    con.execute(
        """CREATE TABLE IF NOT EXISTS approved_rules(
           id INTEGER PRIMARY KEY, rule TEXT NOT NULL, scope TEXT DEFAULT 'global', why TEXT DEFAULT '',
           source TEXT DEFAULT 'manual', status TEXT DEFAULT 'candidate', created TEXT, updated TEXT)"""
    )


def _normalize_scope(scope: str | None) -> str:
    s = (scope or "").strip()
    if not s or s.lower() == "global":
        return "global"
    if s.startswith(("project:", "tool:")):
        return s
    return f"project:{s}"


def _serialize_rule(row, *, check_paths: bool = False) -> dict:
    item = {
        "id": row["id"],
        "rule": row["rule"],
        "scope": row["scope"] or "global",
        "why": row["why"] or "",
        "source": row["source"] or "manual",
        "status": row["status"] or "candidate",
        "created": row["created"],
        "updated": row["updated"],
    }
    if check_paths:
        findings = memcheck.path_findings("approved_rules", item["rule"])
        item["stale_paths"] = [f["path"] for f in findings]
    return item


def list_rules(
    con,
    *,
    status: str | None = None,
    scope: str | None = None,
    check_paths: bool = True,
) -> list[dict]:
    _ensure_table(con)
    sql = "SELECT * FROM approved_rules WHERE 1=1"
    params: list = []
    if status:
        statuses = [s.strip() for s in status.split(",") if s.strip()]
        sql += f" AND status IN ({','.join('?' * len(statuses))})"
        params.extend(statuses)
    if scope:
        norm = _normalize_scope(scope)
        if norm == "global":
            sql += " AND scope = 'global'"
        else:
            sql += " AND scope IN ('global', ?)"
            params.append(norm)
    sql += " ORDER BY CASE status WHEN 'candidate' THEN 0 WHEN 'approved' THEN 1 WHEN 'stale' THEN 2 ELSE 3 END, updated DESC, id DESC"
    return [_serialize_rule(r, check_paths=check_paths) for r in con.execute(sql, params).fetchall()]


def create_rule(
    con,
    *,
    rule: str,
    scope: str = "global",
    why: str = "",
    source: str = "manual",
    status: str = "candidate",
) -> dict:
    _ensure_table(con)
    text = (rule or "").strip()
    if not text:
        raise ValueError("rule text cannot be empty")
    if status not in VALID_RULE_STATUSES:
        raise ValueError(f"invalid rule status {status!r}; expected one of {VALID_RULE_STATUSES}")
    norm_scope = _normalize_scope(scope)
    now = _now_iso()

    existing = con.execute(
        "SELECT * FROM approved_rules WHERE LOWER(TRIM(rule)) = LOWER(?) AND scope = ?",
        (text, norm_scope),
    ).fetchone()
    if existing:
        # Preserve already-approved rules rather than downgrading them to candidate.
        new_status = existing["status"] if (existing["status"] == "approved" and status == "candidate") else status
        new_why = (why or "").strip() or existing["why"] or ""
        con.execute(
            "UPDATE approved_rules SET rule=?, why=?, status=?, updated=? WHERE id=?",
            (text, new_why, new_status, now, existing["id"]),
        )
        con.commit()
        row = con.execute("SELECT * FROM approved_rules WHERE id=?", (existing["id"],)).fetchone()
        return _serialize_rule(row, check_paths=True)

    cur = con.execute(
        """INSERT INTO approved_rules(rule, scope, why, source, status, created, updated)
           VALUES (?,?,?,?,?,?,?)""",
        (text, norm_scope, (why or "").strip(), (source or "manual").strip(), status, now, now),
    )
    con.commit()
    row = con.execute("SELECT * FROM approved_rules WHERE id=?", (cur.lastrowid,)).fetchone()
    return _serialize_rule(row, check_paths=True)


def update_rule(
    con,
    rule_id: int,
    *,
    rule: str | None = None,
    scope: str | None = None,
    why: str | None = None,
    status: str | None = None,
) -> dict | None:
    _ensure_table(con)
    row = con.execute("SELECT * FROM approved_rules WHERE id=?", (rule_id,)).fetchone()
    if not row:
        return None
    if status is not None and status not in VALID_RULE_STATUSES:
        raise ValueError(f"invalid rule status {status!r}; expected one of {VALID_RULE_STATUSES}")
    new_rule = row["rule"] if rule is None else rule.strip()
    if not new_rule:
        raise ValueError("rule text cannot be empty")
    new_scope = row["scope"] if scope is None else _normalize_scope(scope)
    new_why = row["why"] if why is None else why.strip()
    new_status = row["status"] if status is None else status
    con.execute(
        "UPDATE approved_rules SET rule=?, scope=?, why=?, status=?, updated=? WHERE id=?",
        (new_rule, new_scope, new_why, new_status, _now_iso(), rule_id),
    )
    con.commit()
    updated = con.execute("SELECT * FROM approved_rules WHERE id=?", (rule_id,)).fetchone()
    return _serialize_rule(updated, check_paths=True)


def delete_rule(con, rule_id: int) -> bool:
    _ensure_table(con)
    changed = con.execute("DELETE FROM approved_rules WHERE id=?", (rule_id,)).rowcount
    con.commit()
    return bool(changed)


def rules_meta(con) -> dict:
    """Status counts and distinct scopes for filter chips in the Rules Approval UI."""
    _ensure_table(con)
    counts = {"all": 0, "candidate": 0, "approved": 0, "stale": 0, "dismissed": 0}
    for row in con.execute("SELECT status, COUNT(*) AS n FROM approved_rules GROUP BY status").fetchall():
        st = row["status"] or "candidate"
        if st in counts:
            counts[st] = int(row["n"])
        counts["all"] += int(row["n"])
    scopes = [r[0] for r in con.execute("SELECT DISTINCT scope FROM approved_rules ORDER BY scope").fetchall() if r[0]]
    return {"counts": counts, "scopes": scopes}


def preview_rule_candidates(con, *, project: str | None = None, limit: int = 20) -> list[dict]:
    """Preview genuinely distilled standing rule candidates from `rule_runs` (excludes one-off task decisions/ADRs)."""
    _ensure_table(con)
    existing = {
        (r["rule"].strip().lower(), r["scope"] or "global")
        for r in con.execute("SELECT rule, scope FROM approved_rules").fetchall()
    }
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()

    try:
        rr = con.execute("SELECT result FROM rule_runs ORDER BY created DESC LIMIT 1").fetchone()
    except Exception:
        rr = None
    if rr and rr["result"]:
        try:
            parsed = json.loads(rr["result"])
        except ValueError:
            parsed = {}
        for item in parsed.get("rules") or []:
            text = (item.get("rule") or "").strip()
            if not text:
                continue
            sc = _normalize_scope(item.get("scope"))
            if project and sc not in ("global", _normalize_scope(project)):
                continue
            key = (text.lower(), sc)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "rule": text,
                "scope": sc,
                "why": (item.get("why") or "源自跨会话重复纠正提炼").strip(),
                "source": "recurring",
                "ts": "",
                "already_exists": key in existing,
            })
            if len(out) >= limit:
                break
    return out


_STANDING_DECISION_RE = re.compile(
    r"(?:必须|不要|禁止|严禁|统一|保持|默认|优先|规范|避免|原则|一律|零依赖|零新增|纯标准库|标准库|双语|只读|只允许|门禁|"
    r"\b(?:never|always|must|avoid|zero|stdlib|bilingual|strict|convention|standard)\b)",
    re.I,
)


def _pull_standing_decisions(con, *, project: str | None = None, limit: int = 30) -> tuple[int, list[dict]]:
    sql = """SELECT n.text, n.because, n.ts, COALESCE(sp.project, s.project) AS proj
             FROM notes n JOIN sessions s ON s.id = n.session_id
             LEFT JOIN session_projects sp ON sp.session_id = s.id
             WHERE n.kind = 'decision'"""
    params: list = []
    if project:
        sql += " AND (COALESCE(sp.project, s.project) = ? OR COALESCE(sp.project, s.project) LIKE ?)"
        params.extend([project, f"{project}/%"])
    sql += " ORDER BY n.ts DESC LIMIT 200"
    matched: list[dict] = []
    for row in con.execute(sql, params).fetchall():
        combined = f"{row['text'] or ''} {row['because'] or ''}"
        if not _STANDING_DECISION_RE.search(combined):
            continue
        area = area_of(row["proj"] or "")
        matched.append({
            "project": area if area and area not in ("?", "~") else "global",
            "ts": (row["ts"] or "")[:10],
            "text": (row["text"] or "").strip(),
            "because": (row["because"] or "").strip(),
        })
    return len(matched), matched[: max(1, min(limit, 50))]


def pull_correction_candidates(con, *, project: str | None = None, limit: int = 60, offset: int = 0) -> dict:
    """Return high-recall 3-channel signals (corrections/preferences, constraint-like decisions, existing rules) for MCP rule distillation."""
    from . import config, rules

    _ensure_table(con)
    clean_proj = (project or "").strip()
    if clean_proj.lower() in ("", "all", "global"):
        proj_filter = None
    else:
        proj_filter = clean_proj.removeprefix("project:")

    raw = rules.candidates(con, limit=400, include_preferences=True)
    if proj_filter:
        proj_low = proj_filter.lower()
        raw = [
            c for c in raw
            if area_of(c.get("project") or "").lower() == proj_low
            or (c.get("project") or "").lower() == proj_low
        ]
    total_available = len(raw)
    page_size = max(1, min(int(limit or 60), 120))
    start = max(0, int(offset or 0))
    selected = raw[start : start + page_size]
    has_more = (start + len(selected)) < total_available

    total_standing_decisions, standing_decisions = _pull_standing_decisions(con, project=proj_filter, limit=30)
    existing_rules = [
        {"rule": r["rule"], "scope": r["scope"], "status": r["status"]}
        for r in list_rules(con, status="approved,candidate", scope=project, check_paths=False)
    ]
    return {
        "language": config.get().language,
        "total_available": total_available,
        "offset": start,
        "limit": page_size,
        "has_more": has_more,
        "next_offset": (start + len(selected)) if has_more else None,
        "total_corrections": len(selected),
        "total_standing_decisions": total_standing_decisions,
        "existing_rules": existing_rules,
        "corrections": selected,
        "standing_decisions": standing_decisions if start == 0 else [],
        "instructions": (
            "Synthesize reusable, lasting coding/workflow/communication rules suitable for AGENTS.md or global rules "
            "from BOTH 'corrections' (includes signal='strong' corrections and signal='preference' positive habits) "
            "AND 'standing_decisions' (engineering/workflow constraints recorded in past sessions). "
            "If 'has_more' is true, call pull_candidates again with offset=next_offset so older recurring preferences are not missed. "
            "STRICTLY EXCLUDE one-off task ADRs, bug reports, pure questions, temporary deployment choices, or feature specs. "
            "Classify scope conservatively: use 'global' ONLY for cross-project personal habits (e.g. PR format, privacy, zero-tech-debt); "
            "use 'project:<name>' for repository-specific engineering invariants. Avoid duplicating 'existing_rules'. "
            "Submit distilled candidates via kifu_rules(action='propose', rules=[...]) for human approval."
        ),
    }


def batch_rules(con, *, action: str, ids: list[int] | None = None, status_filter: str | None = None) -> dict:
    """Batch approve, dismiss, mark stale, or delete rules by explicit IDs or status bucket."""
    _ensure_table(con)
    act = (action or "").strip().lower()
    if act not in ("approve", "dismiss", "stale", "delete"):
        raise ValueError(f"invalid batch action {action!r}")
    where = []
    params: list = []
    if ids:
        clean_ids = [int(i) for i in ids]
        where.append(f"id IN ({','.join('?' * len(clean_ids))})")
        params.extend(clean_ids)
    elif status_filter:
        if status_filter not in VALID_RULE_STATUSES:
            raise ValueError(f"invalid status_filter {status_filter!r}")
        where.append("status = ?")
        params.append(status_filter)
    else:
        raise ValueError("provide ids or status_filter for batch action")

    clause = " AND ".join(where)
    if act == "delete":
        affected = con.execute(f"DELETE FROM approved_rules WHERE {clause}", params).rowcount
    else:
        target_status = {"approve": "approved", "dismiss": "dismissed", "stale": "stale"}[act]
        affected = con.execute(
            f"UPDATE approved_rules SET status=?, updated=? WHERE {clause}",
            [target_status, _now_iso(), *params],
        ).rowcount
    con.commit()
    return {"action": act, "affected": affected}


def seed_candidates_from_decisions(con, *, project: str | None = None, limit: int = 10) -> dict:
    """Zero-LLM helper: promote recent recorded decisions into the human approval queue as candidate rules."""
    _ensure_table(con)
    sql = """SELECT n.text, n.because, COALESCE(sp.project, s.project) AS proj
             FROM notes n JOIN sessions s ON s.id = n.session_id
             LEFT JOIN session_projects sp ON sp.session_id = s.id
             WHERE n.kind = 'decision'"""
    params: list = []
    if project:
        sql += " AND (COALESCE(sp.project, s.project) = ? OR COALESCE(sp.project, s.project) LIKE ?)"
        params.extend([project, f"{project}/%"])
    sql += " ORDER BY n.ts DESC LIMIT ?"
    params.append(max(1, min(limit, 50)))

    created = []
    for row in con.execute(sql, params).fetchall():
        area = area_of(row["proj"] or "")
        scope = f"project:{area}" if area and area not in ("?", "~") else "global"
        created.append(
            create_rule(
                con,
                rule=row["text"],
                scope=scope,
                why=row["because"] or "源自历史会话决策记录",
                source="decision",
                status="candidate",
            )
        )
    return {"seeded": len(created), "items": created}


def _yaml_quote(value: str) -> str:
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").strip()
    return f'"{escaped}"'


def merge_fenced_block(existing: str, block: str) -> str:
    """Idempotently replace or append Kifu's fenced rules block without touching surrounding user content."""
    clean_block = block.strip()
    pattern = re.compile(rf"{re.escape(FENCE_START)}.*?{re.escape(FENCE_END)}", re.S)
    if pattern.search(existing):
        return pattern.sub(clean_block, existing, count=1).rstrip() + "\n"
    base = existing.rstrip()
    if not base:
        return clean_block + "\n"
    return f"{base}\n\n{clean_block}\n"


def export_rules_markdown(con, *, scope: str | None = None, fmt: str = "agents_md") -> dict:
    """Render approved rules as a fenced AGENTS.md/CLAUDE.md block or a valid SKILL.md document."""
    raw_scope = (scope or "").strip()
    effective_scope = None if (not raw_scope or raw_scope.lower() == "all") else raw_scope
    approved = list_rules(con, status="approved", scope=effective_scope, check_paths=True)
    norm_scope = "all" if effective_scope is None else _normalize_scope(effective_scope)
    if norm_scope == "all":
        title_scope = "全部项目"
    elif norm_scope == "global":
        title_scope = "全局"
    else:
        title_scope = norm_scope.removeprefix("project:")

    grouped: dict[str, list[dict]] = {}
    for item in approved:
        grouped.setdefault(item["scope"], []).append(item)

    lines: list[str] = []
    if fmt == "skill_md":
        slug = re.sub(r"[^a-z0-9-]+", "-", title_scope.lower()).strip("-") or "workspace"
        skill_name = f"kifu-rules-{slug}"
        desc = f"Human-approved coding & workflow rules distilled by Kifu for {title_scope}."
        lines.extend([
            "---",
            f"name: {skill_name}",
            f"description: {_yaml_quote(desc)}",
            "---",
            "",
            f"# Kifu Approved Rules · {title_scope}",
            "",
        ])
        if not approved:
            lines.append("_暂无已批准的规则，请在 Kifu Web 端「规则审批」中批准候选规则后再导出。_")
        else:
            for sc, items in grouped.items():
                lines.append(f"## {sc}")
                for it in items:
                    suffix = f" （原因：{it['why']}）" if it["why"] else ""
                    lines.append(f"- {it['rule']}{suffix}")
                lines.append("")
        content = "\n".join(lines).rstrip() + "\n"
        return {
            "format": "skill_md",
            "scope": norm_scope,
            "filename": f"{skill_name}/SKILL.md",
            "count": len(approved),
            "content": content,
        }

    # Default: fenced AGENTS.md / CLAUDE.md block
    lines.append(FENCE_START)
    lines.append(f"## Kifu 已批准规则（{title_scope}）")
    if not approved:
        lines.append("- （暂无已批准规则）")
    else:
        for sc, items in grouped.items():
            if len(grouped) > 1:
                lines.append(f"### {sc}")
            for it in items:
                suffix = f" — {it['why']}" if it["why"] else ""
                lines.append(f"- {it['rule']}{suffix}")
    lines.append(FENCE_END)
    content = "\n".join(lines) + "\n"
    return {
        "format": "agents_md",
        "scope": norm_scope,
        "filename": "AGENTS.md",
        "count": len(approved),
        "content": content,
    }


def _safe_slug(text: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", (text or "").strip()).strip("-")
    return (cleaned[:60] or fallback).strip("-") or fallback


def export_obsidian_files(
    con,
    *,
    project: str | None = None,
    include_marked: bool = False,
) -> list[dict]:
    """Generate Obsidian-compatible Markdown files (with YAML frontmatter) for ideas, decisions, and rules."""
    data = report.collect(con, habits_data={})
    known_projects = {p["name"] for p in data.get("projects") or []}
    items = domain.filter_lines(
        data["lines"],
        open_only=not include_marked,
        include_personal=False,
        area=project or None,
        known_projects=known_projects,
    )
    approved = list_rules(con, status="approved", scope=project, check_paths=False)

    files: list[dict] = []
    index_lines = [
        "---",
        f"title: {_yaml_quote('Kifu 知识导出索引')}",
        f"exported_at: {_yaml_quote(_now_iso())}",
        f"project_filter: {_yaml_quote(project or 'all')}",
        "---",
        "",
        "# Kifu 知识与想法索引",
        "",
    ]

    by_proj: dict[str, list[dict]] = {}
    for ln in items:
        proj = ln.get("project") or "Unassigned"
        by_proj.setdefault(proj, []).append(ln)

    used_paths: set[str] = set()
    for proj in sorted(by_proj):
        proj_slug = _safe_slug(proj, "unassigned")
        index_lines.append(f"## {proj}")
        for ln in by_proj[proj]:
            slug = _safe_slug(ln["title"], ln["anchor"].replace(":", "-"))
            rel = f"Projects/{proj_slug}/Ideas/{slug}.md"
            if rel in used_paths:
                rel = f"Projects/{proj_slug}/Ideas/{slug}-{ln['id']}.md"
            used_paths.add(rel)
            index_lines.append(f"- [[{rel[:-3]}|{ln['title']}]] (`{ln['status']}`, Aji {ln['score']})")

            fm = [
                "---",
                f"title: {_yaml_quote(ln['title'])}",
                f"anchor: {_yaml_quote(ln['anchor'])}",
                f"project: {_yaml_quote(proj)}",
                f"status: {_yaml_quote(ln['status'])}",
                f"score: {ln['score']}",
                f"tools: {json.dumps(ln.get('tools') or [], ensure_ascii=False)}",
                f"first_seen: {_yaml_quote(ln.get('first') or '')}",
                f"last_seen: {_yaml_quote(ln.get('last') or '')}",
                "---",
                "",
                f"# {ln['title']}",
                "",
            ]
            if ln.get("verdict"):
                fm.extend([f"> {ln['verdict']}", ""])
            if ln.get("summary"):
                fm.extend(["## 摘要", ln["summary"], ""])
            if ln.get("loose"):
                fm.append("## 待办与遗留事项")
                settled = set((ln.get("check") or {}).get("settled") or [])
                for item_text in ln["loose"]:
                    box = "x" if item_text in settled else " "
                    fm.append(f"- [{box}] {item_text}")
                fm.append("")
            if ln.get("next"):
                fm.extend(["## 下一步", ln["next"], ""])
            if ln.get("decisions"):
                fm.append("## 相关决策")
                for d in ln["decisions"]:
                    why = f"（原因：{d['because']}）" if d.get("because") else ""
                    fm.append(f"- {d['text']}{why}")
                fm.append("")
            if ln.get("threads"):
                fm.append("## 会话轨迹")
                for th in ln["threads"]:
                    q = f" — “{th['quote'][:120]}”" if th.get("quote") else ""
                    fm.append(f"- `{(th.get('first') or '')[:10]}` [{th['status']}] {th['title']}{q}")
                fm.append("")
            files.append({"path": rel, "content": "\n".join(fm).rstrip() + "\n"})
        index_lines.append("")

    # Decisions ADR log per project
    dec_sql = """SELECT n.ts, n.text, n.because, n.quote, COALESCE(sp.project, s.project) AS proj
                 FROM notes n JOIN sessions s ON s.id = n.session_id
                 LEFT JOIN session_projects sp ON sp.session_id = s.id
                 WHERE n.kind = 'decision'"""
    dec_params: list = []
    if project:
        dec_sql += " AND (COALESCE(sp.project, s.project) = ? OR COALESCE(sp.project, s.project) LIKE ?)"
        dec_params.extend([project, f"{project}/%"])
    dec_sql += " ORDER BY n.ts DESC LIMIT 200"
    dec_by_proj: dict[str, list] = {}
    for r in con.execute(dec_sql, dec_params).fetchall():
        dec_by_proj.setdefault(r["proj"] or "Unassigned", []).append(r)
    for proj, rows in sorted(dec_by_proj.items()):
        proj_slug = _safe_slug(proj, "unassigned")
        rel = f"Projects/{proj_slug}/Decisions.md"
        dl = [
            "---",
            f"title: {_yaml_quote(f'{proj} 关键决策记录 (ADR)')}",
            f"project: {_yaml_quote(proj)}",
            "---",
            "",
            f"# {proj} 关键决策记录",
            "",
        ]
        for r in rows:
            dl.append(f"- **{(r['ts'] or '')[:10]}** {r['text']}")
            if r["because"]:
                dl.append(f"  - 原因：{r['because']}")
        files.append({"path": rel, "content": "\n".join(dl).rstrip() + "\n"})

    if approved:
        rules_doc = export_rules_markdown(con, scope=project, fmt="agents_md")
        files.append({"path": "Rules/AGENTS-rules.md", "content": rules_doc["content"]})
        index_lines.extend(["## 已批准规则", "- [[Rules/AGENTS-rules|已批准规则汇总]]", ""])

    files.insert(0, {"path": "Index.md", "content": "\n".join(index_lines).rstrip() + "\n"})
    return files


def export_obsidian_zip(con, *, project: str | None = None, include_marked: bool = False) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for f in export_obsidian_files(con, project=project, include_marked=include_marked):
            zf.writestr(f["path"], f["content"].encode("utf-8"))
    return buf.getvalue()
