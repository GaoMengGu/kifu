"""Persistent scheduled sync/organize engine and SessionEnd queue watcher."""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
from zoneinfo import ZoneInfo

from .. import config
from .deps import managed_con
from .jobs import start_job_bg

log = logging.getLogger("kifu")

_schedule_event = threading.Event()
_schedule_lock = threading.Lock()
_queue_event = threading.Event()

_DEFAULT_SCHEDULE = {
    "enabled": False,
    "mode": "interval",
    "interval_minutes": 180,
    "daily_time": "03:00",
    "kind": "sync_link",
    "last_run": None,
    "last_status": None,
    "last_job_id": None,
    "last_error": None,
    "updated": None,
}
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def _parse_utc(ts: str | None) -> dt.datetime | None:
    if not ts:
        return None
    try:
        parsed = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return parsed.astimezone(dt.UTC) if parsed.tzinfo else parsed.replace(tzinfo=dt.UTC)
    except ValueError:
        return None


def _tzinfo():
    tz_name = config.get().timezone or "UTC"
    try:
        return ZoneInfo(tz_name), tz_name
    except Exception:
        return dt.UTC, "UTC"


def compute_next_run(sched: dict, now_utc: dt.datetime | None = None) -> str | None:
    if not sched.get("enabled"):
        return None
    now = now_utc or dt.datetime.now(dt.UTC)
    mode = sched.get("mode") or "interval"
    if mode == "daily":
        m = TIME_RE.match(str(sched.get("daily_time") or "03:00"))
        hour, minute = (int(m.group(1)), int(m.group(2))) if m else (3, 0)
        tz, _ = _tzinfo()
        now_local = now.astimezone(tz)
        today_slot = now_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        last_dt = _parse_utc(sched.get("last_run"))
        upd_dt = _parse_utc(sched.get("updated"))
        last_local = last_dt.astimezone(tz) if last_dt else None
        upd_local = upd_dt.astimezone(tz) if upd_dt else None
        already_ran_today = bool(last_local and last_local >= today_slot)
        configured_after_slot = bool(upd_local and upd_local >= today_slot)
        if now_local < today_slot:
            candidate = today_slot
        elif not already_ran_today and not configured_after_slot:
            candidate = today_slot
        else:
            candidate = today_slot + dt.timedelta(days=1)
        return candidate.astimezone(dt.UTC).isoformat(timespec="seconds")

    minutes = max(15, min(1440, int(sched.get("interval_minutes") or 180)))
    base = _parse_utc(sched.get("last_run")) or _parse_utc(sched.get("updated")) or now
    nxt = base + dt.timedelta(minutes=minutes)
    return nxt.isoformat(timespec="seconds")


def load_schedule_unlocked(c, compute: bool = True) -> dict:
    row = c.execute("SELECT value, updated FROM settings WHERE key='schedule'").fetchone()
    sched = dict(_DEFAULT_SCHEDULE)
    if row:
        try:
            saved = json.loads(row["value"] or "{}")
            if isinstance(saved, dict):
                sched.update(saved)
        except json.JSONDecodeError:
            pass
        if row["updated"]:
            sched["updated"] = row["updated"]
    if compute:
        cfg = config.get()
        _, tz_name = _tzinfo()
        sched["next_run"] = compute_next_run(sched)
        sched["timezone"] = tz_name
        sched["analysis_configured"] = cfg.analysis_configured()
        sched["embed_configured"] = cfg.embed_configured()
    return sched


def load_schedule(c, compute: bool = True) -> dict:
    with _schedule_lock:
        return load_schedule_unlocked(c, compute=compute)


def save_schedule_unlocked(c, sched: dict) -> dict:
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    keep = {k: sched.get(k, _DEFAULT_SCHEDULE[k]) for k in _DEFAULT_SCHEDULE}
    keep["updated"] = now
    c.execute(
        "INSERT OR REPLACE INTO settings(key, value, updated) VALUES ('schedule', ?, ?)",
        (json.dumps(keep, ensure_ascii=False), now),
    )
    c.commit()
    return keep


def update_schedule_atomic(c, updates: dict) -> dict:
    with _schedule_lock:
        sched = load_schedule_unlocked(c, compute=False)
        sched.update(updates)
        save_schedule_unlocked(c, sched)
        result = load_schedule_unlocked(c, compute=True)
    _schedule_event.set()
    return result


def schedule_tick(c, now_utc: dt.datetime | None = None):
    """Evaluate due scheduled sync/organize policy once."""
    now = now_utc or dt.datetime.now(dt.UTC)
    with _schedule_lock:
        sched = load_schedule_unlocked(c, compute=False)
        if not sched.get("enabled"):
            return None
        nxt = _parse_utc(compute_next_run(sched, now_utc=now))
        if not nxt or now < nxt:
            return None
        kind = sched.get("kind") or "sync_link"
        cfg = config.get()
        if kind == "run" and not cfg.analysis_configured():
            sched.update({
                "last_run": now.isoformat(timespec="seconds"), "last_status": "skipped",
                "last_error": "未配置分析模型密钥",
            })
            save_schedule_unlocked(c, sched)
            return None
        if kind == "sync_link" and not cfg.embed_configured():
            sched.update({
                "last_run": now.isoformat(timespec="seconds"), "last_status": "skipped",
                "last_error": "未配置外部向量化服务",
            })
            save_schedule_unlocked(c, sched)
            return None
        job = start_job_bg(kind, trigger="schedule")
        if job is not None:
            sched.update({
                "last_run": now.isoformat(timespec="seconds"), "last_status": "running",
                "last_job_id": job["id"], "last_error": None,
            })
            save_schedule_unlocked(c, sched)
        return job


def schedule_watcher(stop_event: threading.Event | None = None) -> None:
    while not (stop_event and stop_event.is_set()):
        _schedule_event.wait(timeout=30)
        _schedule_event.clear()
        if stop_event and stop_event.is_set():
            break
        try:
            with managed_con() as c:
                schedule_tick(c)
        except Exception:
            log.exception("schedule watcher tick failed")


def queue_watcher(stop_event: threading.Event | None = None) -> None:
    from .. import drain
    while not (stop_event and stop_event.is_set()):
        _queue_event.wait(timeout=60)
        _queue_event.clear()
        if stop_event and stop_event.is_set():
            break
        try:
            if drain.pending():
                start_job_bg("drain")
        except Exception:
            log.exception("queue watcher tick failed")
