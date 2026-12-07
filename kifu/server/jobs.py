"""Background subprocess job runner with timeout, cancellation, and thread-safe log registry."""
from __future__ import annotations

import collections
import datetime as dt
import logging
import os
import subprocess
import sys
import threading
import uuid

from fastapi import HTTPException

from .. import config
from .cache import invalidate
from .deps import managed_con

log = logging.getLogger("kifu")
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
JOB_KINDS = ("pull", "scan", "embed", "analyze", "notes", "link", "verify", "run", "drain", "sync_link")
JOB_TIMEOUT_SECONDS = int(os.environ.get("KIFU_JOB_TIMEOUT") or 3600)

_jobs: collections.OrderedDict[str, dict] = collections.OrderedDict()
_jobs_lock = threading.Lock()


def current_job_summary() -> dict | None:
    with _jobs_lock:
        for j in reversed(_jobs.values()):
            if j["status"] == "running":
                return {k: j[k] for k in ("id", "kind", "status", "started")}
    return None


def _append_job_log(job: dict, text: str) -> None:
    with _jobs_lock:
        job["log"].append(text)
        del job["log"][:-2000]


def _kill_proc(proc, timed_out_flag: list[bool]) -> None:
    timed_out_flag[0] = True
    kill = getattr(proc, "kill", None)
    if callable(kill):
        try:
            kill()
        except Exception:
            pass


def run_job(job: dict) -> None:
    if job["kind"] == "pull":
        steps = ("pull", "scan")
    elif job["kind"] == "sync_link":
        steps = ("pull", "scan", "embed", "link")
    else:
        steps = (job["kind"],)
    cfg = config.get()
    work_cwd = REPO if os.path.isdir(REPO) and os.access(REPO, os.R_OK) else None
    exit_code = 0
    for step in steps:
        with _jobs_lock:
            if job.get("cancelled"):
                exit_code = -15
                break
        _append_job_log(job, f"[{step}]")
        cmd = [sys.executable, "-m", "kifu", step]
        if step == "link" and not cfg.analysis_configured():
            cmd += ["--backend", "agent"]
        proc = subprocess.Popen(
            cmd, cwd=work_cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            bufsize=1, env={**os.environ, "PYTHONUNBUFFERED": "1"},
        )
        with _jobs_lock:
            job["_proc"] = proc
        timed_out = [False]
        timer = threading.Timer(JOB_TIMEOUT_SECONDS, _kill_proc, args=(proc, timed_out))
        timer.daemon = True
        timer.start()
        try:
            for line_ in proc.stdout:
                if "FutureWarning" in line_ or line_.startswith("  warn("):
                    continue
                _append_job_log(job, line_.rstrip())
            exit_code = proc.wait()
        finally:
            timer.cancel()
            with _jobs_lock:
                job.pop("_proc", None)
        if timed_out[0]:
            _append_job_log(job, f"ERROR: stage '{step}' timed out after {JOB_TIMEOUT_SECONDS}s")
            exit_code = exit_code or 124
        if exit_code:
            break
    finished = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    with _jobs_lock:
        cancelled = bool(job.get("cancelled"))
        job["exit_code"] = exit_code
        job["status"] = "cancelled" if cancelled else ("done" if exit_code == 0 else "failed")
        job["finished"] = finished
        status_now = job["status"]
        last_err = job["log"][-1] if status_now in ("failed", "cancelled") and job["log"] else None
    if job.get("trigger") == "schedule":
        try:
            from . import notify, scheduler
            with managed_con() as c:
                with scheduler._schedule_lock:
                    sched = scheduler.load_schedule_unlocked(c, compute=False)
                    sched["last_run"] = finished
                    sched["last_status"] = status_now
                    sched["last_job_id"] = job["id"]
                    sched["last_error"] = last_err
                    scheduler.save_schedule_unlocked(c, sched)
                notify.send_digest(c, trigger="schedule", job_status=status_now)
        except Exception:
            log.exception("failed to persist scheduled job result or send webhook")
    invalidate()


def _start_impl(kind: str, trigger: str = "manual") -> dict | None:
    """Start a job unless one is running; returns the job or None."""
    with _jobs_lock:
        if any(j["status"] == "running" for j in _jobs.values()):
            return None
        job = {
            "id": uuid.uuid4().hex[:12], "kind": kind, "trigger": trigger, "status": "running", "log": [],
            "exit_code": None, "started": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "finished": None,
        }
        _jobs[job["id"]] = job
        while len(_jobs) > 50:
            _jobs.popitem(last=False)
    threading.Thread(target=run_job, args=(job,), daemon=True).start()
    return job


def start_job_bg(kind: str, trigger: str = "manual") -> dict | None:
    """Dispatch through kifu.api._start when monkeypatched in tests, else _start_impl."""
    api_mod = sys.modules.get("kifu.api")
    if api_mod is not None:
        hook = getattr(api_mod, "_start", None)
        if hook is not None and hook is not start_job_bg:
            return hook(kind, trigger=trigger)
    return _start_impl(kind, trigger=trigger)


def conflict_or_retry_start(kind: str, trigger: str = "manual") -> dict:
    job = start_job_bg(kind, trigger=trigger)
    if job is not None:
        return job
    with _jobs_lock:
        running = next((j for j in _jobs.values() if j["status"] == "running"), None)
    if running is not None:
        raise HTTPException(409, f"job {running['id']} ({running['kind']}) is still running")
    job = start_job_bg(kind, trigger=trigger)
    if job is None:
        raise HTTPException(409, "another job is still running")
    return job


def cancel_job_by_id(job_id: str) -> dict:
    with _jobs_lock:
        j = _jobs.get(job_id)
        if not j:
            raise HTTPException(404, "no such job")
        if j["status"] != "running":
            return {k: j[k] for k in ("id", "kind", "status", "started", "finished", "exit_code")}
        j["cancelled"] = True
        j["log"].append("cancelled by user")
        proc = j.get("_proc")
    kill = getattr(proc, "terminate", None) or getattr(proc, "kill", None)
    if callable(kill):
        try:
            kill()
        except Exception:
            pass
    return {"id": job_id, "status": "cancelling"}


def list_jobs() -> list[dict]:
    with _jobs_lock:
        return [
            {k: j[k] for k in ("id", "kind", "status", "started", "finished", "exit_code")}
            for j in reversed(_jobs.values())
        ]


def get_job(job_id: str, tail: int = 200) -> dict:
    with _jobs_lock:
        j = _jobs.get(job_id)
        if not j:
            raise HTTPException(404, "no such job")
        return {
            **{k: j[k] for k in ("id", "kind", "status", "started", "finished", "exit_code")},
            "log": j["log"][-tail:],
        }
