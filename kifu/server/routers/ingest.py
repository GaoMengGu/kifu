"""Agent ingestion and distillation endpoints (/api/ingest/*)."""
from __future__ import annotations

import os

from fastapi import APIRouter, Body, HTTPException, Query

from ... import config, ingest, link
from ..cache import invalidate
from ..deps import managed_con

router = APIRouter()


@router.get("/api/ingest/status", summary="Overview of agent-ingested sessions, pending analysis and cluster queue")
def ingest_status():
    with managed_con() as c:
        tools = [
            {"tool": r["tool"], "sessions": r["n"], "latest": r["latest"]}
            for r in c.execute(
                """SELECT COALESCE(tool, 'claude') AS tool, COUNT(*) n, MAX(ended) latest
                   FROM sessions WHERE automated=0 GROUP BY COALESCE(tool, 'claude') ORDER BY n DESC"""
            )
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


@router.post("/api/ingest/sessions", summary="Push normalized sessions from any Agent/Skill and optionally embed")
def api_ingest_sessions(payload: dict = Body(...)):
    items = payload.get("sessions")
    if items is None and ("turns" in payload or "messages" in payload):
        items = [payload]
    try:
        with managed_con() as c:
            res = ingest.ingest_sessions(
                c,
                items or [],
                auto_embed=bool(payload.get("auto_embed", True)),
                default_host=str(payload.get("host") or "agent"),
                default_tool=str(payload.get("tool") or "custom"),
            )
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    invalidate()
    return res


@router.get("/api/ingest/pending", summary="Fetch unanalyzed session digests for an external Agent to distill")
def api_ingest_pending(limit: int = Query(10, ge=1, le=50), tool: str | None = None, session_id: str | None = None):
    with managed_con() as c:
        return ingest.pending_sessions(c, limit=limit, tool=tool, session_id=session_id)


@router.post("/api/ingest/analysis", summary="Submit Agent-distilled threads and notes (decisions/promises)")
def api_ingest_analysis(payload: dict = Body(...)):
    try:
        with managed_con() as c:
            res = ingest.ingest_analysis(
                c,
                payload,
                auto_embed=bool(payload.get("auto_embed", True)),
                auto_link=bool(payload.get("auto_link", True)),
                link_backend=config.get().backend if payload.get("use_server_llm") else "agent",
            )
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    invalidate()
    return res


@router.get("/api/ingest/pending-links", summary="Fetch multi-session thread clusters for an Agent to consolidate")
def api_ingest_pending_links(limit: int = Query(20, ge=1, le=100)):
    try:
        with managed_con() as c, ingest._ingest_lock:
            return link.pending_consolidations(c, limit=limit)
    except Exception as exc:
        raise HTTPException(502, str(exc)) from exc


@router.post("/api/ingest/links", summary="Submit Agent-consolidated multi-session ideas and rebuild the board")
def api_ingest_links(payload: dict = Body(...)):
    try:
        with managed_con() as c:
            res = ingest.ingest_links(c, payload)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    invalidate()
    return res


@router.post("/api/ingest/bundle", summary="One-shot Agent push: sessions + distilled threads/notes + embed + link")
def api_ingest_bundle(payload: dict = Body(...)):
    try:
        with managed_con() as c:
            res = ingest.ingest_bundle(c, payload)
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    invalidate()
    return res


@router.post("/api/ingest/import", summary="Import ChatGPT or Claude.ai exported conversations.json into Kifu")
def api_ingest_web_import(payload: dict | list = Body(...)):
    from ...parsers import parse_web_export

    if isinstance(payload, list):
        source, host, project, auto_embed, raw = "auto", "web", None, True, payload
    else:
        source = str(payload.get("source") or "auto")
        host = str(payload.get("host") or "web")
        project = (payload.get("project") or "").strip() or None
        auto_embed = bool(payload.get("auto_embed", True))
        raw = payload.get("conversations") if "conversations" in payload else payload
    sessions = parse_web_export(raw, host=host, source=source, project=project)
    if not sessions:
        raise HTTPException(422, "未能从导入数据中解析出有效对话（支持 ChatGPT 与 Claude.ai 官方导出格式）")
    try:
        with managed_con() as c:
            res = ingest.ingest_sessions(c, sessions, auto_embed=auto_embed, default_host=host, default_tool="web")
    except (ValueError, TypeError) as exc:
        raise HTTPException(422, str(exc)) from exc
    invalidate()
    return {"parsed": len(sessions), **res}
