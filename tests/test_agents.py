"""Adapters for other coding agents, on synthetic histories shaped like the real ones."""
import hashlib
import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from kifu import agents, api, config, db, extract, report, sources


def _codex(tmp_path, completed=False):
    root = tmp_path / "codex" / "2026" / "03" / "01"
    root.mkdir(parents=True)
    sid = "019c9286-0769-7cd1-966f-5c0f399aab45"
    lines = [
        {"timestamp": "2026-03-01T10:00:00.000Z", "type": "session_meta",
         "payload": {"id": sid, "cwd": "/home/ada/code/tidepool", "originator": "codex-tui", "git": {"branch": "main"}}},
        {"timestamp": "2026-03-01T10:00:01.000Z", "type": "response_item",
         "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "<environment_context>…"}]}},
        {"timestamp": "2026-03-01T10:00:02.000Z", "type": "event_msg",
         "payload": {"type": "user_message", "message": "# Context from my IDE setup:\nopen files…\n## My request for Codex:\nadd a tide cache"}},
        {"timestamp": "2026-03-01T10:01:00.000Z", "type": "event_msg", "payload": {"type": "agent_message", "message": "Looking at the API first."}},
        {"timestamp": "2026-03-01T10:02:00.000Z", "type": "response_item",
         "payload": {"type": "custom_tool_call", "name": "apply_patch", "input": "*** Begin Patch\n*** Update File: api/cache.py\n@@\n"}},
        {"timestamp": "2026-03-01T10:03:00.000Z", "type": "response_item",
         "payload": {"type": "function_call", "name": "exec_command", "arguments": json.dumps({"cmd": "git commit -m 'tide cache'"})}},
        {"timestamp": "2026-03-01T10:04:00.000Z", "type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "The cache is in."}},
        {"timestamp": "2026-03-01T10:10:00.000Z", "type": "event_msg", "payload": {"type": "user_message", "message": "and expire it after a day"}},
    ]
    if completed:
        for record in lines:
            payload = record.get("payload", {})
            if record["type"] == "event_msg" and payload.get("type") in {"user_message", "agent_message"}:
                item_type = "UserMessage" if payload["type"] == "user_message" else "AgentMessage"
                record["payload"] = {"type": "item_completed", "item": {
                    "type": item_type, "id": record["timestamp"],
                    "content": [{"type": "text", "text": payload["message"]}]}}
    path = root / f"rollout-2026-03-01T10-00-00-{sid}.jsonl"
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    return tmp_path / "codex", sid


@pytest.mark.parametrize("completed", [False, True])
def test_codex(tmp_path, completed):
    root, sid = _codex(tmp_path, completed=completed)
    items, parse, resume = agents.ADAPTERS["codex"]
    (key, where), = items(str(root)).values()
    sp = parse(sid, where)
    assert [t["prompt"] for t in sp.turns] == ["add a tide cache", "and expire it after a day"]
    assert sp.turns[0]["texts"] == ["Looking at the API first.", "The cache is in."]
    kinds = {(e[2], e[3]) for e in sp.evidence}
    assert ("write", "/home/ada/code/tidepool/api/cache.py") in kinds and ("commit", "tide cache") in kinds
    assert sp.id == f"codex-{sid}" and sp.tool == "codex"
    assert resume({"id": sp.id, "cwd": "/home/ada/code/tidepool"}) == f"cd /home/ada/code/tidepool && codex resume {sid}"


def test_codex_old_and_completed_events_do_not_duplicate_prompts(tmp_path):
    root, sid = _codex(tmp_path)
    path = next(root.rglob("*.jsonl"))
    records = []
    for line in path.read_text().splitlines():
        record = json.loads(line)
        records.append(record)
        payload = record["payload"]
        if payload.get("type") == "user_message":
            records.append({"type": "event_msg", "timestamp": record["timestamp"], "payload": {
                "type": "item_completed", "item": {"type": "UserMessage",
                "content": [{"type": "text", "text": payload["message"]}]}}})
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n")
    sp = agents.codex_parse(sid, str(path))
    assert [t["prompt"] for t in sp.turns] == ["add a tide cache", "and expire it after a day"]


@pytest.mark.parametrize("subagent", [{"thread_spawn": {}}, {"other": "review"}])
def test_codex_subagent_prompts_are_not_shown_as_human_sessions(store, tmp_path, subagent):
    _, con = store
    root, sid = _codex(tmp_path, completed=True)
    path = next(root.rglob("*.jsonl"))
    records = [json.loads(line) for line in path.read_text().splitlines()]
    records[0]["payload"]["source"] = {"subagent": subagent}
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n")
    extract.scan_agent(con, "codex", str(root), log=lambda m: None)
    session_id = f"codex-{sid}"
    row = con.execute("SELECT automated, n_turns FROM sessions WHERE id=?", (session_id,)).fetchone()
    assert row["automated"] == 1 and row["n_turns"] == 2
    assert session_id not in {s["id"] for s in report.collect(con, habits_data={})["sessions"]}


def test_web_sync_indexes_sessions_without_model_calls(tmp_path, monkeypatch):
    root, sid = _codex(tmp_path, completed=True)
    cfg_path = tmp_path / "config.toml"
    data_dir = tmp_path / "data"
    cfg_path.write_text(f'data_dir = "{data_dir}"\n[[sources]]\nhost = "laptop"\nkind = "codex"\npath = "{root}"\n')
    monkeypatch.setenv("KIFU_CONFIG", str(cfg_path))
    monkeypatch.delenv("KIFU_DB", raising=False)
    original = next(root.rglob("*.jsonl")).read_bytes()
    job = {"kind": "pull", "log": []}
    api._run_job(job)
    assert job["status"] == "done", job["log"]
    con = db.connect(str(data_dir / "kifu.db"))
    try:
        row = con.execute("SELECT n_turns, automated FROM sessions WHERE id=?", (f"codex-{sid}",)).fetchone()
        assert row is not None, "a successful web sync must index the copied sessions"
        assert row["n_turns"] == 2 and row["automated"] == 0
        assert con.execute("SELECT COUNT(*) FROM analyzed").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM vectors").fetchone()[0] == 0
    finally:
        con.close()
    assert next(root.rglob("*.jsonl")).read_bytes() == original


@pytest.mark.parametrize("suffix", [".zst", ".zstd"])
@pytest.mark.parametrize("completed", [False, True])
def test_compressed_codex_roundtrip_and_plain_copy_precedence(tmp_path, suffix, completed):
    root, sid = _codex(tmp_path, completed=completed)
    plain = next(root.rglob("*.jsonl"))
    expected = agents.codex_parse(sid, str(plain))
    packed = plain.with_name(plain.name + suffix)
    packed.write_bytes(subprocess.check_output(["zstd", "-qc", str(plain)]))
    assert agents.codex_items(str(root))[sid][1] == str(plain)
    plain.unlink()
    _, path = agents.codex_items(str(root))[sid]
    actual = agents.codex_parse(sid, path)
    assert actual.turns == expected.turns
    assert actual.evidence == expected.evidence
    src = config.Source(host="test", path=str(root), kind="codex")
    old_cfg = config.get()
    try:
        config.set_current(config.Config(data_dir=str(tmp_path / "data")))
        result, destination = sources._pull_files(src)
        assert result.returncode == 0
        assert list(Path(destination).rglob("*" + suffix))
    finally:
        config.set_current(old_cfg)


def test_corrupt_compressed_codex_is_reported(tmp_path):
    path = tmp_path / "broken.jsonl.zst"
    path.write_bytes(b"not a zstd stream")
    with pytest.raises(ValueError, match="Cannot decompress"):
        agents.codex_parse("broken", str(path))


def test_gemini(tmp_path):
    chats = tmp_path / "gemini" / hashlib.sha256(b"/home/ada/code/inkwell").hexdigest() / "chats"
    chats.mkdir(parents=True)
    data = {"sessionId": "s-1", "projectHash": hashlib.sha256(b"/home/ada/code/inkwell").hexdigest(), "messages": [
        {"id": "m1", "timestamp": "2026-03-01T09:00:00Z", "type": "user",
         "content": [{"text": "import the vault\nCurrent File Path:\n```python\n/home/ada/code/inkwell/importer.py\n```"}]},
        {"id": "m2", "timestamp": "2026-03-01T09:00:05Z", "type": "user", "content": [{"text": "import the vault"}]},
        {"id": "m3", "timestamp": "2026-03-01T09:01:00Z", "type": "gemini", "content": "Done, see importer.py.",
         "toolCalls": [{"name": "write_file", "args": {"file_path": "importer.py"}},
                       {"name": "run_shell_command", "args": {"command": "git push"}}]},
        {"id": "m4", "timestamp": "2026-03-01T09:02:00Z", "type": "info", "content": "Request cancelled."},
    ]}
    (chats / "session-2026-03-01T09-00-s1.json").write_text(json.dumps(data))
    items, parse, _ = agents.ADAPTERS["gemini"]
    (key, where), = items(str(tmp_path / "gemini")).values()
    sp = parse("s-1", where, known_cwds=["/home/ada/code/inkwell"])
    assert [t["prompt"] for t in sp.turns] == ["import the vault"], "the IDE block is cut and the retry dropped"
    assert sp.cwds.most_common(1)[0][0] == "/home/ada/code/inkwell"
    assert {(e[2], e[3]) for e in sp.evidence} >= {("write", "/home/ada/code/inkwell/importer.py"), ("push", "")}


def test_gemini_finds_its_project_from_the_ide_block(tmp_path):
    chats = tmp_path / "gemini" / "unknownhash" / "chats"
    chats.mkdir(parents=True)
    data = {"sessionId": "s-2", "projectHash": "unknownhash", "messages": [
        {"id": "m1", "timestamp": "2026-03-01T09:00:00Z", "type": "user",
         "content": "fix it\nCurrent File Path:\n```python\n/Users/ada/code/foundry/backend/core.py\n```"}]}
    (chats / "session-x.json").write_text(json.dumps(data))
    sp = agents.gemini_parse("s-2", str(chats / "session-x.json"))
    assert sp.cwds.most_common(1)[0][0] == "/Users/ada/code/foundry"


def test_cline(tmp_path):
    root = tmp_path / "cline"
    (root / "tasks" / "1775" ).mkdir(parents=True)
    (root / "state").mkdir()
    (root / "state" / "taskHistory.json").write_text(json.dumps([{"id": "1775", "cwdOnTaskInitialization": "/home/ada/code/urls"}]))
    (root / "tasks" / "1775" / "ui_messages.json").write_text(json.dumps([
        {"ts": 1775248402570, "type": "say", "say": "task", "text": "collect the top urls per country"},
        {"ts": 1775248403410, "type": "say", "say": "api_req_started", "text": "{\"request\":\"<task>…\"}"},
        {"ts": 1775248404000, "type": "say", "say": "text", "text": "Starting with Germany."},
        {"ts": 1775248405000, "type": "say", "say": "tool", "text": json.dumps({"tool": "newFileCreated", "path": "de.csv"})},
        {"ts": 1775248406000, "type": "say", "say": "user_feedback", "text": "also add austria"},
        {"ts": 1775248407000, "type": "say", "say": "command", "text": "git commit -am 'urls'"},
    ]))
    items, parse, resume = agents.ADAPTERS["cline"]
    (key, where), = items(str(root)).values()
    sp = parse("1775", where)
    assert [t["prompt"] for t in sp.turns] == ["collect the top urls per country", "also add austria"]
    assert ("write", "/home/ada/code/urls/de.csv") in {(e[2], e[3]) for e in sp.evidence}
    assert sp.started.startswith("2026-04-03T") and resume({"id": sp.id}) is None


def test_hermes(tmp_path):
    path = tmp_path / "state.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE sessions(id TEXT PRIMARY KEY, source TEXT, title TEXT, cwd TEXT, started_at REAL);
        CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, tool_calls TEXT,
                              timestamp REAL, display_kind TEXT);
        INSERT INTO sessions VALUES ('20260301_100000_ab', 'telegram', 'Garden plan', '/home/ada', 1772359200);
        INSERT INTO sessions VALUES ('20260301_110000_cd', 'cron', NULL, NULL, 1772362800);
        INSERT INTO messages VALUES (1, '20260301_100000_ab', 'user', 'plan the raised beds for spring', NULL, 1772359200.5, NULL);
        INSERT INTO messages VALUES (2, '20260301_100000_ab', 'assistant', 'Three beds, rotating crops.',
            '[{"function": {"name": "write_file", "arguments": "{\\"path\\": \\"/home/ada/garden.md\\"}"}}]', 1772359260, NULL);
        INSERT INTO messages VALUES (3, '20260301_100000_ab', 'user', '[System note: memory updated]', NULL, 1772359270, NULL);
        INSERT INTO messages VALUES (4, '20260301_100000_ab', 'user', 'hidden', NULL, 1772359280, 'internal_notification');
        INSERT INTO messages VALUES (5, '20260301_110000_cd', 'user', '[IMPORTANT: You are running as a scheduled job', NULL, 1772362800, NULL);
    """)
    con.commit()
    items, parse, resume = agents.ADAPTERS["hermes"]
    found = items(str(path))
    human = parse("20260301_100000_ab", str(path))
    assert [t["prompt"] for t in human.turns] == ["plan the raised beds for spring"]
    assert human.turns[0]["texts"] == ["Three beds, rotating crops."] and human.title == "Garden plan"
    assert ("write", "/home/ada/garden.md") in {(e[2], e[3]) for e in human.evidence} and not human.automated
    assert parse("20260301_110000_cd", str(path)).automated is True
    assert set(found) == {"20260301_100000_ab", "20260301_110000_cd"}
    assert resume({"id": human.id}) == "hermes --resume 20260301_100000_ab"


def test_opencode(tmp_path):
    path = tmp_path / "opencode.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE session(id TEXT PRIMARY KEY, parent_id TEXT, directory TEXT, title TEXT, time_created INTEGER);
        CREATE TABLE message(id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT);
        CREATE TABLE part(id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, data TEXT);
    """)
    rows = [
        ("session", ("ses_1", None, "/home/ada/code/blog", "Blog RSS", 1772359200000)),
        ("session", ("ses_2", "ses_1", "/home/ada/code/blog", "subtask", 1772359300000)),
        ("message", ("msg_1", "ses_1", 1772359200000, json.dumps({"role": "user"}))),
        ("part", ("p1", "msg_1", "ses_1", json.dumps({"type": "text", "text": "add an rss feed"}))),
        ("part", ("p2", "msg_1", "ses_1", json.dumps({"type": "text", "text": "The previous request exceeded…", "synthetic": True}))),
        ("message", ("msg_2", "ses_1", 1772359260000, json.dumps({"role": "assistant"}))),
        ("part", ("p3", "msg_2", "ses_1", json.dumps({"type": "tool", "tool": "write", "state": {"input": {"filePath": "feed.xml"}}}))),
        ("part", ("p4", "msg_2", "ses_1", json.dumps({"type": "text", "text": "Feed added."}))),
    ]
    for table, values in rows:
        con.execute(f"INSERT INTO {table} VALUES ({','.join('?' * len(values))})", values)
    con.commit()
    items, parse, resume = agents.ADAPTERS["opencode"]
    assert set(items(str(path))) == {"ses_1", "ses_2"}
    sp = parse("ses_1", str(path))
    assert [t["prompt"] for t in sp.turns] == ["add an rss feed"] and sp.turns[0]["texts"] == ["Feed added."]
    assert ("write", "/home/ada/code/blog/feed.xml") in {(e[2], e[3]) for e in sp.evidence}
    assert parse("ses_2", str(path)).automated is True
    assert resume({"id": sp.id, "cwd": "/home/ada/code/blog"}) == "cd /home/ada/code/blog && opencode --session ses_1"


def test_a_codex_source_goes_through_pull_scan_and_resume(store, tmp_path):
    cfg, con = store
    root, sid = _codex(tmp_path)
    cfg.sources.append(config.Source(host="laptop", kind="codex", path=str(root)))
    assert sources.pull(log=lambda m: None) == []
    extract.scan_archive(con, log=lambda m: None)
    s = con.execute("SELECT * FROM sessions WHERE id=?", (f"codex-{sid}",)).fetchone()
    assert s["tool"] == "codex" and s["project"] == "tidepool" and s["n_turns"] == 2
    assert extract.scan_archive(con, log=lambda m: None) == 0, "unchanged sessions are not read again"
    from kifu import report
    data = report.collect(con, habits_data={})
    session = next(x for x in data["sessions"] if x["id"] == f"codex-{sid}")
    assert report.resume_command(session) == f"cd /home/ada/code/tidepool && codex resume {sid}"


def test_remote_paths_expand_home_but_stay_quoted():
    assert sources.remote_path("~/.hermes/state.db") == '"$HOME"/.hermes/state.db'
    assert sources.remote_path("/srv/my data/state.db") == "'/srv/my data/state.db'"


def test_dsh_jsonl_and_json_adapters(tmp_path):
    root = tmp_path / "dsh"
    root.mkdir()
    (root / "s-jsonl.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"role": "user", "timestamp": "2026-04-01T08:00:00Z", "cwd": "/home/ada/code/tidepool",
         "title": "DSH session", "content": "add webhook retry"},
        {"role": "assistant", "timestamp": "2026-04-01T08:05:00Z", "content": "Added retry logic.",
         "tool_calls": [{"name": "write_file", "arguments": {"path": "webhook.py"}},
                        {"name": "bash", "arguments": {"command": "git commit -m 'retry'"}}]},
    ]) + "\n")
    (root / "s-json.json").write_text(json.dumps({
        "id": "j1", "cwd": "/home/ada/code/tidepool", "title": "DSH json",
        "messages": [
            {"role": "user", "ts": 1775030400, "text": "check cache ttl"},
            {"role": "assistant", "ts": 1775030500, "text": "TTL is 5 minutes."},
        ],
    }))
    items, parse, resume = agents.ADAPTERS["dsh"]
    found = items(str(root))
    assert set(found) == {"s-jsonl", "s-json"}
    sp1 = parse("s-jsonl", found["s-jsonl"][1])
    assert sp1.tool == "dsh" and [t["prompt"] for t in sp1.turns] == ["add webhook retry"]
    assert ("write", "/home/ada/code/tidepool/webhook.py") in {(e[2], e[3]) for e in sp1.evidence}
    assert resume({"id": sp1.id, "cwd": "/home/ada/code/tidepool"}) == "cd /home/ada/code/tidepool && dsh --resume s-jsonl"
    sp2 = parse("s-json", found["s-json"][1])
    assert sp2.id == "dsh-j1" and [t["prompt"] for t in sp2.turns] == ["check cache ttl"]


def test_antigravity_adapter(tmp_path):
    conv_id = "9f045944-6193-4d00-abbb-7495a7b90916"
    logs = tmp_path / conv_id / ".system_generated" / "logs"
    logs.mkdir(parents=True)
    records = [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "created_at": "2026-12-01T03:51:55Z",
         "content": "<USER_REQUEST>\n重构认证与反重力采集\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\nnow\n</ADDITIONAL_METADATA>"},
        {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "created_at": "2026-12-01T03:52:10Z",
         "model": "gemini-4-neon-high", "input_tokens": 1000, "cache_read_tokens": 500, "output_tokens": 200,
         "content": "已完成认证模块重构。",
         "tool_calls": [
             {"name": "write_file", "args": {"Path": '"/home/ada/code/tidepool/auth.py"'}},
             {"name": "write_file", "args": {"Path": '"/home/ada/.gemini/antigravity-cli/brain/x/notes.md"'}},
             {"name": "run_command", "args": {"CommandLine": '"git commit -m \\"add auth\\""'}},
         ]},
        {"step_index": 2, "source": "SYSTEM", "type": "USER_INPUT", "created_at": "2026-12-01T03:53:00Z",
         "content": "automated system message"},
    ]
    (logs / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in records) + "\n")

    items, parse, resume = agents.ADAPTERS["antigravity"]
    found = items(str(tmp_path))
    assert set(found) == {conv_id}
    sp = parse(conv_id, found[conv_id][1])
    assert sp.id == f"antigravity-{conv_id}" and sp.tool == "antigravity"
    assert [t["prompt"] for t in sp.turns] == ["重构认证与反重力采集"]
    assert sp.turns[0]["texts"] == ["已完成认证模块重构。"]
    assert sp.cwds.most_common(1)[0][0] == "/home/ada/code/tidepool"
    ev = {(e[2], e[3]) for e in sp.evidence}
    assert ("write", "/home/ada/code/tidepool/auth.py") in ev
    assert not any(".gemini" in e[3] for e in sp.evidence), ".gemini internal files must not count as project writes"
    assert any(e[2] == "commit" for e in sp.evidence)
    assert sp.models["gemini-4-neon-high"] == 1 and sp.token_totals()[0] == [1000, 200, 500]
    assert resume({"id": sp.id}) == f"agy resume {conv_id}"


def test_skill_collector_discovers_all_agents_and_scopes_ids(tmp_path):
    import importlib.util
    import os
    script = os.path.join(os.path.dirname(os.path.dirname(__file__)), "skills", "kifu-sync", "scripts", "kifu_push.py")
    spec = importlib.util.spec_from_file_location("kifu_push", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # Gemini
    gdir = tmp_path / "gemini" / "projhash" / "chats"
    gdir.mkdir(parents=True)
    (gdir / "session-1.json").write_text(json.dumps({
        "sessionId": "g-1",
        "messages": [
            {"type": "user", "timestamp": "2026-04-02T09:00:00Z", "content": "design auth page"},
            {"type": "gemini", "timestamp": "2026-04-02T09:01:00Z", "content": "Done."},
        ],
    }))
    # DSH
    ddir = tmp_path / "dsh"
    ddir.mkdir()
    (ddir / "d-1.jsonl").write_text(json.dumps({"role": "user", "ts": "2026-04-02T10:00:00Z", "content": "ship skill"}) + "\n")
    # Antigravity (UUID stays bare)
    agy_uuid = "11111111-2222-3333-4444-555555555555"
    adir = tmp_path / "agy" / agy_uuid / ".system_generated" / "logs"
    adir.mkdir(parents=True)
    (adir / "transcript.jsonl").write_text("\n".join(json.dumps(r) for r in [
        {"type": "USER_INPUT", "source": "USER_EXPLICIT", "created_at": "2026-04-02T11:00:00Z",
         "content": "<USER_REQUEST>\n拉取反重力会话\n</USER_REQUEST>"},
        {"type": "PLANNER_RESPONSE", "created_at": "2026-04-02T11:01:00Z", "content": "已支持。",
         "tool_calls": [{"name": "edit_file", "args": {"Path": '"/home/ada/code/kifu/kifu/agents.py"'}}]},
    ]) + "\n")
    # Cline
    cdir = tmp_path / "cline"
    (cdir / "tasks" / "1775").mkdir(parents=True)
    (cdir / "tasks" / "1775" / "ui_messages.json").write_text(json.dumps([
        {"ts": 1775248402570, "type": "say", "say": "task", "text": "collect cline"},
        {"ts": 1775248404000, "type": "say", "say": "text", "text": "Working on it."},
    ]))
    # Hermes SQLite
    hdb = tmp_path / "state.db"
    hcon = sqlite3.connect(hdb)
    hcon.executescript("""
        CREATE TABLE sessions(id TEXT PRIMARY KEY, source TEXT, title TEXT, cwd TEXT, started_at REAL);
        CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, tool_calls TEXT, timestamp REAL);
        INSERT INTO sessions VALUES ('h_1', 'cli', 'Hermes chat', '/home/ada/code/kifu', 1772359200);
        INSERT INTO messages VALUES (1, 'h_1', 'user', 'sync hermes', NULL, 1772359200);
        INSERT INTO messages VALUES (2, 'h_1', 'assistant', 'Synced.', NULL, 1772359260);
    """)
    hcon.commit()
    hcon.close()

    g_items = mod._collect_gemini(str(tmp_path / "gemini"), "MacBook Pro")
    d_items = mod._collect_dsh(str(ddir), "MacBook Pro")
    a_items = mod._collect_antigravity(str(tmp_path / "agy"), "MacBook Pro")
    c_items = mod._collect_cline(str(cdir), "MacBook Pro")
    h_items = mod._collect_hermes(str(hdb), "MacBook Pro")

    assert len(g_items) == 1 and g_items[0][3]["id"] == "macbook-pro-g-1" and g_items[0][3]["tool"] == "gemini"
    assert len(d_items) == 1 and d_items[0][3]["id"] == "macbook-pro-d-1" and d_items[0][3]["tool"] == "dsh"
    assert len(a_items) == 1 and a_items[0][3]["id"] == agy_uuid and a_items[0][3]["tool"] == "antigravity"
    assert a_items[0][3]["cwd"] == "/home/ada/code/kifu"
    assert len(c_items) == 1 and c_items[0][3]["id"] == "macbook-pro-1775" and c_items[0][3]["tool"] == "cline"
    assert len(h_items) == 1 and h_items[0][3]["id"] == "macbook-pro-h_1" and h_items[0][3]["tool"] == "hermes"


def test_skill_config_priority_and_sqlite_uri_with_spaces(tmp_path, monkeypatch, capsys):
    import importlib.util
    import os
    script = os.path.join(os.path.dirname(os.path.dirname(__file__)), "skills", "kifu-sync", "scripts", "kifu_push.py")
    spec = importlib.util.spec_from_file_location("kifu_push_cfg", script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    cfg_file = str(tmp_path / "my config" / "config.json")
    for var in ("KIFU_URL", "KIFU_API_KEY", "KIFU_INGEST_KEY", "KIFU_AUTH_KEY", "KIFU_MANAGEMENT_KEY", "KIFU_AUTH_PASSWORD", "KIFU_NO_PROXY"):
        monkeypatch.delenv(var, raising=False)

    # Save persistent config via CLI subcommand.
    mod.main(["--config", cfg_file, "config", "--set-url", "http://192.0.2.10:18765/", "--set-key", "cfg-key",
              "--set-host", "win-pc", "--set-no-proxy"])
    out = json.loads(capsys.readouterr().out)
    assert out["saved"] is True and out["url"] == "http://192.0.2.10:18765"
    assert out["key_configured"] is True and out["key_source"] == "config" and out["no_proxy"] is True

    # Priority: CLI > env > config file.
    cfg = mod._load_config(cfg_file)
    assert mod._env_url(None, cfg) == "http://192.0.2.10:18765"
    assert mod._env_key(None, cfg) == "cfg-key"
    monkeypatch.setenv("KIFU_URL", "http://192.0.2.20:18765")
    monkeypatch.setenv("KIFU_API_KEY", "env-key")
    assert mod._env_url(None, cfg) == "http://192.0.2.20:18765"
    assert mod._env_key(None, cfg) == "env-key"
    assert mod._env_url("http://192.0.2.30:18765", cfg) == "http://192.0.2.30:18765"
    assert mod._env_key("cli-key", cfg) == "cli-key"

    # Clear saved config.
    mod.main(["--config", cfg_file, "config", "--clear"])
    assert json.loads(capsys.readouterr().out)["cleared"] is True and not os.path.exists(cfg_file)

    # Read-only SQLite URI works with spaces in path (critical for Windows paths).
    spaced = tmp_path / "App Data" / "state.db"
    spaced.parent.mkdir(parents=True)
    con = sqlite3.connect(spaced)
    con.execute("CREATE TABLE t(x INT)")
    con.execute("INSERT INTO t VALUES (42)")
    con.commit()
    con.close()
    ro = mod._ro_sqlite(str(spaced))
    assert ro.execute("SELECT x FROM t").fetchone()[0] == 42
    ro.close()
