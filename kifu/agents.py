"""Sessions of other coding agents: Codex CLI, Gemini CLI, Antigravity, Cline, Hermes Agent, OpenCode, DSH.

Parsing logic lives in the stdlib-only `kifu.parsers` package (shared with `skills/kifu-sync/scripts/kifu_push.py`).
This module adapts parsed RawSession dicts into `SessionParse` instances for Kifu's scanning pipeline and
provides per-tool resume commands.
"""
from __future__ import annotations

import datetime as dt
import glob
import json
import os
import shlex

from . import parsers
from .extract import SessionParse, classify_bash, clean_prompt, new_turn, touch
from .parsers import (
    HERMES_AUTOMATED,
    HERMES_INJECTED,
    antigravity_items,
    cline_items,
    codex_items,
    codex_lines,
    dsh_items,
    gemini_items,
    hermes_items,
    iso,
    opencode_items,
)
from .parsers import (
    UUID_RE as _UUID_RE,
)
from .parsers import (
    any_text as _any_text,
)
from .parsers import (
    file_stat as _stat,
)


def _parse(kind: str, sid: str, path: str) -> SessionParse:
    sp = SessionParse(f"{kind}-{sid}", path)
    sp.tool = kind
    return sp


def _reply(cur, sp, text, ts):
    if cur is not None and text and text.strip():
        if not cur["texts"] or cur["texts"][-1].strip() != text.strip():
            cur["texts"].append(text)
        touch(cur, ts)


def _write(cur, sp, path, ts, cwd=None):
    if not path:
        return
    if cwd and not os.path.isabs(path):
        path = os.path.normpath(os.path.join(cwd, path))
    sp.add_evidence("write", path, ts)
    if cur is not None:
        cur["n_tools"] += 1
        touch(cur, ts)
        if path not in cur["files"]:
            cur["files"].append(path)


def _command(cur, sp, command, ts):
    if not command:
        return
    for kind, value in classify_bash(command):
        sp.add_evidence(kind, value, ts)
    if cur is not None:
        cur["n_tools"] += 1
        touch(cur, ts)


def _title(sp: SessionParse) -> None:
    if not sp.title and sp.turns:
        sp.ai_title = sp.turns[0]["prompt"].splitlines()[0][:80]


def _raw_to_session_parse(kind: str, raw: dict, path: str, sid_override: str | None = None) -> SessionParse:
    sp = _parse(kind, sid_override or raw["id"], path)
    sp.entrypoint = raw.get("entrypoint") or kind
    sp.title = raw.get("title")
    sp.ai_title = raw.get("ai_title")
    sp.branch = raw.get("branch")
    if raw.get("automated") is not None:
        sp.automated = bool(raw["automated"])
    sp.cwds.update(raw.get("cwds") or {})
    sp.models.update(raw.get("models") or {})
    sp.usage.update(raw.get("usage") or {})
    sp.started = raw.get("started")
    sp.ended = raw.get("ended")
    for t in raw.get("turns") or []:
        cur = new_turn(sp, t["ts"], t["uuid"], t["prompt"], queued=bool(t.get("queued")))
        cur["ended"] = t["ended"]
        cur["texts"] = list(t["texts"])
        cur["files"] = list(t["files"])
        cur["n_tools"] = int(t.get("n_tools") or 0)
    for ev_type, turn_idx, val, ts in raw.get("events") or []:
        if ev_type == "write":
            sp.evidence.append((turn_idx, ts, "write", val, "main"))
        elif ev_type == "cmd":
            for ev_kind, ev_val in classify_bash(val):
                sp.evidence.append((turn_idx, ts, ev_kind, ev_val, "main"))
    _title(sp)
    return sp


# ---- Tool parse & resume adapters --------------------------------------------------------------------------


def codex_parse(sid, path, **_):
    return _raw_to_session_parse("codex", parsers.parse_codex(sid, path), path, sid_override=sid)


def codex_resume(session):
    if not session.get("cwd"):
        return None
    return f"cd {shlex.quote(session['cwd'])} && codex resume {shlex.quote(session['id'].removeprefix('codex-'))}"


def gemini_parse(sid, path, known_cwds=(), **_):
    return _raw_to_session_parse("gemini", parsers.parse_gemini(sid, path, known_cwds=known_cwds), path, sid_override=sid)


def gemini_resume(session):
    return f"cd {shlex.quote(session['cwd'])} && gemini --list-sessions" if session.get("cwd") else None


def cline_parse(sid, path, history=None, **_):
    return _raw_to_session_parse("cline", parsers.parse_cline(sid, path, history=history), path, sid_override=sid)


def cline_resume(session):
    return None


def hermes_parse(sid, path, **_):
    return _raw_to_session_parse("hermes", parsers.parse_hermes(sid, path), path, sid_override=sid)


def hermes_resume(session):
    return f"hermes --resume {shlex.quote(session['id'].removeprefix('hermes-'))}"


def opencode_parse(sid, path, **_):
    return _raw_to_session_parse("opencode", parsers.parse_opencode(sid, path), path, sid_override=sid)


def opencode_resume(session):
    if not session.get("cwd"):
        return None
    return f"cd {shlex.quote(session['cwd'])} && opencode --session {shlex.quote(session['id'].removeprefix('opencode-'))}"


def _parse_structured_session(kind, sid, path, data):
    """Parse a generic JSON session dict (shared by DSH JSON files and the HTTP ingest API)."""
    tool = (data.get("tool") or kind).strip().lower() or kind
    raw_id = str(data.get("id") or data.get("session_id") or sid)
    if tool == "claude":
        bare = raw_id.removeprefix("claude-")
        full_id = bare if _UUID_RE.match(bare) else (raw_id if raw_id.startswith("claude-") else f"claude-{raw_id}")
    else:
        full_id = raw_id if raw_id.startswith(f"{tool}-") else f"{tool}-{raw_id}"
    sp = SessionParse(full_id, path)
    sp.tool = tool
    sp.entrypoint = data.get("entrypoint") or tool
    sp.title = data.get("title") or None
    sp.branch = data.get("branch") or None
    if data.get("automated") is not None:
        sp.automated = bool(data["automated"])
    cwd = data.get("cwd")
    if cwd:
        sp.cwds[cwd] += 1
    if data.get("started"):
        sp.started = iso(data["started"])
    if data.get("ended"):
        sp.ended = iso(data["ended"])
    cur = None
    if isinstance(data.get("turns"), list):
        for n, t in enumerate(data["turns"]):
            ts = iso(t.get("ts") or t.get("timestamp") or sp.started or dt.datetime.now(dt.UTC).isoformat())
            ended = iso(t.get("ended")) or ts
            sp.started, sp.ended = sp.started or ts, ended
            prompt = clean_prompt(t.get("prompt") or "")
            if not prompt:
                continue
            cur = new_turn(sp, ts, t.get("uuid") or f"{full_id}-{n}", prompt, queued=bool(t.get("queued")))
            cur["ended"] = ended
            _reply(cur, sp, t.get("reply") or "", ended)
            for fp in t.get("files") or []:
                _write(cur, sp, fp, ended, cwd)
            for cmd in t.get("commands") or []:
                _command(cur, sp, cmd, ended)
            for msg in t.get("commits") or []:
                sp.add_evidence("commit", str(msg)[:200], ended)
    else:
        for n, m in enumerate(data.get("messages") or data.get("events") or []):
            ts = iso(m.get("timestamp") or m.get("ts") or m.get("created_at") or sp.started)
            if ts:
                sp.started, sp.ended = sp.started or ts, ts
            role = (m.get("role") or m.get("type") or "").lower()
            if role in ("user", "human"):
                prompt = clean_prompt(_any_text(m.get("content") or m.get("text") or m.get("prompt")))
                if prompt:
                    cur = new_turn(
                        sp,
                        ts or dt.datetime.now(dt.UTC).isoformat(),
                        m.get("id") or f"{full_id}-{n}",
                        prompt,
                        queued=bool(m.get("queued")),
                    )
            elif role in ("assistant", "model", "agent", "dsh"):
                _reply(cur, sp, _any_text(m.get("content") or m.get("text") or m.get("reply")), ts)
                for call in m.get("tool_calls") or m.get("toolCalls") or []:
                    fn = call.get("function") or call
                    name = (fn.get("name") or "").lower()
                    args = fn.get("arguments") or fn.get("args") or fn.get("input") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {}
                    if any(k in name for k in ("write", "edit", "patch", "replace")):
                        _write(cur, sp, args.get("file_path") or args.get("path") or args.get("filePath"), ts, cwd)
                    elif any(k in name for k in ("bash", "shell", "command", "terminal", "exec")):
                        _command(cur, sp, args.get("command") or args.get("cmd"), ts)
    for ev in data.get("evidence") or []:
        ev_kind = ev.get("kind")
        if ev_kind:
            idx = ev.get("turn_idx")
            sp.evidence.append((idx, iso(ev.get("ts")) or sp.ended, ev_kind, str(ev.get("value") or ""), ev.get("source") or tool))
    _title(sp)
    return sp


def dsh_parse(sid, path, **_):
    if path.endswith(".json"):
        with open(path, encoding="utf-8", errors="replace") as fh:
            return _parse_structured_session("dsh", sid, path, json.load(fh))
    return _raw_to_session_parse("dsh", parsers.parse_dsh(sid, path), path, sid_override=sid)


def dsh_resume(session):
    sid = shlex.quote(session["id"].removeprefix("dsh-"))
    return f"cd {shlex.quote(session['cwd'])} && dsh --resume {sid}" if session.get("cwd") else f"dsh --resume {sid}"


def generic_items(root):
    out = {}
    for path in glob.glob(os.path.join(root, "**", "*.json"), recursive=True):
        sid = os.path.splitext(os.path.basename(path))[0]
        if sid:
            out.setdefault(sid, (_stat(path), path))
    return out


def generic_parse(sid, path, **_):
    with open(path, encoding="utf-8", errors="replace") as fh:
        return _parse_structured_session("custom", sid, path, json.load(fh))


def generic_resume(session):
    return None


def antigravity_parse(sid, path, known_cwds=(), **_):
    return _raw_to_session_parse("antigravity", parsers.parse_antigravity(sid, path, known_cwds=known_cwds), path, sid_override=sid)


def antigravity_resume(session):
    sid = shlex.quote(session["id"].removeprefix("antigravity-"))
    return f"agy resume {sid}"


ADAPTERS = {
    "codex": (codex_items, codex_parse, codex_resume),
    "gemini": (gemini_items, gemini_parse, gemini_resume),
    "antigravity": (antigravity_items, antigravity_parse, antigravity_resume),
    "cline": (cline_items, cline_parse, cline_resume),
    "hermes": (hermes_items, hermes_parse, hermes_resume),
    "opencode": (opencode_items, opencode_parse, opencode_resume),
    "dsh": (dsh_items, dsh_parse, dsh_resume),
    "generic": (generic_items, generic_parse, generic_resume),
}


def resume_command(session):
    tool = session.get("tool") or "claude"
    if tool == "claude":
        sid = shlex.quote(str(session["id"]))
        return f"cd {shlex.quote(session['cwd'])} && claude --resume {sid}" if session.get("cwd") else f"claude --resume {sid}"
    return ADAPTERS[tool][2](session) if tool in ADAPTERS else None


__all__ = [
    "ADAPTERS",
    "HERMES_AUTOMATED",
    "HERMES_INJECTED",
    "_parse_structured_session",
    "antigravity_items",
    "antigravity_parse",
    "antigravity_resume",
    "cline_items",
    "cline_parse",
    "cline_resume",
    "codex_items",
    "codex_lines",
    "codex_parse",
    "codex_resume",
    "dsh_items",
    "dsh_parse",
    "dsh_resume",
    "gemini_items",
    "gemini_parse",
    "gemini_resume",
    "generic_items",
    "generic_parse",
    "generic_resume",
    "hermes_items",
    "hermes_parse",
    "hermes_resume",
    "iso",
    "opencode_items",
    "opencode_parse",
    "opencode_resume",
    "resume_command",
]
