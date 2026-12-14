"""Cross-device startup context, human-approved rules, Markdown/Obsidian export, and Webhook settings routes."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import PlainTextResponse, Response

from ... import context_brief, knowledge
from ..deps import managed_con
from ..notify import load_webhook, preview_digest, send_digest, update_webhook

router = APIRouter()


@router.get("/api/context", summary="Compact (<300 token) startup context brief for hooks and remote agents")
def get_context(
    project: str | None = Query(None, description="Explicit project name"),
    cwd: str | None = Query(None, description="Working directory path (mapped via project_roots)"),
    limit_ideas: int = Query(2, ge=1, le=10),
    limit_promises: int = Query(1, ge=0, le=5),
    limit_decisions: int = Query(2, ge=0, le=10),
    limit_rules: int = Query(4, ge=0, le=15),
    fmt: Literal["json", "text"] = Query("json", alias="format"),
):
    with managed_con() as c:
        out = context_brief.build_context(
            c,
            project=project,
            cwd=cwd,
            limit_ideas=limit_ideas,
            limit_promises=limit_promises,
            limit_decisions=limit_decisions,
            limit_rules=limit_rules,
        )
    if fmt == "text":
        return PlainTextResponse(out["text"], media_type="text/markdown; charset=utf-8")
    return out


@router.get("/api/approved-rules", summary="List candidate, approved, stale, or dismissed rules with stale-path checks")
def list_rules(
    status: str | None = Query(None, description="Comma-separated filter: candidate,approved,dismissed,stale"),
    scope: str | None = Query(None, description="Optional scope/project filter"),
):
    with managed_con() as c:
        items = knowledge.list_rules(c, status=status, scope=scope, check_paths=True)
        meta = knowledge.rules_meta(c)
    return {"total": len(items), "items": items, **meta}


@router.get("/api/approved-rules/candidates-preview", summary="Preview distilled standing rule candidates from `kifu rules` runs")
def preview_rule_candidates(
    project: str | None = Query(None),
    limit: int = Query(20, ge=1, le=50),
):
    with managed_con() as c:
        items = knowledge.preview_rule_candidates(c, project=project, limit=limit)
        corr = knowledge.pull_correction_candidates(c, project=project, limit=1, offset=0)
    return {
        "total": len(items),
        "items": items,
        "raw_corrections_count": corr["total_available"],
        "standing_decisions_count": corr["total_standing_decisions"],
    }


@router.post("/api/approved-rules/batch", summary="Batch approve, dismiss, mark stale, or delete rules")
def batch_rules(
    action: Literal["approve", "dismiss", "stale", "delete"] = Body(..., embed=True),
    ids: list[int] | None = Body(None, embed=True),
    status_filter: Literal["candidate", "approved", "dismissed", "stale"] | None = Body(None, embed=True),
):
    try:
        with managed_con() as c:
            return knowledge.batch_rules(c, action=action, ids=ids, status_filter=status_filter)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/api/approved-rules", summary="Create a candidate or approved rule (deduplicated by rule+scope)")
def create_rule(
    rule: str = Body(..., embed=True),
    scope: str = Body("global", embed=True),
    why: str = Body("", embed=True),
    source: str = Body("manual", embed=True),
    status: Literal["candidate", "approved", "dismissed", "stale"] = Body("candidate", embed=True),
):
    try:
        with managed_con() as c:
            return knowledge.create_rule(c, rule=rule, scope=scope, why=why, source=source, status=status)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/api/approved-rules/seed", summary="Zero-LLM: seed candidate rules from recent recorded decisions")
def seed_rules(
    project: str | None = Body(None, embed=True),
    limit: int = Body(10, ge=1, le=50, embed=True),
):
    with managed_con() as c:
        return knowledge.seed_candidates_from_decisions(c, project=project, limit=limit)


@router.put("/api/approved-rules/{rule_id}", summary="Approve, dismiss, mark stale, or edit a rule")
def update_rule(
    rule_id: int,
    rule: str | None = Body(None, embed=True),
    scope: str | None = Body(None, embed=True),
    why: str | None = Body(None, embed=True),
    status: Literal["candidate", "approved", "dismissed", "stale"] | None = Body(None, embed=True),
):
    try:
        with managed_con() as c:
            updated = knowledge.update_rule(c, rule_id, rule=rule, scope=scope, why=why, status=status)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if updated is None:
        raise HTTPException(404, f"no rule with id {rule_id}")
    return updated


@router.delete("/api/approved-rules/{rule_id}", summary="Delete a rule permanently")
def delete_rule(rule_id: int):
    with managed_con() as c:
        if not knowledge.delete_rule(c, rule_id):
            raise HTTPException(404, f"no rule with id {rule_id}")
    return {"deleted": rule_id}


@router.get("/api/approved-rules/export", summary="Export approved rules as fenced AGENTS.md block or SKILL.md")
def export_rules(
    scope: str | None = Query(None, description="Optional project/scope name"),
    fmt: Literal["agents_md", "skill_md"] = Query("agents_md", alias="format"),
):
    with managed_con() as c:
        return knowledge.export_rules_markdown(c, scope=scope, fmt=fmt)


@router.get("/api/export/markdown", summary="Export ideas, ADR decisions, and approved rules as Obsidian Markdown")
def export_markdown(
    project: str | None = Query(None, description="Optional project filter"),
    include_marked: bool = Query(False),
    fmt: Literal["json", "zip"] = Query("json", alias="format"),
):
    with managed_con() as c:
        if fmt == "zip":
            raw = knowledge.export_obsidian_zip(c, project=project, include_marked=include_marked)
            fname = f"kifu-obsidian-{project or 'all'}.zip"
            return Response(
                content=raw,
                media_type="application/zip",
                headers={"Content-Disposition": f'attachment; filename="{fname}"'},
            )
        files = knowledge.export_obsidian_files(c, project=project, include_marked=include_marked)
    return {"total_files": len(files), "files": files}


@router.get("/api/webhook", summary="Get masked scheduled Webhook push configuration")
def get_webhook():
    with managed_con() as c:
        return load_webhook(c, mask=True)


@router.put("/api/webhook", summary="Configure scheduled Webhook push notifications")
def put_webhook(
    enabled: bool = Body(..., embed=True),
    url: str | None = Body(None, embed=True),
    provider: Literal["auto", "feishu", "wecom", "dingtalk", "bark", "telegram", "generic"] = Body("auto", embed=True),
    clear_url: bool = Body(False, embed=True),
    secret: str | None = Body(None, embed=True),
    clear_secret: bool = Body(False, embed=True),
    chat_id: str | None = Body(None, embed=True),
    public_url: str | None = Body(None, embed=True),
    only_when_actionable: bool | None = Body(None, embed=True),
    top_ideas: int | None = Body(None, ge=1, le=8, embed=True),
    sections: dict | None = Body(None, embed=True),
):
    try:
        with managed_con() as c:
            return update_webhook(
                c,
                enabled=enabled,
                url=url,
                provider=provider,
                clear_url=clear_url,
                secret=secret,
                clear_secret=clear_secret,
                chat_id=chat_id,
                public_url=public_url,
                only_when_actionable=only_when_actionable,
                top_ideas=top_ideas,
                sections=sections,
            )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/api/webhook/preview", summary="Render live Webhook digest preview with optional unsaved form overrides")
def webhook_preview(overrides: dict | None = Body(None)):
    with managed_con() as c:
        return preview_digest(c, overrides=overrides or {})


@router.post("/api/webhook/test", summary="Send a live test digest to the configured Webhook")
def test_webhook():
    with managed_con() as c:
        res = send_digest(c, trigger="test", job_status="done", force=True)
    if res.get("skipped"):
        raise HTTPException(400, "请先保存 Webhook 推送地址后再测试")
    if not res.get("sent"):
        raise HTTPException(502, f"Webhook 推送失败：{res.get('error')}")
    return res
