"""CLI layer bundled with `kifu/parsers/*` by `scripts/build_skill_push.py` into `skills/kifu-sync/scripts/kifu_push.py`."""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from kifu.parsers.common import (
    default_tool_paths,
    ro_sqlite,
)
from kifu.parsers.tools import (
    COLLECTORS,
    collect_antigravity,
    collect_claude,
    collect_cline,
    collect_codex,
    collect_cursor,
    collect_dsh,
    collect_gemini,
    collect_hermes,
    collect_opencode,
    load_web_export_file,
)

# Backward-compatible aliases kept for scripts and unit tests importing kifu_push.py directly.
_ro_sqlite = ro_sqlite
_default_tool_paths = default_tool_paths
_collect_claude = collect_claude
_collect_codex = collect_codex
_collect_gemini = collect_gemini
_collect_antigravity = collect_antigravity
_collect_dsh = collect_dsh
_collect_cursor = collect_cursor
_collect_cline = collect_cline
_collect_hermes = collect_hermes
_collect_opencode = collect_opencode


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
    for val in (
        arg,
        os.environ.get("KIFU_API_KEY"),
        os.environ.get("KIFU_INGEST_KEY"),
        os.environ.get("KIFU_AUTH_KEY"),
        os.environ.get("KIFU_MANAGEMENT_KEY"),
        cfg.get("key"),
    ):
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


def _resolve_host(arg: str | None = None, cfg: dict | None = None, *, default_fallback: str | None = None) -> str:
    """Resolve the device/source tag: CLI --host > KIFU_HOST/KIFU_DEVICE env > saved config host > hostname."""
    cfg = _load_config() if cfg is None else cfg
    for val in (arg, os.environ.get("KIFU_HOST"), os.environ.get("KIFU_DEVICE"), cfg.get("host"), default_fallback):
        if val and str(val).strip():
            return str(val).strip()
    return socket.gethostname()


class KifuHttpError(RuntimeError):
    """Raised when a Kifu HTTP request fails (converted to SystemExit in CLI or isError in mcp-local)."""

    def __init__(self, message: str, *, status: int | None = None):
        super().__init__(message)
        self.status = status


def _http(
    base_url: str,
    api_key: str,
    method: str,
    path: str,
    body=None,
    timeout: int = 120,
    no_proxy: bool = False,
):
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
            ctype = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.read().decode("utf-8", errors="replace")
            if not raw.strip():
                return {}
            if "text/html" in ctype or raw.lstrip().lower().startswith(("<!doctype html", "<html")):
                raise KifuHttpError(
                    f"Unexpected HTML response from {url} (Content-Type: {ctype or 'unknown'}). "
                    "Verify KIFU_URL points to the Kifu backend rather than an MCP gateway dashboard.",
                    status=getattr(resp, "status", 200),
                )
            try:
                return json.loads(raw)
            except ValueError as exc:
                raise KifuHttpError(f"Invalid JSON response from {url}: {raw[:160]}", status=getattr(resp, "status", 200)) from exc
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        hint = ""
        if exc.code in (401, 403):
            hint = " (auth_required: check --key / KIFU_API_KEY / KIFU_INGEST_KEY)"
        raise KifuHttpError(f"HTTP {exc.code} from {url}{hint}: {detail}", status=exc.code) from exc
    except urllib.error.URLError as exc:
        raise KifuHttpError(f"Cannot reach Kifu at {url}: {exc.reason}") from exc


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


def _read_json_input(source: str):
    if source == "-":
        raw = sys.stdin.read()
    else:
        with open(source, encoding="utf-8") as fh:
            raw = fh.read()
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
    key_source = (
        "cli"
        if args.key
        else "env"
        if any(os.environ.get(v) for v in ("KIFU_API_KEY", "KIFU_INGEST_KEY", "KIFU_AUTH_KEY", "KIFU_MANAGEMENT_KEY"))
        else "config"
        if cfg.get("key")
        else "none"
    )
    print(
        json.dumps(
            {
                "config_path": cfg_path,
                "state_path": DEFAULT_STATE,
                "saved": changed,
                "url": eff_url,
                "key_configured": bool(eff_key),
                "key_source": key_source,
                "host": _resolve_host(None, cfg),
                "host_source": (
                    "env"
                    if (os.environ.get("KIFU_HOST") or os.environ.get("KIFU_DEVICE"))
                    else "config"
                    if cfg.get("host")
                    else "hostname"
                ),
                "no_proxy": _resolve_no_proxy(args.no_proxy, cfg),
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def _status_summary(url: str, key: str, *, no_proxy: bool = False) -> dict:
    health = _http(url, key, "GET", "/api/health", no_proxy=no_proxy)
    ingest_st = None
    ingest_error = None
    can_try_ingest = bool(key) or not health.get("auth_required", False) or health.get("authenticated") or health.get("ingest_authenticated")
    if can_try_ingest:
        try:
            ingest_st = _http(url, key, "GET", "/api/ingest/status", no_proxy=no_proxy)
        except KifuHttpError as exc:
            ingest_error = str(exc)
    out = {
        "url": url,
        "health": health,
        "ingest_authenticated": ingest_st is not None,
        "ingest": ingest_st,
    }
    if ingest_error:
        out["ingest_error"] = ingest_error
    return out


def cmd_status(args):
    url, key, _, no_proxy = _ctx(args)
    print(json.dumps(_status_summary(url, key, no_proxy=no_proxy), indent=2, ensure_ascii=False))


def _collect_local(
    url: str,
    key: str,
    host: str,
    *,
    tool: str = "all",
    path: str | None = None,
    since_days: int = 0,
    batch: int = 10,
    state_path: str = DEFAULT_STATE,
    force: bool = False,
    no_embed: bool = False,
    dry_run: bool = False,
    no_proxy: bool = False,
) -> dict:
    state = {} if force else _load_state(state_path)
    defaults = default_tool_paths()
    tools = list(COLLECTORS) if tool == "all" else [tool]
    cutoff = (dt.datetime.now(dt.UTC) - dt.timedelta(days=since_days)).timestamp() if since_days else 0

    # Collect tools that carry explicit cwd first so Gemini/Antigravity can reuse known_cwds.
    ordered_tools = [t for t in tools if t not in ("gemini", "antigravity")] + [
        t for t in tools if t in ("gemini", "antigravity")
    ]
    candidates = []
    seen_keys: set[str] = set()
    known_cwds: set[str] = set()
    warnings: list[str] = []
    scanned_roots: dict[str, list[str]] = {}
    for t in ordered_tools:
        roots = [path] if (path and tool != "all") else defaults.get(t, [])
        for raw_root in roots:
            root = os.path.expanduser(raw_root)
            if not os.path.exists(root):
                continue
            scanned_roots.setdefault(t, []).append(root)
            extra = {}
            if t in ("gemini", "antigravity"):
                extra["known_cwds"] = tuple(known_cwds)
            if t in ("codex", "dsh"):
                extra["warnings"] = warnings
            items = COLLECTORS[t](root, host, state=state, cutoff=cutoff, seen_keys=seen_keys, **extra)
            for state_key, sig, _mtime, session in items:
                if state_key in seen_keys:
                    continue
                seen_keys.add(state_key)
                if session.get("cwd"):
                    known_cwds.add(session["cwd"])
                candidates.append((state_key, sig, session))

    if not candidates:
        out = {"host": host, "collected": 0, "message": "No new or changed sessions found"}
        if scanned_roots:
            out["scanned_roots"] = scanned_roots
        if warnings:
            out["warnings"] = warnings
        return out

    if dry_run:
        by_tool = collections.Counter(s["tool"] for _, _, s in candidates)
        out = {
            "dry_run": True,
            "host": host,
            "would_push": len(candidates),
            "by_tool": dict(by_tool),
            "scanned_roots": scanned_roots,
            "sessions": [{"tool": s["tool"], "id": s["id"], "turns": len(s.get("turns") or [])} for _, _, s in candidates],
        }
        if warnings:
            out["warnings"] = warnings
        return out

    pushed = []
    by_tool = collections.Counter(s["tool"] for _, _, s in candidates)
    step = max(1, int(batch or 10))
    for i in range(0, len(candidates), step):
        chunk = candidates[i : i + step]
        res = _http(
            url,
            key,
            "POST",
            "/api/ingest/sessions",
            {
                "host": host,
                "auto_embed": not no_embed,
                "sessions": [s for _, _, s in chunk],
            },
            no_proxy=no_proxy,
        )
        pushed.append(res)
        for state_key, sig, _ in chunk:
            state[state_key] = sig
        _save_state(state_path, state)

    out = {"host": host, "batches": len(pushed), "total_pushed": len(candidates), "by_tool": dict(by_tool), "results": pushed}
    if warnings:
        out["warnings"] = warnings
    return out


def cmd_collect(args):
    url, key, cfg, no_proxy = _ctx(args)
    host = _resolve_host(args.host, cfg)
    res = _collect_local(
        url,
        key,
        host,
        tool=args.tool,
        path=args.path,
        since_days=args.since_days,
        batch=args.batch,
        state_path=args.state,
        force=args.force,
        no_embed=args.no_embed,
        dry_run=args.dry_run,
        no_proxy=no_proxy,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))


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
    qs = urllib.parse.urlencode(
        {k: v for k, v in (("limit", args.limit), ("tool", args.tool), ("session_id", args.session_id)) if v is not None}
    )
    res = _http(url, key, "GET", f"/api/ingest/pending?{qs}", no_proxy=no_proxy)
    text = json.dumps(res, indent=2, ensure_ascii=False)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text)


def cmd_push_analysis(args):
    url, key, _, no_proxy = _ctx(args)
    data = _read_json_input(args.file)
    body = {"analyses": data} if isinstance(data, list) else dict(data)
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


def _fetch_context(url: str, key: str, *, cwd: str | None = None, project: str | None = None, no_proxy: bool = False) -> dict:
    params = {k: v for k, v in (("project", project), ("cwd", cwd)) if v}
    qs = urllib.parse.urlencode(params)
    path = f"/api/context?{qs}" if qs else "/api/context"
    return _http(url, key, "GET", path, no_proxy=no_proxy)


def cmd_context(args):
    url, key, _, no_proxy = _ctx(args)
    cwd = args.cwd or (None if args.project else os.getcwd())
    res = _fetch_context(url, key, cwd=cwd, project=args.project, no_proxy=no_proxy)
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(res.get("text") or "", end="")


def _merge_fenced_rules(existing: str, block: str) -> str:
    start, end = "<!-- kifu:rules:start -->", "<!-- kifu:rules:end -->"
    clean = block.strip()
    pat = re.compile(rf"{re.escape(start)}.*?{re.escape(end)}", re.S)
    if pat.search(existing):
        return pat.sub(clean, existing, count=1).rstrip() + "\n"
    base = existing.rstrip()
    return (f"{base}\n\n{clean}\n") if base else (clean + "\n")


def cmd_sync_rules(args):
    url, key, _, no_proxy = _ctx(args)
    scope = args.project
    if not scope and args.cwd:
        scope = os.path.basename(os.path.abspath(os.path.expanduser(args.cwd)))
    qs = urllib.parse.urlencode({k: v for k, v in (("scope", scope), ("format", "agents_md")) if v})
    res = _http(url, key, "GET", f"/api/approved-rules/export?{qs}", no_proxy=no_proxy)
    target = Path(os.path.expanduser(args.target))
    if not target.is_absolute():
        base_dir = Path(os.path.expanduser(args.cwd)) if args.cwd else Path.cwd()
        target = base_dir / target
    existing = target.read_text(encoding="utf-8") if target.exists() else ""
    merged = _merge_fenced_rules(existing, res.get("content") or "")
    if args.dry_run:
        print(json.dumps({"dry_run": True, "target": str(target), "rules_count": res.get("count", 0), "content": merged}, indent=2, ensure_ascii=False))
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(merged, encoding="utf-8")
    print(json.dumps({"synced": True, "target": str(target), "rules_count": res.get("count", 0)}, indent=2, ensure_ascii=False))


def cmd_export_md(args):
    url, key, _, no_proxy = _ctx(args)
    params = {"format": "json"}
    if args.project:
        params["project"] = args.project
    if args.include_marked:
        params["include_marked"] = "true"
    res = _http(url, key, "GET", f"/api/export/markdown?{urllib.parse.urlencode(params)}", no_proxy=no_proxy)
    out_dir = Path(os.path.expanduser(args.out))
    files = res.get("files") or []
    for item in files:
        dest = out_dir / item["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(item["content"], encoding="utf-8")
    print(json.dumps({"exported_files": len(files), "out_dir": str(out_dir)}, indent=2, ensure_ascii=False))


def cmd_import_web(args):
    url, key, cfg, no_proxy = _ctx(args)
    host = _resolve_host(args.host, cfg, default_fallback="web")
    sessions = load_web_export_file(args.file, host=host, source=args.source, project=args.project)
    if not sessions:
        print(json.dumps({"imported": 0, "message": "No valid ChatGPT or Claude.ai conversations found"}, ensure_ascii=False))
        return
    if args.dry_run:
        by_tool = collections.Counter(s["tool"] for s in sessions)
        print(json.dumps({"dry_run": True, "would_import": len(sessions), "by_tool": dict(by_tool)}, indent=2, ensure_ascii=False))
        return
    pushed = []
    step = max(1, int(args.batch or 10))
    for i in range(0, len(sessions), step):
        chunk = sessions[i : i + step]
        res = _http(
            url,
            key,
            "POST",
            "/api/ingest/sessions",
            {"host": host, "auto_embed": not args.no_embed, "sessions": chunk},
            no_proxy=no_proxy,
        )
        pushed.append(res)
    print(json.dumps({"batches": len(pushed), "total_imported": len(sessions), "results": pushed}, indent=2, ensure_ascii=False))


# ---- Local stdio MCP collector (`kifu_push.py mcp-local`) ---------------------------------------------------

_LOCAL_MCP_SUPPORTED = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_LOCAL_MCP_INSTRUCTIONS = (
    "kifu-local scans coding-agent session logs on THIS machine (claude, codex, gemini, antigravity, dsh, cline, "
    "hermes, opencode) and pushes them directly to the remote Kifu server over HTTP without passing raw transcripts "
    "through the LLM context. Call kifu_collect_local to sync local logs, then use the remote Kifu MCP "
    "(kifu_pull_pending / kifu_push_analysis / kifu_pull_links / kifu_push_links) to distill and consolidate."
)
_LOCAL_MCP_TOOLS = [
    {
        "name": "kifu_local_status",
        "description": "Inspect local kifu-sync configuration, detected local agent log directories, and remote Kifu server connectivity.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "kifu_collect_local",
        "description": "Incrementally scan local coding-agent sessions on this machine and push them directly to the remote Kifu server.",
        "annotations": {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool": {
                    "type": "string",
                    "enum": ["all", *COLLECTORS],
                    "description": "Agent tool to collect (default 'all')",
                },
                "since_days": {"type": "integer", "description": "Only collect files modified within the last N days (0 = all)"},
                "batch": {"type": "integer", "description": "Sessions per HTTP batch (default 10)"},
                "dry_run": {"type": "boolean", "description": "Preview matching sessions without pushing (default false)"},
                "force": {"type": "boolean", "description": "Ignore incremental state file and re-push matched sessions (default false)"},
                "host": {"type": "string", "description": "Optional device/source tag override (defaults to config host, KIFU_HOST, or hostname)"},
                "path": {"type": "string", "description": "Optional directory/db override when tool != 'all'"},
            },
            "required": [],
        },
    },
    {
        "name": "kifu_context_local",
        "description": "Fetch a compact (<300 token) startup context brief (open ideas, promises, decisions, approved rules) for the current directory or project from the remote Kifu server.",
        "annotations": {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
        "inputSchema": {
            "type": "object",
            "properties": {
                "cwd": {"type": "string", "description": "Optional working directory path (defaults to current working directory)"},
                "project": {"type": "string", "description": "Optional explicit project name"},
            },
            "required": [],
        },
    },
]


def _local_mcp_handle(msg: dict, args) -> dict | None:
    mid, method = msg.get("id"), msg.get("method")
    params = msg.get("params") or {}
    if mid is None and isinstance(method, str) and method.startswith("notifications/"):
        return None
    if method == "initialize":
        req_ver = params.get("protocolVersion")
        ver = req_ver if req_ver in _LOCAL_MCP_SUPPORTED else _LOCAL_MCP_SUPPORTED[0]
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": ver,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "kifu-local", "version": "1.0.0"},
                "instructions": _LOCAL_MCP_INSTRUCTIONS,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": _LOCAL_MCP_TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        targs = params.get("arguments") or {}
        try:
            url, key, cfg, no_proxy = _ctx(args)
            host = _resolve_host(targs.get("host") or getattr(args, "host", None), cfg)
            state_path = getattr(args, "state", None) or DEFAULT_STATE
            if name == "kifu_local_status":
                defaults = default_tool_paths()
                detected = {
                    t: [os.path.expanduser(p) for p in paths if os.path.exists(os.path.expanduser(p))]
                    for t, paths in defaults.items()
                }
                detected = {t: p for t, p in detected.items() if p}
                out = {
                    "host": host,
                    "url": url,
                    "key_configured": bool(key),
                    "no_proxy": no_proxy,
                    "state_path": state_path,
                    "detected_roots": detected,
                }
                try:
                    out["remote"] = _status_summary(url, key, no_proxy=no_proxy)
                except KifuHttpError as exc:
                    out["remote_error"] = str(exc)
            elif name == "kifu_collect_local":
                tool = str(targs.get("tool") or "all")
                if tool != "all" and tool not in COLLECTORS:
                    raise ValueError(f"unsupported tool {tool!r}")
                out = _collect_local(
                    url,
                    key,
                    host,
                    tool=tool,
                    path=targs.get("path"),
                    since_days=int(targs.get("since_days") or 0),
                    batch=int(targs.get("batch") or 10),
                    state_path=state_path,
                    force=bool(targs.get("force", False)),
                    dry_run=bool(targs.get("dry_run", False)),
                    no_proxy=no_proxy,
                )
            elif name == "kifu_context_local":
                proj = targs.get("project")
                cwd = targs.get("cwd") or (None if proj else os.getcwd())
                out = _fetch_context(url, key, cwd=cwd, project=proj, no_proxy=no_proxy)
            else:
                raise ValueError(f"unknown tool {name}")
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}], "isError": False},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "result": {"content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}], "isError": True},
            }
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def cmd_mcp_local(args):
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            sys.stdout.flush()
            continue
        resp = _local_mcp_handle(msg, args)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def _sub_global_parser() -> argparse.ArgumentParser:
    """Allow global connection flags (--url/--key/--config/--no-proxy) after subcommands too without clobbering top-level values."""
    gp = argparse.ArgumentParser(add_help=False)
    gp.add_argument("--url", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    gp.add_argument("--key", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    gp.add_argument("--config", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    gp.add_argument("--no-proxy", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    return gp


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass

    p = argparse.ArgumentParser(
        description=__doc__,
        epilog="Global flags (--url/--key/--config/--no-proxy) may be placed before or after the subcommand.",
    )
    p.add_argument("--url", help="Kifu server base URL (priority: --url > $KIFU_URL > config.json)")
    p.add_argument("--key", help="Kifu access/ingest key (priority: --key > $KIFU_API_KEY > config.json)")
    p.add_argument("--config", help="Override local config file path (or $KIFU_SYNC_CONFIG)")
    p.add_argument("--no-proxy", action="store_true", help="Bypass OS/environment HTTP proxy (useful on Windows LAN/Tailscale)")
    sub_common = [_sub_global_parser()]
    sub = p.add_subparsers(dest="cmd", required=True)

    cfg_p = sub.add_parser("config", parents=sub_common, help="Save or inspect persistent local Kifu URL/key config (works across all shells & IDEs)")
    cfg_p.add_argument("--set-url", dest="set_url", help="Save Kifu server URL to local config")
    cfg_p.add_argument("--set-key", dest="set_key", help="Save Kifu API/ingest key to local config")
    cfg_p.add_argument("--set-host", dest="set_host", help="Save default machine label to local config")
    cfg_p.add_argument(
        "--set-no-proxy",
        dest="set_no_proxy",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Persist proxy bypass for LAN/Tailscale access",
    )
    cfg_p.add_argument("--clear", action="store_true", help="Delete saved local config file")

    sub.add_parser("status", parents=sub_common, help="Check Kifu server status and pending counts")

    c = sub.add_parser("collect", parents=sub_common, help="Incrementally collect local agent sessions and push to Kifu")
    c.add_argument("--tool", choices=["all", *COLLECTORS], default="all")
    c.add_argument("--path", help="Override default session directory/db for a single --tool")
    c.add_argument("--host", help="Machine label (default: hostname)")
    c.add_argument("--since-days", type=int, default=0, help="Only collect items modified in the last N days")
    c.add_argument("--batch", type=int, default=10, help="Sessions per HTTP request")
    c.add_argument("--state", default=DEFAULT_STATE, help="Incremental sync state file")
    c.add_argument("--force", action="store_true", help="Ignore sync state and push all matched sessions")
    c.add_argument("--no-embed", action="store_true", help="Skip immediate server-side embedding")
    c.add_argument("--dry-run", action="store_true", help="List sessions without pushing")

    ml = sub.add_parser("mcp-local", parents=sub_common, help="Run a lightweight local stdio MCP server for local session collection")
    ml.add_argument("--host", help="Override machine label (default: config host or hostname)")
    ml.add_argument("--state", default=DEFAULT_STATE, help="Incremental sync state file")

    ps = sub.add_parser("push-session", parents=sub_common, help="Push session JSON from file or stdin ('-')")
    ps.add_argument("file", help="JSON file path or '-' for stdin")
    ps.add_argument("--no-embed", action="store_true")

    pp = sub.add_parser("pull-pending", parents=sub_common, help="Pull unanalyzed session digests for Agent distillation")
    pp.add_argument("--limit", type=int, default=5)
    pp.add_argument("--tool")
    pp.add_argument("--session-id")
    pp.add_argument("--out", help="Write JSON output to file")

    pa = sub.add_parser("push-analysis", parents=sub_common, help="Push Agent-distilled threads and notes")
    pa.add_argument("file", help="JSON file path or '-' for stdin")
    pa.add_argument("--analyzer", default="agent:skill", help="Analyzer tag, e.g. agent:gemini, agent:antigravity or agent:dsh")
    pa.add_argument("--no-embed", action="store_true")
    pa.add_argument("--no-link", action="store_true")

    pl = sub.add_parser("pull-links", parents=sub_common, help="Pull multi-session clusters needing consolidation")
    pl.add_argument("--limit", type=int, default=10)
    pl.add_argument("--out")

    plk = sub.add_parser("push-links", parents=sub_common, help="Push Agent-consolidated multi-session ideas")
    plk.add_argument("file", help="JSON file path or '-' for stdin")

    pb = sub.add_parser("push-bundle", parents=sub_common, help="One-shot push of sessions + inline threads/notes")
    pb.add_argument("file", help="JSON file path or '-' for stdin")

    ctx_p = sub.add_parser("context", parents=sub_common, help="Fetch compact (<300 token) startup context brief for hooks/agents")
    ctx_p.add_argument("--cwd", help="Working directory path (default: current directory)")
    ctx_p.add_argument("--project", help="Explicit project name")
    ctx_p.add_argument("--json", action="store_true", help="Output structured JSON instead of Markdown")

    sr_p = sub.add_parser("sync-rules", parents=sub_common, help="Sync human-approved Kifu rules into local AGENTS.md / CLAUDE.md")
    sr_p.add_argument("--cwd", help="Project working directory")
    sr_p.add_argument("--project", help="Explicit project scope name")
    sr_p.add_argument("--target", default="AGENTS.md", help="Target filename or path (default: AGENTS.md)")
    sr_p.add_argument("--dry-run", action="store_true", help="Preview merged file without writing")

    em_p = sub.add_parser("export-md", parents=sub_common, help="Export Kifu ideas, decisions, and rules as Obsidian Markdown")
    em_p.add_argument("--out", default="kifu-vault", help="Output directory (default: ./kifu-vault)")
    em_p.add_argument("--project", help="Optional project filter")
    em_p.add_argument("--include-marked", action="store_true", help="Include done/parked/dismissed ideas")

    iw_p = sub.add_parser("import-web", parents=sub_common, help="Import ChatGPT or Claude.ai exported conversations (.json or .zip)")
    iw_p.add_argument("file", help="Path to conversations.json or official export .zip")
    iw_p.add_argument("--source", choices=["auto", "chatgpt", "claude-web"], default="auto")
    iw_p.add_argument("--project", help="Optional project name to tag imported sessions")
    iw_p.add_argument("--host", help="Optional source host label (default: web)")
    iw_p.add_argument("--batch", type=int, default=10)
    iw_p.add_argument("--no-embed", action="store_true")
    iw_p.add_argument("--dry-run", action="store_true")

    args = p.parse_args(argv)
    try:
        {
            "config": cmd_config,
            "status": cmd_status,
            "collect": cmd_collect,
            "mcp-local": cmd_mcp_local,
            "context": cmd_context,
            "sync-rules": cmd_sync_rules,
            "export-md": cmd_export_md,
            "import-web": cmd_import_web,
            "push-session": cmd_push_session,
            "pull-pending": cmd_pull_pending,
            "push-analysis": cmd_push_analysis,
            "pull-links": cmd_pull_links,
            "push-links": cmd_push_links,
            "push-bundle": cmd_push_bundle,
        }[args.cmd](args)
    except KifuHttpError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
