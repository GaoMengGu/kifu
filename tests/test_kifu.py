import datetime as dt
import json
import os
import sqlite3
import subprocess

import pytest

from kifu import analyze, db, embed, extract, habits, link, marks, report, verify
from kifu.embed import is_continuation


def one(con, sql, *params):
    return con.execute(sql, params).fetchone()[0]


# ---- scan --------------------------------------------------------------------------------------------------

def test_scan_reads_every_session_with_its_host_and_project(store):
    cfg, con = store
    assert one(con, "SELECT COUNT(*) FROM sessions") == len(__import__("kifu.demo").demo.SESSIONS)
    assert {r[0] for r in con.execute("SELECT DISTINCT host FROM sessions")} == {"laptop", "studio"}
    assert {r[0] for r in con.execute("SELECT DISTINCT project FROM sessions")} == {
        "tidepool", "sensor-hub", "inkwell", "chess-lab", "dotfiles"}


def test_evidence_counts_writes_commits_and_subagent_work(store):
    _, con = store
    kinds = dict(con.execute("SELECT kind, COUNT(*) FROM evidence GROUP BY kind").fetchall())
    assert kinds["commit"] == 18 and kinds["write"] >= 20
    assert one(con, "SELECT COUNT(*) FROM evidence WHERE source='subagent' AND turn_idx IS NULL") == 1


def test_question_dialogs_record_outcome_and_whether_the_recommendation_was_taken(store):
    _, con = store
    outcomes = [json.loads(v) for (v,) in con.execute("SELECT value FROM evidence WHERE kind='ask'")]
    assert sorted(o["outcome"] for o in outcomes) == ["answered", "answered", "dismissed"]
    picks = sorted(p["pick"] for o in outcomes for p in o.get("picks", []))
    assert picks == ["option", "recommended"]


def test_a_turn_ends_before_autonomous_work_resumes_hours_later(store):
    _, con = store
    started, ended = con.execute("SELECT ts, ended FROM turns WHERE prompt='yes run it'").fetchone()
    minutes = extract._minutes(started, ended)
    assert minutes < 60, "the overnight gauntlet must not count as one focused turn"


def test_project_names_are_the_same_on_every_machine():
    roots = ["~/code"]
    assert extract.project_name("/home/ada/code/tidepool", roots) == "tidepool"
    assert extract.project_name("/Users/ada/code/tidepool/web", roots) == "tidepool/web"
    assert extract.project_name("/home/ada", roots) == "~"
    assert extract.project_name("/srv/app", roots) == "/srv/app"


def test_rescan_skips_unchanged_files(store):
    cfg, con = store
    src = cfg.source_list()[0]
    root = os.path.expanduser(src.path)
    extract.scan(con, root, host=src.host, log=lambda m: None)       # the copied store has new paths
    assert extract.scan(con, root, host=src.host, log=lambda m: None) == 0


def test_a_forked_session_keeps_its_copied_turns_in_the_original(store):
    cfg, con = store
    src = cfg.source_list()[0]
    root = os.path.expanduser(src.path)
    original = next(p for p, _ in extract.discover(root).values())
    fork = os.path.join(os.path.dirname(original), "00000000-0000-4000-8000-00000000f0f0.jsonl")
    lines = open(original).read().splitlines()
    with open(fork, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    extract.scan(con, root, host=src.host, log=lambda m: None)
    assert one(con, "SELECT COUNT(*) FROM links WHERE kind='fork'") == 1
    assert one(con, "SELECT COUNT(*) FROM turns WHERE session_id=? AND dup_of IS NOT NULL",
               "00000000-0000-4000-8000-00000000f0f0") > 0


# ---- moves -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("prompt, expected", [
    ("go on", True), ("OK", True), ("a", True), ("2", True), ("sounds good, do it", True),
    ("fixed ip then", True), ("do we have seki?", False), ("results?", False),
    ("could it work offline on the beach? there is no signal down there", False),
])
def test_continuations(store, prompt, expected):
    assert is_continuation(prompt) is expected


def test_configured_confirmations_extend_the_defaults(store):
    cfg, _ = store
    cfg.confirmations = ["auf geht's"]
    embed._confirm_re = None
    assert is_continuation("auf geht's")


def test_moves_skip_claude_code_commands_and_fold_confirmations(store):
    _, con = store
    assert one(con, "SELECT COUNT(*) FROM moves WHERE prompts LIKE '/model%'") == 0
    folded = one(con, "SELECT prompts FROM moves WHERE prompts LIKE 'the NOAA endpoint wants a key%'")
    assert "• go on" in folded


# ---- analyze -----------------------------------------------------------------------------------------------

def test_analysis_is_cached_per_session(store):
    cfg, con = store
    calls = []
    original = analyze.fixture

    def counting(*a):
        calls.append(1)
        return original(*a)

    analyze.fixture = counting
    analyze.analyze(lambda: db.connect(cfg.db_path), backend="fixture", workers=1, log=lambda m: None)
    assert calls == []
    con.execute("UPDATE sessions SET digest_hash='changed' WHERE id=(SELECT id FROM sessions LIMIT 1)")
    con.commit()
    analyze.analyze(lambda: db.connect(cfg.db_path), backend="fixture", workers=1, log=lambda m: None)
    assert len(calls) == 1


def test_prompts_name_the_configured_user(store):
    cfg, _ = store
    assert "between Ada and an AI coding assistant" in analyze.system_prompt()
    assert "Ada" in analyze.system_prompt(link.LINE_SYSTEM)


def test_output_language_and_chinese_notes(store):
    from kifu import notes
    cfg, _ = store
    old_key = analyze.cache_key("same-session", "fixture")
    cfg.language = "简体中文"
    assert analyze.cache_key("same-session", "fixture") != old_key
    for template in (analyze.SYSTEM, link.LINE_SYSTEM, notes.SYSTEM, verify.JUDGE_SYSTEM):
        prompt = analyze.system_prompt(template)
        assert "简体中文" in prompt and "JSON keys" in prompt
    assert notes.DECISION.search("这里决定采用 SQLite，因为维护简单。")
    assert notes.PROMISE.search("这次先跳过，下次补上导出功能。")


@pytest.mark.parametrize("model", ["gpt-6.1-sol", "openai/o3", "qwen3"])
def test_openai_backend_uses_compatible_parameters(store, monkeypatch, model):
    import httpx
    cfg, _ = store
    cfg.openai_model = model
    sent = []

    def post(url, **kwargs):
        sent.append(kwargs["json"])
        return httpx.Response(200, request=httpx.Request("POST", url),
                              json={"choices": [{"message": {"content": '{"session_gist": "test", "threads": []}'}}]})

    monkeypatch.setattr(httpx, "post", post)
    assert analyze.call_openai("system", "user") == {"session_gist": "test", "threads": []}
    body, = sent
    assert json.dumps(analyze.THREAD_SCHEMA, ensure_ascii=False) in body["messages"][0]["content"]
    if model == "qwen3":
        assert body["max_tokens"] == 6000 and "chat_template_kwargs" in body
    else:
        assert body["max_completion_tokens"] == 6000
        assert not {"max_tokens", "temperature", "chat_template_kwargs"} & body.keys()


@pytest.mark.parametrize("content, finish_reason, error", [
    ('[]', 'stop', 'object'),
    ('{"session_gist":"test","threads":[{"title":"incomplete"}]}', 'stop', 'missing'),
    ('{"session_gist":"test","threads":[]}', 'length', 'truncated'),
    ('{"session_gist":"test","threads":[{"title":', 'stop', 'JSON'),
])
def test_openai_rejects_bad_model_output_before_writing(store, monkeypatch, content, finish_reason, error):
    import httpx

    def post(url, **kwargs):
        return httpx.Response(200, request=httpx.Request("POST", url), json={"choices": [{
            "finish_reason": finish_reason, "message": {"content": content}}]})

    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(ValueError, match=error):
        analyze.call_openai("system", "user")


def test_failed_analysis_rolls_back_and_releases_database_lock(store, monkeypatch):
    cfg, con = store
    sid = one(con, "SELECT session_id FROM threads LIMIT 1")
    before = [tuple(r) for r in con.execute("SELECT * FROM threads WHERE session_id=?", (sid,))]
    con.execute("DELETE FROM analyzed WHERE session_id=?", (sid,))
    con.commit()
    broken = {"title": "incomplete", "summary": "missing keywords", "kind": "feature", "status": "proposed",
              "first_move": 1, "last_move": 1, "quote": "test", "next_step": "test", "loose_ends": []}
    monkeypatch.setitem(analyze.BACKENDS, "fixture", lambda *args: {"threads": [broken]})
    with pytest.raises(KeyError) as failure:
        analyze.analyze_session(lambda: db.connect(cfg.db_path), sid, "fixture")
    assert failure.value.args == ("keywords",)
    probe = sqlite3.connect(cfg.db_path, timeout=0.05)
    try:
        probe.execute("UPDATE sessions SET title=title WHERE id=?", (sid,))
        probe.commit()
    finally:
        probe.close()
    assert [tuple(r) for r in con.execute("SELECT * FROM threads WHERE session_id=?", (sid,))] == before
    assert not con.execute("SELECT 1 FROM analyzed WHERE session_id=?", (sid,)).fetchone()


def test_run_publishes_successes_before_reporting_failed_sessions(store, monkeypatch):
    from types import SimpleNamespace

    from kifu import cli, notes, sources
    _, con = store
    monkeypatch.setattr(sources, "pull", lambda: [])
    monkeypatch.setattr(extract, "scan_archive", lambda con: None)
    monkeypatch.setattr(cli, "cmd_embed", lambda *args: None)
    monkeypatch.setattr(analyze, "analyze", lambda *args, **kwargs: 1)
    monkeypatch.setattr(notes, "take", lambda *args, **kwargs: pytest.fail("must not proceed after failed analysis"))
    published = []
    monkeypatch.setattr(link, "build_lines", lambda *args, **kwargs: published.append(True))
    with pytest.raises(SystemExit, match="sessions failed"):
        cli.cmd_run(SimpleNamespace(db=None, backend="fixture", workers=1), con)
    assert published == [True], "successful threads must reach the report even when another session fails"


@pytest.mark.parametrize("first_failure", ["truncated", "502", "reasoning_502"])
def test_openai_retries_transient_failure_with_a_bounded_budget(store, monkeypatch, first_failure):
    import httpx

    sent = []
    pauses = []

    def post(url, **kwargs):
        sent.append(dict(kwargs["json"]))
        request = httpx.Request("POST", url)
        if len(sent) == 1:
            if first_failure == "502":
                return httpx.Response(502, request=request)
            if first_failure == "reasoning_502":
                return httpx.Response(502, request=request, json={"error": {"message":
                    "empty reply: whole output spent on reasoning; raise max_tokens"}})
            return httpx.Response(200, request=request, json={"choices": [{
                "finish_reason": "length", "message": {"content": "{broken"}}]})
        return httpx.Response(200, request=request, json={"choices": [{
            "finish_reason": "stop", "message": {"content": '{"session_gist":"test","threads":[]}'}}]})

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(analyze.time, "sleep", pauses.append)
    assert analyze.call_openai("system", "user")["threads"] == []
    assert len(sent) == 2
    if first_failure in {"truncated", "reasoning_502"}:
        assert sent[1]["max_tokens"] > sent[0]["max_tokens"]
    else:
        assert sent[1]["max_tokens"] == sent[0]["max_tokens"]
        assert pauses


@pytest.mark.parametrize("status", [401, 429, 502])
def test_openai_retry_limit_and_auth_failures(store, monkeypatch, status):
    import httpx

    calls = []

    def post(url, **kwargs):
        calls.append(True)
        return httpx.Response(status, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(analyze.time, "sleep", lambda _: None)
    with pytest.raises(httpx.HTTPStatusError):
        analyze.call_openai("system", "user")
    assert len(calls) == (1 if status == 401 else 2)


# ---- link --------------------------------------------------------------------------------------------------

def test_an_idea_is_followed_across_sessions(store):
    _, con = store
    row = con.execute("SELECT n_sessions, status, loose_ends FROM lines WHERE title='Offline mode for tidepool'").fetchone()
    assert row["n_sessions"] == 2 and row["status"] == "started"
    assert json.loads(row["loose_ends"]) == ["Banner when cached predictions are older than a week"]


def test_only_open_ideas_score(store):
    _, con = store
    assert one(con, "SELECT COUNT(*) FROM lines WHERE score > 0 AND status IN ('shipped','dropped','answered')") == 0
    top = con.execute("SELECT title FROM lines ORDER BY score DESC LIMIT 1").fetchone()[0]
    assert top == "Weekend low-tide push alerts"


def test_marks_survive_a_relink(store):
    cfg, con = store
    anchor = one(con, "SELECT anchor FROM lines WHERE title='Weekend low-tide push alerts'")
    marks.set_mark(con, anchor, "dismissed")
    con.execute("UPDATE lines SET verdict='x'")      # anything; the rebuild replaces lines
    link.build_lines(con, backend="fixture", workers=1, log=lambda m: None)
    data = report.collect(con, habits_data={})
    line = next(l for l in data["lines"] if l["title"] == "Weekend low-tide push alerts")
    assert line["mark"]["state"] == "dismissed"


# ---- habits ------------------------------------------------------------------------------------------------

def test_habits_summary(store):
    _, con = store
    h = habits.compute(con)
    s = h["summary"]
    assert s["questions_asked"] > 0
    assert s["recommendation_offered"] == 2 and s["recommendation_taken"] == 1
    assert s["dialogs_dismissed_pct"] == 33
    assert h["timezone"] == "Europe/Lisbon"
    assert sum(sum(row) for row in h["rhythm"]["grid"]) == h["n_prompts"]


# ---- api ---------------------------------------------------------------------------------------------------

@pytest.fixture
def client(store, monkeypatch):
    from fastapi.testclient import TestClient

    from kifu import api
    started = []
    # Endpoints that start jobs record the request instead of spawning `kifu …` processes.
    monkeypatch.setattr(api, "_start", lambda kind, **_kw: started.append(kind) or {"id": f"job{len(started)}", "kind": kind,
                                                                                    "status": "running", "started": "now"})
    c = TestClient(api.app, base_url="http://127.0.0.1:8765")
    c.started = started
    return c


def test_password_protects_reads_writes_and_keeps_origin_checks(client, monkeypatch):
    from kifu import auth
    auth.reset_rate_limits()
    # Legacy KIFU_AUTH_PASSWORD is no longer supported.
    monkeypatch.setenv("KIFU_AUTH_PASSWORD", "ignored-legacy-password")
    assert auth.auth_required() is False
    monkeypatch.delenv("KIFU_AUTH_PASSWORD", raising=False)
    monkeypatch.setenv("KIFU_AUTH_KEY", "local-test-password")
    monkeypatch.setenv("KIFU_AUTH_USER", "kifu")
    # The SPA shell and auth bootstrap stay public so the browser renders the key login screen (no Basic popup).
    assert client.get("/").status_code == 200
    assert client.get("/api/auth/status").json() == {"auth_required": True, "authenticated": False, "mode": "key"}
    response = client.get("/api/report")
    assert response.status_code == 401 and "www-authenticate" not in response.headers
    assert client.get("/api/report", headers={"authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/report", auth=("kifu", "wrong")).status_code == 401
    assert client.get("/api/report", headers={"authorization": "Basic broken"}).status_code == 401

    # Bearer, X-Management-Key, login cookie, and legacy Basic all work.
    assert client.get("/api/report", headers={"authorization": "Bearer local-test-password"}).status_code == 200
    assert client.get("/api/report", headers={"x-management-key": "local-test-password"}).status_code == 200
    assert client.get("/api/report", auth=("kifu", "local-test-password")).status_code == 200

    # Login sets HttpOnly signed session cookie; logout clears it.
    assert client.post("/api/auth/login", json={"key": "wrong"}).status_code == 401
    login = client.post("/api/auth/login", json={"key": "local-test-password", "remember": True})
    assert login.status_code == 200 and auth.SESSION_COOKIE in login.cookies
    assert client.get("/api/auth/status").json()["authenticated"] is True
    assert client.get("/api/report").status_code == 200
    assert client.post("/api/jobs", json={"kind": "pull"},
                       headers={"origin": "https://evil.example"}).status_code == 403
    assert not client.started
    assert client.post("/api/auth/logout").status_code == 200
    assert client.get("/api/report").status_code == 401


def test_separate_ingest_key_only_authorizes_ingest_routes(client, monkeypatch):
    from kifu import auth
    auth.reset_rate_limits()
    monkeypatch.setenv("KIFU_AUTH_KEY", "admin-secret-key")
    monkeypatch.setenv("KIFU_INGEST_KEY", "agent-push-only-key")
    assert client.get("/api/report", headers={"authorization": "Bearer agent-push-only-key"}).status_code == 401
    assert client.get("/api/ingest/status", headers={"authorization": "Bearer agent-push-only-key"}).status_code == 200
    assert client.get("/api/ingest/status", headers={"authorization": "Bearer admin-secret-key"}).status_code == 200


def test_agent_ingest_distill_and_bundle_work_without_server_llm(client, store):
    cfg, con = store
    cfg.backend = "agent"
    # 1. Push a DSH session with a secret that must be redacted before storage.
    push = client.post("/api/ingest/sessions", json={
        "tool": "dsh",
        "host": "macbook",
        "sessions": [{
            "id": "dsh-sess-001",
            "cwd": "/home/ada/code/tidepool",
            "title": "DSH 重构讨论",
            "turns": [{
                "ts": "2026-03-10T10:00:00Z",
                "ended": "2026-03-10T10:15:00Z",
                "prompt": "帮我设计一个 DSH 推送插件，测试密钥 OPENWEATHER_API_KEY=4b7e9c2d8f1a6e3b",
                "reply": "已规划好通过 HTTP Skill 接口提交会话与提炼结果，测试部分稍后补齐。",
                "files": ["/home/ada/code/tidepool/dsh_plugin.py"],
            }],
        }],
    })
    assert push.status_code == 200
    body = push.json()
    assert body["ingested"] == 1 and body["session_ids"] == ["dsh-sess-001"]
    assert body["embed_error"] is None
    assert one(con, "SELECT COUNT(*) FROM turns WHERE prompt LIKE '%4b7e9c2d8f1a6e3b%'") == 0

    # 2. Pull pending session digest for external Agent distillation.
    pending = client.get("/api/ingest/pending", params={"tool": "dsh"}).json()
    assert pending["total_pending"] >= 1
    assert any(s["session_id"] == "dsh-sess-001" for s in pending["sessions"])

    # 3. Submit Agent-distilled threads + decisions + promises -> embeds threads & rebuilds lines without LLM API.
    ana = client.post("/api/ingest/analysis", json={
        "analyzer": "agent:dsh",
        "analyses": [{
            "session_id": "dsh-sess-001",
            "threads": [{
                "title": "DSH 会话推送插件",
                "kind": "feature",
                "status": "started",
                "summary": "通过 Skill 将 DSH 会话直接推送到 Kifu 并由 Agent 自主提炼。",
                "first_move": 1,
                "last_move": 1,
                "quote": "帮我设计一个 DSH 推送插件",
                "loose_ends": ["补齐推送插件的集成测试"],
                "next_step": "编写 kifu_push.py 测试",
                "keywords": ["dsh", "skill", "ingest"],
            }],
            "decisions": [{"text": "使用零依赖 Python 脚本推送", "because": "可在任意 Agent 沙箱中直接运行", "quote": "通过 HTTP Skill 接口"}],
            "promises": [{"text": "补充测试代码", "because": "当前先完成接口", "quote": "测试部分稍后补齐"}],
        }],
    })
    assert ana.status_code == 200
    assert ana.json()["linked"] is True and ana.json()["threads_embedded"] == 1

    # Verify it appears on the web API immediately and is no longer pending.
    lines_res = client.get("/api/lines", params={"q": "DSH", "tool": "dsh"}).json()
    assert lines_res["total"] == 1 and lines_res["items"][0]["title"] == "DSH 会话推送插件"
    assert client.get("/api/ingest/pending", params={"session_id": "dsh-sess-001"}).json()["total_pending"] == 0
    # Server LLM analyze also treats agent-analyzed sessions as cached.
    sid, n, status = analyze.analyze_session(lambda: db.connect(cfg.db_path), "dsh-sess-001", "fixture")
    assert status == "cached"

    # 4. One-shot bundle push from Gemini CLI.
    bundle = client.post("/api/ingest/bundle", json={
        "tool": "gemini",
        "host": "workstation",
        "sessions": [{
            "id": "gem-002",
            "project": "kifu-skill",
            "title": "Gemini 自主提炼体验",
            "turns": [{"ts": "2026-03-11T12:00:00Z", "prompt": "自动整理今天的思路", "reply": "已整理完成"}],
            "threads": [{
                "title": "Gemini 自动整理思路",
                "kind": "idea",
                "status": "proposed",
                "summary": "让 Gemini CLI 在会话结束后自动调用 kifu-sync。",
                "loose_ends": ["配置 Gemini 结束钩子"],
                "keywords": ["gemini", "skill"],
            }],
        }],
    })
    assert bundle.status_code == 200
    assert bundle.json()["sessions"]["ingested"] == 1 and bundle.json()["analysis"]["linked"] is True
    assert client.get("/api/lines", params={"tool": "gemini", "q": "Gemini"}).json()["total"] == 1


def test_embeddings_probe_endpoint(client):
    res = client.post("/api/embeddings/test")
    assert res.status_code == 200
    assert res.json()["ok"] is True and res.json()["dimensions"] > 0


def test_multidevice_claude_uuid_dedup_and_windows_project_paths(client, store):
    _, con = store
    assert extract.project_name(r"C:\Users\Ada\code\tidepool\web", roots=["~/code"]) == "tidepool/web"
    assert extract.project_name(r"C:\Users\Ada", roots=["~/code"]) == "~"

    existing_sid = one(con, "SELECT id FROM sessions WHERE automated=0 AND COALESCE(tool, 'claude')='claude' LIMIT 1")
    before_count = one(con, "SELECT COUNT(*) FROM sessions")
    # Pushing the same Claude UUID via Skill ingest must update/deduplicate instead of creating `claude-<uuid>`.
    res = client.post("/api/ingest/sessions", json={
        "tool": "claude",
        "host": "laptop",
        "sessions": [{
            "id": existing_sid,
            "cwd": r"C:\Users\Ada\code\tidepool",
            "title": "Updated via skill",
            "turns": [{"ts": "2026-03-12T08:00:00Z", "prompt": "check dedup", "reply": "ok"}],
        }],
    })
    assert res.status_code == 200
    assert res.json()["session_ids"] == [existing_sid]
    assert one(con, "SELECT COUNT(*) FROM sessions") == before_count
    assert one(con, "SELECT project FROM sessions WHERE id=?", existing_sid) == "tidepool"


def test_missing_analysis_key_does_not_start_paid_jobs(client, store, monkeypatch):
    cfg, _ = store
    cfg.backend, cfg.openai_api_key_env = "openai", "KIFU_TEST_ANALYSIS_KEY"
    monkeypatch.delenv("KIFU_TEST_ANALYSIS_KEY", raising=False)
    assert client.get("/api/health").json()["analysis_configured"] is False
    response = client.post("/api/jobs", json={"kind": "run"})
    assert response.status_code == 503 and not client.started
    with pytest.raises(RuntimeError, match="KIFU_TEST_ANALYSIS_KEY"):
        analyze.call_openai("system", "user")
    assert client.post("/api/jobs", json={"kind": "pull"}).status_code == 202


@pytest.mark.parametrize("exit_codes, expected", [([1], ["pull"]), ([0, 1], ["pull", "scan"])])
def test_web_sync_stops_and_reports_a_failed_stage(monkeypatch, exit_codes, expected):
    from types import SimpleNamespace

    from kifu import api
    called = []

    def popen(cmd, **kwargs):
        called.append(cmd[-1])
        code = exit_codes[len(called) - 1]
        return SimpleNamespace(stdout=iter(["stage output\n"]), wait=lambda: code)

    monkeypatch.setattr(api.subprocess, "Popen", popen)
    job = {"kind": "pull", "log": []}
    api._run_job(job)
    assert called == expected
    assert job["status"] == "failed" and job["exit_code"] == 1


def test_chinese_digest_preserves_structured_statuses(client, store):
    cfg, _ = store
    cfg.language = "简体中文"
    result = client.get("/api/digest?quiet_days=0").json()
    assert "想法已沉寂" in result["text"]
    assert result["items"] and result["items"][0]["status"] in link.OPEN


def test_api_reads(client):
    assert client.get("/").status_code == 200
    assert client.get("/api/health").json()["ok"] is True
    overview = client.get("/api/overview").json()
    assert overview["config"]["user"] == "Ada" and overview["top"][0]["title"] == "Weekend low-tide push alerts"
    compact = client.get("/api/lines", params={"open": "true", "compact": "true"}).json()
    assert compact["total"] == 6 and set(compact["items"][0]) >= {"anchor", "loose_ends", "resume", "quiet_days"}
    assert client.get("/api/lines", params={"q": "offline"}).json()["total"] == 1
    assert "quiet for" in client.get("/api/digest", params={"quiet_days": 0}).json()["text"]
    sid = compact["items"][0]["resume"].split()[-1]
    detail = client.get(f"/api/sessions/{sid[:8]}").json()
    assert detail["threads"] and detail["turns"]
    assert client.get("/api/sessions/zzzz").status_code == 404
    assert client.get("/api/lines/nope").status_code == 404


def test_api_mark_roundtrip(client):
    anchor = client.get("/api/lines", params={"open": "true"}).json()["items"][0]["anchor"]
    assert client.put(f"/api/lines/{anchor}/mark", json={"state": "done"}).json()["mark"]["state"] == "done"
    assert client.get("/api/stats").json()["marked"] == 1
    assert client.get("/api/lines", params={"open": "true"}).json()["total"] == 5
    assert client.put(f"/api/lines/{anchor}/mark", json={"state": "open"}).json()["mark"] is None
    assert client.put(f"/api/lines/{anchor}/mark", json={"state": "bogus"}).status_code == 422


# ---- db ----------------------------------------------------------------------------------------------------

def test_an_old_database_is_migrated(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("""
        CREATE TABLE sessions(id TEXT PRIMARY KEY, path TEXT, project TEXT);
        CREATE TABLE turns(session_id TEXT, idx INT, ts TEXT, prompt TEXT, PRIMARY KEY(session_id, idx));
        CREATE TABLE lines(id INTEGER PRIMARY KEY, title TEXT);
        CREATE TABLE topics(id INTEGER PRIMARY KEY);
        INSERT INTO sessions VALUES ('s1', '/x', 'p');""")
    old.commit()
    old.close()
    con = db.connect(str(path))
    assert {"host", "digest_hash"} <= {r[1] for r in con.execute("PRAGMA table_info(sessions)")}
    assert "anchor" in {r[1] for r in con.execute("PRAGMA table_info(lines)")}
    assert one(con, "SELECT COUNT(*) FROM sqlite_master WHERE name='topics'") == 0
    assert one(con, "SELECT project FROM sessions WHERE id='s1'") == "p"


def test_the_api_notices_a_relink_that_keeps_the_same_ids(client, store):
    _, con = store
    before = client.get("/api/lines", params={"q": "offline"}).json()["items"][0]["summary"]
    con.execute("UPDATE lines SET summary='rewritten by a relink' WHERE title='Offline mode for tidepool'")
    con.commit()
    after = client.get("/api/lines", params={"q": "offline"}).json()["items"][0]["summary"]
    assert before != after == "rewritten by a relink"


def test_dns_rebinding_and_cross_site_writes_are_refused(client, store):
    cfg, _ = store
    assert client.get("/api/stats", headers={"host": "evil.example"}).status_code == 421
    assert client.get("/api/stats", headers={"host": "localhost:8765"}).status_code == 200
    assert client.get("/api/stats", headers={"host": "[::1]:8765"}).status_code == 200
    anchor = client.get("/api/lines", params={"open": "true"}).json()["items"][0]["anchor"]
    body = {"state": "done"}
    assert client.put(f"/api/lines/{anchor}/mark", json=body, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.post("/api/jobs", json={"kind": "pull"}, headers={"origin": "https://evil.example"}).status_code == 403
    assert client.put(f"/api/lines/{anchor}/mark", json={"state": "open"},
                      headers={"origin": "http://127.0.0.1:8765"}).status_code == 200
    cfg.allowed_hosts = ["kifu.example.org", "https://proxy.example.org:9390/"]
    assert client.get("/api/stats", headers={"host": "kifu.example.org"}).status_code == 200
    assert client.put(f"/api/lines/{anchor}/mark", json={"state": "open"},
                      headers={"host": "127.0.0.1:8765", "origin": "https://proxy.example.org:9390"}).status_code == 200


def test_a_mark_follows_its_idea_when_reanalysis_moves_the_anchor(store):
    _, con = store
    old_anchor = one(con, "SELECT anchor FROM lines WHERE title='Offline mode for tidepool'")
    marks.set_mark(con, old_anchor, "done")
    # Re-analysing the first session finds the idea one turn later: its anchor changes.
    sid, turn = old_anchor.split(":")[:2]
    con.execute("UPDATE threads SET first_turn=first_turn+1 WHERE session_id=? AND first_turn=?", (sid, int(turn)))
    con.commit()
    link.build_lines(con, backend="fixture", workers=1, log=lambda m: None)
    new_anchor = one(con, "SELECT anchor FROM lines WHERE title='Offline mode for tidepool'")
    assert new_anchor != old_anchor
    assert one(con, "SELECT state FROM marks WHERE anchor=?", new_anchor) == "done"
    assert one(con, "SELECT COUNT(*) FROM marks") == 1


def test_a_mark_without_a_matching_idea_stays_unattached(store):
    _, con = store
    anchor = one(con, "SELECT anchor FROM lines WHERE title='Offline mode for tidepool'")
    marks.set_mark(con, anchor, "dismissed")
    con.execute("UPDATE marks SET anchor='gone:0', sessions='[]'")      # its sessions no longer hold the idea
    con.commit()
    assert marks.reattach(con, log=lambda m: None) == (0, 1)
    data = report.collect(con, habits_data={})
    assert not any(l["mark"] for l in data["lines"]), "an orphaned mark must not land on some other idea"


# ---- verify ------------------------------------------------------------------------------------------------

def _git(repo, *args, date=None):
    env = {**os.environ, "GIT_AUTHOR_NAME": "Ada", "GIT_AUTHOR_EMAIL": "ada@example.org",
           "GIT_COMMITTER_NAME": "Ada", "GIT_COMMITTER_EMAIL": "ada@example.org"}
    if date:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = date
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def test_verify_finds_later_commits_that_settle_an_idea(store, tmp_path):
    cfg, con = store
    line = con.execute("SELECT * FROM lines WHERE title='Weekend low-tide push alerts'").fetchone()
    thread = con.execute("SELECT * FROM threads WHERE line_id=?", (line["id"],)).fetchone()
    repo = tmp_path / "tidepool"
    (repo / "jobs").mkdir(parents=True)
    _git(repo, "init", "-q")
    alerts = repo / "jobs" / "alerts.py"
    alerts.write_text("# first draft\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "draft alerts, during the session", date=line["last_ts"])
    # The idea's session wrote this file; move the session to the temporary repository.
    con.execute("UPDATE sessions SET cwd=? WHERE id=?", (str(repo), thread["session_id"]))
    con.execute("INSERT INTO evidence VALUES (?,?,?,?,?,?)",
                (thread["session_id"], thread["first_turn"], line["last_ts"], "write", str(alerts), "main"))
    con.commit()
    later = (dt.datetime.fromisoformat(line["last_ts"].replace("Z", "+00:00")) + dt.timedelta(days=9)).isoformat()
    for subject in ("add daily job that checks the next 7 days", "web push subscription for alerts"):
        alerts.write_text(alerts.read_text() + subject + "\n")
        _git(repo, "commit", "-qam", subject, date=later)

    counts = verify.verify(lambda: db.connect(cfg.db_path), backend="fixture", workers=1, log=lambda m: None)
    assert counts["with_commits"] == 1 and counts["likely_done"] == 1
    data = report.collect(con, habits_data={})
    idea = next(l for l in data["lines"] if l["title"] == "Weekend low-tide push alerts")
    check = idea["check"]
    assert check["commits_since"] == 2, "the commit made during the session does not count"
    assert check["likely_done"] and len(check["settled"]) == 2
    assert idea["score"] == round(line["score"] * verify.LIKELY_DONE_FACTOR, 2)
    assert data["lines"][0]["title"] != "Weekend low-tide push alerts", "a likely-done idea drops down the ranking"
    assert report.compact(idea, data)["activity"]["latest_commit"]["subject"].startswith("web push")


def test_verify_says_so_when_an_idea_wrote_no_files(store):
    cfg, con = store
    verify.verify(lambda: db.connect(cfg.db_path), backend="fixture", workers=1, log=lambda m: None)
    errors = [c["error"] for c in con.execute("SELECT error FROM checks")]
    assert errors and all(e for e in errors), "demo sessions live in /home/ada, which is no repository here"


def test_two_ideas_from_the_same_move_get_different_anchors(store):
    cfg, con = store
    first = con.execute("SELECT * FROM threads ORDER BY id LIMIT 1").fetchone()
    con.execute("""INSERT INTO threads(session_id, title, summary, kind, status, first_turn, last_turn, first_ts, last_ts,
                   quote, next_step, keywords, loose_ends, backend, digest_hash)
                   SELECT session_id, 'A second idea in the same move', 'x', 'idea', 'proposed', first_turn, last_turn,
                   first_ts, last_ts, quote, '', '["zzz"]', '["something"]', backend, digest_hash FROM threads WHERE id=?""",
                (first["id"],))
    con.commit()
    link.build_lines(con, backend="fixture", workers=1, log=lambda m: None)
    assert one(con, "SELECT COUNT(*) FROM lines") == one(con, "SELECT COUNT(DISTINCT anchor) FROM lines")


# ---- redaction ---------------------------------------------------------------------------------------------

FAKE = {
    "anthropic-key": "sk-ant-api03-" + "a1B2" * 12,
    "openai-key": "sk-proj-" + "Z9y8" * 8,
    "github-token": "ghp_" + "x7Y6" * 9,
    "aws-access-key": "AKIA" + "ABCDEFGHIJ234567",
    "google-api-key": "AIza" + "S" * 35,
    "slack-token": "xoxb-1234567890-abcdefghij",
    "jwt": "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U",
    "telegram-bot-token": "1234567890:AA" + "b" * 33,
}


@pytest.mark.parametrize("kind", sorted(FAKE))
def test_token_formats_are_redacted(store, kind):
    from kifu.redact import redact
    out = redact(f"here it is: {FAKE[kind]} thanks")
    assert FAKE[kind] not in out and f"[redacted:{kind}]" in out


@pytest.mark.parametrize("text, secret", [
    ("export OPENWEATHER_API_KEY=4b7e9c2d8f1a6e3b", "4b7e9c2d8f1a6e3b"),
    ('{"password": "hunter2hunter2", "user": "ada"}', "hunter2hunter2"),
    ("DB_PASSWORD: 'Tr0ub4dor&3xyz'", "Tr0ub4dor&3xyz"),
    ("postgres://ada:s3cretpass@db.local:5432/app", "s3cretpass"),
    ("curl -H 'Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456'", "abcdefghijklmnopqrstuvwxyz123456"),
    ("pty auth rejected cred=token 2e364c24f26a72e4e9df209927e4d1c8", "2e364c24f26a72e4e9df209927e4d1c8"),
    ("https://host/api/events?channel=chat-1&token=k7Qz91LmXvB2w8PdRt", "k7Qz91LmXvB2w8PdRt"),
    ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAAA\n-----END OPENSSH PRIVATE KEY-----", "b3BlbnNzaC1rZXktdjEAAAAA"),
])
def test_assigned_and_embedded_secrets_are_redacted(store, text, secret):
    from kifu.redact import redact
    assert secret not in redact(text)


@pytest.mark.parametrize("text", [
    "commit 3f9a1c2e8b7d6a5f4e3d2c1b0a9f8e7d6c5b4a39 fixed it",
    "session 16551ea1-7849-4d73-9337-83776885cb1b",
    "API_KEY=${API_KEY}",
    "set TOKEN=<your-token> in .env",
    "the token counts dropped after the prompt change",
    "password reset flow needs a second screen",
    "self.threshold_tokens = int(self.context_length * self.threshold_percent)",
    '"token_uri":"https://oauth2.googleapis.com/token"',
    "XSOAR_API_KEY: required variable is missing",
    "secret_name = config.token_name",
    "22:30  big-thinking   27.564 Token   22:31  big-thinking",
    "before: 10–14 rounds × ~60–90k Token = ~600k–1.3M Token",
    "~60–90k Token = **825.000–1.270.000 Token**",
])
def test_ordinary_text_is_left_alone(store, text):
    from kifu.redact import redact
    assert redact(text) == text


def test_secrets_never_reach_the_database_or_the_analyzer(store):
    cfg, con = store
    secret = "9f3c2a7e41b8d6f0c5e2"
    for table, column in (("turns", "prompt"), ("moves", "prompts")):
        assert one(con, f"SELECT COUNT(*) FROM {table} WHERE {column} LIKE ?", f"%{secret}%") == 0
    assert one(con, "SELECT COUNT(*) FROM turns WHERE prompt LIKE '%[redacted:secret]%'") == 1
    _, blocks = analyze.digest_moves(con, one(con, "SELECT session_id FROM moves WHERE prompts LIKE '%NOAA%'"))
    assert not any(secret in b for b in blocks)


def test_an_old_database_can_be_scrubbed(store):
    cfg, con = store
    from kifu import redact
    con.execute("UPDATE threads SET quote=? WHERE id=(SELECT MIN(id) FROM threads)", (f"use {FAKE['github-token']}",))
    con.commit()
    assert redact.scrub_database(con, log=lambda m: None) == 1
    assert one(con, "SELECT COUNT(*) FROM threads WHERE quote LIKE '%ghp_%'") == 0
    assert redact.scrub_database(con, log=lambda m: None) == 0, "scrubbing twice changes nothing"


# ---- messages typed while the assistant worked ------------------------------------------------------------

def test_a_message_sent_mid_task_becomes_a_turn_and_is_marked_for_the_analyzer(store):
    _, con = store
    row = con.execute("SELECT * FROM turns WHERE prompt LIKE '%weekly email summary%'").fetchone()
    assert row and row["queued"] == 1
    move = one(con, "SELECT prompts FROM moves WHERE prompts LIKE '%weekly email summary%'")
    assert move.startswith("[sent while the assistant was working]")
    idea = con.execute("SELECT status, score FROM lines WHERE title='Weekly email summary per garden bed'").fetchone()
    assert idea["status"] == "proposed" and idea["score"] > 0


def test_a_queued_message_that_is_later_recorded_again_counts_once(tmp_path, store):
    import json as _json
    folder = tmp_path / "projects" / "-home-ada-code-x"
    folder.mkdir(parents=True)
    base = {"sessionId": "q1", "cwd": "/home/ada/code/x", "isSidechain": False}
    records = [
        {"type": "user", "uuid": "u1", "timestamp": "2026-03-01T10:00:00.000Z", "message": {"content": "build the thing"},
         "origin": {"kind": "human"}, **base},
        {"type": "attachment", "uuid": "a1", "timestamp": "2026-03-01T10:02:00.000Z", **base,
         "attachment": {"type": "queued_command", "prompt": [{"type": "text", "text": "also think about caching"}],
                        "commandMode": "prompt", "origin": {"kind": "human"}}},
        {"type": "assistant", "uuid": "r1", "timestamp": "2026-03-01T10:05:00.000Z", "message": {"content": [{"type": "text", "text": "done"}]}, **base},
        {"type": "user", "uuid": "u2", "timestamp": "2026-03-01T10:05:10.000Z", "message": {"content": "also think about caching"},
         "origin": {"kind": "human"}, **base},
    ]
    (folder / "q1.jsonl").write_text("\n".join(_json.dumps(r) for r in records) + "\n")
    sp = extract.parse_session(str(folder / "q1.jsonl"))
    assert [(t["prompt"], t["queued"]) for t in sp.turns] == [("build the thing", False), ("also think about caching", True)]


# ---- corrections, renames, calibration ----------------------------------------------------------------------

def test_merge_detach_and_undo_through_the_api(client, store):
    _, con = store
    a = one(con, "SELECT anchor FROM lines WHERE title='Opening book from own games'")
    b = one(con, "SELECT anchor FROM lines WHERE title='Run MQTT broker and hub on studio'")
    res = client.post(f"/api/lines/{a}/merge", json={"into": b}).json()
    assert res["correction"] and res["job"] and client.started == ["link"]
    link.build_lines(con, backend="fixture", workers=1, log=lambda m: None)    # what the job runs
    merged = con.execute("SELECT * FROM lines WHERE json_array_length(thread_ids)=2 AND areas LIKE '%chess-lab%'").fetchone()
    assert merged and "sensor-hub" in merged["areas"], "a merge is kept even though the model would split it"

    data = report.collect(con, habits_data={})
    line = next(l for l in data["lines"] if l["anchor"] == merged["anchor"])
    from kifu import api
    api._cache.clear()
    thread = line["threads"][0]["key"]
    assert client.post(f"/api/lines/{merged['anchor']}/detach", json={"thread": thread}).status_code == 200
    link.build_lines(con, backend="fixture", workers=1, log=lambda m: None)
    assert one(con, "SELECT COUNT(*) FROM lines WHERE json_array_length(thread_ids)=2 AND areas LIKE '%chess-lab%'") == 0

    ids = [c["id"] for c in client.get("/api/corrections").json()]
    assert len(ids) == 2
    for cid in ids:
        assert client.delete(f"/api/corrections/{cid}").status_code == 200
    assert client.get("/api/corrections").json() == []
    assert client.post(f"/api/lines/{a}/merge", json={"into": a}).status_code == 400


def test_a_detach_request_for_a_single_thread_idea_is_refused(client, store):
    _, con = store
    anchor = one(con, "SELECT anchor FROM lines WHERE title='Opening book from own games'")
    data = client.get(f"/api/lines/{anchor}").json()
    assert client.post(f"/api/lines/{anchor}/detach", json={"thread": data["threads"][0]["key"]}).status_code == 400
    assert client.post(f"/api/lines/{anchor}/detach", json={"thread": "nope"}).status_code == 404


def test_a_rename_survives_a_rebuild_and_is_not_a_mark(client, store):
    _, con = store
    anchor = one(con, "SELECT anchor FROM lines WHERE title='Offline mode for tidepool'")
    renamed = client.put(f"/api/lines/{anchor}/title", json={"title": "Tidepool on the beach"}).json()
    assert renamed["title"] == "Tidepool on the beach" and renamed["analyzed_title"] == "Offline mode for tidepool"
    assert renamed["mark"] is None and client.get("/api/stats").json()["marked"] == 0
    link.build_lines(con, backend="fixture", workers=1, log=lambda m: None)
    data = report.collect(con, habits_data={})
    assert any(l["title"] == "Tidepool on the beach" for l in data["lines"])
    back = client.put(f"/api/lines/{anchor}/title", json={"title": ""}).json()
    assert back["title"] == "Offline mode for tidepool" and one(con, "SELECT COUNT(*) FROM marks") == 0


def test_scores_learn_from_marks_only_once_there_are_enough(store):
    _, con = store
    lines = report.collect(con, habits_data={})["lines"]
    idea = next(l for l in lines if l["title"] == "Weekend low-tide push alerts")
    fake = []
    for i in range(12):   # the user keeps dismissing tidepool ideas
        fake.append({"mark": {"state": "dismissed" if i < 10 else "done"}, "kinds": ["idea"], "areas": ["tidepool"],
                     "score": 0, "title": f"x{i}"})
    few = [dict(idea)] + fake[:5]
    report.calibrate(few)
    assert "calibration" not in few[0], "five marks are not enough to judge"
    many = [dict(idea)] + fake
    report.calibrate(many)
    assert many[0]["calibration"]["factor"] < 1 and "tidepool" in many[0]["calibration"]["reason"]
    assert many[0]["score"] < idea["score"]


def test_a_refused_session_is_recorded_and_not_asked_again(store):
    cfg, con = store
    calls = []

    def refusing(system, user, schema):
        calls.append(1)
        raise analyze.Refused("API Error: can't help with this")

    sid = one(con, "SELECT id FROM sessions WHERE automated=0 LIMIT 1")
    con.execute("UPDATE sessions SET digest_hash='changed' WHERE id=?", (sid,))
    con.commit()
    original = analyze.fixture
    analyze.fixture = refusing
    try:
        assert analyze.analyze(lambda: db.connect(cfg.db_path), backend="fixture", workers=1, log=lambda m: None) == 0
        analyze.analyze(lambda: db.connect(cfg.db_path), backend="fixture", workers=1, log=lambda m: None)
    finally:
        analyze.fixture = original
    assert calls == [1]
    assert one(con, "SELECT backend FROM analyzed WHERE session_id=?", sid) == "fixture:refused"


def test_verify_explains_a_session_without_working_directory(store):
    cfg, con = store
    line = con.execute("SELECT * FROM lines WHERE title='Offline mode for tidepool'").fetchone()
    con.execute("UPDATE sessions SET cwd=NULL WHERE id IN (SELECT session_id FROM threads WHERE line_id=?)", (line["id"],))
    con.commit()
    result = verify.check_line(con, line, verify.hosts())
    assert result["error"] == "the session recorded no working directory"


# ---- chat tools, private conversation, real projects -------------------------------------------------------

def test_chat_tools_rank_lower_unless_the_idea_also_lives_in_a_coding_agent(store):
    now, last = "2026-03-01T12:00:00", "2026-02-01T12:00:00"
    base = link.score_line("proposed", ["idea"], 2, 1, last, now, tools=["claude"])
    assert abs(link.score_line("proposed", ["idea"], 2, 1, last, now, tools=["hermes"]) - base * 0.5) <= 0.01
    assert link.score_line("proposed", ["idea"], 2, 1, last, now, tools=["claude", "hermes"]) == base
    assert 0 < link.score_line("proposed", ["personal"], 2, 1, last, now) < base * 0.1


def test_only_real_projects_are_offered(store):
    cfg, _ = store
    cfg.ignore_projects = [".bench*"]
    assert extract.is_project("tidepool") and extract.is_project(".hermes")
    for area in ("?", "~", "code", "/tmp", "_e2e3", ".bench-dsh-eval", ""):
        assert not extract.is_project(area), area


def test_reclassify_moves_private_conversation_out_of_the_ideas(store):
    cfg, con = store
    sid = one(con, "SELECT session_id FROM threads WHERE title='Weekend low-tide push alerts'")
    con.execute("UPDATE sessions SET tool='hermes' WHERE id=?", (sid,))
    con.execute("UPDATE threads SET title='Evening plans with the kids' WHERE title='Fix DST offset in tide chart'")
    con.execute("UPDATE threads SET status='proposed' WHERE title='Evening plans with the kids'")
    con.commit()
    link.build_lines(con, backend="fixture", workers=1, log=lambda m: None)
    assert one(con, "SELECT score FROM lines WHERE title='Evening plans with the kids'") > 0
    from kifu import reclassify
    assert reclassify.reclassify(con, backend="fixture", log=lambda m: None) == 1
    assert one(con, "SELECT kind FROM threads WHERE title='Evening plans with the kids'") == "personal"
    evening = one(con, "SELECT score FROM lines WHERE title='Evening plans with the kids'")
    assert 0 < evening < min(r[0] for r in con.execute("SELECT score FROM lines WHERE score > 0 AND title != 'Evening plans with the kids'"))
    assert reclassify.reclassify(con, backend="fixture", log=lambda m: None) == 0, "each thread is reviewed once"


def test_api_filters_by_tool_and_lists_only_real_projects(client, store):
    _, con = store
    sid = one(con, "SELECT session_id FROM threads WHERE title='Opening book from own games'")
    con.execute("UPDATE sessions SET tool='codex' WHERE id=?", (sid,))
    con.commit()
    from kifu import api
    api._cache.clear()
    codex = client.get("/api/lines", params={"open": "true", "tool": "codex"}).json()
    assert [i["title"] for i in codex["items"]] == ["Opening book from own games"]
    stats = client.get("/api/stats").json()
    assert "codex" in stats["tools"] and all(extract.is_project(a) for a in stats["areas"])


def test_a_moved_project_keeps_its_sessions(store):
    cfg, con = store
    cfg.moved_paths = {"/home/ada/code/tidepool": "/home/ada/code/tides"}
    src = cfg.source_list()[0]
    extract.scan(con, os.path.expanduser(src.path), force=True, host=src.host, log=lambda m: None)
    assert one(con, "SELECT COUNT(*) FROM sessions WHERE cwd LIKE '/home/ada/code/tidepool%'") == 0
    assert one(con, "SELECT COUNT(*) FROM sessions WHERE cwd='/home/ada/code/tides'") > 0
    assert one(con, "SELECT COUNT(*) FROM evidence WHERE kind='write' AND value LIKE '/home/ada/code/tides/%'") > 0
    assert extract.moved("/home/ada/code/tidepoolx") == "/home/ada/code/tidepoolx", "only whole path segments move"


# ---- memory check ------------------------------------------------------------------------------------------

def test_memory_check_finds_what_memory_points_at_that_is_gone(store, tmp_path):
    from kifu import memcheck
    cfg, con = store
    code = tmp_path / "code"
    (code / "tides" / "src").mkdir(parents=True)
    (code / "tides" / "src" / "a.py").write_text("")
    cfg.project_roots = [str(code)]
    cfg.moved_paths = {str(code / "tidepool"): str(code / "tides")}
    cfg.other_hosts = ["nas"]
    claude = tmp_path / "claude"
    memory = claude / "projects" / "-code-tidepool" / "memory"
    memory.mkdir(parents=True)
    (memory / "MEMORY.md").write_text("- [Build](build.md) — how\n- [Gone](gone.md) — deleted\n")
    (memory / "build.md").write_text("---\nname: build\n---\n\nHow the project builds.\n\n"
                                     f"Run `{code}/tidepool/make.sh`.\nLogs: {code}/tides/src/a.py\n"
                                     f"On nas: {code}/backups/x.tar\nTemplate {code}/tides/log-DATE.txt\n")
    (memory / "forgotten.md").write_text("never indexed\n")
    (claude / "projects" / "-code-tidepool" / "s.jsonl").write_text(json.dumps({"cwd": str(code / "tidepool")}) + "\n")
    cfg.moved_paths = {}
    con.executemany("INSERT INTO evidence(session_id, turn_idx, ts, kind, value, source) VALUES ('s', 0, ?, 'write', ?, 'main')",
                    [("2026-01-01", f"{code}/tidepool/src/{n}.py") for n in "abc"]
                    + [("2026-02-01", f"{code}/tides/src/{n}.py") for n in "abc"])
    for n in "bc":
        (code / "tides" / "src" / f"{n}.py").write_text("")
    found = memcheck.check(con, root=str(claude))
    kinds = sorted((f["kind"], os.path.basename(f.get("path") or f["file"])) for f in found)
    assert kinds == [("index-missing-file", "gone.md"), ("missing-path", "make.sh"), ("not-in-index", "forgotten.md"),
                     ("orphaned-memory", "tidepool")], "other hosts' paths, placeholders and existing files are skipped"
    orphan = next(f for f in found if f["kind"] == "orphaned-memory")
    assert orphan["went_to"] == {"path": str(code / "tides"), "files": 3}
    cfg.moved_paths = {str(code / "tidepool"): str(code / "tides")}
    missing = next(f for f in memcheck.check(con, root=str(claude)) if f["kind"] == "missing-path")
    assert missing["moved_to"] == f"{code}/tides/make.sh" and not missing["moved_exists"]
    assert all(memcheck.describe(f) for f in found)


def test_an_idea_that_moved_between_tools_shows_its_journey(store):
    cfg, con = store
    data = report.collect(con, habits_data={})
    line = next(l for l in data["lines"] if len({t["session"] for t in l["threads"]}) >= 2)
    assert line["journey"] == [], "one tool: no journey"
    first = line["threads"][0]["session"]
    con.execute("UPDATE sessions SET tool='hermes' WHERE id=?", (first,))
    data = report.collect(con, habits_data={})
    line = next(l for l in data["lines"] if l["anchor"] == line["anchor"])
    assert [j["tool"] for j in line["journey"]][:2] == ["hermes", "claude"]
    pair = next(p for p in data["stats"]["handoffs"] if (p["from"], p["to"]) == ("hermes", "claude"))
    assert pair["ideas"] >= 1 and any(e["anchor"] == line["anchor"] for e in pair["examples"])
    assert report.compact(line, data)["journey"].startswith("hermes → claude")


# ---- blame -------------------------------------------------------------------------------------------------

def _transcript(folder, sid, cwd, events):
    """A Claude Code transcript: events are (iso time, 'prompt', text) or (iso time, tool name, input)."""
    folder.mkdir(parents=True, exist_ok=True)
    base = {"sessionId": sid, "cwd": cwd, "entrypoint": "cli", "isSidechain": False}
    with open(folder / f"{sid}.jsonl", "w") as fh:
        for n, (ts, kind, body) in enumerate(events):
            if kind == "prompt":
                r = {"type": "user", "message": {"role": "user", "content": body}, "origin": {"kind": "human"}}
            else:
                r = {"type": "assistant", "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": f"toolu_{n}", "name": kind, "input": body}]}}
            fh.write(json.dumps({**base, **r, "uuid": f"{sid}-{n}", "timestamp": ts}) + "\n")


def test_blame_finds_the_prompt_behind_each_line(store, tmp_path):
    from kifu import blame
    cfg, con = store
    repo = tmp_path / "code" / "lab"
    repo.mkdir(parents=True)
    path = str(repo / "calc.py")
    sid = "0b1a2c3d-0000-4000-8000-000000000001"
    _transcript(tmp_path / "sessions" / "-code-lab", sid, str(repo), [
        ("2026-02-10T09:00:00Z", "prompt", "add a total() helper for the invoice screen"),
        ("2026-02-10T09:01:00Z", "Write", {"file_path": path, "content": "def total(items):\n    return sum(items)\n"}),
        ("2026-02-10T09:20:00Z", "prompt", "prices need VAT, Germany is 19 percent"),
        ("2026-02-10T09:21:00Z", "Edit", {"file_path": path, "old_string": "    return sum(items)",
                                          "new_string": "    return round(sum(items) * VAT, 2)"}),
        ("2026-02-10T09:22:00Z", "prompt", "go on"),
        ("2026-02-10T09:23:00Z", "Write", {"file_path": path, "content": "VAT = 1.19\n\n\ndef total(items):\n"
                                                                       "    return round(sum(items) * VAT, 2)\n"}),
    ])
    extract.scan(con, str(tmp_path / "sessions"), host="laptop", log=lambda m: None)
    (repo / "calc.py").write_text("VAT = 1.19\n\n\ndef total(items):\n    return round(sum(items) * VAT, 2)\n")
    _git(repo, "init", "-q")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "invoice totals with VAT", date="2026-02-10T09:30:00Z")
    with open(path, "a") as fh:
        fh.write("\n\ndef by_hand():\n    return 42\n")
    _git(repo, "commit", "-qam", "typed without a session", date="2026-02-12T10:00:00Z")

    result = blame.blame(con, f"{path}:1-10")
    at = {line: g for g in result["ranges"] for line in range(g["start"], g["end"] + 1)}
    assert at[1]["how"] == "edit" and at[1]["origin"]["prompt"] == "go on"
    assert at[1]["origin"]["asked"] == "prices need VAT, Germany is 19 percent", "'go on' explains nothing"
    assert at[5]["origin"]["prompt"] == "prices need VAT, Germany is 19 percent"
    assert at[4]["origin"]["prompt"] == "add a total() helper for the invoice screen"
    assert at[9]["origin"] is None and at[9]["commit"]["summary"] == "typed without a session"
    assert result["sessions_that_wrote_it"] == 1 and result["edits_replayed"] == 3
    folded = blame.by_session(result)
    assert folded[0]["origin"]["session"] == sid and folded[0]["lines"] == 5, "blank lines of the same commit go by time"
    assert "prices need VAT" in blame.format_text(blame.blame(con, f"{path}:5"))
    with pytest.raises(blame.BlameError):
        blame.blame(con, str(repo / "nope.py"))


# ---- effort ------------------------------------------------------------------------------------------------

def test_tokens_count_each_api_response_once_and_subagents_count_for_the_session(tmp_path):
    sid = "0b1a2c3d-0000-4000-8000-0000000000e1"
    folder = tmp_path / "-code-lab"
    folder.mkdir()
    base = {"sessionId": sid, "cwd": "/home/ada/code/lab", "isSidechain": False}
    usage = {"input_tokens": 10, "output_tokens": 500, "cache_creation_input_tokens": 90, "cache_read_input_tokens": 4000}
    records = [
        {**base, "type": "user", "uuid": "u1", "timestamp": "2026-02-10T09:00:00Z", "origin": {"kind": "human"},
         "message": {"role": "user", "content": "draft the importer"}},
        # One response, written as two records (text, then a tool call) that repeat the same usage.
        {**base, "type": "assistant", "uuid": "a1", "timestamp": "2026-02-10T09:00:20Z",
         "message": {"id": "msg_1", "model": "claude-sonnet-5", "usage": usage, "content": [{"type": "text", "text": "ok"}]}},
        {**base, "type": "assistant", "uuid": "a2", "timestamp": "2026-02-10T09:00:21Z",
         "message": {"id": "msg_1", "model": "claude-sonnet-5", "usage": usage,
                     "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]}},
        {**base, "type": "assistant", "uuid": "a3", "timestamp": "2026-02-10T09:01:00Z",
         "message": {"id": "msg_2", "model": "claude-sonnet-5", "usage": {**usage, "output_tokens": 100},
                     "content": [{"type": "text", "text": "done"}]}},
    ]
    (folder / f"{sid}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    sub = folder / sid / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-1.jsonl").write_text(json.dumps({"type": "assistant", "timestamp": "2026-02-10T09:00:40Z", "isSidechain": True,
        "message": {"id": "msg_sub", "usage": {"input_tokens": 1, "output_tokens": 50}, "content": []}}) + "\n")
    con = db.connect(str(tmp_path / "t.db"))
    extract.scan(con, str(tmp_path), host="laptop", log=lambda m: None)
    t = con.execute("SELECT tokens_in, tokens_out, tokens_cache FROM turns WHERE session_id=?", (sid,)).fetchone()
    assert tuple(t) == (200, 600, 8000), "msg_1 once, msg_2 once"
    s = con.execute("SELECT tokens_in, tokens_out, tokens_cache, model FROM sessions WHERE id=?", (sid,)).fetchone()
    assert tuple(s) == (201, 650, 8000, "claude-sonnet-5")


def test_effort_per_idea_and_where_the_time_went(store):
    _, con = store
    data = report.collect(con, habits_data={})
    efforts = [l["effort"] for l in data["lines"]]
    assert all(e["minutes"] >= 0 for e in efforts) and sum(e["tokens_out"] for e in efforts) > 0
    longest = max(data["lines"], key=lambda l: l["effort"]["minutes"])
    assert longest["effort"]["minutes"] > 30 and longest["effort"]["turns"] >= 1
    eff = data["stats"]["effort"]
    assert {b["outcome"] for b in eff["by_outcome"]} <= {"shipped or done", "answered", "still open",
                                                         "parked or gone quiet", "dropped or dismissed"}
    assert sum(b["ideas"] for b in eff["by_outcome"]) == len(data["lines"])
    assert all(x["outcome"] in ("dropped or dismissed", "parked or gone quiet") for x in eff["unfinished"])
    assert report.compact(longest, data)["effort"]["minutes"] == longest["effort"]["minutes"]


# ---- rules -------------------------------------------------------------------------------------------------

def test_rules_need_real_repetition_across_sessions(store, tmp_path, monkeypatch):
    from kifu import rules
    cfg, con = store
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    (tmp_path / "claude").mkdir()
    (tmp_path / "claude" / "CLAUDE.md").write_text("# Rules\n\nWrite commit messages in English.\n")
    sessions = [r[0] for r in con.execute("SELECT id FROM sessions WHERE automated=0 ORDER BY started LIMIT 3")]
    said = [(sessions[0], "don't add compatibility shims, remove the legacy bridge"),
            (sessions[1], "again: no compatibility shims and no legacy bridge please"),
            (sessions[2], "never keep compatibility shims around, delete the legacy bridge"),
            (sessions[0], "stop pausing for confirmation"), (sessions[0], "stop pausing for confirmation now"),
            (sessions[0], "i said stop pausing for confirmation")]
    for n, (sid, text) in enumerate(said):
        con.execute("INSERT INTO turns(session_id, idx, ts, prompt, reply, n_tools, files) VALUES (?,?,?,?,?,0,'[]')",
                    (sid, 900 + n, f"2026-02-2{n}T10:00:00Z", text, ""))
    con.commit()
    assert {c["text"] for c in rules.candidates(con)} >= {t for _, t in said}
    calls = []
    real = analyze.BACKENDS["fixture"]
    monkeypatch.setitem(analyze.BACKENDS, "fixture", lambda s, u, schema: calls.append(s) or real(s, u, schema))
    result = rules.suggest(con, backend="fixture", root=str(tmp_path / "claude"), log=lambda m: None)
    assert [r["times"] for r in result["rules"]] == [3], "one session repeating itself is not a rule yet"
    rule = result["rules"][0]
    assert rule["sessions"] == 3 and rule["target"] == str(tmp_path / "claude" / "CLAUDE.md")
    assert "Write commit messages in English" in calls[0], "the model sees the rules that exist"
    again = rules.suggest(con, backend="fixture", root=str(tmp_path / "claude"), log=lambda m: None)
    assert again["cached"] and len(calls) == 1, "unchanged input costs no second call"
    assert "3 times in 3 sessions" in rules.format_text(result)


# ---- decisions and promises --------------------------------------------------------------------------------

def test_decisions_and_promises_attach_to_their_idea(store):
    from kifu import brief, notes
    cfg, con = store
    data = report.collect(con, habits_data={})
    offline = next(l for l in data["lines"] if l["title"] == "Offline mode for tidepool")
    assert [d["text"] for d in offline["decisions"]] == ["I went with Svelte instead of React"]
    assert offline["decisions"][0]["because"] == "the bundle stays small on a phone at the beach"
    assert [p["open"] for p in offline["promises"]] == [False], "a later session went on with the idea"
    assert notes.search(con, "decision", "svelte")[0]["idea"] == "Offline mode for tidepool"
    sid = offline["threads"][0]["session"]
    con.execute("INSERT INTO notes(session_id, turn_idx, ts, kind, text, because, quote) VALUES (?, 9999, '2026-03-01', "
                "'decision', 'Tabs over spaces', 'the linter says so', 'tabs it is')", (sid,))
    loose = notes.search(con, "decision", "tabs")
    assert len(loose) == 1 and loose[0]["idea"] is None and loose[0]["project"] == "tidepool", "outside any idea, still found"
    # The same promise in the idea's last session is open, until the idea is done.
    only_first = {**offline, "threads": offline["threads"][:1], "mark": None}
    notes.for_lines(con, [only_first])
    assert [p["open"] for p in only_first["promises"]] == [True]
    assert "The assistant said it would come back to:" in brief.build(con, only_first, data)
    assert report.compact(only_first, data)["open_promises"] == ["The offline cache I left for later, it needs its own pass"]
    done = {**only_first, "mark": {"state": "done"}}
    notes.for_lines(con, [done])
    assert [p["open"] for p in done["promises"]] == [False], "a done idea keeps no open promises"


def test_notes_read_only_changed_sessions(store):
    from kifu import notes
    cfg, con = store
    calls = []
    real = analyze.BACKENDS["fixture"]
    analyze.BACKENDS["fixture"] = lambda s, u, schema: calls.append(u) or real(s, u, schema)
    try:
        assert notes.take(lambda: db.connect(cfg.db_path), backend="fixture", workers=1, log=lambda m: None) == 0
        assert calls == [], "every session was read when the store was built"
        con.execute("UPDATE sessions SET digest_hash='changed' WHERE ai_title='Tide prediction API'")
        con.commit()
        notes.take(lambda: db.connect(cfg.db_path), backend="fixture", workers=1, log=lambda m: None)
        assert len(calls) == 1 and "instead of React" in calls[0]
    finally:
        analyze.BACKENDS["fixture"] = real
    assert notes.excerpt("x" * 2000 + " we chose A instead of B " + "y" * 2000).count("instead of") == 1


def test_a_failed_notes_call_leaves_only_its_sessions_pending(store, monkeypatch):
    from kifu import notes
    cfg, con = store
    con.execute("DELETE FROM noted")
    con.commit()
    monkeypatch.setattr(notes, "BATCH_CHARS", 200)             # one turn per call
    real = analyze.BACKENDS["fixture"]

    def flaky(system, user, schema):
        if "instead of React" in user:
            raise RuntimeError("rate limited")
        return real(system, user, schema)

    monkeypatch.setitem(analyze.BACKENDS, "fixture", flaky)
    failed = notes.take(lambda: db.connect(cfg.db_path), backend="fixture", workers=2, log=lambda m: None)
    assert failed == 1
    left = [s["session"] for s in notes.pending(con)]
    tide = one(con, "SELECT id FROM sessions WHERE ai_title='Tide prediction API'")
    assert left == [tide], "every other session is written as its calls finish"
    monkeypatch.setitem(analyze.BACKENDS, "fixture", real)
    assert notes.take(lambda: db.connect(cfg.db_path), backend="fixture", workers=2, log=lambda m: None) == 0
    assert notes.pending(con) == [] and one(con, "SELECT COUNT(*) FROM notes WHERE text LIKE '%Svelte%'") == 1


def test_effort_splits_a_turn_among_the_ideas_it_served(store):
    _, con = store
    data = report.collect(con, habits_data={})
    total = sum(v[0] for v in report._turn_costs(con).values())
    counted = sum(l["effort"]["minutes"] for l in data["lines"])
    assert counted <= total + len(data["lines"]), "ideas never count more time than the turns hold (rounding aside)"


# ---- projects & session pipeline status --------------------------------------------------------------------

def test_projects_create_archive_delete_and_reassign_api(client, store):
    _, con = store
    # Create a custom project and verify it appears in /api/projects and stats.areas.
    r = client.post("/api/projects", json={"name": "workbench", "note": "Side experiments"})
    assert r.status_code == 201 and r.json()["name"] == "workbench" and r.json()["note"] == "Side experiments"
    projs = {p["name"]: p for p in client.get("/api/projects").json()}
    assert "workbench" in projs and projs["workbench"]["custom"] is True and projs["workbench"]["archived"] is False
    assert "workbench" in client.get("/api/stats").json()["areas"]

    # Reassign an idea to the new project and verify it survives link.build_lines().
    anchor = one(con, "SELECT anchor FROM lines WHERE title='Offline mode for tidepool'")
    moved = client.put(f"/api/lines/{anchor}/project", json={"project": "workbench"}).json()
    assert moved["project"] == "workbench" and moved["areas"] == ["workbench"]
    assert moved["analyzed_project"] == "tidepool"
    link.build_lines(con, backend="fixture", workers=1, log=lambda m: None)
    rebuilt = client.get(f"/api/lines/{anchor}").json()
    assert rebuilt["project"] == "workbench" and rebuilt["areas"] == ["workbench"]

    # Archive the project: idea becomes archived and disappears from active stats.areas / open count.
    open_before = client.get("/api/stats").json()["open"]
    arch = client.put("/api/projects/workbench/archive", json={"archived": True}).json()
    assert arch["archived"] is True
    st = client.get("/api/stats").json()
    assert "workbench" not in st["areas"] and "workbench" in st["archived_areas"]
    assert client.get(f"/api/lines/{anchor}").json()["archived"] is True
    assert st["open"] == open_before - 1

    # Unarchive & restore line's automatic project.
    assert client.put("/api/projects/workbench/archive", json={"archived": False}).json()["archived"] is False
    restored = client.put(f"/api/lines/{anchor}/project", json={"project": ""}).json()
    assert restored["project"] == "tidepool" and restored["analyzed_project"] is None

    # Reassign a session's project and restore it.
    sid = one(con, "SELECT id FROM sessions WHERE automated=0 LIMIT 1")
    orig_proj = one(con, "SELECT project FROM sessions WHERE id=?", sid)
    s_moved = client.put(f"/api/sessions/{sid}/project", json={"project": "workbench"}).json()
    assert s_moved["project"] == "workbench" and s_moved["auto_project"] == orig_proj
    s_back = client.put(f"/api/sessions/{sid}/project", json={"project": ""}).json()
    assert s_back["project"] == orig_proj and s_back["auto_project"] is None

    # Delete custom empty project.
    assert client.delete("/api/projects/workbench").status_code == 200
    assert "workbench" not in {p["name"] for p in client.get("/api/projects").json()}


def test_report_pipeline_status_tracks_embed_analyze_and_link(store):
    _, con = store
    data = report.collect(con, habits_data={})
    pipe = data["stats"]["pipeline"]
    assert pipe["sessions_total"] == len(data["sessions"]) > 0
    assert pipe["sessions_analyzed"] == pipe["sessions_total"]
    assert pipe["sessions_pending_analyze"] == 0
    assert any(s["pipeline"]["stage"] == "linked" for s in data["sessions"])

    # Mark one session as un-analyzed and another as analyzed-but-unlinked.
    sids = [s["id"] for s in data["sessions"][:2]]
    con.execute("DELETE FROM analyzed WHERE session_id=?", (sids[0],))
    con.execute("UPDATE threads SET line_id=NULL WHERE session_id=?", (sids[1],))
    con.commit()
    data2 = report.collect(con, habits_data={})
    by_id = {s["id"]: s for s in data2["sessions"]}
    assert by_id[sids[0]]["pipeline"]["stage"] in ("pending_analyze", "pending_embed")
    assert by_id[sids[0]]["pipeline"]["analyze_state"] == "pending"
    assert data2["stats"]["pipeline"]["sessions_pending_analyze"] == 1
    if by_id[sids[1]]["pipeline"]["threads"] > 0:
        assert by_id[sids[1]]["pipeline"]["stage"] == "pending_link"
        assert data2["stats"]["pipeline"]["sessions_pending_link"] >= 1


def test_http_error_summary_extracts_upstream_message():
    import httpx
    req = httpx.Request("POST", "http://gateway.local/v1/chat/completions")
    r_json = httpx.Response(
        403,
        request=req,
        json={"error": {"type": "permission_error", "message": "key may not use model X"}},
    )
    msg = analyze.http_error_summary(r_json)
    assert "HTTP 403 Forbidden" in msg and "permission_error" in msg and "key may not use model X" in msg

    r_text = httpx.Response(502, request=req, text="bad\n  gateway   upstream")
    msg2 = analyze.http_error_summary(r_text)
    assert "HTTP 502" in msg2 and "bad gateway upstream" in msg2


def test_schedule_api_and_tick(client, store):
    from kifu import api
    _, con = store

    sc0 = client.get("/api/schedule").json()
    assert sc0["enabled"] is False and sc0["next_run"] is None

    # Invalid daily_time rejected
    assert client.put("/api/schedule", json={
        "enabled": True, "mode": "daily", "daily_time": "25:99", "kind": "pull"
    }).status_code == 422

    # Save interval schedule
    sc1 = client.put("/api/schedule", json={
        "enabled": True, "mode": "interval", "interval_minutes": 60, "daily_time": "03:00", "kind": "pull"
    }).json()
    assert sc1["enabled"] is True and sc1["interval_minutes"] == 60 and sc1["next_run"] is not None

    # Run-now triggers the configured kind
    r = client.post("/api/schedule/run-now", json={})
    assert r.status_code == 202 and client.started[-1] == "pull"

    # Tick before due does not trigger; tick after 61 minutes triggers once
    now = dt.datetime.now(dt.UTC)
    before_n = len(client.started)
    assert api._schedule_tick(con, now_utc=now + dt.timedelta(minutes=10)) is None
    assert len(client.started) == before_n
    assert api._schedule_tick(con, now_utc=now + dt.timedelta(minutes=65)) is not None
    assert len(client.started) == before_n + 1

    # Daily mode fires once after today's slot and then advances to tomorrow
    saved_at = dt.datetime(2026, 6, 1, 1, 0, tzinfo=dt.UTC).isoformat(timespec="seconds")
    con.execute(
        "INSERT OR REPLACE INTO settings(key, value, updated) VALUES ('schedule', ?, ?)",
        (json.dumps({"enabled": True, "mode": "daily", "daily_time": "03:00", "kind": "pull",
                     "last_run": None, "updated": saved_at}), saved_at),
    )
    con.commit()
    after_slot = dt.datetime(2026, 6, 1, 3, 5, tzinfo=dt.UTC)
    assert api._schedule_tick(con, now_utc=after_slot) is not None
    assert api._schedule_tick(con, now_utc=after_slot + dt.timedelta(minutes=5)) is None


def test_session_mark_reanalyze_and_batch_archive_no_threads(client, store):
    _, con = store
    sid = one(con, "SELECT id FROM sessions WHERE automated=0 LIMIT 1")
    # Remove its threads while keeping it analyzed -> becomes a no_threads session
    con.execute("DELETE FROM threads WHERE session_id=?", (sid,))
    con.commit()

    rep = client.get("/api/report").json()
    s0 = next(x for x in rep["sessions"] if x["id"] == sid)
    assert s0["pipeline"]["stage"] == "no_threads"
    assert rep["stats"]["pipeline"]["sessions_no_threads"] >= 1

    # Single archive & restore
    archived = client.put(f"/api/sessions/{sid}/mark", json={"state": "archived"}).json()
    assert archived["pipeline"]["stage"] == "archived" and archived["mark"]["state"] == "archived"
    restored = client.put(f"/api/sessions/{sid}/mark", json={"state": "open"}).json()
    assert restored["pipeline"]["stage"] == "no_threads" and restored["mark"] is None

    # Batch archive all no-thread sessions
    batch = client.post("/api/sessions/archive-no-threads", json={"session_ids": [sid]}).json()
    assert batch["archived"] == 1
    rep2 = client.get("/api/report").json()
    assert next(x for x in rep2["sessions"] if x["id"] == sid)["pipeline"]["stage"] == "archived"

    # Reanalyze resets both analyzed and session_marks -> back to pending_analyze / pending_embed
    reana = client.post(f"/api/sessions/{sid}/reanalyze", json={}).json()
    assert reana["mark"] is None and reana["pipeline"]["stage"] in ("pending_analyze", "pending_embed")
