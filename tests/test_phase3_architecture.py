"""Phase 3 architecture tests: domain semantics, modular server, stdlib parsers, push bundler, and Demo parity."""
from __future__ import annotations

import ast
import importlib.util
import json
import os
import sqlite3
import sys
import tomllib
from pathlib import Path

from fastapi.testclient import TestClient

from kifu import api, cli, domain, hooks, mcp, report
from kifu.parsers import common as parser_common
from kifu.parsers import tools as parser_tools
from kifu.server import app as server_app
from kifu.server import cache as server_cache
from kifu.server import jobs as server_jobs

REPO = Path(__file__).resolve().parent.parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_unified_chinese_project_description_matches_readme():
    expected = "Kifu（棋谱）· AI 会话归档与想法回顾：找回你在 AI 编程助手会话中遗落的想法、未完成事项、关键决策与工作习惯。"
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "Kifu（棋谱）· AI 会话归档与想法回顾" in readme
    assert "找回你在 AI 编程助手会话中遗落的想法、未完成事项、关键决策与工作习惯。" in readme

    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["description"] == expected

    plugin = json.loads((REPO / "claude-code-plugin" / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert plugin["description"] == expected

    assert api.app.description == expected


def test_offline_demo_sandbox_exposes_full_interactive_ui():
    app_js = (REPO / "kifu" / "web" / "app.js").read_text(encoding="utf-8")
    assert "function demoApi(" in app_js
    assert "if (!LIVE) return demoApi(url, opts);" in app_js
    # Interactive controls must no longer be stripped out in offline Demo mode.
    assert "if (!LIVE) return;" not in app_js
    assert "if (LIVE) initJobs()" not in app_js
    # Offline rendered report embeds the full sandbox JS and stays standalone.
    html = report.render_html(json.dumps({"stats": {"sessions": 0, "areas": []}, "lines": [], "sessions": [], "projects": []}))
    assert "demoApi" in html and "DATA = " in html


def test_domain_semantics_consistent_across_api_cli_mcp_and_hooks(store, capsys):
    _, con = store
    con.executescript("DELETE FROM marks; DELETE FROM projects; DELETE FROM threads; DELETE FROM lines; DELETE FROM sessions;")
    # Seed 4 sessions + threads + lines:
    # 1) open idea in 'tidepool'
    # 2) personal-only idea in 'tidepool' (excluded by default)
    # 3) idea originally in 'tidepool' but reassigned via marks.project to 'forge'
    # 4) idea in 'legacy' which is archived in projects table (excluded by default)
    rows = [
        ("s-open", "tidepool", "2026-04-01T10:00:00Z", "Add cache layer", "feature", ["add ttl"], "a-open"),
        ("s-pers", "tidepool", "2026-04-02T10:00:00Z", "Plan weekend trip", "personal", ["book train"], "a-pers"),
        ("s-move", "tidepool", "2026-04-03T10:00:00Z", "Forge CLI flags", "feature", ["add --json"], "a-move"),
        ("s-arch", "legacy", "2026-04-04T10:00:00Z", "Old legacy task", "feature", ["migrate"], "a-arch"),
    ]
    for idx, (sid, proj, ts, title, kind, ends, anchor) in enumerate(rows, start=101):
        con.execute(
            "INSERT INTO sessions(id, path, host, project, cwd, started, ended, n_turns, automated, tool) "
            "VALUES (?,?,?,?,?,?,?,?,0,'claude')",
            (sid, f"/tmp/{sid}.jsonl", "local", proj, f"/home/ada/code/{proj}", ts, ts, 2),
        )
        cur = con.execute(
            "INSERT INTO lines(anchor, title, summary, project, status, first_ts, last_ts, n_sessions, score, loose_ends, areas, thread_ids) "
            "VALUES (?,?,?,?,'open',?,?,1,0.8,?,?,?)",
            (anchor, title, title, proj, ts, ts, json.dumps(ends), json.dumps([proj]), json.dumps([idx])),
        )
        lid = cur.lastrowid
        con.execute(
            "INSERT INTO threads(id, session_id, title, summary, kind, status, first_turn, last_turn, first_ts, last_ts, loose_ends, line_id) "
            "VALUES (?,?,?,?,?,'open',0,1,?,?,?,?)",
            (idx, sid, title, title, kind, ts, ts, json.dumps(ends), lid),
        )

    con.execute("INSERT INTO marks(anchor, state, project, updated) VALUES ('a-move', NULL, 'forge', '2026-04-05T00:00:00Z')")
    con.execute(
        "INSERT INTO projects(name, archived, note, created, updated) VALUES ('legacy', 1, '', '2026-04-01', '2026-04-05')"
    )
    con.commit()
    api._invalidate()

    # 1. Domain helper
    data = report.collect(con, habits_data={})
    open_default = domain.filter_lines(data["lines"], open_only=True)
    assert {x["anchor"] for x in open_default} == {"a-open", "a-move"}
    open_with_personal = domain.filter_lines(data["lines"], open_only=True, include_personal=True)
    assert {x["anchor"] for x in open_with_personal} == {"a-open", "a-move", "a-pers"}
    assert [x["anchor"] for x in domain.open_ideas_for_area(con, "forge")] == ["a-move"]
    assert [x["anchor"] for x in domain.open_ideas_for_area(con, "tidepool")] == ["a-open"]
    assert domain.open_ideas_for_area(con, "legacy") == []

    # 2. Web API /api/lines
    client = TestClient(api.app, base_url="http://127.0.0.1:8765")
    r_all = client.get("/api/lines?open=true").json()["items"]
    assert {x["anchor"] for x in r_all} == {"a-open", "a-move"}
    r_forge = client.get("/api/lines?open=true&area=forge").json()["items"]
    assert [x["anchor"] for x in r_forge] == ["a-move"]
    r_legacy = client.get("/api/lines?open=true&area=legacy").json()["items"]
    assert r_legacy == []

    # 3. CLI `kifu ideas`
    args = type("Args", (), {"q": None, "limit": 20})()
    cli.cmd_ideas(args, con)
    cli_out = capsys.readouterr().out
    assert "Add cache layer" in cli_out and "Forge CLI flags" in cli_out
    assert "Plan weekend trip" not in cli_out and "Old legacy task" not in cli_out

    # 4. MCP `kifu_ideas`
    mcp_all = mcp.call("kifu_ideas", {"scope": "all", "limit": 20})
    assert {x["anchor"] for x in mcp_all["ideas"]} == {"a-open", "a-move"}

    # 5. Hooks `open_ideas_for` (takes cwd and returns (area, ideas))
    assert [x["anchor"] for x in hooks.open_ideas_for(con, "/home/ada/code/forge")[1]] == ["a-move"]
    assert [x["anchor"] for x in hooks.open_ideas_for(con, "/home/ada/code/tidepool")[1]] == ["a-open"]
    assert hooks.open_ideas_for(con, "/home/ada/code/legacy")[1] == []


def test_modular_server_and_api_facade_identity(store):
    assert api.app is server_app.app
    assert api._cache is server_cache._cache
    assert api._jobs is server_jobs._jobs
    assert api._jobs_lock is server_jobs._jobs_lock

    client = TestClient(api.app, base_url="http://127.0.0.1:8765")
    for endpoint in ("/api/health", "/api/report", "/api/lines", "/api/projects", "/api/sessions", "/api/ingest/status", "/api/jobs", "/api/schedule"):
        resp = client.get(endpoint)
        assert resp.status_code == 200, f"{endpoint} returned {resp.status_code}: {resp.text}"


def test_parsers_package_is_stdlib_only():
    stdlib = set(sys.stdlib_module_names)
    for path in (REPO / "kifu" / "parsers").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    assert top in stdlib, f"{path.name} imports non-stdlib module {alias.name}"
            elif isinstance(node, ast.ImportFrom):
                if node.level > 0:
                    continue
                top = (node.module or "").split(".")[0]
                assert top in stdlib, f"{path.name} imports non-stdlib module {node.module}"


def test_skill_push_bundle_has_zero_drift():
    bundler = _load_module("build_skill_push", REPO / "scripts" / "build_skill_push.py")
    expected = bundler.build_source()
    actual = (REPO / "skills" / "kifu-sync" / "scripts" / "kifu_push.py").read_text(encoding="utf-8")
    assert actual == expected, "skills/kifu-sync/scripts/kifu_push.py drifted — run scripts/build_skill_push.py"


def test_skill_collect_prefilters_before_parsing_and_fixes_parser_parity(tmp_path, monkeypatch):
    # 1) clip_reply preserves head + [...] + tail
    long_chunks = ["HEAD_START " + "a" * 500, "b" * 3000 + " TAIL_END"]
    clipped = parser_common.clip_reply(long_chunks)
    assert clipped.startswith("HEAD_START") and "\n[...]\n" in clipped and clipped.endswith("TAIL_END")
    assert len(clipped) <= parser_common.REPLY_KEEP

    # 2) Codex parser parity: response_item reply + apply_patch + exec_command + pre-filter skip
    croot = tmp_path / "codex" / "2026" / "04"
    croot.mkdir(parents=True)
    sid = "019c9286-0769-7cd1-966f-5c0f399aab45"
    cpath = croot / f"rollout-2026-04-01-{sid}.jsonl"
    cpath.write_text(
        "\n".join(
            json.dumps(x)
            for x in [
                {"timestamp": "2026-04-01T10:00:00Z", "type": "session_meta", "payload": {"cwd": "/home/ada/code/demo", "git": {"branch": "feat/x"}}},
                {"timestamp": "2026-04-01T10:00:01Z", "type": "event_msg", "payload": {"type": "user_message", "message": "patch auth"}},
                {"timestamp": "2026-04-01T10:00:02Z", "type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Patched auth."}]}},
                {"timestamp": "2026-04-01T10:00:03Z", "type": "response_item", "payload": {"type": "custom_tool_call", "name": "apply_patch", "input": "*** Update File: auth.py\n"}},
                {"timestamp": "2026-04-01T10:00:04Z", "type": "response_item", "payload": {"type": "function_call", "name": "exec_command", "arguments": json.dumps({"cmd": "pytest -q"})}},
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    items = parser_tools.collect_codex(str(tmp_path / "codex"), "laptop")
    assert len(items) == 1
    state_key, sig, mtime, sess = items[0]
    assert sess["branch"] == "feat/x"
    assert sess["turns"][0]["reply"] == "Patched auth."
    assert "/home/ada/code/demo/auth.py" in sess["turns"][0]["files"]
    assert "pytest -q" in sess["turns"][0]["commands"]

    # Unchanged state must skip BEFORE calling parse_codex
    called = []
    monkeypatch.setattr(parser_tools, "parse_codex", lambda *a, **kw: called.append(a))
    assert parser_tools.collect_codex(str(tmp_path / "codex"), "laptop", state={state_key: sig}) == []
    assert called == [], "unchanged codex rollout must be skipped before parsing/decompression"
    assert parser_tools.collect_codex(str(tmp_path / "codex"), "laptop", cutoff=mtime + 10) == []
    assert called == [], "old codex rollout must be skipped before parsing/decompression"

    # 3) DSH jsonl parity: branch + tool_calls
    droot = tmp_path / "dsh"
    droot.mkdir()
    (droot / "dsh1.jsonl").write_text(
        "\n".join(
            json.dumps(x)
            for x in [
                {"role": "user", "ts": "2026-04-01T08:00:00Z", "cwd": "/home/ada/code/demo", "branch": "main", "content": "fix bug"},
                {"role": "assistant", "ts": "2026-04-01T08:01:00Z", "content": "Fixed.", "tool_calls": [
                    {"name": "edit_file", "arguments": {"path": "bug.py"}},
                    {"name": "bash", "arguments": {"command": "pytest"}},
                ]},
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    d_items = parser_tools.collect_dsh(str(droot), "laptop")
    assert len(d_items) == 1
    d_sess = d_items[0][3]
    assert d_sess["branch"] == "main"
    assert "/home/ada/code/demo/bug.py" in d_sess["turns"][0]["files"]
    assert "pytest" in d_sess["turns"][0]["commands"]

    # 4) OpenCode batched part read
    odb = tmp_path / "opencode.db"
    ocon = sqlite3.connect(odb)
    ocon.executescript(
        """
        CREATE TABLE session(id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT, title TEXT, time_created INTEGER);
        CREATE TABLE message(id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT);
        CREATE TABLE part(id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, data TEXT);
        INSERT INTO session VALUES ('s1', NULL, '/home/ada/code/demo', 'OC', 1772359200000);
        INSERT INTO message VALUES ('m1', 's1', 1772359200000, '{"role":"user"}');
        INSERT INTO part VALUES ('p1', 'm1', 's1', '{"type":"text","text":"build api"}');
        INSERT INTO message VALUES ('m2', 's1', 1772359260000, '{"role":"assistant"}');
        INSERT INTO part VALUES ('p2', 'm2', 's1', '{"type":"text","text":"Built."}');
        """
    )
    ocon.commit()
    ocon.close()
    o_items = parser_tools.collect_opencode(str(odb), "laptop")
    assert len(o_items) == 1 and o_items[0][3]["turns"][0]["reply"] == "Built."
    assert os.path.exists(odb)
