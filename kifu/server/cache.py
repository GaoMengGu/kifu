"""Thread-safe report payload, ETag, and static HTML shell cache."""
from __future__ import annotations

import hashlib
import json
import os
import threading

from .. import habits, report
from .deps import managed_con

_cache: dict = {}
_cache_lock = threading.Lock()

_html_cache: dict = {}
_html_lock = threading.Lock()


def fingerprint(c, with_marks: bool) -> str:
    """Cheap content fingerprint of tables feeding habits and report payload."""
    parts = [
        tuple(c.execute("SELECT COUNT(*), MAX(ended), SUM(n_turns) FROM sessions").fetchone()),
        tuple(c.execute("SELECT COUNT(*), MAX(mtime) FROM files").fetchone()),
        tuple(c.execute("SELECT COUNT(*) FROM vectors").fetchone()),
        tuple(c.execute("SELECT COUNT(*), SUM(n_threads) FROM analyzed").fetchone()),
        tuple(c.execute(
            "SELECT COUNT(*), MAX(id), TOTAL(LENGTH(summary)), TOTAL(LENGTH(loose_ends)) FROM threads"
        ).fetchone()),
        tuple(c.execute(
            "SELECT COUNT(*), TOTAL(score), TOTAL(LENGTH(title) + LENGTH(summary) + "
            "LENGTH(COALESCE(verdict, '')) + LENGTH(COALESCE(loose_ends, ''))), MAX(last_ts) FROM lines"
        ).fetchone()),
        tuple(c.execute("SELECT COUNT(*), MAX(id) FROM notes").fetchone()),
    ]
    if with_marks:
        parts.append(tuple(c.execute(
            "SELECT COUNT(*), MAX(updated), TOTAL(LENGTH(COALESCE(project, ''))) FROM marks"
        ).fetchone()))
        parts.append(tuple(c.execute("SELECT COUNT(*), SUM(archived), MAX(updated) FROM projects").fetchone()))
        parts.append(tuple(c.execute("SELECT COUNT(*), MAX(updated) FROM session_projects").fetchone()))
        parts.append(tuple(c.execute("SELECT COUNT(*), MAX(updated) FROM session_marks").fetchone()))
    return repr(parts)


def _ensure_payload_locked() -> None:
    with managed_con() as c:
        hkey = fingerprint(c, with_marks=False)
        if _cache.get("habits_key") != hkey:
            _cache["habits"] = habits.compute(c)
            _cache["habits_key"] = hkey
        key = fingerprint(c, with_marks=True)
        if _cache.get("key") != key or "data" not in _cache or "json" not in _cache:
            data = report.collect(c, habits_data=_cache["habits"])
            raw = json.dumps(data, ensure_ascii=False).encode()
            _cache["data"] = data
            _cache["sessions_by_id"] = {s["id"]: s for s in data["sessions"]}
            _cache["json"] = raw
            _cache["etag"] = f'"{hashlib.sha256(key.encode()).hexdigest()[:16]}"'
            _cache["key"] = key


def payload() -> dict:
    with _cache_lock:
        _ensure_payload_locked()
        return _cache["data"]


def payload_with_meta() -> tuple[dict, dict, str]:
    with _cache_lock:
        _ensure_payload_locked()
        return _cache["data"], _cache["sessions_by_id"], _cache["etag"]


def payload_json() -> bytes:
    with _cache_lock:
        _ensure_payload_locked()
        return _cache["json"]


def payload_json_and_etag() -> tuple[bytes, str]:
    with _cache_lock:
        _ensure_payload_locked()
        return _cache["json"], _cache["etag"]


def invalidate() -> None:
    """Drop cached report payload immediately after an explicit API mutation."""
    with _cache_lock:
        _cache.pop("key", None)
        _cache.pop("data", None)
        _cache.pop("sessions_by_id", None)
        _cache.pop("json", None)
        _cache.pop("etag", None)


def cached_web_bundle() -> dict:
    paths = report.web_asset_files()
    sig = tuple((p, os.path.getmtime(p)) for p in paths if os.path.exists(p))
    with _html_lock:
        if _html_cache.get("sig") != sig:
            assets = report.web_assets()
            css_href = f"assets/styles.{assets['css_hash']}.css"
            js_src = f"assets/app.{assets['js_hash']}.js"
            html = report.render_html(external_assets=(css_href, js_src))
            etag = f'"{hashlib.sha256(html.encode("utf-8")).hexdigest()[:16]}"'
            _html_cache.update(
                sig=sig,
                css=assets["css"],
                css_hash=assets["css_hash"],
                js=assets["js"],
                js_hash=assets["js_hash"],
                html=html,
                etag=etag,
            )
        return dict(_html_cache)


def cached_index_html() -> tuple[str, str]:
    bundle = cached_web_bundle()
    return bundle["html"], bundle["etag"]
