"""Background jobs, scheduled sync/organize policy, and SessionEnd queue endpoints."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Body, HTTPException, Query

from ... import config
from ..deps import managed_con
from ..jobs import cancel_job_by_id, conflict_or_retry_start, get_job, list_jobs
from ..scheduler import TIME_RE, _queue_event, load_schedule, update_schedule_atomic

router = APIRouter()


@router.post(
    "/api/jobs",
    status_code=202,
    summary="Start pull, scan, embed, analyze, link, sync_link or run in the background",
)
def start_job(
    kind: Literal["pull", "scan", "embed", "analyze", "notes", "link", "verify", "run", "drain", "sync_link"] = Body(
        ..., embed=True
    ),
):
    cfg = config.get()
    if kind in {"analyze", "notes", "verify", "run", "drain"} and not cfg.analysis_configured():
        raise HTTPException(503, "请先配置分析模型的 API 密钥，或使用 Agent Skill 自主提炼并提交。")
    if kind in {"embed", "link", "sync_link"} and not cfg.embed_configured():
        raise HTTPException(503, "请先配置自行部署的外部向量化服务地址与模型（[embeddings] 或 KIFU_EMBED_URL）。")
    job = conflict_or_retry_start(kind)
    return {k: job[k] for k in ("id", "kind", "status", "started")}


@router.post("/api/jobs/{job_id}/cancel", summary="Cancel a running background job")
def cancel_job(job_id: str):
    return cancel_job_by_id(job_id)


@router.get("/api/jobs")
def jobs():
    return list_jobs()


@router.get("/api/jobs/{job_id}")
def job(job_id: str, tail: int = Query(200, ge=1, le=2000)):
    return get_job(job_id, tail=tail)


@router.get("/api/schedule", summary="Get automatic scheduled sync/organize policy and status")
def get_schedule():
    with managed_con() as c:
        return load_schedule(c)


@router.put("/api/schedule", summary="Update automatic scheduled sync/organize policy")
def update_schedule(
    enabled: bool = Body(..., embed=True),
    mode: Literal["interval", "daily"] = Body("interval", embed=True),
    interval_minutes: int = Body(180, ge=15, le=1440, embed=True),
    daily_time: str = Body("03:00", embed=True),
    kind: Literal["pull", "sync_link", "run"] = Body("sync_link", embed=True),
):
    if mode == "daily" and not TIME_RE.match(daily_time.strip()):
        raise HTTPException(422, "每日执行时间格式应为 HH:MM（00:00–23:59）")
    with managed_con() as c:
        return update_schedule_atomic(
            c,
            {
                "enabled": bool(enabled),
                "mode": mode,
                "interval_minutes": int(interval_minutes),
                "daily_time": daily_time.strip(),
                "kind": kind,
            },
        )


@router.post("/api/schedule/run-now", status_code=202, summary="Run the configured scheduled job immediately")
def run_schedule_now():
    with managed_con() as c:
        sched = load_schedule(c, compute=False)
    kind = sched.get("kind") or "sync_link"
    cfg = config.get()
    if kind == "run" and not cfg.analysis_configured():
        raise HTTPException(503, "请先配置分析模型密钥，或将定时任务类型切换为「仅同步」/「同步并汇总」。")
    if kind == "sync_link" and not cfg.embed_configured():
        raise HTTPException(503, "请先配置外部向量化服务，或将定时任务类型切换为「仅同步」。")
    job = conflict_or_retry_start(kind, trigger="schedule")
    return {k: job[k] for k in ("id", "kind", "status", "started")}


@router.post("/api/queue", summary="A session ended (the SessionEnd hook): analyze queued sessions soon")
def queue():
    from ... import drain
    _queue_event.set()
    return {"pending": drain.pending()}
