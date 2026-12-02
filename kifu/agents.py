"""Sessions of other coding agents: Codex CLI, Gemini CLI, Cline, Hermes Agent, OpenCode.

Each adapter turns one tool's on-disk history into the same SessionParse the Claude Code parser produces, so
everything after scanning — redaction, analysis, linking, git checks, the web app, the hooks — works unchanged.

    kind       where                                                  one session is
    codex      ~/.codex/sessions/**/rollout-*.jsonl                   a rollout file
    gemini     ~/.gemini/tmp/<sha256 of cwd>/chats/session-*.json     a chat file
    cline      <VS Code globalStorage>/saoudrizwan.claude-dev          tasks/<id>/ui_messages.json
    hermes     ~/.hermes/state.db (SQLite)                            a row in sessions
    opencode   ~/.local/share/opencode/opencode.db (SQLite)           a row in session

Only what the user typed becomes a prompt; injected context (IDE blocks, scheduler notes, compaction summaries)
is dropped. Session ids get the tool as prefix (codex-…) so they never collide with Claude Code's.
"""
import datetime as dt
import glob
import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess

from .extract import SessionParse, _text_of, classify_bash, clean_prompt, new_turn, touch


def iso(value):
    """Timestamps from every tool as the ISO strings Claude Code writes: seconds, milliseconds or ISO in."""
    if isinstance(value, str):
        if value.isdigit():
            value = int(value)
        else:
            return value if value.endswith("Z") else value.replace("+00:00", "Z")
    if isinstance(value, int | float):
        seconds = value / 1000 if value > 1e11 else value
        return dt.datetime.fromtimestamp(seconds, dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.") + \
            f"{int(seconds * 1000) % 1000:03d}Z"
    return None


def _parse(kind, sid, path):
    sp = SessionParse(f"{kind}-{sid}", path)
    sp.tool = kind
    return sp


def _reply(cur, sp, text, ts):
    if cur is not None and text and text.strip():
        if not cur["texts"] or cur["texts"][-1].strip() != text.strip():     # tools often log a reply twice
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


def _title(sp):
    if not sp.title and sp.turns:
        sp.ai_title = sp.turns[0]["prompt"].splitlines()[0][:80]


def _stat(path):
    st = os.stat(path)
    return st.st_size, st.st_mtime


# ---- Codex CLI ----------------------------------------------------------------------------------------------

_CODEX_REQUEST = "## My request for Codex:"


def codex_items(root):
    out = {}
    for suffix in (".jsonl", ".jsonl.zst", ".jsonl.zstd"):
        for path in glob.glob(os.path.join(root, "**", "rollout-*" + suffix), recursive=True):
            m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl(?:\.zstd?)?$", path)
            if m:
                out.setdefault(m.group(1), (_stat(path), path))
    return out


def codex_lines(path):
    if path.endswith((".zst", ".zstd")):
        with subprocess.Popen(["zstd", "-dc", "--", path], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace") as proc:
            yield from proc.stdout
            error = proc.stderr.read()
            if proc.wait():
                raise ValueError(f"Cannot decompress {path}: {error.strip()}")
    else:
        with open(path, encoding="utf-8", errors="replace") as stream:
            yield from stream


def codex_parse(sid, path, **_):
    sp = _parse("codex", sid, path)
    cur = None
    for line in codex_lines(path):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        ts, p = r.get("timestamp"), r.get("payload") or {}
        if ts:
            sp.started, sp.ended = sp.started or ts, ts
        kind, ptype = r.get("type"), p.get("type")
        if kind == "event_msg" and ptype == "item_completed":
            item = p.get("item") or {}
            if item.get("type") in {"UserMessage", "AgentMessage"}:
                ptype = "user_message" if item["type"] == "UserMessage" else "agent_message"
                p = {"message": _text_of(item.get("content") or [])}
        if kind == "session_meta":
            if p.get("cwd"):
                sp.cwds[p["cwd"]] += 1
            sp.entrypoint = sp.entrypoint or f"codex:{p.get('originator', '')}"
            sp.branch = (p.get("git") or {}).get("branch") or sp.branch
            if isinstance(p.get("source"), dict) and "subagent" in p["source"]:
                sp.automated = True
        elif kind == "turn_context" and p.get("cwd"):
            sp.cwds[p["cwd"]] += 1
        elif kind == "event_msg" and ptype == "user_message":
            text = p.get("message") or ""
            if _CODEX_REQUEST in text:              # the VS Code extension wraps the prompt in IDE context
                text = text.split(_CODEX_REQUEST, 1)[1]
            prompt = clean_prompt(text)
            if prompt:
                if cur is not None and cur["ts"] == ts and cur["prompt"] == prompt:
                    continue  # some rollouts contain both representations of the same user message
                cur = new_turn(sp, ts, f"codex-{sid}-{len(sp.turns)}", prompt)
        elif kind == "event_msg" and ptype == "agent_message":
            _reply(cur, sp, p.get("message"), ts)
        elif kind == "event_msg" and ptype == "task_complete":
            _reply(cur, sp, p.get("last_agent_message"), ts)
        elif kind == "response_item" and ptype == "message" and p.get("role") == "assistant":
            _reply(cur, sp, "\n".join(c.get("text", "") for c in p.get("content") or []
                                      if isinstance(c, dict) and c.get("type") == "output_text"), ts)
        elif kind == "response_item" and ptype == "function_call" and p.get("name") == "exec_command":
            try:
                _command(cur, sp, json.loads(p.get("arguments") or "{}").get("cmd"), ts)
            except ValueError:
                pass
        elif kind == "response_item" and ptype == "custom_tool_call" and p.get("name") == "apply_patch":
            cwd = sp.cwds.most_common(1)[0][0] if sp.cwds else None
            for f in re.findall(r"^\*\*\* (?:Add|Update|Delete) File: (.+)$", p.get("input") or "", re.M):
                _write(cur, sp, f.strip(), ts, cwd)
    _title(sp)
    return sp


def codex_resume(session):
    if not session.get("cwd"):
        return None
    return f"cd {shlex.quote(session['cwd'])} && codex resume {shlex.quote(session['id'].removeprefix('codex-'))}"


# ---- Gemini CLI ---------------------------------------------------------------------------------------------

def gemini_items(root):
    out = {}
    for path in glob.glob(os.path.join(root, "*", "chats", "session-*.json")):
        try:
            sid = json.load(open(path)).get("sessionId") or os.path.basename(path)
        except (ValueError, OSError):
            continue
        out[sid] = (_stat(path), path)
    return out


def _gemini_text(content):
    if isinstance(content, list):
        return "\n".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content or "")


def gemini_parse(sid, path, known_cwds=(), **_):
    data = json.load(open(path))
    sp = _parse("gemini", sid, path)
    sp.entrypoint = "gemini"
    # Gemini stores sha256(cwd) instead of the directory: recover it from directories kifu has seen on that host.
    by_hash = {hashlib.sha256(c.encode()).hexdigest(): c for c in known_cwds if c}
    if data.get("projectHash") in by_hash:
        sp.cwds[by_hash[data["projectHash"]]] += 1
    if not sp.cwds:
        # IDE mode names the open file: its project folder is the working directory (~/code/<project>/...).
        for m in data.get("messages", []):
            found = re.search(r"Current File Path:\s*(?:```\w*\s*)?(/(?:home|Users)/[^/\s]+/[^/\s]+/[^/\s]+)/",
                              _gemini_text(m.get("content")))
            if found:
                sp.cwds[found.group(1)] += 1
                break
    cwd = sp.cwds.most_common(1)[0][0] if sp.cwds else None
    cur = None
    for m in data.get("messages", []):
        ts = m.get("timestamp") or m.get("ts")
        if ts:
            ts = iso(ts)
            sp.started, sp.ended = sp.started or ts, ts
        mtype = m.get("type") or m.get("role")
        raw_content = m.get("content") if m.get("content") is not None else m.get("parts")
        if mtype == "user":
            text = _gemini_text(raw_content).split("\nCurrent File Path:", 1)[0]   # IDE mode appends the open file
            prompt = clean_prompt(text)
            if not prompt:
                continue
            if cur is not None and cur["prompt"] == prompt and not cur["texts"]:
                continue                                                         # a retried request
            cur = new_turn(sp, ts, m.get("id") or f"gemini-{sid}-{len(sp.turns)}", prompt)
        elif mtype in ("gemini", "model", "assistant"):
            _reply(cur, sp, _gemini_text(raw_content), ts)
            for call in m.get("toolCalls") or m.get("tool_calls") or []:
                args = call.get("args") or call.get("arguments") or {}
                if isinstance(args, str):
                    try:
                        args = json.loads(args)
                    except ValueError:
                        args = {}
                if call.get("name") in ("write_file", "replace", "edit", "write_to_file", "replace_file_content"):
                    _write(cur, sp, args.get("file_path") or args.get("path") or args.get("TargetFile"),
                           iso(call.get("timestamp")) or ts, cwd)
                elif call.get("name") in ("run_shell_command", "run_command", "bash", "shell"):
                    _command(cur, sp, args.get("command") or args.get("CommandLine"),
                             iso(call.get("timestamp")) or ts)
    _title(sp)
    return sp


def gemini_resume(session):
    return f"cd {shlex.quote(session['cwd'])} && gemini --list-sessions" if session.get("cwd") else None


# ---- Cline (VS Code extension) ------------------------------------------------------------------------------

def cline_items(root):
    out = {}
    for path in glob.glob(os.path.join(root, "tasks", "*", "ui_messages.json")):
        out[os.path.basename(os.path.dirname(path))] = (_stat(path), path)
    return out


def _cline_history(path):
    history = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(path))), "state", "taskHistory.json")
    try:
        return {str(t.get("id")): t for t in json.load(open(history))}
    except (OSError, ValueError):
        return {}


def cline_parse(sid, path, **_):
    sp = _parse("cline", sid, path)
    sp.entrypoint = "cline"
    meta = _cline_history(path).get(sid, {})
    if meta.get("cwdOnTaskInitialization"):
        sp.cwds[meta["cwdOnTaskInitialization"]] += 1
    cwd = meta.get("cwdOnTaskInitialization")
    cur = None
    for m in json.load(open(path)):
        ts = iso(m.get("ts"))
        if ts:
            sp.started, sp.ended = sp.started or ts, ts
        say = m.get("say")
        if m.get("type") == "say" and say in ("task", "user_feedback"):
            prompt = clean_prompt(m.get("text") or "")
            if prompt:
                cur = new_turn(sp, ts, f"cline-{sid}-{len(sp.turns)}", prompt)
        elif say == "text":
            _reply(cur, sp, m.get("text"), ts)
        elif say == "command":
            _command(cur, sp, m.get("text"), ts)
        elif say == "tool":
            try:
                tool = json.loads(m.get("text") or "{}")
            except ValueError:
                continue
            if tool.get("tool") in ("newFileCreated", "editedExistingFile"):
                _write(cur, sp, tool.get("path"), ts, cwd)
    _title(sp)
    return sp


def cline_resume(session):
    return None     # Cline reopens tasks from its history panel; there is no command line


# ---- SQLite-based tools -------------------------------------------------------------------------------------

def _ro(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def _columns(con, table):
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


# ---- Hermes Agent -------------------------------------------------------------------------------------------

HERMES_AUTOMATED = {"cron", "kanban", "subagent"}
HERMES_INJECTED = ("[IMPORTANT: You are running as a schedul", "[CONTEXT COMPACTION", "[IMPORTANT: Background process",
                   "[System note:", "You've reached the maximum number of too", "[Your active task list was preserved",
                   "### Task:\nSuggest 3-5 relevant follow-up")


def hermes_items(path):
    con = _ro(path)
    rows = con.execute("""SELECT s.id, COUNT(m.id) n, MAX(m.timestamp) last FROM sessions s
                          LEFT JOIN messages m ON m.session_id=s.id GROUP BY s.id""").fetchall()
    return {r["id"]: ((r["n"], r["last"] or 0), path) for r in rows}


def hermes_parse(sid, path, **_):
    con = _ro(path)
    s = con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    sp = _parse("hermes", sid, path)
    sp.entrypoint = f"hermes:{s['source']}"
    sp.automated = s["source"] in HERMES_AUTOMATED
    sp.title = s["title"] if "title" in s.keys() else None
    if "cwd" in s.keys() and s["cwd"]:
        sp.cwds[s["cwd"]] += 1
    cwd = s["cwd"] if "cwd" in s.keys() else None
    has_display = "display_kind" in _columns(con, "messages")
    cur = None
    for m in con.execute("SELECT * FROM messages WHERE session_id=? ORDER BY timestamp, id", (sid,)):
        ts = iso(m["timestamp"])
        if ts:
            sp.started, sp.ended = sp.started or ts, ts
        if m["role"] == "user":
            if has_display and m["display_kind"]:
                continue
            text = m["content"] or ""
            if text.lstrip().startswith(HERMES_INJECTED):
                continue
            prompt = clean_prompt(text)
            if prompt:
                cur = new_turn(sp, ts, f"hermes-{sid}-{m['id']}", prompt)
        elif m["role"] == "assistant":
            _reply(cur, sp, m["content"], ts)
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
                    _write(cur, sp, args.get("path") or args.get("file_path"), ts, cwd)
                elif fn.get("name") == "terminal":
                    _command(cur, sp, args.get("command"), ts)
    _title(sp)
    return sp


def hermes_resume(session):
    return f"hermes --resume {shlex.quote(session['id'].removeprefix('hermes-'))}"


# ---- OpenCode -----------------------------------------------------------------------------------------------

def opencode_items(path):
    con = _ro(path)
    rows = con.execute("""SELECT s.id, COUNT(m.id) n, MAX(m.time_created) last FROM session s
                          LEFT JOIN message m ON m.session_id=s.id GROUP BY s.id""").fetchall()
    return {r["id"]: ((r["n"], r["last"] or 0), path) for r in rows}


def opencode_parse(sid, path, **_):
    con = _ro(path)
    s = con.execute("SELECT * FROM session WHERE id=?", (sid,)).fetchone()
    sp = _parse("opencode", sid, path)
    sp.entrypoint = "opencode"
    sp.automated = bool(s["parent_id"])          # child sessions are the agent's own subtasks
    sp.title = s["title"]
    if s["directory"]:
        sp.cwds[s["directory"]] += 1
    cur = None
    for m in con.execute("SELECT * FROM message WHERE session_id=? ORDER BY time_created, id", (sid,)):
        data = json.loads(m["data"] or "{}")
        ts = iso(m["time_created"])
        if ts:
            sp.started, sp.ended = sp.started or ts, ts
        parts = [json.loads(p["data"] or "{}") for p in
                 con.execute("SELECT data FROM part WHERE message_id=? ORDER BY rowid", (m["id"],))]
        if data.get("role") == "user":
            text = "\n".join(p.get("text", "") for p in parts if p.get("type") == "text" and not p.get("synthetic"))
            prompt = clean_prompt(text)
            if prompt:
                cur = new_turn(sp, ts, f"opencode-{m['id']}", prompt)
        elif data.get("role") == "assistant":
            for p in parts:
                if p.get("type") == "text":
                    _reply(cur, sp, p.get("text"), ts)
                elif p.get("type") == "tool":
                    args = (p.get("state") or {}).get("input") or {}
                    if p.get("tool") == "bash":
                        _command(cur, sp, args.get("command"), ts)
                    elif p.get("tool") in ("write", "edit"):
                        _write(cur, sp, args.get("filePath"), ts, s["directory"])
    _title(sp)
    return sp


def opencode_resume(session):
    if not session.get("cwd"):
        return None
    return f"cd {shlex.quote(session['cwd'])} && opencode --session {shlex.quote(session['id'].removeprefix('opencode-'))}"


# ---- DSH & Generic Agent Exchange Format --------------------------------------------------------------------

def _any_text(content):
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


_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)


def _parse_structured_session(kind, sid, path, data):
    """Parse a generic JSON session dict (shared by DSH JSON files and the generic inbox adapter)."""
    tool = (data.get("tool") or kind).strip().lower() or kind
    raw_id = str(data.get("id") or data.get("session_id") or sid)
    # Claude Code local scans store bare UUIDs without a "claude-" prefix: keep the same ID shape
    # so local scan and Skill push deduplicate automatically instead of creating duplicate sessions.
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
                    cur = new_turn(sp, ts or dt.datetime.now(dt.UTC).isoformat(),
                                   m.get("id") or f"{full_id}-{n}", prompt, queued=bool(m.get("queued")))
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
            sp.evidence.append((idx, iso(ev.get("ts")) or sp.ended, ev_kind, str(ev.get("value") or ""),
                                ev.get("source") or tool))
    _title(sp)
    return sp


def dsh_items(root):
    out = {}
    for pattern in ("*.jsonl", "*.json"):
        for path in glob.glob(os.path.join(root, "**", pattern), recursive=True):
            sid = os.path.splitext(os.path.basename(path))[0]
            if sid:
                out.setdefault(sid, (_stat(path), path))
    return out


def dsh_parse(sid, path, **_):
    if path.endswith(".json"):
        with open(path, encoding="utf-8", errors="replace") as fh:
            return _parse_structured_session("dsh", sid, path, json.load(fh))
    sp = _parse("dsh", sid, path)
    sp.entrypoint = "dsh"
    cur = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for n, line in enumerate(fh):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            ts = iso(r.get("timestamp") or r.get("ts") or r.get("created_at"))
            if ts:
                sp.started, sp.ended = sp.started or ts, ts
            if r.get("cwd"):
                sp.cwds[r["cwd"]] += 1
            if r.get("branch"):
                sp.branch = r["branch"]
            if r.get("title") and not sp.title:
                sp.title = r["title"]
            role = (r.get("role") or r.get("type") or "").lower()
            cwd = sp.cwds.most_common(1)[0][0] if sp.cwds else None
            if role in ("user", "human", "user_message"):
                prompt = clean_prompt(_any_text(r.get("content") or r.get("text") or r.get("message")))
                if prompt:
                    cur = new_turn(sp, ts or dt.datetime.now(dt.UTC).isoformat(),
                                   r.get("id") or f"dsh-{sid}-{n}", prompt)
            elif role in ("assistant", "model", "agent", "agent_message"):
                _reply(cur, sp, _any_text(r.get("content") or r.get("text") or r.get("message")), ts)
                for call in r.get("tool_calls") or r.get("toolCalls") or []:
                    fn = call.get("function") or call
                    name = (fn.get("name") or "").lower()
                    args = fn.get("arguments") or fn.get("args") or fn.get("input") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {}
                    if any(k in name for k in ("write", "edit", "patch", "replace")):
                        _write(cur, sp, args.get("file_path") or args.get("path"), ts, cwd)
                    elif any(k in name for k in ("bash", "shell", "command", "terminal", "exec")):
                        _command(cur, sp, args.get("command") or args.get("cmd"), ts)
    _title(sp)
    return sp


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


# ---- Antigravity (CLI & IDE) --------------------------------------------------------------------------------

_AGY_USER_REQ = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.S)
_AGY_META_BLOCKS = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE|CONVERSATION_SUMMARY)>.*?"
    r"</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE|SYSTEM_MESSAGE|CONVERSATION_SUMMARY)>",
    re.S,
)


def _agy_unquote(val):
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


def _agy_clean_user(text):
    if not text:
        return ""
    m = _AGY_USER_REQ.search(text)
    if m:
        return clean_prompt(m.group(1))
    return clean_prompt(_AGY_META_BLOCKS.sub("", text))


def _agy_project_dir(file_path, known_cwds=()):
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
    parent = os.path.dirname(norm)
    return parent or None


def antigravity_items(root):
    out = {}
    patterns = (
        os.path.join(root, "*", ".system_generated", "logs", "transcript.jsonl"),
        os.path.join(root, "brain", "*", ".system_generated", "logs", "transcript.jsonl"),
    )
    for pat in patterns:
        for path in glob.glob(pat):
            # .../<conv-id>/.system_generated/logs/transcript.jsonl
            conv_id = os.path.basename(os.path.dirname(os.path.dirname(os.path.dirname(path))))
            if conv_id:
                out.setdefault(conv_id, (_stat(path), path))
    return out


def antigravity_parse(sid, path, known_cwds=(), **_):
    sp = _parse("antigravity", sid, path)
    sp.entrypoint = "antigravity"
    cur = None
    with open(path, encoding="utf-8", errors="replace") as fh:
        for n, line in enumerate(fh):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            ts = iso(r.get("created_at") or r.get("timestamp") or r.get("ts"))
            if ts:
                sp.started, sp.ended = sp.started or ts, ts
            stype = r.get("type")
            if stype == "USER_INPUT" and r.get("source") in (None, "USER_EXPLICIT"):
                prompt = _agy_clean_user(r.get("content") or "")
                if prompt:
                    cur = new_turn(sp, ts or dt.datetime.now(dt.UTC).isoformat(),
                                   f"antigravity-{sid}-{r.get('step_index', n)}", prompt)
            elif stype == "PLANNER_RESPONSE":
                _reply(cur, sp, r.get("content") or "", ts)
                if r.get("model"):
                    sp.models[r["model"]] += 1
                inp_t, out_t, cache_t = int(r.get("input_tokens") or 0), int(r.get("output_tokens") or 0), int(r.get("cache_read_tokens") or 0)
                if inp_t or out_t or cache_t:
                    msg_id = f"agy-{sid}-{r.get('step_index', n)}"
                    sp.usage[msg_id] = (cur["idx"] if cur is not None else None, inp_t, out_t, 0, cache_t)
                for tc in r.get("tool_calls") or []:
                    name = (tc.get("name") or "").lower()
                    args = tc.get("args") or tc.get("arguments") or {}
                    if isinstance(args, str):
                        try:
                            args = json.loads(args)
                        except ValueError:
                            args = {}
                    fp = _agy_unquote(args.get("Path") or args.get("TargetFile") or args.get("file_path") or args.get("path") or "")
                    if fp:
                        proj_dir = _agy_project_dir(fp, known_cwds=known_cwds)
                        if proj_dir:
                            sp.cwds[proj_dir] += 1
                    if name in ("write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"):
                        if fp and "/.gemini/" not in fp.replace("\\", "/"):
                            _write(cur, sp, fp, ts)
                    elif name in ("run_command", "bash", "shell", "exec"):
                        cmd = _agy_unquote(args.get("CommandLine") or args.get("command") or args.get("cmd") or "")
                        _command(cur, sp, cmd, ts)
    _title(sp)
    return sp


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
