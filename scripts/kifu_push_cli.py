"""CLI layer bundled with `kifu/parsers/*` by `scripts/build_skill_push.py` into `skills/kifu-sync/scripts/kifu_push.py`."""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import os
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
    collect_dsh,
    collect_gemini,
    collect_hermes,
    collect_opencode,
)

# Backward-compatible aliases kept for scripts and unit tests importing kifu_push.py directly.
_ro_sqlite = ro_sqlite
_default_tool_paths = default_tool_paths
_collect_claude = collect_claude
_collect_codex = collect_codex
_collect_gemini = collect_gemini
_collect_antigravity = collect_antigravity
_collect_dsh = collect_dsh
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
                "host": cfg.get("host") or socket.gethostname(),
                "no_proxy": _resolve_no_proxy(args.no_proxy, cfg),
            },
            indent=2,
            ensure_ascii=False,
        )
    )


def cmd_status(args):
    url, key, _, no_proxy = _ctx(args)
    health = _http(url, key, "GET", "/api/health", no_proxy=no_proxy)
    ingest_st = _http(url, key, "GET", "/api/ingest/status", no_proxy=no_proxy) if health.get("authenticated", True) else None
    print(json.dumps({"url": url, "health": health, "ingest": ingest_st}, indent=2, ensure_ascii=False))


def cmd_collect(args):
    url, key, cfg, no_proxy = _ctx(args)
    host = args.host or cfg.get("host") or socket.gethostname()
    state = {} if args.force else _load_state(args.state)
    defaults = default_tool_paths()
    tools = list(COLLECTORS) if args.tool == "all" else [args.tool]
    cutoff = (dt.datetime.now(dt.UTC) - dt.timedelta(days=args.since_days)).timestamp() if args.since_days else 0

    # Collect tools that carry explicit cwd first so Gemini/Antigravity can reuse known_cwds.
    ordered_tools = [t for t in tools if t not in ("gemini", "antigravity")] + [
        t for t in tools if t in ("gemini", "antigravity")
    ]
    candidates = []
    seen_keys: set[str] = set()
    known_cwds: set[str] = set()
    for tool in ordered_tools:
        roots = [args.path] if (args.path and args.tool != "all") else defaults[tool]
        for raw_root in roots:
            root = os.path.expanduser(raw_root)
            if not os.path.exists(root):
                continue
            extra = {"known_cwds": tuple(known_cwds)} if tool in ("gemini", "antigravity") else {}
            items = COLLECTORS[tool](root, host, state=state, cutoff=cutoff, seen_keys=seen_keys, **extra)
            for state_key, sig, _mtime, session in items:
                if state_key in seen_keys:
                    continue
                seen_keys.add(state_key)
                if session.get("cwd"):
                    known_cwds.add(session["cwd"])
                candidates.append((state_key, sig, session))

    if not candidates:
        print(json.dumps({"collected": 0, "message": "No new or changed sessions found"}, ensure_ascii=False))
        return

    if args.dry_run:
        by_tool = collections.Counter(s["tool"] for _, _, s in candidates)
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "would_push": len(candidates),
                    "by_tool": dict(by_tool),
                    "sessions": [{"tool": s["tool"], "id": s["id"], "turns": len(s.get("turns") or [])} for _, _, s in candidates],
                },
                indent=2,
                ensure_ascii=False,
            )
        )
        return

    pushed = []
    for i in range(0, len(candidates), args.batch):
        chunk = candidates[i : i + args.batch]
        res = _http(
            url,
            key,
            "POST",
            "/api/ingest/sessions",
            {
                "host": host,
                "auto_embed": not args.no_embed,
                "sessions": [s for _, _, s in chunk],
            },
            no_proxy=no_proxy,
        )
        pushed.append(res)
        for state_key, sig, _ in chunk:
            state[state_key] = sig
        _save_state(args.state, state)

    print(json.dumps({"batches": len(pushed), "total_pushed": len(candidates), "results": pushed}, indent=2, ensure_ascii=False))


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
    cfg_p.add_argument(
        "--set-no-proxy",
        dest="set_no_proxy",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Persist proxy bypass for LAN/Tailscale access",
    )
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
