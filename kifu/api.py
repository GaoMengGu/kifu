"""kifu web app and API compatibility facade.

    /            the web app (Aji, Timeline, Sessions, Habits)
    /api/...     JSON API, documented at /docs
Run: kifu serve   (or: uvicorn kifu.api:app --host 127.0.0.1 --port 8765)

All routes, caching, background jobs, and scheduling now live under `kifu.server`.
This module re-exports the ASGI `app` and key helpers/registries for backward
compatibility with existing callers, CLI entrypoints, and test monkeypatches.
"""
from __future__ import annotations

from .server.app import (
    APP_DESCRIPTION,
    LOOPBACK,
    MAX_INGEST_BYTES,
    SECURITY_HEADERS,
    _hostname,
    app,
    create_app,
)
from .server.cache import (
    _cache,
    _cache_lock,
    payload,
    payload_json,
)
from .server.cache import (
    invalidate as _invalidate,
)
from .server.deps import (
    con,
)
from .server.deps import (
    managed_con as _managed_con,
)
from .server.jobs import (
    JOB_KINDS,
    JOB_TIMEOUT_SECONDS,
    REPO,
    _jobs,
    _jobs_lock,
    subprocess,
)
from .server.jobs import (
    run_job as _run_job,
)
from .server.jobs import (
    start_job_bg as _start,
)
from .server.scheduler import (
    _queue_event,
    _schedule_event,
    _schedule_lock,
)
from .server.scheduler import (
    schedule_tick as _schedule_tick,
)

__all__ = [
    "APP_DESCRIPTION",
    "JOB_KINDS",
    "JOB_TIMEOUT_SECONDS",
    "LOOPBACK",
    "MAX_INGEST_BYTES",
    "REPO",
    "SECURITY_HEADERS",
    "_cache",
    "_cache_lock",
    "_hostname",
    "_invalidate",
    "_jobs",
    "_jobs_lock",
    "_managed_con",
    "_queue_event",
    "_run_job",
    "_schedule_event",
    "_schedule_lock",
    "_schedule_tick",
    "_start",
    "app",
    "con",
    "create_app",
    "payload",
    "payload_json",
    "subprocess",
]
