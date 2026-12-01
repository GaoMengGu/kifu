#!/usr/bin/env python3
"""Zero-dependency CLI helper for the kifu-sync Agent Skill.

Collects local sessions from Gemini CLI, DSH, Claude Code, Codex, or generic JSON files,
pushes them to a Kifu server for redaction & vectorization, pulls pending digests for
Agent-driven distillation, and submits distilled threads/notes/consolidations back.

Environment variables:
  KIFU_URL      Base URL of the Kifu server (default: http://127.0.0.1:8765)
  KIFU_API_KEY  Management key or ingest key (fallback: KIFU_INGEST_KEY, KIFU_AUTH_KEY)
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import os
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_STATE = os.path.expanduser("~/.local/share/kifu-sync/state.json")

DEFAULT_TOOL_PATHS = {
    "gemini": "~/.gemini/tmp",
    "dsh": "~/.dsh/sessions",
    "claude": "~/.claude/projects",
    "codex": "~/.codex/sessions",
}


def _env_url(arg: str | None) -> str:
    return (arg or os.environ.get("KIFU_URL") or "http://127.0.0.1:8765").rstrip("/")


def _env_key(arg: str | None) -> str:
    for val in (arg, os.environ.get("KIFU_API_KEY"), os.environ.get("KIFU_INGEST_KEY"),
                os.environ.get("KIFU_AUTH_KEY"), os.environ.get("KIFU_MANAGEMENT_KEY"),
                os.environ.get("KIFU_AUTH_PASSWORD")):
        if val and val.strip():
            return val.strip()
    return ""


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


def _http(base_url: str, api_key: str, method: str, path: str, body=None, timeout: int = 120):
    url = f"{base_url}{path}"
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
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


# ---- Lightweight local collectors (stdlib only) -------------------------------------------------------------

def _collect_gemini(root: str, host: str) -> list[tuple[str, dict]]:
    out = []
    for path in glob.glob(os.path.join(root, "*", "chats", "session-*.json")):
        try:
            data = json.load(open(path, encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        sid = data.get("sessionId") or Path(path).stem
        turns = []
        cur = None
        cwd = None
        for m in data.get("messages", []):
            ts = _iso(m.get("timestamp") or m.get("ts"))
            mtype = m.get("type") or m.get("role")
            text = _text_of(m.get("content") if m.get("content") is not None else m.get("parts"))
            if mtype == "user":
                if not cwd:
                    found = re.search(r"Current File Path:\s*(?:```\w*\s*)?(/(?:home|Users)/[^/\s]+/[^/\s]+/[^/\s]+)/", text)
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
            out.append((path, {"id": sid, "tool": "gemini", "host": host, "cwd": cwd, "turns": turns}))
    return out


def _collect_dsh(root: str, host: str) -> list[tuple[str, dict]]:
    out = []
    for pattern in ("*.jsonl", "*.json"):
        for path in glob.glob(os.path.join(root, "**", pattern), recursive=True):
            sid = Path(path).stem
            if path.endswith(".json"):
                try:
                    data = json.load(open(path, encoding="utf-8", errors="replace"))
                except (OSError, ValueError):
                    continue
                if isinstance(data, dict):
                    item = {**data, "id": data.get("id") or data.get("session_id") or sid,
                            "tool": data.get("tool") or "dsh", "host": data.get("host") or host}
                    out.append((path, item))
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
                out.append((path, {"id": sid, "tool": "dsh", "host": host, "cwd": cwd, "title": title, "turns": turns}))
    return out


def _collect_claude(root: str, host: str) -> list[tuple[str, dict]]:
    out = []
    for path in glob.glob(os.path.join(root, "*", "*.jsonl")):
        sid = Path(path).stem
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
            out.append((path, {"id": sid, "tool": "claude", "host": host, "cwd": cwd, "title": title, "turns": turns}))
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


def _collect_codex(root: str, host: str) -> list[tuple[str, dict]]:
    seen = {}
    for suffix in (".jsonl", ".jsonl.zst", ".jsonl.zstd"):
        for path in glob.glob(os.path.join(root, "**", "rollout-*" + suffix), recursive=True):
            m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl(?:\.zstd?)?$", path)
            if m:
                seen.setdefault(m.group(1), path)
    out = []
    for sid, path in seen.items():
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
            out.append((path, {"id": sid, "tool": "codex", "host": host, "cwd": cwd, "turns": turns}))
    return out


COLLECTORS = {
    "gemini": _collect_gemini,
    "dsh": _collect_dsh,
    "claude": _collect_claude,
    "codex": _collect_codex,
}


def _read_json_input(source: str):
    raw = sys.stdin.read() if source == "-" else open(source, encoding="utf-8").read()
    return json.loads(raw)


def cmd_status(args):
    url, key = _env_url(args.url), _env_key(args.key)
    health = _http(url, key, "GET", "/api/health")
    ingest_st = _http(url, key, "GET", "/api/ingest/status") if health.get("authenticated", True) else None
    print(json.dumps({"url": url, "health": health, "ingest": ingest_st}, indent=2, ensure_ascii=False))


def cmd_collect(args):
    url, key = _env_url(args.url), _env_key(args.key)
    host = args.host or socket.gethostname()
    state = {} if args.force else _load_state(args.state)
    tools = list(COLLECTORS) if args.tool == "all" else [args.tool]
    cutoff = (dt.datetime.now(dt.UTC) - dt.timedelta(days=args.since_days)).timestamp() if args.since_days else 0

    candidates = []
    for tool in tools:
        root = os.path.expanduser(args.path if (args.path and args.tool != "all") else DEFAULT_TOOL_PATHS[tool])
        if not os.path.exists(root):
            continue
        for path, session in COLLECTORS[tool](root, host):
            try:
                st = os.stat(path)
            except OSError:
                continue
            if cutoff and st.st_mtime < cutoff:
                continue
            sig = [st.st_size, round(st.st_mtime, 2)]
            if state.get(path) == sig:
                continue
            candidates.append((path, sig, session))

    if not candidates:
        print(json.dumps({"collected": 0, "message": "No new or changed sessions found"}, ensure_ascii=False))
        return

    if args.dry_run:
        print(json.dumps({
            "dry_run": True,
            "would_push": len(candidates),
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
        })
        pushed.append(res)
        for path, sig, _ in chunk:
            state[path] = sig
        _save_state(args.state, state)

    print(json.dumps({"batches": len(pushed), "total_pushed": len(candidates), "results": pushed},
                     indent=2, ensure_ascii=False))


def cmd_push_session(args):
    data = _read_json_input(args.file)
    if isinstance(data, list):
        body = {"sessions": data, "auto_embed": not args.no_embed}
    elif "sessions" in data:
        body = {**data, "auto_embed": not args.no_embed}
    else:
        body = {"sessions": [data], "auto_embed": not args.no_embed}
    res = _http(_env_url(args.url), _env_key(args.key), "POST", "/api/ingest/sessions", body)
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_pull_pending(args):
    qs = urllib.parse.urlencode({k: v for k, v in (("limit", args.limit), ("tool", args.tool),
                                                   ("session_id", args.session_id)) if v is not None})
    res = _http(_env_url(args.url), _env_key(args.key), "GET", f"/api/ingest/pending?{qs}")
    text = json.dumps(res, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text)


def cmd_push_analysis(args):
    data = _read_json_input(args.file)
    if isinstance(data, list):
        body = {"analyses": data}
    else:
        body = dict(data)
    if args.analyzer:
        body.setdefault("analyzer", args.analyzer)
    body["auto_embed"] = not args.no_embed
    body["auto_link"] = not args.no_link
    res = _http(_env_url(args.url), _env_key(args.key), "POST", "/api/ingest/analysis", body)
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_pull_links(args):
    res = _http(_env_url(args.url), _env_key(args.key), "GET", f"/api/ingest/pending-links?limit={args.limit}")
    text = json.dumps(res, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text)


def cmd_push_links(args):
    data = _read_json_input(args.file)
    body = {"consolidations": data} if isinstance(data, list) else data
    res = _http(_env_url(args.url), _env_key(args.key), "POST", "/api/ingest/links", body)
    print(json.dumps(res, indent=2, ensure_ascii=False))


def cmd_push_bundle(args):
    data = _read_json_input(args.file)
    res = _http(_env_url(args.url), _env_key(args.key), "POST", "/api/ingest/bundle", data)
    print(json.dumps(res, indent=2, ensure_ascii=False))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url", help="Kifu server base URL (or $KIFU_URL)")
    p.add_argument("--key", help="Kifu access/ingest key (or $KIFU_API_KEY)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="Check Kifu server status and pending counts")

    c = sub.add_parser("collect", help="Incrementally collect local agent sessions and push to Kifu")
    c.add_argument("--tool", choices=["all", *COLLECTORS], default="all")
    c.add_argument("--path", help="Override default session directory for a single --tool")
    c.add_argument("--host", help="Machine label (default: hostname)")
    c.add_argument("--since-days", type=int, default=0, help="Only collect files modified in the last N days")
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
    pa.add_argument("--analyzer", default="agent:skill", help="Analyzer tag, e.g. agent:gemini or agent:dsh")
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
