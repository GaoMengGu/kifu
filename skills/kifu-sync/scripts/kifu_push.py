#!/usr/bin/env python3
"""Zero-dependency CLI helper for the kifu-sync Agent Skill.

Incrementally collects local sessions across all 8 supported coding agents:
  claude, codex, gemini, antigravity (CLI & IDE), dsh, cline, hermes, opencode
pushes them to a Kifu server for redaction & vectorization, pulls pending digests for
Agent-driven distillation, and submits distilled threads/notes/consolidations back.

Environment variables:
  KIFU_URL      Base URL of the Kifu server (default: http://127.0.0.1:8765)
  KIFU_API_KEY  Management key or ingest key (fallback: KIFU_INGEST_KEY, KIFU_AUTH_KEY)
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import glob
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def _default_config_path() -> str:
    if os.environ.get("KIFU_SYNC_CONFIG"):
        return os.path.expanduser(os.environ["KIFU_SYNC_CONFIG"])
    if os.name == "nt" and os.environ.get("APPDATA"):
        return os.path.join(os.environ["APPDATA"], "kifu-sync", "config.json")
    xdg = os.environ.get("XDG_CONFIG_HOME")
    if xdg:
        return os.path.join(os.path.expanduser(xdg), "kifu-sync", "config.json")
    return os.path.expanduser("~/.config/kifu-sync/config.json")


def _default_state_path() -> str:
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return os.path.join(os.environ["LOCALAPPDATA"], "kifu-sync", "state.json")
    return os.path.expanduser("~/.local/share/kifu-sync/state.json")


DEFAULT_STATE = _default_state_path()

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_AGY_USER_REQ = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
_AGY_META_BLOCKS = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE|CONVERSATION_SUMMARY)>.*?"
    r"</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE|CONVERSATION_SUMMARY)>",
    re.S,
)
_HERMES_AUTOMATED = {"cron", "kanban", "subagent"}
_HERMES_INJECTED = (
    "[IMPORTANT: You are running as a schedul", "[CONTEXT COMPACTION", "[IMPORTANT: Background process",
    "[System note:", "You've reached the maximum number of too", "[Your active task list was preserved",
    "### Task:\nSuggest 3-5 relevant follow-up",
)


def _default_tool_paths() -> dict[str, list[str]]:
    appdata = os.environ.get("APPDATA", "")
    cline_paths = [
        "~/.config/Code/User/globalStorage/saoudrizwan.claude-dev",
        "~/.config/Code - Insiders/User/globalStorage/saoudrizwan.claude-dev",
        "~/.config/Cursor/User/globalStorage/saoudrizwan.claude-dev",
        "~/Library/Application Support/Code/User/globalStorage/saoudrizwan.claude-dev",
        "~/Library/Application Support/Cursor/User/globalStorage/saoudrizwan.claude-dev",
    ]
    if appdata:
        cline_paths += [
            os.path.join(appdata, "Code", "User", "globalStorage", "saoudrizwan.claude-dev"),
            os.path.join(appdata, "Cursor", "User", "globalStorage", "saoudrizwan.claude-dev"),
        ]
    opencode_paths = ["~/.local/share/opencode/opencode.db"]
    localappdata = os.environ.get("LOCALAPPDATA", "")
    if localappdata:
        opencode_paths.append(os.path.join(localappdata, "opencode", "opencode.db"))
    if appdata:
        opencode_paths.append(os.path.join(appdata, "opencode", "opencode.db"))
    return {
        "claude": ["~/.claude/projects"],
        "codex": ["~/.codex/sessions"],
        "gemini": ["~/.gemini/tmp"],
        "antigravity": ["~/.gemini/antigravity-cli/brain", "~/.gemini/antigravity/brain"],
        "dsh": ["~/.dsh/sessions"],
        "cline": cline_paths,
        "hermes": ["~/.hermes/state.db"],
        "opencode": opencode_paths,
    }


def _load_config(path: str | None = None) -> dict:
    cfg_path = path or _default_config_path()
    try:
        data = json.loads(Path(cfg_path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_config(data: dict, path: str | None = None) -> str:
    cfg_path = path or _default_config_path()
    os.makedirs(os.path.dirname(os.path.abspath(cfg_path)), exist_ok=True)
    Path(cfg_path).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(cfg_path, 0o600)
        except OSError:
            pass
    return cfg_path


def _env_url(arg: str | None, cfg: dict | None = None) -> str:
    cfg = _load_config() if cfg is None else cfg
    return (arg or os.environ.get("KIFU_URL") or cfg.get("url") or "http://127.0.0.1:8765").strip().rstrip("/")


def _env_key(arg: str | None, cfg: dict | None = None) -> str:
    cfg = _load_config() if cfg is None else cfg
    for val in (arg, os.environ.get("KIFU_API_KEY"), os.environ.get("KIFU_INGEST_KEY"),
                os.environ.get("KIFU_AUTH_KEY"), os.environ.get("KIFU_MANAGEMENT_KEY"),
                os.environ.get("KIFU_AUTH_PASSWORD"), cfg.get("key")):
        if val and str(val).strip():
            return str(val).strip()
    return ""


def _resolve_no_proxy(arg: bool, cfg: dict | None = None) -> bool:
    if arg:
        return True
    env_flag = (os.environ.get("KIFU_NO_PROXY") or "").strip().lower()
    if env_flag in ("1", "true", "yes"):
        return True
    cfg = _load_config() if cfg is None else cfg
    return bool(cfg.get("no_proxy", False))


def _host_slug(host: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", (host or "agent").lower()).strip("-") or "agent"


def _scoped_id(raw_id: str, host: str) -> str:
    """Keep globally unique UUIDs bare; namespace short/sequential IDs with host to prevent multi-device collisions."""
    sid = str(raw_id).strip()
    if _UUID_RE.match(sid):
        return sid
    slug = _host_slug(host)
    if sid.lower().startswith(slug + "-"):
        return sid
    return f"{slug}-{sid}"


def _iso(value) -> str | None:
    if isinstance(value, str):
        if value.isdigit():
            value = int(value)
        else:
            return value if value.endswith("Z") else value.replace("+00:00", "Z")
    if isinstance(value, (int, float)):
        sec = value / 1000 if value > 1e11 else value
        return dt.datetime.fromtimestamp(sec, dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.") + f"{int(sec * 1000) % 1000:03d}Z"
    return None


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
        return "\n".join(parts)
    if isinstance(content, dict) and content.get("text"):
        return str(content["text"])
    return ""


def _unquote(val):
    if isinstance(val, str):
        s = val.strip()
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            try:
                parsed = json.loads(s)
                if isinstance(parsed, str):
                    return parsed
            except ValueError:
                pass
        return s
    return val


def _http(base_url: str, api_key: str, method: str, path: str, body=None, timeout: int = 120,
          no_proxy: bool = False):
    url = f"{base_url}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    bypass_proxy = no_proxy or host in ("127.0.0.1", "localhost", "::1")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if bypass_proxy else urllib.request.build_opener()
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise SystemExit(f"HTTP {exc.code} from {url}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"Cannot reach Kifu at {url}: {exc.reason}") from exc


def _load_state(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _save_state(path: str, state: dict) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2, ensure_ascii=False)


def _file_sig(path: str) -> tuple[list, float]:
    st = os.stat(path)
    return [st.st_size, round(st.st_mtime, 2)], st.st_mtime


def _ro_sqlite(path: str):
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


# ---- Collectors: each returns [(state_key, sig, mtime_epoch, session_dict)] --------------------------------

def _collect_gemini(root: str, host: str) -> list[tuple[str, list, float, dict]]:
    out = []
    for path in glob.glob(os.path.join(root, "*", "chats", "session-*.json")):
        try:
            sig, mtime = _file_sig(path)
            data = json.load(open(path, encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        sid = _scoped_id(data.get("sessionId") or Path(path).stem, host)
        turns, cur, cwd = [], None, None
        for m in data.get("messages", []):
            ts = _iso(m.get("timestamp") or m.get("ts"))
            mtype = m.get("type") or m.get("role")
            text = _text_of(m.get("content") if m.get("content") is not None else m.get("parts"))
            if mtype == "user":
                if not cwd:
                    found = re.search(
                        r"Current File Path:\s*(?:```\w*\s*)?((?:/(?:home|Users)|[A-Za-z]:[/\\]Users)[/\\][^/\s\\]+[/\\][^/\s\\]+[/\\][^/\s\\]+)",
                        text,
                    )
                    if found:
                        cwd = found.group(1)
                prompt = text.split("\nCurrent File Path:", 1)[0].strip()
                if prompt:
                    cur = {"ts": ts, "ended": ts, "prompt": prompt, "reply": "", "files": [], "commands": []}
                    turns.append(cur)
            elif mtype in ("gemini", "model", "assistant") and cur is not None:
                if text.strip():
                    cur["reply"] = (cur["reply"] + "\n\n" + text.strip()).strip()[-2400:]
                if ts:
                    cur["ended"] = ts
                for call in m.get("toolCalls") or m.get("tool_calls") or []:
                    args = call.get("args") or call.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {}
                    name = call.get("name") or ""
                    if name in ("write_file", "replace", "edit", "write_to_file", "replace_file_content"):
                        fp = args.get("file_path") or args.get("path") or args.get("TargetFile")
                        if fp:
                            cur["files"].append(fp)
                    elif name in ("run_shell_command", "run_command", "bash", "shell"):
                        cmd = args.get("command") or args.get("CommandLine")
                        if cmd:
                            cur["commands"].append(cmd)
        if turns:
            out.append((path, sig, mtime, {"id": sid, "tool": "gemini", "host": host, "cwd": cwd, "turns": turns}))
    return out


def _agy_project_dir(file_path: str) -> str | None:
    if not file_path:
        return None
    norm = file_path.replace("\\", "/")
    if "/.gemini/" in norm or norm.startswith(("/tmp/", "/private/tmp/")):
        return None
    m = re.match(r"^((?:/(?:home|Users)|[A-Za-z]:/Users)/[^/]+/[^/]+/[^/]+)(?:/|$)", norm)
    if m:
        return m.group(1)
    return os.path.dirname(norm) or None


def _collect_antigravity(root: str, host: str) -> list[tuple[str, list, float, dict]]:
    out = []
    patterns = (
        os.path.join(root, "*", ".system_generated", "logs", "transcript.jsonl"),
        os.path.join(root, "brain", "*", ".system_generated", "logs", "transcript.jsonl"),
    )
    seen = set()
    for pat in patterns:
        for path in glob.glob(pat):
            conv_id = os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(path))))
            if not conv_id or conv_id in seen:
                continue
            seen.add(conv_id)
            try:
                sig, mtime = _file_sig(path)
            except OSError:
                continue
            turns, cur, cwds = [], None, collections.Counter()
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    ts = _iso(r.get("created_at") or r.get("timestamp") or r.get("ts"))
                    stype = r.get("type")
                    if stype == "USER_INPUT" and r.get("source") in (None, "USER_EXPLICIT"):
                        raw_text = r.get("content") or ""
                        m = _AGY_USER_REQ.search(raw_text)
                        prompt = (m.group(1) if m else _AGY_META_BLOCKS.sub("", raw_text)).strip()
                        if prompt:
                            cur = {"ts": ts, "ended": ts, "prompt": prompt, "reply": "", "files": [], "commands": []}
                            turns.append(cur)
                    elif stype == "PLANNER_RESPONSE" and cur is not None:
                        reply = (r.get("content") or "").strip()
                        if reply:
                            cur["reply"] = (cur["reply"] + "\n\n" + reply).strip()[-2400:]
                        if ts:
                            cur["ended"] = ts
                        for tc in r.get("tool_calls") or []:
                            name = (tc.get("name") or "").lower()
                            args = tc.get("args") or tc.get("arguments") or {}
                            if isinstance(args, str):
                                try:
                                    args = json.loads(args)
                                except ValueError:
                                    args = {}
                            fp = _unquote(args.get("Path") or args.get("TargetFile") or args.get("file_path") or args.get("path") or "")
                            if fp:
                                pdir = _agy_project_dir(fp)
                                if pdir:
                                    cwds[pdir] += 1
                            if name in ("write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"):
                                if fp and "/.gemini/" not in fp.replace("\\", "/"):
                                    cur["files"].append(fp)
                            elif name in ("run_command", "bash", "shell", "exec"):
                                cmd = _unquote(args.get("CommandLine") or args.get("command") or args.get("cmd") or "")
                                if cmd:
                                    cur["commands"].append(cmd)
            if turns:
                cwd = cwds.most_common(1)[0][0] if cwds else None
                out.append((path, sig, mtime, {
                    "id": _scoped_id(conv_id, host), "tool": "antigravity", "host": host, "cwd": cwd, "turns": turns,
                }))
    return out


def _collect_dsh(root: str, host: str) -> list[tuple[str, list, float, dict]]:
    out = []
    for pattern in ("*.jsonl", "*.json"):
        for path in glob.glob(os.path.join(root, "**", pattern), recursive=True):
            try:
                sig, mtime = _file_sig(path)
            except OSError:
                continue
            sid = Path(path).stem
            if path.endswith(".json"):
                try:
                    data = json.load(open(path, encoding="utf-8", errors="replace"))
                except (OSError, ValueError):
                    continue
                if isinstance(data, dict):
                    raw_id = data.get("id") or data.get("session_id") or sid
                    item = {**data, "id": _scoped_id(raw_id, host),
                            "tool": data.get("tool") or "dsh", "host": data.get("host") or host}
                    out.append((path, sig, mtime, item))
                continue
            turns, cur, cwd, title = [], None, None, None
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    ts = _iso(r.get("timestamp") or r.get("ts") or r.get("created_at"))
                    cwd = r.get("cwd") or cwd
                    title = title or r.get("title")
                    role = (r.get("role") or r.get("type") or "").lower()
                    if role in ("user", "human", "user_message"):
                        prompt = _text_of(r.get("content") or r.get("text") or r.get("message")).strip()
                        if prompt:
                            cur = {"ts": ts, "ended": ts, "prompt": prompt, "reply": "", "files": [], "commands": []}
                            turns.append(cur)
                    elif role in ("assistant", "model", "agent", "agent_message") and cur is not None:
                        reply = _text_of(r.get("content") or r.get("text") or r.get("message")).strip()
                        if reply:
                            cur["reply"] = (cur["reply"] + "\n\n" + reply).strip()[-2400:]
                        if ts:
                            cur["ended"] = ts
            if turns:
                out.append((path, sig, mtime, {
                    "id": _scoped_id(sid, host), "tool": "dsh", "host": host, "cwd": cwd, "title": title, "turns": turns,
                }))
    return out


def _collect_claude(root: str, host: str) -> list[tuple[str, list, float, dict]]:
    out = []
    for path in glob.glob(os.path.join(root, "*", "*.jsonl")):
        try:
            sig, mtime = _file_sig(path)
        except OSError:
            continue
        sid = _scoped_id(Path(path).stem, host)
        turns, cur, cwd, title = [], None, None, None
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                t = r.get("type")
                ts = _iso(r.get("timestamp"))
                if t == "custom-title":
                    title = r.get("customTitle") or title
                elif t == "ai-title" and not title:
                    title = r.get("aiTitle")
                if r.get("isSidechain"):
                    continue
                if r.get("cwd"):
                    cwd = r["cwd"]
                if t == "user" and not r.get("isMeta") and not r.get("isCompactSummary"):
                    content = (r.get("message") or {}).get("content")
                    if isinstance(content, list) and any(isinstance(x, dict) and x.get("type") == "tool_result" for x in content):
                        continue
                    prompt = _text_of(content).strip()
                    if prompt:
                        cur = {"ts": ts, "ended": ts, "prompt": prompt, "reply": "", "files": [], "commands": []}
                        turns.append(cur)
                elif t == "assistant" and cur is not None:
                    if ts:
                        cur["ended"] = ts
                    for blk in (r.get("message") or {}).get("content") or []:
                        if not isinstance(blk, dict):
                            continue
                        if blk.get("type") == "text" and blk.get("text"):
                            cur["reply"] = (cur["reply"] + "\n\n" + blk["text"].strip()).strip()[-2400:]
                        elif blk.get("type") == "tool_use":
                            inp = blk.get("input") or {}
                            if blk.get("name") in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                                fp = inp.get("file_path") or inp.get("notebook_path")
                                if fp:
                                    cur["files"].append(fp)
                            elif blk.get("name") == "Bash" and inp.get("command"):
                                cur["commands"].append(inp["command"])
        if turns:
            out.append((path, sig, mtime, {"id": sid, "tool": "claude", "host": host, "cwd": cwd, "title": title, "turns": turns}))
    return out


def _codex_lines(path: str):
    if path.endswith((".zst", ".zstd")):
        with subprocess.Popen(["zstd", "-dc", "--", path], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace") as proc:
            yield from proc.stdout
            proc.wait()
    else:
        with open(path, encoding="utf-8", errors="replace") as fh:
            yield from fh


def _collect_codex(root: str, host: str) -> list[tuple[str, list, float, dict]]:
    seen = {}
    for suffix in (".jsonl", ".jsonl.zst", ".jsonl.zstd"):
        for path in glob.glob(os.path.join(root, "**", "rollout-*" + suffix), recursive=True):
            m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl(?:\.zstd?)?$", path)
            if m:
                seen.setdefault(m.group(1), path)
    out = []
    for sid, path in seen.items():
        try:
            sig, mtime = _file_sig(path)
        except OSError:
            continue
        turns, cur, cwd, automated = [], None, None, False
        for line in _codex_lines(path):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            ts, p = _iso(r.get("timestamp")), r.get("payload") or {}
            kind, ptype = r.get("type"), p.get("type")
            if kind == "event_msg" and ptype == "item_completed":
                item = p.get("item") or {}
                if item.get("type") in {"UserMessage", "AgentMessage"}:
                    ptype = "user_message" if item["type"] == "UserMessage" else "agent_message"
                    p = {"message": _text_of(item.get("content") or [])}
            if kind == "session_meta":
                cwd = p.get("cwd") or cwd
                if isinstance(p.get("source"), dict) and "subagent" in p["source"]:
                    automated = True
            elif kind == "turn_context" and p.get("cwd"):
                cwd = p["cwd"]
            elif kind == "event_msg" and ptype == "user_message":
                text = p.get("message") or ""
                if "## My request for Codex:" in text:
                    text = text.split("## My request for Codex:", 1)[1]
                prompt = text.strip()
                if prompt and not (cur and cur["ts"] == ts and cur["prompt"] == prompt):
                    cur = {"ts": ts, "ended": ts, "prompt": prompt, "reply": "", "files": [], "commands": []}
                    turns.append(cur)
            elif kind == "event_msg" and ptype in ("agent_message", "task_complete") and cur is not None:
                msg = (p.get("message") or p.get("last_agent_message") or "").strip()
                if msg:
                    cur["reply"] = (cur["reply"] + "\n\n" + msg).strip()[-2400:]
                if ts:
                    cur["ended"] = ts
        if turns and not automated:
            out.append((path, sig, mtime, {"id": sid, "tool": "codex", "host": host, "cwd": cwd, "turns": turns}))
    return out


def _collect_cline(root: str, host: str) -> list[tuple[str, list, float, dict]]:
    history_path = os.path.join(root, "state", "taskHistory.json")
    try:
        history = {str(t.get("id")): t for t in json.load(open(history_path, encoding="utf-8", errors="replace"))}
    except (OSError, ValueError):
        history = {}
    out = []
    for path in glob.glob(os.path.join(root, "tasks", "*", "ui_messages.json")):
        try:
            sig, mtime = _file_sig(path)
            msgs = json.load(open(path, encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        tid = os.path.basename(os.path.dirname(path))
        cwd = (history.get(tid) or {}).get("cwdOnTaskInitialization")
        turns, cur = [], None
        for m in msgs:
            ts = _iso(m.get("ts"))
            say = m.get("say")
            if m.get("type") == "say" and say in ("task", "user_feedback"):
                prompt = (m.get("text") or "").strip()
                if prompt:
                    cur = {"ts": ts, "ended": ts, "prompt": prompt, "reply": "", "files": [], "commands": []}
                    turns.append(cur)
            elif say == "text" and cur is not None:
                txt = (m.get("text") or "").strip()
                if txt:
                    cur["reply"] = (cur["reply"] + "\n\n" + txt).strip()[-2400:]
                if ts:
                    cur["ended"] = ts
            elif say == "command" and cur is not None and m.get("text"):
                cur["commands"].append(m["text"])
            elif say == "tool" and cur is not None:
                try:
                    tool = json.loads(m.get("text") or "{}")
                except ValueError:
                    continue
                if tool.get("tool") in ("newFileCreated", "editedExistingFile") and tool.get("path"):
                    cur["files"].append(tool["path"])
        if turns:
            out.append((path, sig, mtime, {"id": _scoped_id(tid, host), "tool": "cline", "host": host, "cwd": cwd, "turns": turns}))
    return out


def _collect_hermes(db_path: str, host: str) -> list[tuple[str, list, float, dict]]:
    if not os.path.isfile(db_path):
        return []
    out = []
    try:
        con = _ro_sqlite(db_path)
    except sqlite3.Error:
        return []
    try:
        msg_cols = {r[1] for r in con.execute("PRAGMA table_info(messages)")}
        has_display = "display_kind" in msg_cols
        sess_cols = {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
        rows = con.execute("""SELECT s.id, COUNT(m.id) n, MAX(m.timestamp) last FROM sessions s
                              LEFT JOIN messages m ON m.session_id=s.id GROUP BY s.id""").fetchall()
        for row in rows:
            sid = row["id"]
            s = con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
            if not s or (s["source"] in _HERMES_AUTOMATED):
                continue
            cwd = s["cwd"] if "cwd" in sess_cols else None
            title = s["title"] if "title" in sess_cols else None
            turns, cur = [], None
            for m in con.execute("SELECT * FROM messages WHERE session_id=? ORDER BY timestamp, id", (sid,)):
                ts = _iso(m["timestamp"])
                if m["role"] == "user":
                    if has_display and m["display_kind"]:
                        continue
                    text = m["content"] or ""
                    if text.lstrip().startswith(_HERMES_INJECTED):
                        continue
                    prompt = text.strip()
                    if prompt:
                        cur = {"ts": ts, "ended": ts, "prompt": prompt, "reply": "", "files": [], "commands": []}
                        turns.append(cur)
                elif m["role"] == "assistant" and cur is not None:
                    reply = (m["content"] or "").strip()
                    if reply:
                        cur["reply"] = (cur["reply"] + "\n\n" + reply).strip()[-2400:]
                    if ts:
                        cur["ended"] = ts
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
                            fp = args.get("path") or args.get("file_path")
                            if fp:
                                cur["files"].append(fp)
                        elif fn.get("name") == "terminal" and args.get("command"):
                            cur["commands"].append(args["command"])
            if turns:
                last_ts = float(row["last"] or 0)
                mtime = last_ts / 1000 if last_ts > 1e11 else last_ts
                out.append((f"{db_path}#{sid}", [int(row["n"]), round(last_ts, 2)], mtime, {
                    "id": _scoped_id(sid, host), "tool": "hermes", "host": host, "cwd": cwd, "title": title, "turns": turns,
                }))
    except sqlite3.Error:
        return []
    finally:
        con.close()
    return out


def _collect_opencode(db_path: str, host: str) -> list[tuple[str, list, float, dict]]:
    if not os.path.isfile(db_path):
        return []
    out = []
    try:
        con = _ro_sqlite(db_path)
    except sqlite3.Error:
        return []
    try:
        rows = con.execute("""SELECT s.id, COUNT(m.id) n, MAX(m.time_created) last FROM session s
                              LEFT JOIN message m ON m.session_id=s.id GROUP BY s.id""").fetchall()
        for row in rows:
            sid = row["id"]
            s = con.execute("SELECT * FROM session WHERE id=?", (sid,)).fetchone()
            if not s or s["parent_id"]:
                continue
            turns, cur = [], None
            for m in con.execute("SELECT * FROM message WHERE session_id=? ORDER BY time_created, id", (sid,)):
                data = json.loads(m["data"] or "{}")
                ts = _iso(m["time_created"])
                parts = [json.loads(p["data"] or "{}") for p in
                         con.execute("SELECT data FROM part WHERE message_id=? ORDER BY rowid", (m["id"],))]
                if data.get("role") == "user":
                    prompt = "\n".join(p.get("text", "") for p in parts if p.get("type") == "text" and not p.get("synthetic")).strip()
                    if prompt:
                        cur = {"ts": ts, "ended": ts, "prompt": prompt, "reply": "", "files": [], "commands": []}
                        turns.append(cur)
                elif data.get("role") == "assistant" and cur is not None:
                    for p in parts:
                        if p.get("type") == "text" and p.get("text"):
                            cur["reply"] = (cur["reply"] + "\n\n" + p["text"].strip()).strip()[-2400:]
                            if ts:
                                cur["ended"] = ts
                        elif p.get("type") == "tool":
                            args = (p.get("state") or {}).get("input") or {}
                            if p.get("tool") == "bash" and args.get("command"):
                                cur["commands"].append(args["command"])
                            elif p.get("tool") in ("write", "edit") and args.get("filePath"):
                                cur["files"].append(args["filePath"])
            if turns:
                last_ts = float(row["last"] or 0)
                mtime = last_ts / 1000 if last_ts > 1e11 else last_ts
                out.append((f"{db_path}#{sid}", [int(row["n"]), round(last_ts, 2)], mtime, {
                    "id": _scoped_id(sid, host), "tool": "opencode", "host": host, "cwd": s["directory"], "title": s["title"], "turns": turns,
                }))
    except sqlite3.Error:
        return []
    finally:
        con.close()
    return out


COLLECTORS = {
    "claude": _collect_claude,
    "codex": _collect_codex,
    "gemini": _collect_gemini,
    "antigravity": _collect_antigravity,
    "dsh": _collect_dsh,
    "cline": _collect_cline,
    "hermes": _collect_hermes,
    "opencode": _collect_opencode,
}


def _read_json_input(source: str):
    raw = sys.stdin.read() if source == "-" else open(source, encoding="utf-8").read()
    return json.loads(raw)


def _ctx(args) -> tuple[str, str, dict, bool]:
    cfg = _load_config(args.config)
    return _env_url(args.url, cfg), _env_key(args.key, cfg), cfg, _resolve_no_proxy(args.no_proxy, cfg)


def cmd_config(args):
    cfg_path = args.config or _default_config_path()
    if args.clear:
        if os.path.exists(cfg_path):
            os.remove(cfg_path)
            print(json.dumps({"cleared": True, "path": cfg_path}, indent=2, ensure_ascii=False))
        else:
            print(json.dumps({"cleared": False, "path": cfg_path, "message": "config file not found"}, indent=2, ensure_ascii=False))
        return
    cfg = _load_config(cfg_path)
    changed = False
    for attr, key_name in (("set_url", "url"), ("set_key", "key"), ("set_host", "host")):
        val = getattr(args, attr, None)
        if val is not None:
            cfg[key_name] = val.strip()
            changed = True
    if args.set_no_proxy is not None:
        cfg["no_proxy"] = args.set_no_proxy
        changed = True
    if changed:
        _save_config(cfg, cfg_path)
    eff_url = _env_url(args.url, cfg)
    eff_key = _env_key(args.key, cfg)
    key_source = ("cli" if args.key else
                  "env" if any(os.environ.get(v) for v in ("KIFU_API_KEY", "KIFU_INGEST_KEY", "KIFU_AUTH_KEY",
                                                           "KIFU_MANAGEMENT_KEY", "KIFU_AUTH_PASSWORD")) else
                  "config" if cfg.get("key") else "none")
    print(json.dumps({
        "config_path": cfg_path,
        "state_path": DEFAULT_STATE,
        "saved": changed,
        "url": eff_url,
        "key_configured": bool(eff_key),
        "key_source": key_source,
        "host": cfg.get("host") or socket.gethostname(),
        "no_proxy": _resolve_no_proxy(args.no_proxy, cfg),
    }, indent=2, ensure_ascii=False))


def cmd_status(args):
    url, key, _, no_proxy = _ctx(args)
    health = _http(url, key, "GET", "/api/health", no_proxy=no_proxy)
    ingest_st = _http(url, key, "GET", "/api/ingest/status", no_proxy=no_proxy) if health.get("authenticated", True) else None
    print(json.dumps({"url": url, "health": health, "ingest": ingest_st}, indent=2, ensure_ascii=False))


def cmd_collect(args):
    url, key, cfg, no_proxy = _ctx(args)
    host = args.host or cfg.get("host") or socket.gethostname()
    state = {} if args.force else _load_state(args.state)
    defaults = _default_tool_paths()
    tools = list(COLLECTORS) if args.tool == "all" else [args.tool]
    cutoff = (dt.datetime.now(dt.UTC) - dt.timedelta(days=args.since_days)).timestamp() if args.since_days else 0

    candidates = []
    seen_keys = set()
    for tool in tools:
        roots = [args.path] if (args.path and args.tool != "all") else defaults[tool]
        for raw_root in roots:
            root = os.path.expanduser(raw_root)
            if not os.path.exists(root):
                continue
            for state_key, sig, mtime, session in COLLECTORS[tool](root, host):
                if state_key in seen_keys:
                    continue
                seen_keys.add(state_key)
                if cutoff and mtime and mtime < cutoff:
                    continue
                if state.get(state_key) == sig:
                    continue
                candidates.append((state_key, sig, session))

    if not candidates:
        print(json.dumps({"collected": 0, "message": "No new or changed sessions found"}, ensure_ascii=False))
        return

    if args.dry_run:
        by_tool = collections.Counter(s["tool"] for _, _, s in candidates)
        print(json.dumps({
            "dry_run": True,
            "would_push": len(candidates),
            "by_tool": dict(by_tool),
            "sessions": [{"tool": s["tool"], "id": s["id"], "turns": len(s.get("turns") or [])} for _, _, s in candidates],
        }, indent=2, ensure_ascii=False))
        return

    pushed = []
    for i in range(0, len(candidates), args.batch):
        chunk = candidates[i:i + args.batch]
        res = _http(url, key, "POST", "/api/ingest/sessions", {
            "host": host,
            "auto_embed": not args.no_embed,
            "sessions": [s for _, _, s in chunk],
        }, no_proxy=no_proxy)
        pushed.append(res)
        for state_key, sig, _ in chunk:
            state[state_key] = sig
        _save_state(args.state, state)

    print(json.dumps({"batches": len(pushed), "total_pushed": len(candidates), "results": pushed},
                     indent=2, ensure_ascii=False))


def cmd_push_session(args):
    url, key, _, no_proxy = _ctx(args)
    data = _read_json_input(args.file)
    if isinstance(data, list):
        body = {"sessions": data, "auto_embed": not args.no_embed}
    elif "sessions" in data:
        body = {**data, "auto_embed": not args.no_embed}
    else:
        body = {"sessions": [data], "auto_embed": not args.no_embed}
    res = _http(url, key, "POST", "/api/ingest/sessions", body, no_proxy=no_proxy)
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_pull_pending(args):
    url, key, _, no_proxy = _ctx(args)
    qs = urllib.parse.urlencode({k: v for k, v in (("limit", args.limit), ("tool", args.tool),
                                                   ("session_id", args.session_id)) if v is not None})
    res = _http(url, key, "GET", f"/api/ingest/pending?{qs}", no_proxy=no_proxy)
    text = json.dumps(res, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text)


def cmd_push_analysis(args):
    url, key, _, no_proxy = _ctx(args)
    data = _read_json_input(args.file)
    if isinstance(data, list):
        body = {"analyses": data}
    else:
        body = dict(data)
    if args.analyzer:
        body.setdefault("analyzer", args.analyzer)
    body["auto_embed"] = not args.no_embed
    body["auto_link"] = not args.no_link
    res = _http(url, key, "POST", "/api/ingest/analysis", body, no_proxy=no_proxy)
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_pull_links(args):
    url, key, _, no_proxy = _ctx(args)
    res = _http(url, key, "GET", f"/api/ingest/pending-links?limit={args.limit}", no_proxy=no_proxy)
    text = json.dumps(res, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text)


def cmd_push_links(args):
    url, key, _, no_proxy = _ctx(args)
    data = _read_json_input(args.file)
    body = {"consolidations": data} if isinstance(data, list) else data
    res = _http(url, key, "POST", "/api/ingest/links", body, no_proxy=no_proxy)
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_push_bundle(args):
    url, key, _, no_proxy = _ctx(args)
    data = _read_json_input(args.file)
    res = _http(url, key, "POST", "/api/ingest/bundle", data, no_proxy=no_proxy)
    print(json.dumps(res, indent=2, ensure_ascii=False))


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", help="Kifu server base URL (priority: --url > $KIFU_URL > config.json)")
    p.add_argument("--key", help="Kifu access/ingest key (priority: --key > $KIFU_API_KEY > config.json)")
    p.add_argument("--config", help="Override local config file path (or $KIFU_SYNC_CONFIG)")
    p.add_argument("--no-proxy", action="store_true", help="Bypass OS/environment HTTP proxy (useful on Windows LAN/Tailscale)")
    sub = p.add_subparsers(dest="cmd", required=True)

    cfg_p = sub.add_parser("config", help="Save or inspect persistent local Kifu URL/key config (works across all shells & IDEs)")
    cfg_p.add_argument("--set-url", dest="set_url", help="Save Kifu server URL to local config")
    cfg_p.add_argument("--set-key", dest="set_key", help="Save Kifu API/ingest key to local config")
    cfg_p.add_argument("--set-host", dest="set_host", help="Save default machine label to local config")
    cfg_p.add_argument("--set-no-proxy", dest="set_no_proxy", action=argparse.BooleanOptionalAction, default=None,
                       help="Persist proxy bypass for LAN/Tailscale access")
    cfg_p.add_argument("--clear", action="store_true", help="Delete saved local config file")

    sub.add_parser("status", help="Check Kifu server status and pending counts")

    c = sub.add_parser("collect", help="Incrementally collect local agent sessions and push to Kifu")
    c.add_argument("--tool", choices=["all", *COLLECTORS], default="all")
    c.add_argument("--path", help="Override default session directory/db for a single --tool")
    c.add_argument("--host", help="Machine label (default: hostname)")
    c.add_argument("--since-days", type=int, default=0, help="Only collect items modified in the last N days")
    c.add_argument("--batch", type=int, default=10, help="Sessions per HTTP request")
    c.add_argument("--state", default=DEFAULT_STATE, help="Incremental sync state file")
    c.add_argument("--force", action="store_true", help="Ignore sync state and push all matched sessions")
    c.add_argument("--no-embed", action="store_true", help="Skip immediate server-side embedding")
    c.add_argument("--dry-run", action="store_true", help="List sessions without pushing")

    ps = sub.add_parser("push-session", help="Push session JSON from file or stdin ('-')")
    ps.add_argument("file", help="JSON file path or '-' for stdin")
    ps.add_argument("--no-embed", action="store_true")

    pp = sub.add_parser("pull-pending", help="Pull unanalyzed session digests for Agent distillation")
    pp.add_argument("--limit", type=int, default=5)
    pp.add_argument("--tool")
    pp.add_argument("--session-id")
    pp.add_argument("--out", help="Write JSON output to file")

    pa = sub.add_parser("push-analysis", help="Push Agent-distilled threads and notes")
    pa.add_argument("file", help="JSON file path or '-' for stdin")
    pa.add_argument("--analyzer", default="agent:skill", help="Analyzer tag, e.g. agent:gemini, agent:antigravity or agent:dsh")
    pa.add_argument("--no-embed", action="store_true")
    pa.add_argument("--no-link", action="store_true")

    pl = sub.add_parser("pull-links", help="Pull multi-session clusters needing consolidation")
    pl.add_argument("--limit", type=int, default=10)
    pl.add_argument("--out")

    plk = sub.add_parser("push-links", help="Push Agent-consolidated multi-session ideas")
    plk.add_argument("file", help="JSON file path or '-' for stdin")

    pb = sub.add_parser("push-bundle", help="One-shot push of sessions + inline threads/notes")
    pb.add_argument("file", help="JSON file path or '-' for stdin")

    args = p.parse_args(argv)
    {
        "config": cmd_config,
        "status": cmd_status,
        "collect": cmd_collect,
        "push-session": cmd_push_session,
        "pull-pending": cmd_pull_pending,
        "push-analysis": cmd_push_analysis,
        "pull-links": cmd_pull_links,
        "push-links": cmd_push_links,
        "push-bundle": cmd_push_bundle,
    }[args.cmd](args)


if __name__ == "__main__":
    main()
