"""Phase 1 regression tests: correctness fixes, SQLite lifecycle, concurrency, security & integrations."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from kifu import (
    analyze,
    api,
    auth,
    cli,
    config,
    db,
    drain,
    extract,
    hooks,
    mcp,
    notes,
    reclassify,
    redact,
    rules,
    verify,
)


def test_db_user_version_migrates_once_and_managed_closes(tmp_path):
    db_file = str(tmp_path / "once.db")
    with db.managed(db_file) as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"notes", "noted", "rule_runs", "session_marks", "settings"} <= tables
    # Connection must be closed after exiting db.managed()
    with pytest.raises(sqlite3.ProgrammingError):
        con.execute("SELECT 1")


def test_chunked_session_move_indices_not_double_offset(store, monkeypatch):
    cfg, con = store
    sid = "chunked-test-session"
    con.execute(
        """INSERT OR REPLACE INTO sessions(id, path, project, cwd, started, ended, title, n_prompts, n_turns,
           n_tool_calls, n_subagents, n_compactions, bytes, automated, digest_hash, host, tool)
           VALUES (?, '/tmp/chunked.jsonl', 'tidepool', '/home/ada/code/tidepool',
                   '2026-06-01T10:00:00Z', '2026-06-01T11:00:00Z', 'Chunked session', 3, 3, 0, 0, 0, 1000, 0, 'dig1', 'laptop', 'claude')""",
        (sid,),
    )
    con.execute("DELETE FROM moves WHERE session_id=?", (sid,))
    # Force two chunks by making CHUNK_CHARS small
    monkeypatch.setattr(analyze, "CHUNK_CHARS", 180)
    for idx, ts, text in (
        (0, "2026-06-01T10:00:00Z", "First move text " + "a" * 80),
        (1, "2026-06-01T10:20:00Z", "Second move text " + "b" * 80),
        (2, "2026-06-01T10:45:00Z", "Third move text " + "c" * 80),
    ):
        con.execute(
            """INSERT INTO moves(session_id, first_idx, last_idx, ts_first, ts_last, prompts, reply_tail,
               n_writes, n_commits, text_hash) VALUES (?,?,?,?,?,?,?,0,0,?)""",
            (sid, idx, idx, ts, ts, text, "ok", f"h{idx}"),
        )
    con.commit()

    calls = []

    def fake_backend(_sys, user, _schema=None):
        calls.append(user)
        if "[M3 " in user:
            return {
                "session_gist": "part 2",
                "threads": [{
                    "title": "Chunk two idea",
                    "kind": "feature",
                    "summary": "Started on move 2 and continued on move 3.",
                    "status": "started",
                    "first_move": 2,
                    "last_move": 3,
                    "quote": "Second move text",
                    "loose_ends": ["finish M3"],
                    "next_step": "test M3",
                    "keywords": ["chunk"],
                }],
            }
        return {"session_gist": "part 1", "threads": []}

    monkeypatch.setitem(analyze.BACKENDS, "fixture", fake_backend)
    _, n_threads, _ = analyze.analyze_session(lambda: db.connect(cfg.db_path), sid, "fixture")
    assert len(calls) >= 2 and n_threads == 1
    row = con.execute("SELECT first_turn, last_turn, first_ts, last_ts FROM threads WHERE session_id=?", (sid,)).fetchone()
    assert (row["first_turn"], row["last_turn"]) == (1, 2)
    assert (row["first_ts"], row["last_ts"]) == ("2026-06-01T10:20:00Z", "2026-06-01T10:45:00Z")


def test_digest_hash_detects_reply_changes_and_aligns_unchanged(tmp_path):
    db_path = str(tmp_path / "dig.db")
    cfg = config.Config(data_dir=str(tmp_path), backend="fixture", demo=True)
    config.set_current(cfg)
    with db.managed(db_path) as con:
        sp = extract.SessionParse("s-dig", "/tmp/s-dig.jsonl")
        sp.tool = "dsh"
        sp.started = sp.ended = "2026-06-01T12:00:00Z"
        sp.turns = [{"idx": 0, "ts": sp.started, "ended": sp.ended, "uuid": "s-dig-1",
                     "prompt": "build parser", "texts": ["initial draft"], "n_tools": 0, "files": []}]
        extract.store(con, sp, n_subagents=0, size=100, mtime=1.0, host="local")
        con.commit()

        # Simulate legacy pre-upgrade digest_hash with identical stored turns
        legacy_digest = "legacy0000000000"
        old_ana_key = analyze.cache_key(legacy_digest, "fixture")
        old_note_key = notes._key(legacy_digest)
        con.execute("UPDATE sessions SET digest_hash=? WHERE id='s-dig'", (legacy_digest,))
        con.execute("INSERT OR REPLACE INTO analyzed VALUES ('s-dig', ?, 'fixture', 1)", (old_ana_key,))
        con.execute("INSERT OR REPLACE INTO noted VALUES ('s-dig', ?, 0)", (old_note_key,))
        con.commit()

        # Re-storing identical turns upgrades digest_hash AND keeps analyzed/noted aligned
        extract.store(con, sp, n_subagents=0, size=100, mtime=2.0, host="local")
        con.commit()
        upgraded = con.execute("SELECT digest_hash FROM sessions WHERE id='s-dig'").fetchone()[0]
        assert upgraded != legacy_digest
        ana_hash = con.execute("SELECT digest_hash FROM analyzed WHERE session_id='s-dig'").fetchone()[0]
        assert ana_hash == analyze.cache_key(upgraded, "fixture")
        noted_hash = con.execute("SELECT digest_hash FROM noted WHERE session_id='s-dig'").fetchone()[0]
        assert noted_hash == notes._key(upgraded)

        # Updating reply content (same positional uuid & len(texts)==1) MUST change digest_hash and invalidate analysis
        sp.turns[0]["texts"] = ["updated final implementation"]
        extract.store(con, sp, n_subagents=0, size=120, mtime=3.0, host="local")
        con.commit()
        changed = con.execute("SELECT digest_hash FROM sessions WHERE id='s-dig'").fetchone()[0]
        assert changed != upgraded
        ana_after = con.execute("SELECT digest_hash FROM analyzed WHERE session_id='s-dig'").fetchone()[0]
        assert ana_after != analyze.cache_key(changed, "fixture")


def test_openai_direct_env_key_fenced_json_and_cli_config_masking(store, monkeypatch, capsys):
    cfg, _ = store
    cfg.openai_api_key_env = ""
    cfg.openai_api_key = ""
    cfg.embed_api_key = "super-secret-embed-key"
    monkeypatch.setenv("KIFU_OPENAI_API_KEY", "sk-direct-env-test-key-12345")
    captured_headers = {}

    def fake_post(url, **kwargs):
        captured_headers.update(kwargs.get("headers") or {})
        fenced = '```json\n{"session_gist": "ok", "threads": []}\n```'
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"finish_reason": "stop", "message": {"content": fenced}}]})

    monkeypatch.setattr(httpx, "post", fake_post)
    out = analyze.call_openai("sys", "usr")
    assert out == {"session_gist": "ok", "threads": []}
    assert captured_headers.get("Authorization") == "Bearer sk-direct-env-test-key-12345"

    cfg.openai_api_key = "sk-literal-secret"
    cli.main(["config"])
    printed = capsys.readouterr().out
    assert "super-secret-embed-key" not in printed
    assert "sk-literal-secret" not in printed
    assert '"***"' in printed


def test_chinese_rules_empty_reclassify_non_llm_backends_and_redact_notes(store):
    cfg, con = store
    assert rules.CUE.search("不要每次都重新生成整个配置文件")
    assert rules.CUE.search("请记住所有文件路径必须做成可点击链接")
    assert rules.CUE.search("跟你说过很多次了，别再用旧字段")

    # Empty low-weight tools should not produce invalid SQL `IN ()`
    old_weights = dict(cfg.tool_weights)
    try:
        cfg.tool_weights = {"hermes": 1.0}
        assert reclassify.reclassify(con, log=lambda _m: None) == 0
    finally:
        cfg.tool_weights = old_weights

    # Non-LLM backends ("agent" / "none") skip cleanly without KeyError
    assert analyze.analyze(lambda: db.connect(cfg.db_path), backend="agent", log=lambda _m: None) == 0
    assert notes.take(lambda: db.connect(cfg.db_path), backend="agent", log=lambda _m: None) == 0
    assert rules.suggest(con, backend="agent", refresh=True, log=lambda _m: None)["cached"] is False
    assert reclassify.reclassify(con, backend="none", log=lambda _m: None) == 0
    assert verify.verify(lambda: db.connect(cfg.db_path), backend="agent", log=lambda _m: None)["checked"] == 0

    # scrub_database covers notes and rule_runs
    con.execute("INSERT INTO notes(session_id, turn_idx, ts, kind, text, because, quote) VALUES (?,?,?,?,?,?,?)",
                ("s1", 0, "2026-06-01T00:00:00Z", "decision", "Use key sk-ant-api03-abcdefghijklmnopqrstuvwx", "", ""))
    con.execute("INSERT OR REPLACE INTO rule_runs VALUES (?,?,?)",
                ("rk1", "2026-06-01T00:00:00Z", '{"rules":[{"why":"token ghp_1234567890abcdefghijklmnopqrstuvwxyzABCD"}]}'))
    con.commit()
    changed = redact.scrub_database(con, log=lambda _m: None)
    assert changed >= 2
    note_txt = con.execute("SELECT text FROM notes WHERE session_id='s1'").fetchone()[0]
    rule_txt = con.execute("SELECT result FROM rule_runs WHERE input_hash='rk1'").fetchone()[0]
    assert "[redacted:anthropic-key]" in note_txt
    assert "[redacted:github-token]" in rule_txt


def test_security_headers_rate_limit_cookie_revocation_and_blame_boundary(store, monkeypatch):
    monkeypatch.setenv("KIFU_AUTH_KEY", "phase1-test-mgmt-key")
    auth.reset_rate_limits()
    try:
        with TestClient(api.app, base_url="http://127.0.0.1:8765") as c:
            # Security headers present even on public endpoints and 421 rejections
            r_pub = c.get("/api/health")
            assert r_pub.status_code == 200
            assert r_pub.headers["x-content-type-options"] == "nosniff"
            assert r_pub.headers["x-frame-options"] == "DENY"
            assert "frame-ancestors 'none'" in r_pub.headers["content-security-policy"]

            # Malformed IPv6 Host header rejected cleanly
            assert c.get("/api/health", headers={"Host": "[::1"}).status_code == 421

            # 12 unauthenticated calls WITHOUT credentials do NOT trigger 429 lockout
            for _ in range(12):
                assert c.get("/api/stats").status_code == 401
            # Login over X-Forwarded-Proto: https sets Secure cookie
            login_https = c.post("/api/auth/login", json={"key": "phase1-test-mgmt-key", "remember": True},
                                 headers={"X-Forwarded-Proto": "https"})
            assert login_https.status_code == 200
            set_cookie = login_https.headers.get("set-cookie", "").lower()
            assert "httponly" in set_cookie and "secure" in set_cookie

            # Login over plain HTTP loopback sets HttpOnly (non-Secure) cookie usable on http://127.0.0.1
            login = c.post("/api/auth/login", json={"key": "phase1-test-mgmt-key", "remember": True})
            assert login.status_code == 200
            assert "secure" not in login.headers.get("set-cookie", "").lower()
            session_tok = login.cookies.get(auth.SESSION_COOKIE)
            assert session_tok

            # Malformed nested ingest payload returns 422 (not 500), oversized Content-Length returns 413
            bad_ingest = c.post("/api/ingest/links", json={"consolidations": ["not-a-dict"]})
            assert bad_ingest.status_code == 422
            too_big = c.post("/api/ingest/sessions", content=b"{}",
                             headers={"content-type": "application/json", "content-length": str(api.MAX_INGEST_BYTES + 1)})
            assert too_big.status_code == 413

            # /api/blame refuses paths outside project_roots / session cwds when auth is active
            assert c.get("/api/blame", params={"file": "/etc/hosts"}).status_code == 403

            # Logout revokes the issued token immediately even if replayed manually
            assert c.post("/api/auth/logout").status_code == 200
            replayed = c.get("/api/stats", cookies={auth.SESSION_COOKIE: session_tok})
            assert replayed.status_code == 401

            # 10 failed Bearer attempts from a forwarded IP trigger 429 rate limit for that IP only
            bad_headers = {"Authorization": "Bearer wrong-secret", "X-Forwarded-For": "203.0.113.77"}
            for _ in range(10):
                assert c.get("/api/stats", headers=bad_headers).status_code == 401
            assert c.get("/api/stats", headers=bad_headers).status_code == 429
            # Another client IP behind the same reverse proxy is NOT locked out
            ok_other = c.get("/api/stats", headers={
                "Authorization": "Bearer phase1-test-mgmt-key",
                "X-Forwarded-For": "203.0.113.88",
            })
            assert ok_other.status_code == 200
    finally:
        auth.reset_rate_limits()


def test_job_cancel_and_concurrent_payload_json_safety(store, monkeypatch):
    # Concurrent payload_json() and _invalidate() must never raise KeyError
    errors = []

    def reader():
        for _ in range(15):
            try:
                raw = api.payload_json()
                assert isinstance(raw, bytes) and len(raw) > 10
            except Exception as exc:
                errors.append(exc)

    def invalidator():
        for _ in range(15):
            api._invalidate()
            time.sleep(0.002)

    t1 = threading.Thread(target=reader)
    t2 = threading.Thread(target=invalidator)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert not errors

    # Job cancel endpoint marks running job cancelled and calls terminate
    terminated = []

    class DummyProc:
        def terminate(self):
            terminated.append(True)

    jid = "canceltest01"
    with api._jobs_lock:
        api._jobs[jid] = {
            "id": jid, "kind": "pull", "status": "running", "log": [],
            "started": "2026-06-01T00:00:00Z", "finished": None, "exit_code": None,
            "_proc": DummyProc(),
        }
    try:
        with TestClient(api.app, base_url="http://127.0.0.1:8765") as c:
            res = c.post(f"/api/jobs/{jid}/cancel")
            assert res.status_code == 200 and res.json()["status"] == "cancelling"
            assert terminated == [True]
    finally:
        with api._jobs_lock:
            api._jobs.pop(jid, None)


def test_cli_hook_flag_mcp_validation_queue_lock_and_hermes_auth(store, tmp_path, monkeypatch):
    cfg, _ = store
    # 1. `kifu --config <file> hook unknown-event` dispatches cleanly without KeyError
    cfg_file = tmp_path / "c.toml"
    cfg_file.write_text(f'data_dir = "{cfg.data_dir}"\n', encoding="utf-8")
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("{}"))
    with pytest.raises(SystemExit) as ex:
        cli.main(["--config", str(cfg_file), "hook", "session-start"])
    assert ex.value.code == 0

    # 2. MCP kifu_mark validates state enum
    err_resp = mcp.handle({
        "jsonrpc": "2.0", "id": 99, "method": "tools/call",
        "params": {"name": "kifu_mark", "arguments": {"anchor": "nope", "state": "invalid-state"}},
    })
    assert err_resp["result"]["isError"] is True
    assert "invalid mark state" in err_resp["result"]["content"][0]["text"]

    # 3. hooks.session_end + drain._consume preserve concurrent entries safely
    qpath = Path(hooks.queue_path())
    qpath.unlink(missing_ok=True)
    monkeypatch.setattr(hooks, "_post", lambda *_a, **_k: {})
    hooks.session_end({"session_id": "q1", "transcript_path": "/a.jsonl", "reason": "exit"})
    hooks.session_end({"session_id": "q2", "transcript_path": "/b.jsonl", "reason": "exit"})
    assert drain.pending() == 2
    drain._consume(1)
    assert drain.pending() == 1
    remaining = json.loads(qpath.read_text(encoding="utf-8").strip())
    assert remaining["session_id"] == "q2"
    qpath.unlink(missing_ok=True)

    # 4. Hermes kifu_client sends Authorization: Bearer when KIFU_AUTH_KEY is set
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "hermes_kifu_client_test",
        Path(__file__).resolve().parent.parent / "hermes-plugin" / "kifu_client.py",
    )
    hc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(hc)  # type: ignore[union-attr]
    monkeypatch.setenv("KIFU_AUTH_KEY", "hermes-secret-token")
    assert hc.api_key() == "hermes-secret-token"
