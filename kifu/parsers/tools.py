"""Unified stdlib-only parsers and incremental collectors for all 8 coding agents."""
from __future__ import annotations

import collections
import datetime as dt
import glob
import hashlib
import json
import os
import re
import sqlite3
import zipfile
from pathlib import Path

from .common import (
    AGY_META_BLOCKS,
    AGY_USER_REQ,
    CODEX_REQUEST,
    DSH_INJECTED,
    HERMES_AUTOMATED,
    HERMES_INJECTED,
    ZstdUnavailableError,
    any_text,
    append_reply,
    clean_prompt,
    clip_reply,
    file_sig,
    file_stat,
    iso,
    new_raw_turn,
    open_text_stream,
    record_command,
    record_write,
    ro_sqlite_ctx,
    scoped_id,
    should_skip,
    table_columns,
    text_of,
    unquote,
)


def _new_raw(tool: str, sid: str, path: str) -> dict:
    return {
        "id": sid,
        "tool": tool,
        "path": path,
        "entrypoint": tool,
        "title": None,
        "branch": None,
        "automated": None,
        "cwds": collections.Counter(),
        "models": collections.Counter(),
        "usage": {},
        "started": None,
        "ended": None,
        "turns": [],
        "events": [],
    }


def _finalize_raw(raw: dict) -> dict:
    raw["cwd"] = raw["cwds"].most_common(1)[0][0] if raw["cwds"] else None
    if not raw["title"] and raw["turns"]:
        raw["ai_title"] = raw["turns"][0]["prompt"].splitlines()[0][:80]
    else:
        raw["ai_title"] = None
    return raw


def raw_to_wire_session(raw: dict, host: str) -> dict:
    """Convert a parsed RawSession into the /api/ingest/sessions JSON wire format."""
    wire_turns = []
    for t in raw["turns"]:
        wire_turns.append({
            "ts": t["ts"],
            "ended": t["ended"],
            "prompt": t["prompt"],
            "reply": clip_reply(t["texts"]),
            "files": list(t["files"]),
            "commands": list(t["commands"]),
            **({"queued": True} if t.get("queued") else {}),
        })
    out = {
        "id": scoped_id(raw["id"], host),
        "tool": raw["tool"],
        "host": host,
        "cwd": raw.get("cwd"),
        "turns": wire_turns,
    }
    if raw.get("title"):
        out["title"] = raw["title"]
    if raw.get("branch"):
        out["branch"] = raw["branch"]
    if raw.get("entrypoint") and raw["entrypoint"] != raw["tool"]:
        out["entrypoint"] = raw["entrypoint"]
    if raw.get("automated"):
        out["automated"] = True
    return out


# ---- Codex CLI ----------------------------------------------------------------------------------------------


def codex_items(root: str) -> dict:
    out = {}
    for suffix in (".jsonl", ".jsonl.zst", ".jsonl.zstd"):
        for path in glob.glob(os.path.join(root, "**", "rollout-*" + suffix), recursive=True):
            m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl(?:\.zstd?)?$", path)
            if m:
                out.setdefault(m.group(1), (file_stat(path), path))
    return out


def codex_lines(path: str):
    yield from open_text_stream(path)


def parse_codex(sid: str, path: str, **_) -> dict:
    raw = _new_raw("codex", sid, path)
    raw["entrypoint"] = None
    cur = None
    for line in codex_lines(path):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        ts, p = r.get("timestamp"), r.get("payload") or {}
        if ts:
            raw["started"], raw["ended"] = raw["started"] or ts, ts
        kind, ptype = r.get("type"), p.get("type")
        if kind == "event_msg" and ptype == "item_completed":
            item = p.get("item") or {}
            if item.get("type") in {"UserMessage", "AgentMessage"}:
                ptype = "user_message" if item["type"] == "UserMessage" else "agent_message"
                p = {"message": text_of(item.get("content") or [])}
        if kind == "session_meta":
            if p.get("cwd"):
                raw["cwds"][p["cwd"]] += 1
            raw["entrypoint"] = raw["entrypoint"] or f"codex:{p.get('originator', '')}"
            raw["branch"] = (p.get("git") or {}).get("branch") or raw["branch"]
            if isinstance(p.get("source"), dict) and "subagent" in p["source"]:
                raw["automated"] = True
        elif kind == "turn_context" and p.get("cwd"):
            raw["cwds"][p["cwd"]] += 1
        elif kind == "event_msg" and ptype == "user_message":
            text = p.get("message") or ""
            if CODEX_REQUEST in text:
                text = text.split(CODEX_REQUEST, 1)[1]
            prompt = clean_prompt(text)
            if prompt:
                if cur is not None and cur["ts"] == ts and cur["prompt"] == prompt:
                    continue
                cur = new_raw_turn(raw["turns"], ts, f"codex-{sid}-{len(raw['turns'])}", prompt)
        elif kind == "event_msg" and ptype == "agent_message":
            append_reply(cur, p.get("message"), ts)
        elif kind == "event_msg" and ptype == "task_complete":
            append_reply(cur, p.get("last_agent_message"), ts)
        elif kind == "response_item" and ptype == "message" and p.get("role") == "assistant":
            reply = "\n".join(
                c.get("text", "")
                for c in p.get("content") or []
                if isinstance(c, dict) and c.get("type") == "output_text"
            )
            append_reply(cur, reply, ts)
        elif kind == "response_item" and ptype == "function_call" and p.get("name") == "exec_command":
            try:
                record_command(cur, raw["events"], json.loads(p.get("arguments") or "{}").get("cmd"), ts)
            except ValueError:
                pass
        elif kind == "response_item" and ptype == "custom_tool_call" and p.get("name") == "apply_patch":
            cwd = raw["cwds"].most_common(1)[0][0] if raw["cwds"] else None
            for f in re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", p.get("input") or "", re.M):
                record_write(cur, raw["events"], f.strip(), ts, cwd)
    return _finalize_raw(raw)


def collect_codex(
    root: str,
    host: str,
    *,
    state: dict | None = None,
    cutoff: float = 0,
    seen_keys: set[str] | None = None,
    warnings: list[str] | None = None,
) -> list[tuple[str, list, float, dict]]:
    out = []
    zstd_skipped = 0
    for sid, (_, path) in codex_items(root).items():
        try:
            sig, mtime = file_sig(path)
        except OSError:
            continue
        if should_skip(path, sig, mtime, state=state, cutoff=cutoff, seen_keys=seen_keys):
            continue
        try:
            raw = parse_codex(sid, path)
        except ZstdUnavailableError:
            zstd_skipped += 1
            continue
        except (OSError, ValueError):
            continue
        if raw["turns"] and not raw["automated"]:
            out.append((path, sig, mtime, raw_to_wire_session(raw, host)))
    if zstd_skipped and warnings is not None:
        warnings.append(
            f"codex: skipped {zstd_skipped} compressed .zst/.zstd archive(s) under {root} "
            "(install Python 3.14+, 'pip install zstandard', or the 'zstd' CLI)"
        )
    return out


# ---- Gemini CLI ---------------------------------------------------------------------------------------------


def _gemini_text(content) -> str:
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content or "")


def gemini_items(root: str) -> dict:
    out = {}
    for path in glob.glob(os.path.join(root, "*", "chats", "session-*.json")):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                sid = json.load(fh).get("sessionId") or os.path.basename(path)
        except (ValueError, OSError):
            continue
        out[sid] = (file_stat(path), path)
    return out


def parse_gemini(sid: str, path: str, known_cwds=(), **_) -> dict:
    with open(path, encoding="utf-8", errors="replace") as fh:
        data = json.load(fh)
    raw = _new_raw("gemini", data.get("sessionId") or sid, path)
    by_hash = {hashlib.sha256(c.encode()).hexdigest(): c for c in known_cwds if c}
    if data.get("projectHash") in by_hash:
        raw["cwds"][by_hash[data["projectHash"]]] += 1
    if not raw["cwds"]:
        for m in data.get("messages", []):
            found = re.search(
                r"Current File Path:\s*(?:```\w*\s*)?((?:/(?:home|Users)|[A-Za-z]:[/\\]Users)[/\\][^/\s\\]+[/\\][^/\s\\]+[/\\][^/\s\\]+)",
                _gemini_text(m.get("content")),
            )
            if found:
                raw["cwds"][found.group(1)] += 1
                break
    cwd = raw["cwds"].most_common(1)[0][0] if raw["cwds"] else None
    cur = None
    for m in data.get("messages", []):
        ts = m.get("timestamp") or m.get("ts")
        if ts:
            ts = iso(ts)
            raw["started"], raw["ended"] = raw["started"] or ts, ts
        mtype = m.get("type") or m.get("role")
        raw_content = m.get("content") if m.get("content") is not None else m.get("parts")
        if mtype == "user":
            text = _gemini_text(raw_content).split("\nCurrent File Path:", 1)[0]
            prompt = clean_prompt(text)
            if not prompt:
                continue
            if cur is not None and cur["prompt"] == prompt and not cur["texts"]:
                continue
            cur = new_raw_turn(raw["turns"], ts, m.get("id") or f"gemini-{sid}-{len(raw['turns'])}", prompt)
        elif mtype in ("gemini", "model", "assistant"):
            append_reply(cur, _gemini_text(raw_content), ts)
            for call in m.get("toolCalls") or m.get("tool_calls") or []:
                args = call.get("args") or call.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                call_ts = iso(call.get("timestamp")) or ts
                if call.get("name") in ("write_file", "replace", "edit", "write_to_file", "replace_file_content"):
                    record_write(
                        cur, raw["events"], args.get("file_path") or args.get("path") or args.get("TargetFile"),
                        call_ts, cwd,
                    )
                elif call.get("name") in ("run_shell_command", "run_command", "bash", "shell"):
                    record_command(cur, raw["events"], args.get("command") or args.get("CommandLine"), call_ts)
    return _finalize_raw(raw)


def collect_gemini(
    root: str,
    host: str,
    *,
    state: dict | None = None,
    cutoff: float = 0,
    seen_keys: set[str] | None = None,
    known_cwds=(),
) -> list[tuple[str, list, float, dict]]:
    out = []
    for path in glob.glob(os.path.join(root, "*", "chats", "session-*.json")):
        try:
            sig, mtime = file_sig(path)
        except OSError:
            continue
        if should_skip(path, sig, mtime, state=state, cutoff=cutoff, seen_keys=seen_keys):
            continue
        try:
            raw = parse_gemini(Path(path).stem, path, known_cwds=known_cwds)
        except (OSError, ValueError):
            continue
        if raw["turns"]:
            out.append((path, sig, mtime, raw_to_wire_session(raw, host)))
    return out


# ---- Cline (VS Code / Cursor extension) ---------------------------------------------------------------------


def cline_items(root: str) -> dict:
    out = {}
    for path in glob.glob(os.path.join(root, "tasks", "*", "ui_messages.json")):
        out[os.path.basename(os.path.dirname(path))] = (file_stat(path), path)
    return out


def load_cline_history(root_or_task_path: str) -> dict:
    """Load Cline's state/taskHistory.json once from either the Cline root or a task's ui_messages.json path."""
    if os.path.isfile(root_or_task_path):
        root = os.path.dirname(os.path.dirname(os.path.dirname(root_or_task_path)))
    else:
        root = root_or_task_path
    history = os.path.join(root, "state", "taskHistory.json")
    try:
        with open(history, encoding="utf-8", errors="replace") as fh:
            return {str(t.get("id")): t for t in json.load(fh)}
    except (OSError, ValueError):
        return {}


def parse_cline(sid: str, path: str, history: dict | None = None, **_) -> dict:
    raw = _new_raw("cline", sid, path)
    hist = history if history is not None else load_cline_history(path)
    meta = hist.get(sid, {})
    cwd = meta.get("cwdOnTaskInitialization")
    if cwd:
        raw["cwds"][cwd] += 1
    with open(path, encoding="utf-8", errors="replace") as fh:
        msgs = json.load(fh)
    cur = None
    for m in msgs:
        ts = iso(m.get("ts"))
        if ts:
            raw["started"], raw["ended"] = raw["started"] or ts, ts
        say = m.get("say")
        if m.get("type") == "say" and say in ("task", "user_feedback"):
            prompt = clean_prompt(m.get("text") or "")
            if prompt:
                cur = new_raw_turn(raw["turns"], ts, f"cline-{sid}-{len(raw['turns'])}", prompt)
        elif say == "text":
            append_reply(cur, m.get("text"), ts)
        elif say == "command":
            record_command(cur, raw["events"], m.get("text"), ts)
        elif say == "tool":
            try:
                tool = json.loads(m.get("text") or "{}")
            except ValueError:
                continue
            if tool.get("tool") in ("newFileCreated", "editedExistingFile"):
                record_write(cur, raw["events"], tool.get("path"), ts, cwd)
    return _finalize_raw(raw)


def collect_cline(
    root: str, host: str, *, state: dict | None = None, cutoff: float = 0, seen_keys: set[str] | None = None
) -> list[tuple[str, list, float, dict]]:
    history = load_cline_history(root)
    out = []
    for path in glob.glob(os.path.join(root, "tasks", "*", "ui_messages.json")):
        try:
            sig, mtime = file_sig(path)
        except OSError:
            continue
        if should_skip(path, sig, mtime, state=state, cutoff=cutoff, seen_keys=seen_keys):
            continue
        tid = os.path.basename(os.path.dirname(path))
        try:
            raw = parse_cline(tid, path, history=history)
        except (OSError, ValueError):
            continue
        if raw["turns"]:
            out.append((path, sig, mtime, raw_to_wire_session(raw, host)))
    return out


# ---- Hermes Agent (SQLite) ----------------------------------------------------------------------------------


def hermes_items(path: str) -> dict:
    with ro_sqlite_ctx(path) as con:
        rows = con.execute(
            """SELECT s.id, COUNT(m.id) n, MAX(m.timestamp) last FROM sessions s
               LEFT JOIN messages m ON m.session_id=s.id GROUP BY s.id"""
        ).fetchall()
    return {r["id"]: ((r["n"], r["last"] or 0), path) for r in rows}


def _parse_hermes_con(
    con: sqlite3.Connection, sid: str, path: str, has_display: bool, sess_cols: set[str]
) -> dict | None:
    s = con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    if not s:
        return None
    raw = _new_raw("hermes", sid, path)
    raw["entrypoint"] = f"hermes:{s['source']}"
    raw["automated"] = s["source"] in HERMES_AUTOMATED
    raw["title"] = s["title"] if "title" in sess_cols else None
    cwd = s["cwd"] if "cwd" in sess_cols else None
    if cwd:
        raw["cwds"][cwd] += 1
    cur = None
    for m in con.execute("SELECT * FROM messages WHERE session_id=? ORDER BY timestamp, id", (sid,)):
        ts = iso(m["timestamp"])
        if ts:
            raw["started"], raw["ended"] = raw["started"] or ts, ts
        if m["role"] == "user":
            if has_display and m["display_kind"]:
                continue
            text = m["content"] or ""
            if text.lstrip().startswith(HERMES_INJECTED):
                continue
            prompt = clean_prompt(text)
            if prompt:
                cur = new_raw_turn(raw["turns"], ts, f"hermes-{sid}-{m['id']}", prompt)
        elif m["role"] == "assistant":
            append_reply(cur, m["content"], ts)
            try:
                calls = json.loads(m["tool_calls"] or "[]")
            except ValueError:
                calls = []
            for call in calls:
                fn = call.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except ValueError:
                    args = {}
                if fn.get("name") in ("write_file", "patch"):
                    record_write(cur, raw["events"], args.get("path") or args.get("file_path"), ts, cwd)
                elif fn.get("name") == "terminal":
                    record_command(cur, raw["events"], args.get("command"), ts)
    return _finalize_raw(raw)


def parse_hermes(sid: str, path: str, **_) -> dict:
    with ro_sqlite_ctx(path) as con:
        has_display = "display_kind" in table_columns(con, "messages")
        sess_cols = table_columns(con, "sessions")
        res = _parse_hermes_con(con, sid, path, has_display, sess_cols)
        if res is None:
            return _finalize_raw(_new_raw("hermes", sid, path))
        return res


def collect_hermes(
    db_path: str, host: str, *, state: dict | None = None, cutoff: float = 0, seen_keys: set[str] | None = None
) -> list[tuple[str, list, float, dict]]:
    if not os.path.isfile(db_path):
        return []
    out = []
    try:
        with ro_sqlite_ctx(db_path) as con:
            has_display = "display_kind" in table_columns(con, "messages")
            sess_cols = table_columns(con, "sessions")
            rows = con.execute(
                """SELECT s.id, COUNT(m.id) n, MAX(m.timestamp) last FROM sessions s
                   LEFT JOIN messages m ON m.session_id=s.id GROUP BY s.id"""
            ).fetchall()
            for row in rows:
                sid = row["id"]
                last_ts = float(row["last"] or 0)
                mtime = last_ts / 1000 if last_ts > 1e11 else last_ts
                state_key = f"{db_path}#{sid}"
                sig = [int(row["n"]), round(last_ts, 2)]
                if should_skip(state_key, sig, mtime, state=state, cutoff=cutoff, seen_keys=seen_keys):
                    continue
                raw = _parse_hermes_con(con, sid, db_path, has_display, sess_cols)
                if raw and raw["turns"] and not raw["automated"]:
                    out.append((state_key, sig, mtime, raw_to_wire_session(raw, host)))
    except sqlite3.Error:
        return []
    return out


# ---- OpenCode (SQLite) --------------------------------------------------------------------------------------


def opencode_items(path: str) -> dict:
    with ro_sqlite_ctx(path) as con:
        rows = con.execute(
            """SELECT s.id, COUNT(m.id) n, MAX(m.time_created) last FROM session s
               LEFT JOIN message m ON m.session_id=s.id GROUP BY s.id"""
        ).fetchall()
    return {r["id"]: ((r["n"], r["last"] or 0), path) for r in rows}


def _parse_opencode_con(con: sqlite3.Connection, sid: str, path: str) -> dict | None:
    s = con.execute("SELECT * FROM session WHERE id=?", (sid,)).fetchone()
    if not s:
        return None
    raw = _new_raw("opencode", sid, path)
    raw["automated"] = bool(s["parent_id"])
    raw["title"] = s["title"]
    if s["directory"]:
        raw["cwds"][s["directory"]] += 1
    # Batch-fetch all parts for the session in a single query (avoids N+1 per message).
    parts_by_msg: dict[str, list[dict]] = collections.defaultdict(list)
    part_cols = table_columns(con, "part")
    if "session_id" in part_cols:
        for p in con.execute("SELECT message_id, data FROM part WHERE session_id=? ORDER BY rowid", (sid,)):
            try:
                parts_by_msg[p["message_id"]].append(json.loads(p["data"] or "{}"))
            except ValueError:
                pass
    else:
        for p in con.execute(
            """SELECT p.message_id, p.data FROM part p
               JOIN message m ON m.id=p.message_id WHERE m.session_id=? ORDER BY p.rowid""",
            (sid,),
        ):
            try:
                parts_by_msg[p["message_id"]].append(json.loads(p["data"] or "{}"))
            except ValueError:
                pass
    cur = None
    for m in con.execute("SELECT * FROM message WHERE session_id=? ORDER BY time_created, id", (sid,)):
        try:
            data = json.loads(m["data"] or "{}")
        except ValueError:
            data = {}
        ts = iso(m["time_created"])
        if ts:
            raw["started"], raw["ended"] = raw["started"] or ts, ts
        parts = parts_by_msg.get(m["id"], [])
        if data.get("role") == "user":
            text = "\n".join(p.get("text", "") for p in parts if p.get("type") == "text" and not p.get("synthetic"))
            prompt = clean_prompt(text)
            if prompt:
                cur = new_raw_turn(raw["turns"], ts, f"opencode-{m['id']}", prompt)
        elif data.get("role") == "assistant":
            for p in parts:
                if p.get("type") == "text":
                    append_reply(cur, p.get("text"), ts)
                elif p.get("type") == "tool":
                    args = (p.get("state") or {}).get("input") or {}
                    if p.get("tool") == "bash":
                        record_command(cur, raw["events"], args.get("command"), ts)
                    elif p.get("tool") in ("write", "edit"):
                        record_write(cur, raw["events"], args.get("filePath"), ts, s["directory"])
    return _finalize_raw(raw)


def parse_opencode(sid: str, path: str, **_) -> dict:
    with ro_sqlite_ctx(path) as con:
        res = _parse_opencode_con(con, sid, path)
        if res is None:
            return _finalize_raw(_new_raw("opencode", sid, path))
        return res


def collect_opencode(
    db_path: str, host: str, *, state: dict | None = None, cutoff: float = 0, seen_keys: set[str] | None = None
) -> list[tuple[str, list, float, dict]]:
    if not os.path.isfile(db_path):
        return []
    out = []
    try:
        with ro_sqlite_ctx(db_path) as con:
            rows = con.execute(
                """SELECT s.id, COUNT(m.id) n, MAX(m.time_created) last FROM session s
                   LEFT JOIN message m ON m.session_id=s.id GROUP BY s.id"""
            ).fetchall()
            for row in rows:
                sid = row["id"]
                last_ts = float(row["last"] or 0)
                mtime = last_ts / 1000 if last_ts > 1e11 else last_ts
                state_key = f"{db_path}#{sid}"
                sig = [int(row["n"]), round(last_ts, 2)]
                if should_skip(state_key, sig, mtime, state=state, cutoff=cutoff, seen_keys=seen_keys):
                    continue
                raw = _parse_opencode_con(con, sid, db_path)
                if raw and raw["turns"] and not raw["automated"]:
                    out.append((state_key, sig, mtime, raw_to_wire_session(raw, host)))
    except sqlite3.Error:
        return []
    return out


# ---- DSH ----------------------------------------------------------------------------------------------------

_DSH_DIR_UUID = re.compile(r"session-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)
_DSH_ANY_UUID = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)


def _dsh_session_id(path: str) -> str:
    """Derive a stable session ID from DSH v4 (`.../session-<uuid>/session.v4.jsonl.zstd`) or legacy filenames."""
    norm = path.replace("\\", "/")
    m = _DSH_DIR_UUID.search(norm)
    if m:
        return m.group(1).lower()
    base = os.path.basename(norm)
    for ext in (".jsonl.zstd", ".jsonl.zst", ".json.zstd", ".json.zst", ".jsonl", ".json"):
        if base.lower().endswith(ext):
            base = base[: -len(ext)]
            break
    if base.lower().startswith("session"):
        parent = os.path.basename(os.path.dirname(norm))
        m_any = _DSH_ANY_UUID.search(parent)
        if m_any:
            return m_any.group(1).lower()
        if parent and parent not in (".", "sessions"):
            return parent
    return base


def _dsh_clean_prompt(text: str) -> str:
    """Remove DSH harness injections (`<system-reminder>`, time samples, skill payloads, checkpoints)."""
    cleaned = clean_prompt(text)
    if not cleaned:
        return ""
    kept_lines = []
    for ln in cleaned.splitlines():
        s = ln.lstrip()
        if s.startswith(DSH_INJECTED):
            continue
        kept_lines.append(ln)
    out = "\n".join(kept_lines).strip()
    if not out or out.lstrip().startswith(DSH_INJECTED):
        return ""
    return out


def _dsh_extract_text(content) -> str:
    """Extract readable assistant/user text from DSH v4 content lists, dicts, or strings (skipping thinking/tool blocks)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                itype = (item.get("type") or "").lower()
                if itype in ("thinking", "reasoning", "redacted_thinking", "tool_use", "tool_call", "tool_result"):
                    continue
                if item.get("text"):
                    parts.append(str(item["text"]))
                elif item.get("content") and isinstance(item["content"], str):
                    parts.append(item["content"])
        return "\n".join(p for p in parts if p)
    if isinstance(content, dict):
        if content.get("content") is not None:
            return _dsh_extract_text(content["content"])
        if content.get("text"):
            return str(content["text"])
    return ""


def _dsh_record_tools(cur, raw, calls, ts, cwd):
    for call in calls or []:
        if not isinstance(call, dict):
            continue
        fn = call.get("function") if isinstance(call.get("function"), dict) else call
        name = (fn.get("name") or "").lower()
        args = fn.get("arguments") or fn.get("args") or fn.get("input") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        if not isinstance(args, dict):
            args = {}
        if any(k in name for k in ("write", "edit", "patch", "replace")):
            record_write(cur, raw["events"], args.get("file_path") or args.get("path"), ts, cwd)
        elif any(k in name for k in ("bash", "shell", "command", "terminal", "exec")):
            record_command(cur, raw["events"], args.get("command") or args.get("cmd"), ts)


def dsh_items(root: str) -> dict:
    out = {}
    for pattern in ("*.jsonl.zstd", "*.jsonl.zst", "*.jsonl", "*.json"):
        for path in glob.glob(os.path.join(root, "**", pattern), recursive=True):
            sid = _dsh_session_id(path)
            if sid:
                out.setdefault(sid, (file_stat(path), path))
    return out


def parse_dsh(sid: str, path: str, **_) -> dict:
    raw = _new_raw("dsh", sid, path)
    cur = None
    stream_buf: dict[tuple[int, object], list[str]] = {}
    attempt_buf: dict[int, list[tuple[str, str | None]]] = {}

    def _flush_turn_buffers(turn_obj: dict | None) -> None:
        if turn_obj is None:
            return
        t_idx = turn_obj["idx"]
        # Flush any buffered streaming chunks for this turn first.
        for key in list(stream_buf):
            if key[0] == t_idx:
                joined = "".join(stream_buf.pop(key)).strip()
                if joined:
                    append_reply(turn_obj, joined, turn_obj.get("ended"))
        # Fallback to assistant/attempt text only if the turn still has no reply text.
        if not turn_obj["texts"] and t_idx in attempt_buf:
            for att_text, att_ts in attempt_buf.pop(t_idx):
                append_reply(turn_obj, att_text, att_ts)
        else:
            attempt_buf.pop(t_idx, None)

    for n, line in enumerate(open_text_stream(path)):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        data = r.get("data") if isinstance(r.get("data"), dict) else {}
        msg = data.get("message") if isinstance(data.get("message"), dict) else (
            r.get("message") if isinstance(r.get("message"), dict) else {}
        )
        ts = iso(
            r.get("timestamp")
            or r.get("ts")
            or r.get("created_at")
            or data.get("timestamp")
            or data.get("ts")
        )
        if ts:
            raw["started"], raw["ended"] = raw["started"] or ts, ts
        for cwd_cand in (r.get("cwd"), data.get("cwd"), data.get("workdir"), data.get("working_directory")):
            if isinstance(cwd_cand, str) and cwd_cand.strip():
                raw["cwds"][cwd_cand.strip()] += 1
                break
        branch = r.get("branch") or data.get("branch") or data.get("git_branch")
        if isinstance(branch, str) and branch.strip():
            raw["branch"] = branch.strip()
        title = r.get("title") or data.get("title")
        if isinstance(title, str) and title.strip() and not raw["title"]:
            raw["title"] = title.strip()
        model = r.get("model") or data.get("model") or msg.get("model")
        if isinstance(model, str) and model.strip():
            raw["models"][model.strip()] += 1

        etype = (r.get("type") or "").lower()
        role = (r.get("role") or msg.get("role") or data.get("role") or etype).lower()
        cwd = raw["cwds"].most_common(1)[0][0] if raw["cwds"] else None

        if etype == "agent/inbox/spliced":
            for ins in data.get("inserted") or []:
                if not isinstance(ins, dict):
                    continue
                src = ins.get("source")
                if isinstance(src, dict) and src.get("kind") and str(src["kind"]).lower() not in ("user", "human"):
                    continue
                ins_role = (ins.get("role") or (ins.get("message") or {}).get("role") or "user").lower() if isinstance(ins.get("message"), dict) else (ins.get("role") or "user").lower()
                if ins_role not in ("user", "human"):
                    continue
                prompt = _dsh_clean_prompt(_dsh_extract_text(ins.get("content") or ins.get("message")))
                if prompt:
                    _flush_turn_buffers(cur)
                    cur = new_raw_turn(
                        raw["turns"],
                        iso(ins.get("timestamp") or ins.get("ts")) or ts or dt.datetime.now(dt.UTC).isoformat(),
                        ins.get("id") or f"dsh-{sid}-{n}",
                        prompt,
                    )
            continue

        if etype in ("user/message", "user_message") or role in ("user", "human", "user_message"):
            src = data.get("source") if isinstance(data.get("source"), dict) else r.get("source")
            if isinstance(src, dict) and src.get("kind") and str(src["kind"]).lower() not in ("user", "human"):
                continue
            raw_content = (
                data.get("content")
                if data.get("content") is not None
                else (msg.get("content") if msg.get("content") is not None else (r.get("content") or r.get("text") or r.get("message")))
            )
            prompt = _dsh_clean_prompt(_dsh_extract_text(raw_content))
            if prompt:
                _flush_turn_buffers(cur)
                cur = new_raw_turn(
                    raw["turns"], ts or dt.datetime.now(dt.UTC).isoformat(), r.get("id") or f"dsh-{sid}-{n}", prompt
                )
        elif etype in ("assistant/message", "assistant/attempt", "assistant/delta", "agent_message") or role in (
            "assistant",
            "model",
            "agent",
            "agent_message",
        ):
            reply_text = (
                _dsh_extract_text(msg.get("content"))
                or _dsh_extract_text(data.get("content"))
                or _dsh_extract_text(data.get("response") or data.get("output") or data.get("delta") or data.get("text"))
                or _dsh_extract_text(r.get("content") or r.get("text") or r.get("message"))
            )
            if cur is not None:
                step_key = (cur["idx"], data.get("turn"), data.get("step"))
                if etype == "assistant/delta" or (etype == "assistant/message" and data.get("stream") is True):
                    if reply_text:
                        stream_buf.setdefault((cur["idx"], step_key), []).append(reply_text)
                        if ts:
                            cur["ended"] = ts
                elif etype == "assistant/attempt":
                    if reply_text and reply_text.strip():
                        attempt_buf.setdefault(cur["idx"], []).append((reply_text, ts))
                        if ts:
                            cur["ended"] = ts
                else:
                    if reply_text and reply_text.strip():
                        append_reply(cur, reply_text, ts)
            # Extract tool calls from top-level, data, message, or Anthropic-style tool_use blocks
            tool_calls = (
                msg.get("tool_calls")
                or msg.get("toolCalls")
                or data.get("tool_calls")
                or r.get("tool_calls")
                or r.get("toolCalls")
                or []
            )
            _dsh_record_tools(cur, raw, tool_calls, ts, cwd)
            msg_blocks = msg.get("content") if isinstance(msg.get("content"), list) else []
            block_calls = [b for b in msg_blocks if isinstance(b, dict) and (b.get("type") or "").lower() in ("tool_use", "tool_call")]
            _dsh_record_tools(cur, raw, block_calls, ts, cwd)

    _flush_turn_buffers(cur)
    return _finalize_raw(raw)


def collect_dsh(
    root: str,
    host: str,
    *,
    state: dict | None = None,
    cutoff: float = 0,
    seen_keys: set[str] | None = None,
    warnings: list[str] | None = None,
) -> list[tuple[str, list, float, dict]]:
    out = []
    zstd_skipped = 0
    matched_files = 0
    for sid, (_, path) in dsh_items(root).items():
        matched_files += 1
        try:
            sig, mtime = file_sig(path)
        except OSError:
            continue
        if should_skip(path, sig, mtime, state=state, cutoff=cutoff, seen_keys=seen_keys):
            continue
        if path.endswith(".json"):
            try:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    data = json.load(fh)
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                raw_id = data.get("id") or data.get("session_id") or sid
                item = {
                    **data,
                    "id": scoped_id(raw_id, host),
                    "tool": data.get("tool") or "dsh",
                    "host": data.get("host") or host,
                }
                out.append((path, sig, mtime, item))
            continue
        try:
            raw = parse_dsh(sid, path)
        except ZstdUnavailableError:
            zstd_skipped += 1
            continue
        except (OSError, ValueError):
            continue
        if raw["turns"]:
            out.append((path, sig, mtime, raw_to_wire_session(raw, host)))
    if zstd_skipped and warnings is not None:
        warnings.append(
            f"dsh: skipped {zstd_skipped} compressed .zst/.zstd archive(s) under {root} "
            "(install Python 3.14+, 'pip install zstandard', or the 'zstd' CLI)"
        )
    elif matched_files == 0 and warnings is not None and os.path.isdir(root):
        try:
            has_entries = any(os.scandir(root))
        except OSError:
            has_entries = False
        if has_entries:
            warnings.append(f"dsh: directory {root} is non-empty but matched 0 known session files (*.jsonl/.jsonl.zstd/.json)")
    return out


# ---- Antigravity (CLI & IDE) --------------------------------------------------------------------------------


def _agy_clean_user(text: str) -> str:
    if not text:
        return ""
    m = AGY_USER_REQ.search(text)
    if m:
        return clean_prompt(m.group(1))
    return clean_prompt(AGY_META_BLOCKS.sub("", text))


def agy_project_dir(file_path: str, known_cwds=()) -> str | None:
    """Infer a project working directory from a touched file path (ignoring .gemini internal dirs)."""
    if not file_path:
        return None
    norm = file_path.replace("\\", "/")
    if "/.gemini/" in norm or norm.startswith(("/tmp/", "/private/tmp/")):
        return None
    for kc in sorted((c.replace("\\", "/").rstrip("/") for c in known_cwds if c), key=len, reverse=True):
        if norm == kc or norm.startswith(kc + "/"):
            return kc
    m = re.match(r"^((?:/(?:home|Users)|[A-Za-z]:/Users)/[^/]+/[^/]+/[^/]+)(?:/|$)", norm)
    if m:
        return m.group(1)
    m_drive = re.match(r"^([A-Za-z]:/[^/]+/[^/]+)(?:/|$)", norm)
    if m_drive:
        return m_drive.group(1)
    return os.path.dirname(norm) or None


def antigravity_items(root: str) -> dict:
    out = {}
    patterns = (
        os.path.join(root, "*", ".system_generated", "logs", "transcript.jsonl"),
        os.path.join(root, "brain", "*", ".system_generated", "logs", "transcript.jsonl"),
    )
    for pat in patterns:
        for path in glob.glob(pat):
            conv_id = os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(path))))
            if conv_id:
                out.setdefault(conv_id, (file_stat(path), path))
    return out


def parse_antigravity(sid: str, path: str, known_cwds=(), **_) -> dict:
    raw = _new_raw("antigravity", sid, path)
    cur = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for n, line in enumerate(fh):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            ts = iso(r.get("created_at") or r.get("timestamp") or r.get("ts"))
            if ts:
                raw["started"], raw["ended"] = raw["started"] or ts, ts
            stype = r.get("type")
            if stype == "USER_INPUT" and r.get("source") in (None, "USER_EXPLICIT"):
                prompt = _agy_clean_user(r.get("content") or "")
                if prompt:
                    cur = new_raw_turn(
                        raw["turns"],
                        ts or dt.datetime.now(dt.UTC).isoformat(),
                        f"antigravity-{sid}-{r.get('step_index', n)}",
                        prompt,
                    )
            elif stype == "PLANNER_RESPONSE":
                append_reply(cur, r.get("content") or "", ts)
                if r.get("model"):
                    raw["models"][r["model"]] += 1
                inp_t = int(r.get("input_tokens") or 0)
                out_t = int(r.get("output_tokens") or 0)
                cache_t = int(r.get("cache_read_tokens") or 0)
                if inp_t or out_t or cache_t:
                    msg_id = f"agy-{sid}-{r.get('step_index', n)}"
                    raw["usage"][msg_id] = (cur["idx"] if cur is not None else None, inp_t, out_t, 0, cache_t)
                for tc in r.get("tool_calls") or []:
                    name = (tc.get("name") or "").lower()
                    args = tc.get("args") or tc.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {}
                    fp = unquote(args.get("Path") or args.get("TargetFile") or args.get("file_path") or args.get("path") or "")
                    if fp:
                        proj_dir = agy_project_dir(fp, known_cwds=known_cwds)
                        if proj_dir:
                            raw["cwds"][proj_dir] += 1
                    if name in ("write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"):
                        if fp and "/.gemini/" not in fp.replace("\\", "/"):
                            record_write(cur, raw["events"], fp, ts)
                    elif name in ("run_command", "bash", "shell", "exec"):
                        cmd = unquote(args.get("CommandLine") or args.get("command") or args.get("cmd") or "")
                        record_command(cur, raw["events"], cmd, ts)
    return _finalize_raw(raw)


def collect_antigravity(
    root: str,
    host: str,
    *,
    state: dict | None = None,
    cutoff: float = 0,
    seen_keys: set[str] | None = None,
    known_cwds=(),
) -> list[tuple[str, list, float, dict]]:
    out = []
    for conv_id, (_, path) in antigravity_items(root).items():
        try:
            sig, mtime = file_sig(path)
        except OSError:
            continue
        if should_skip(path, sig, mtime, state=state, cutoff=cutoff, seen_keys=seen_keys):
            continue
        try:
            raw = parse_antigravity(conv_id, path, known_cwds=known_cwds)
        except (OSError, ValueError):
            continue
        if raw["turns"]:
            out.append((path, sig, mtime, raw_to_wire_session(raw, host)))
    return out


# ---- Claude Code --------------------------------------------------------------------------------------------


def claude_items(root: str) -> dict:
    out = {}
    for path in glob.glob(os.path.join(root, "*", "*.jsonl")):
        sid = Path(path).stem
        if sid:
            out.setdefault(sid, (file_stat(path), path))
    return out


def _claude_is_human_prompt(r: dict) -> bool:
    if r.get("type") != "user" or r.get("isMeta") or r.get("isCompactSummary") or r.get("isSidechain"):
        return False
    origin = r.get("origin")
    if origin is not None:
        return origin.get("kind") == "human"
    content = (r.get("message") or {}).get("content")
    if isinstance(content, list) and any(isinstance(x, dict) and x.get("type") == "tool_result" for x in content):
        return False
    return bool(any_text(content).strip())


def _claude_queued_prompt(r: dict) -> str | None:
    a = r.get("attachment")
    if not isinstance(a, dict) or a.get("type") != "queued_command" or (a.get("origin") or {}).get("kind") != "human":
        return None
    if a.get("commandMode") not in (None, "prompt"):
        return None
    text = a.get("prompt")
    text = text_of(text) if isinstance(text, list) else str(text or "")
    return clean_prompt(text) or None


def parse_claude(sid: str, path: str, **_) -> dict:
    raw = _new_raw("claude", sid, path)
    cur = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for n, line in enumerate(fh):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            t = r.get("type")
            ts = iso(r.get("timestamp"))
            if ts:
                raw["started"], raw["ended"] = raw["started"] or ts, ts
            if t == "custom-title":
                raw["title"] = r.get("customTitle") or raw["title"]
            elif t == "ai-title" and not raw["title"]:
                raw["title"] = r.get("aiTitle")
            if r.get("isSidechain"):
                continue
            if r.get("cwd"):
                raw["cwds"][r["cwd"]] += 1
            if r.get("gitBranch") and not raw["branch"]:
                raw["branch"] = r["gitBranch"]
            qp = _claude_queued_prompt(r)
            if qp:
                cur = new_raw_turn(raw["turns"], ts, r.get("uuid") or f"claude-{sid}-q{n}", qp, queued=True)
            elif t == "queue-operation" and r.get("operation") == "enqueue":
                prompt = clean_prompt(any_text(r.get("content")))
                if prompt:
                    cur = new_raw_turn(raw["turns"], ts, r.get("uuid") or f"claude-{sid}-q{n}", prompt, queued=True)
            elif _claude_is_human_prompt(r):
                prompt = clean_prompt(any_text((r.get("message") or {}).get("content")))
                if prompt:
                    cur = new_raw_turn(raw["turns"], ts, r.get("uuid") or f"claude-{sid}-{n}", prompt)
            elif t == "assistant" and cur is not None:
                if ts:
                    cur["ended"] = ts
                for blk in (r.get("message") or {}).get("content") or []:
                    if not isinstance(blk, dict):
                        continue
                    if blk.get("type") == "text" and blk.get("text"):
                        append_reply(cur, blk["text"], ts)
                    elif blk.get("type") == "tool_use":
                        inp = blk.get("input") or {}
                        if blk.get("name") in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                            record_write(cur, raw["events"], inp.get("file_path") or inp.get("notebook_path"), ts)
                        elif blk.get("name") == "Bash" and inp.get("command"):
                            record_command(cur, raw["events"], inp["command"], ts)
    return _finalize_raw(raw)


def collect_claude(
    root: str, host: str, *, state: dict | None = None, cutoff: float = 0, seen_keys: set[str] | None = None
) -> list[tuple[str, list, float, dict]]:
    out = []
    for sid, (_, path) in claude_items(root).items():
        try:
            sig, mtime = file_sig(path)
        except OSError:
            continue
        if should_skip(path, sig, mtime, state=state, cutoff=cutoff, seen_keys=seen_keys):
            continue
        try:
            raw = parse_claude(sid, path)
        except (OSError, ValueError):
            continue
        if raw["turns"]:
            out.append((path, sig, mtime, raw_to_wire_session(raw, host)))
    return out


# ---- Cursor IDE (state.vscdb: cursorDiskKV / ItemTable) -----------------------------------------------------


def _cursor_uri_to_path(uri: str | None) -> str | None:
    if not uri or not isinstance(uri, str):
        return None
    s = uri.strip()
    if s.startswith("file://"):
        s = s[7:]
        if re.match(r"^/[A-Za-z]:/", s):
            s = s[1:]
    return s or None


def _parse_cursor_composer(cid: str, comp: dict, db_path: str, bubble_lookup) -> dict:
    raw = _new_raw("cursor", cid, db_path)
    title = comp.get("name") or comp.get("title")
    if isinstance(title, str) and title.strip():
        raw["title"] = title.strip()
    for ws in comp.get("workspaceUris") or comp.get("workspacePaths") or []:
        p = _cursor_uri_to_path(ws)
        if p:
            raw["cwds"][p] += 1
    created_ts = iso(comp.get("createdAt") or comp.get("lastUpdatedAt"))
    if created_ts:
        raw["started"] = created_ts
        raw["ended"] = created_ts

    bubbles = []
    if isinstance(comp.get("conversation"), list) and comp["conversation"]:
        bubbles = comp["conversation"]
    else:
        for hdr in comp.get("fullConversationHeadersOnly") or []:
            if not isinstance(hdr, dict):
                continue
            bid = hdr.get("bubbleId")
            if not bid:
                continue
            b = bubble_lookup(cid, bid)
            if isinstance(b, dict):
                if "type" not in b and "type" in hdr:
                    b = {**b, "type": hdr["type"]}
                bubbles.append(b)

    cur = None
    for idx, b in enumerate(bubbles):
        if not isinstance(b, dict):
            continue
        ts = iso(b.get("createdAt") or b.get("timestamp") or b.get("ts")) or raw["ended"] or created_ts
        if ts:
            raw["started"], raw["ended"] = raw["started"] or ts, ts
        btype = b.get("type")
        role = (b.get("role") or "").lower()
        is_user = btype == 1 or btype == "user" or role in ("user", "human")
        is_assistant = btype == 2 or btype == "ai" or btype == "assistant" or role in ("assistant", "ai", "model")
        text = b.get("text") or b.get("rawText") or any_text(b.get("content"))
        if is_user:
            prompt = clean_prompt(str(text or ""))
            if prompt:
                cur = new_raw_turn(
                    raw["turns"],
                    ts or dt.datetime.now(dt.UTC).isoformat(),
                    b.get("bubbleId") or f"cursor-{cid}-{idx}",
                    prompt,
                )
        elif is_assistant:
            append_reply(cur, str(text or ""), ts)
            for rf in b.get("relevantFiles") or []:
                fp = _cursor_uri_to_path(rf if isinstance(rf, str) else (rf.get("path") if isinstance(rf, dict) else None))
                if fp:
                    record_write(cur, raw["events"], fp, ts)
    return _finalize_raw(raw)


def cursor_items(db_path: str) -> dict:
    if not os.path.isfile(db_path):
        return {}
    out = {}
    try:
        with ro_sqlite_ctx(db_path) as con:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "cursorDiskKV" in tables:
                for row in con.execute("SELECT key, value FROM cursorDiskKV WHERE key LIKE 'composerData:%'"):
                    try:
                        comp = json.loads(row["value"] or "{}")
                    except ValueError:
                        continue
                    if not isinstance(comp, dict):
                        continue
                    cid = str(comp.get("composerId") or row["key"].split(":", 1)[1]).strip()
                    n_bub = len(comp.get("conversation") or comp.get("fullConversationHeadersOnly") or [])
                    last_raw = float(comp.get("lastUpdatedAt") or comp.get("createdAt") or 0)
                    mtime = last_raw / 1000 if last_raw > 1e11 else last_raw
                    if cid:
                        out[cid] = ((n_bub, mtime), db_path)
    except sqlite3.Error:
        return {}
    return out


def collect_cursor(
    db_path: str, host: str, *, state: dict | None = None, cutoff: float = 0, seen_keys: set[str] | None = None
) -> list[tuple[str, list, float, dict]]:
    if not os.path.isfile(db_path):
        return []
    out = []
    try:
        with ro_sqlite_ctx(db_path) as con:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "cursorDiskKV" in tables:
                def _lookup(cid: str, bid: str):
                    r = con.execute("SELECT value FROM cursorDiskKV WHERE key=?", (f"bubbleId:{cid}:{bid}",)).fetchone()
                    if not r or not r["value"]:
                        return None
                    try:
                        return json.loads(r["value"])
                    except ValueError:
                        return None

                for row in con.execute("SELECT key, value FROM cursorDiskKV WHERE key LIKE 'composerData:%'"):
                    try:
                        comp = json.loads(row["value"] or "{}")
                    except ValueError:
                        continue
                    if not isinstance(comp, dict):
                        continue
                    cid = str(comp.get("composerId") or row["key"].split(":", 1)[1]).strip()
                    if not cid:
                        continue
                    n_bub = len(comp.get("conversation") or comp.get("fullConversationHeadersOnly") or [])
                    last_raw = float(comp.get("lastUpdatedAt") or comp.get("createdAt") or 0)
                    mtime = last_raw / 1000 if last_raw > 1e11 else last_raw
                    state_key = f"{db_path}#{cid}"
                    sig = [n_bub, round(last_raw, 2)]
                    if should_skip(state_key, sig, mtime, state=state, cutoff=cutoff, seen_keys=seen_keys):
                        continue
                    raw = _parse_cursor_composer(cid, comp, db_path, _lookup)
                    if raw["turns"]:
                        out.append((state_key, sig, mtime, raw_to_wire_session(raw, host)))
            elif "ItemTable" in tables:
                row = con.execute("SELECT value FROM ItemTable WHERE key='workbench.panel.aichat.view.aichat.chatdata'").fetchone()
                if row and row["value"]:
                    try:
                        data = json.loads(row["value"])
                    except ValueError:
                        data = {}
                    for tab in data.get("tabs") or []:
                        if not isinstance(tab, dict):
                            continue
                        cid = str(tab.get("tabId") or "").strip()
                        bubbles = tab.get("bubbles") or []
                        if not cid or not bubbles:
                            continue
                        last_raw = float(tab.get("lastSendTime") or 0)
                        mtime = last_raw / 1000 if last_raw > 1e11 else last_raw
                        state_key = f"{db_path}#{cid}"
                        sig = [len(bubbles), round(last_raw, 2)]
                        if should_skip(state_key, sig, mtime, state=state, cutoff=cutoff, seen_keys=seen_keys):
                            continue
                        comp = {"composerId": cid, "name": tab.get("chatTitle"), "lastUpdatedAt": last_raw, "conversation": bubbles}
                        raw = _parse_cursor_composer(cid, comp, db_path, lambda _c, _b: None)
                        if raw["turns"]:
                            out.append((state_key, sig, mtime, raw_to_wire_session(raw, host)))
    except sqlite3.Error:
        return []
    return out


# ---- Web Chat Export Importer (ChatGPT / Claude.ai conversations.json or .zip) ------------------------------


def _chatgpt_extract_parts(content: dict | None) -> str:
    if not isinstance(content, dict):
        return ""
    parts = content.get("parts")
    if isinstance(parts, list):
        out = []
        for p in parts:
            if isinstance(p, str) and p.strip():
                out.append(p)
            elif isinstance(p, dict) and p.get("text"):
                out.append(str(p["text"]))
        return "\n".join(out)
    if isinstance(content.get("text"), str):
        return content["text"]
    return ""


def _parse_chatgpt_conversation(conv: dict, host: str) -> dict | None:
    mapping = conv.get("mapping")
    if not isinstance(mapping, dict) or not mapping:
        return None
    node_id = conv.get("current_node")
    if not node_id or node_id not in mapping:
        # Pick the leaf node with the latest create_time
        node_id = next(iter(reversed(mapping.keys())))
    chain = []
    seen = set()
    while node_id and node_id in mapping and node_id not in seen:
        seen.add(node_id)
        node = mapping[node_id]
        chain.append(node)
        node_id = node.get("parent")
    chain.reverse()

    raw_id = str(conv.get("id") or conv.get("conversation_id") or "").strip()
    if not raw_id:
        raw_id = hashlib.sha1(json.dumps(conv.get("title") or "", ensure_ascii=False).encode()).hexdigest()[:12]
    raw = _new_raw("chatgpt", raw_id, f"web://chatgpt/{raw_id}")
    if conv.get("title"):
        raw["title"] = str(conv["title"]).strip()
    cur = None
    for idx, node in enumerate(chain):
        msg = node.get("message") if isinstance(node, dict) else None
        if not isinstance(msg, dict):
            continue
        role = ((msg.get("author") or {}).get("role") or "").lower()
        ts = iso(msg.get("create_time") or conv.get("create_time"))
        if ts:
            raw["started"], raw["ended"] = raw["started"] or ts, ts
        text = _chatgpt_extract_parts(msg.get("content"))
        if role == "user":
            prompt = clean_prompt(text)
            if prompt:
                cur = new_raw_turn(raw["turns"], ts or dt.datetime.now(dt.UTC).isoformat(), msg.get("id") or f"cgpt-{raw_id}-{idx}", prompt)
        elif role == "assistant":
            append_reply(cur, text, ts)
    if not raw["turns"]:
        return None
    return raw_to_wire_session(_finalize_raw(raw), host)


def _parse_claude_web_conversation(conv: dict, host: str) -> dict | None:
    msgs = conv.get("chat_messages")
    if not isinstance(msgs, list) or not msgs:
        return None
    raw_id = str(conv.get("uuid") or conv.get("id") or "").strip()
    if not raw_id:
        raw_id = hashlib.sha1(json.dumps(conv.get("name") or "", ensure_ascii=False).encode()).hexdigest()[:12]
    raw = _new_raw("claude-web", raw_id, f"web://claude-web/{raw_id}")
    if conv.get("name") or conv.get("title"):
        raw["title"] = str(conv.get("name") or conv.get("title")).strip()
    cur = None
    for idx, m in enumerate(msgs):
        if not isinstance(m, dict):
            continue
        sender = (m.get("sender") or m.get("role") or "").lower()
        ts = iso(m.get("created_at") or m.get("updated_at") or conv.get("created_at"))
        if ts:
            raw["started"], raw["ended"] = raw["started"] or ts, ts
        text = m.get("text") or any_text(m.get("content"))
        if sender in ("human", "user"):
            prompt = clean_prompt(str(text or ""))
            if prompt:
                cur = new_raw_turn(raw["turns"], ts or dt.datetime.now(dt.UTC).isoformat(), m.get("uuid") or f"cw-{raw_id}-{idx}", prompt)
        elif sender in ("assistant", "model"):
            append_reply(cur, str(text or ""), ts)
    if not raw["turns"]:
        return None
    return raw_to_wire_session(_finalize_raw(raw), host)


def parse_web_export(payload, *, host: str = "web", source: str = "auto", project: str | None = None) -> list[dict]:
    """Convert ChatGPT or Claude.ai official export JSON into Kifu wire sessions."""
    items = payload.get("conversations") if isinstance(payload, dict) and isinstance(payload.get("conversations"), list) else (
        payload if isinstance(payload, list) else ([payload] if isinstance(payload, dict) else [])
    )
    src = (source or "auto").strip().lower()
    sessions: list[dict] = []
    for conv in items:
        if not isinstance(conv, dict):
            continue
        wire = None
        if src == "chatgpt" or (src == "auto" and "mapping" in conv):
            wire = _parse_chatgpt_conversation(conv, host)
        elif src in ("claude-web", "claude") or (src == "auto" and "chat_messages" in conv):
            wire = _parse_claude_web_conversation(conv, host)
        if wire:
            if project and not wire.get("project"):
                wire["project"] = project
            sessions.append(wire)
    return sessions


def load_web_export_file(path: str, *, host: str = "web", source: str = "auto", project: str | None = None) -> list[dict]:
    """Read a ChatGPT / Claude.ai export .json or .zip file and convert to Kifu wire sessions."""
    if path.lower().endswith(".zip"):
        with zipfile.ZipFile(path, "r") as zf:
            names = [n for n in zf.namelist() if n.endswith("conversations.json")]
            if not names:
                raise ValueError(f"no conversations.json found inside {path}")
            raw_json = json.loads(zf.read(names[0]).decode("utf-8", errors="replace"))
    else:
        raw_json = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
    return parse_web_export(raw_json, host=host, source=source, project=project)


COLLECTORS = {
    "claude": collect_claude,
    "codex": collect_codex,
    "gemini": collect_gemini,
    "antigravity": collect_antigravity,
    "dsh": collect_dsh,
    "cursor": collect_cursor,
    "cline": collect_cline,
    "hermes": collect_hermes,
    "opencode": collect_opencode,
}
