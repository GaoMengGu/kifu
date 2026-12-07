"""Shared stdlib-only primitives for parsing coding-agent session histories."""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib
import io
import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path

REPLY_KEEP = 2400
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
CODEX_REQUEST = "## My request for Codex:"
AGY_USER_REQ = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
AGY_META_BLOCKS = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE|CONVERSATION_SUMMARY)>.*?"
    r"</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE|CONVERSATION_SUMMARY)>",
    re.S,
)
HERMES_AUTOMATED = {"cron", "kanban", "subagent"}
HERMES_INJECTED = (
    "[IMPORTANT: You are running as a schedul",
    "[CONTEXT COMPACTION",
    "[IMPORTANT: Background process",
    "[System note:",
    "You've reached the maximum number of too",
    "[Your active task list was preserved",
    "### Task:\nSuggest 3-5 relevant follow-up",
)
DSH_INJECTED = (
    "<system-reminder>",
    "Time sampled while preparing",
    "<skill_content",
    "The user changed the approval policy",
    "<send_user_message_question_reply",
    "This is an automatically generated checkpoint condensing",
)

_TAG_BLOCKS = re.compile(
    r"<(ide_opened_file|ide_selection|system-reminder|local-command-stdout|local-command-stderr|"
    r"skill_content|send_user_message_question_reply)(?:\s[^>]*)?>.*?</\1>",
    re.S,
)
_NOT_PROMPTS = (
    "<task-notification>",
    "<local-command",
    "Caveat: The messages below",
    "This session is being continued from a previous conversation",
    "This is an automatically generated checkpoint condensing",
)


class ZstdUnavailableError(RuntimeError):
    """Raised when a .zst/.zstd session archive cannot be decompressed in the current environment."""


def open_text_stream(path: str):
    """Yield UTF-8 text lines from plain files or .zst/.zstd archives.

    Decompression priority for .zst/.zstd:
      1. Python 3.14+ stdlib `compression.zstd`
      2. Optional third-party `zstandard` package
      3. System `zstd` CLI (`zstd -dc -- <path>`)
    """
    if not path.endswith((".zst", ".zstd")):
        with open(path, encoding="utf-8", errors="replace") as stream:
            yield from stream
        return

    try:
        _stdlib_zstd = importlib.import_module("compression.zstd")
    except ImportError:
        _stdlib_zstd = None
    if _stdlib_zstd is not None:
        with _stdlib_zstd.open(path, mode="rt", encoding="utf-8", errors="replace") as stream:
            yield from stream
        return

    try:
        _zstd = importlib.import_module("zstandard")
    except ImportError:
        _zstd = None
    if _zstd is not None:
        with (
            open(path, "rb") as raw,
            _zstd.ZstdDecompressor().stream_reader(raw) as reader,
            io.TextIOWrapper(reader, encoding="utf-8", errors="replace") as stream,
        ):
            yield from stream
        return

    try:
        proc = subprocess.Popen(
            ["zstd", "-dc", "--", path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as exc:
        raise ZstdUnavailableError(
            f"Cannot decompress {path}: install Python 3.14+ (compression.zstd), 'pip install zstandard', or the 'zstd' CLI"
        ) from exc
    with proc:
        assert proc.stdout is not None and proc.stderr is not None
        yield from proc.stdout
        error = proc.stderr.read()
        if proc.wait():
            raise ValueError(f"Cannot decompress {path}: {error.strip()}")


def clean_prompt(text: str) -> str:
    """Strip IDE and harness wrappers; return '' when nothing a human wrote is left."""
    if not text:
        return ""
    if text.lstrip().startswith(_NOT_PROMPTS):
        return ""
    m = re.search(r"<command-name>(.*?)</command-name>", text, re.S)
    if m:
        args = re.search(r"<command-args>(.*?)</command-args>", text, re.S)
        return f"{m.group(1).strip()} {args.group(1).strip() if args else ''}".strip()
    text = _TAG_BLOCKS.sub("", text)
    text = text.replace("[Request interrupted by user]", "").replace("[Request interrupted by user for tool use]", "")
    return text.strip()


def clip_reply(texts: list[str]) -> str:
    """Keep head + tail of assistant replies (matching kifu.extract._clip_reply)."""
    cleaned = [t.strip() for t in texts if t and t.strip()]
    if not cleaned:
        return ""
    joined = "\n\n".join(cleaned)
    if len(joined) <= REPLY_KEEP:
        return joined
    head = cleaned[0][:400]
    return head + "\n[...]\n" + joined[-(REPLY_KEEP - 420):]


def iso(value) -> str | None:
    """Normalize seconds, milliseconds, or ISO timestamps to UTC ISO-8601 strings."""
    if isinstance(value, str):
        if value.isdigit():
            value = int(value)
        else:
            return value if value.endswith("Z") else value.replace("+00:00", "Z")
    if isinstance(value, int | float):
        seconds = value / 1000 if value > 1e11 else value
        return (
            dt.datetime.fromtimestamp(seconds, dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.")
            + f"{int(seconds * 1000) % 1000:03d}Z"
        )
    return None


def text_of(content) -> str:
    """Extract text blocks from Claude/Codex/Gemini message content."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(x.get("text", "") for x in content if isinstance(x, dict) and x.get("type") == "text")
    return ""


def any_text(content) -> str:
    """Extract text from string, list of strings/dicts, or dict content."""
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


def unquote(val):
    if isinstance(val, str):
        s = val.strip()
        if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
            try:
                parsed = json.loads(s)
                if isinstance(parsed, str):
                    return parsed
            except ValueError:
                return s[1:-1]
        return s
    return val


def host_slug(host: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", (host or "agent").lower()).strip("-") or "agent"


def scoped_id(raw_id: str, host: str) -> str:
    """Keep globally unique UUIDs bare; namespace short/sequential IDs with host to prevent multi-device collisions."""
    sid = str(raw_id).strip()
    if UUID_RE.match(sid):
        return sid
    slug = host_slug(host)
    if sid.lower().startswith(slug + "-"):
        return sid
    return f"{slug}-{sid}"


def ro_sqlite(path: str) -> sqlite3.Connection:
    """Open a read-only SQLite connection using a properly URI-escaped file URI (safe for spaces/Windows)."""
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


@contextlib.contextmanager
def ro_sqlite_ctx(path: str):
    con = ro_sqlite(path)
    try:
        yield con
    finally:
        con.close()


def table_columns(con: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def file_stat(path: str) -> tuple[int, float]:
    st = os.stat(path)
    return st.st_size, st.st_mtime


def file_sig(path: str) -> tuple[list, float]:
    st = os.stat(path)
    return [st.st_size, round(st.st_mtime, 2)], st.st_mtime


def should_skip(
    state_key: str,
    sig: list,
    mtime: float,
    *,
    state: dict | None = None,
    cutoff: float = 0,
    seen_keys: set[str] | None = None,
) -> bool:
    """Pre-filter unchanged/old/duplicate items BEFORE parsing or decompressing."""
    if seen_keys is not None and state_key in seen_keys:
        return True
    if cutoff and mtime and mtime < cutoff:
        return True
    if state is not None and state.get(state_key) == sig:
        return True
    return False


def new_raw_turn(turns: list[dict], ts: str | None, uid: str, prompt: str, queued: bool = False) -> dict:
    cur = {
        "idx": len(turns),
        "ts": ts,
        "ended": ts,
        "uuid": uid,
        "prompt": prompt,
        "texts": [],
        "files": [],
        "commands": [],
        "writes": [],
        "execs": [],
        "queued": queued,
        "n_tools": 0,
    }
    turns.append(cur)
    return cur


def append_reply(cur: dict | None, text: str | None, ts: str | None) -> None:
    if cur is None:
        return
    if text and text.strip():
        if not cur["texts"] or cur["texts"][-1].strip() != text.strip():
            cur["texts"].append(text)
        if ts:
            cur["ended"] = ts


def record_write(cur: dict | None, events: list, path: str | None, ts: str | None, cwd: str | None = None) -> None:
    if not path:
        return
    if cwd and not os.path.isabs(path):
        path = os.path.normpath(os.path.join(cwd, path))
    events.append(("write", cur["idx"] if cur is not None else None, path, ts))
    if cur is not None:
        cur["n_tools"] += 1
        if ts:
            cur["ended"] = ts
        if path not in cur["files"]:
            cur["files"].append(path)


def record_command(cur: dict | None, events: list, command: str | None, ts: str | None) -> None:
    if not command:
        return
    events.append(("cmd", cur["idx"] if cur is not None else None, command, ts))
    if cur is not None:
        cur["n_tools"] += 1
        if ts:
            cur["ended"] = ts
        cur["commands"].append(command)


def default_tool_paths() -> dict[str, list[str]]:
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
    cursor_paths = [
        "~/.config/Cursor/User/globalStorage/state.vscdb",
        "~/Library/Application Support/Cursor/User/globalStorage/state.vscdb",
    ]
    localappdata = os.environ.get("LOCALAPPDATA", "")
    if localappdata:
        opencode_paths.append(os.path.join(localappdata, "opencode", "opencode.db"))
    if appdata:
        opencode_paths.append(os.path.join(appdata, "opencode", "opencode.db"))
        cursor_paths.append(os.path.join(appdata, "Cursor", "User", "globalStorage", "state.vscdb"))
    return {
        "claude": ["~/.claude/projects"],
        "codex": ["~/.codex/sessions"],
        "gemini": ["~/.gemini/tmp"],
        "antigravity": ["~/.gemini/antigravity-cli/brain", "~/.gemini/antigravity/brain"],
        "dsh": ["~/.dsh/sessions"],
        "cursor": cursor_paths,
        "cline": cline_paths,
        "hermes": ["~/.hermes/state.db"],
        "opencode": opencode_paths,
    }
