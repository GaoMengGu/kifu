"""End-to-end verification of multi-device, multi-agent sync, distillation, and cross-session consolidation.

Simulates 3 distinct devices (macOS, Windows D:\\ drive, Linux) running 5 different coding agents
(Claude Code, Antigravity IDE, Codex CLI, Cline, Gemini CLI, DSH) pushing through the standalone
`skills/kifu-sync/scripts/kifu_push.py` CLI against the real FastAPI app with `KIFU_INGEST_KEY`
least-privilege authentication and zero server-side LLM API keys.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from kifu import api, config, embed, extract, link

REPO = Path(__file__).resolve().parent.parent


def _load_push_cli():
    script = REPO / "skills" / "kifu-sync" / "scripts" / "kifu_push.py"
    spec = importlib.util.spec_from_file_location("kifu_push_e2e", str(script))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _deterministic_embed(texts: list[str], **_kw) -> np.ndarray:
    """Topic-aware deterministic embeddings so auth-related threads cluster cleanly across devices."""
    vecs = []
    for text in texts:
        t = (text or "").lower()
        v = np.zeros(16, dtype=np.float32)
        if any(k in t for k in ("oauth", "login", "cookie", "auth", "限流", "登录", "鉴权")):
            v[0] = 1.0
            v[1] = 0.25
        elif any(k in t for k in ("cline", "csv", "导出")):
            v[2] = 1.0
        elif any(k in t for k in ("gemini", "hash", "向量")):
            v[3] = 1.0
        else:
            h = int(hashlib.sha256(t.encode()).hexdigest()[:8], 16)
            v[4 + (h % 12)] = 1.0
        n = np.linalg.norm(v)
        vecs.append(v / (n or 1.0))
    return np.vstack(vecs)


def test_cross_os_project_name_alignment():
    roots = ["~/code", "D:/code", "/srv/repos"]
    assert extract.project_name("/Users/ada/code/kifu", roots=roots) == "kifu"
    assert extract.project_name("/home/ada/code/kifu", roots=roots) == "kifu"
    assert extract.project_name(r"C:\Users\ada\code\kifu", roots=roots) == "kifu"
    assert extract.project_name(r"D:\code\kifu", roots=roots) == "kifu"
    assert extract.project_name(r"d:\code\kifu\sub", roots=roots) == "kifu/sub"
    assert extract.project_name("/srv/repos/kifu", roots=roots) == "kifu"


def test_multidevice_multiagent_sync_distill_and_consolidate_e2e(store, tmp_path, monkeypatch, capsys):
    cfg, con = store
    # Clear demo fixtures so assertions reflect strictly our 3-device synthetic world.
    con.executescript(
        "DELETE FROM marks; DELETE FROM projects; DELETE FROM session_projects; DELETE FROM session_marks;"
        "DELETE FROM notes; DELETE FROM noted; DELETE FROM threads; DELETE FROM lines; DELETE FROM moves;"
        "DELETE FROM moved_sessions; DELETE FROM vectors; DELETE FROM analyzed; DELETE FROM evidence;"
        "DELETE FROM turns; DELETE FROM sessions; DELETE FROM files;"
    )
    con.commit()
    api._invalidate()

    # Configure non-home Windows root D:/code alongside ~/code; disable server-side LLM API completely.
    cfg.project_roots = ["~/code", "D:/code"]
    cfg.backend = "none"
    cfg.embed_url = "http://embed.local/v1/embeddings"
    cfg.embed_model = "test-bge-m3"
    config.set_current(cfg)

    monkeypatch.setenv("KIFU_AUTH_KEY", "mgmt-secret-key")
    monkeypatch.setenv("KIFU_INGEST_KEY", "ingest-only-key")
    monkeypatch.setattr(embed, "embed_texts", _deterministic_embed)

    client = TestClient(api.app, base_url="http://127.0.0.1:8765")
    push = _load_push_cli()

    # Bridge kifu_push._http directly to in-process FastAPI TestClient.
    def _bridge_http(base_url, api_key, method, path, body=None, timeout=120, no_proxy=False):
        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        resp = client.request(method, path, json=body, headers=headers)
        if resp.status_code >= 400:
            raise SystemExit(f"HTTP {resp.status_code} from {base_url}{path}: {resp.text}")
        return resp.json() if resp.content else {}

    monkeypatch.setattr(push, "_http", _bridge_http)

    # Verify least-privilege key boundary: ingest key accesses /api/ingest/* but NOT /api/report.
    assert client.get("/api/ingest/status", headers={"Authorization": "Bearer ingest-only-key"}).status_code == 200
    assert client.get("/api/report", headers={"Authorization": "Bearer ingest-only-key"}).status_code == 401
    assert client.get("/api/report", headers={"Authorization": "Bearer mgmt-secret-key"}).status_code == 200

    # ---- Prepare realistic on-disk logs for 3 devices x 6 agent formats ----
    # Device A (macOS): Claude Code (UUID) + Cline (short numeric ID 1775)
    dev_a_claude = tmp_path / "dev_a" / "claude" / "proj-kifu"
    dev_a_claude.mkdir(parents=True)
    claude_uuid = "aaaaaaaa-1111-2222-3333-444444444444"
    (dev_a_claude / f"{claude_uuid}.jsonl").write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {
                    "type": "user",
                    "uuid": "u1",
                    "timestamp": "2026-04-01T09:00:00Z",
                    "cwd": "/Users/ada/code/kifu",
                    "gitBranch": "feat/auth",
                    "message": {"content": "实现访问密钥登录页和 Cookie 鉴权，测试密钥 sk-ant-api03-SECRETTOKEN1234567890123456"},
                },
                {
                    "type": "assistant",
                    "timestamp": "2026-04-01T09:05:00Z",
                    "cwd": "/Users/ada/code/kifu",
                    "message": {
                        "content": [
                            {"type": "text", "text": "已完成登录页前端与 HMAC Cookie 签发，后续再补登出吊销和限流。"},
                            {"type": "tool_use", "name": "Write", "input": {"file_path": "/Users/ada/code/kifu/kifu/auth.py"}},
                        ]
                    },
                },
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    dev_a_cline = tmp_path / "dev_a" / "cline"
    (dev_a_cline / "tasks" / "1775").mkdir(parents=True)
    (dev_a_cline / "state").mkdir()
    (dev_a_cline / "state" / "taskHistory.json").write_text(
        json.dumps([{"id": "1775", "cwdOnTaskInitialization": "/Users/ada/code/kifu"}]), encoding="utf-8"
    )
    (dev_a_cline / "tasks" / "1775" / "ui_messages.json").write_text(
        json.dumps([
            {"ts": 1775030400000, "type": "say", "say": "task", "text": "导出 CSV 报表"},
            {"ts": 1775030460000, "type": "say", "say": "text", "text": "已生成导出脚本。"},
        ]),
        encoding="utf-8",
    )

    # Device B (Windows D:\code\kifu): Antigravity IDE (UUID) + Cline (SAME short ID 1775!)
    agy_uuid = "bbbbbbbb-1111-2222-3333-444444444444"
    dev_b_agy = tmp_path / "dev_b" / "agy" / agy_uuid / ".system_generated" / "logs"
    dev_b_agy.mkdir(parents=True)
    agy_transcript = dev_b_agy / "transcript.jsonl"
    agy_records = [
        {
            "step_index": 0,
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "created_at": "2026-04-02T10:00:00Z",
            "content": "<USER_REQUEST>\n在 Windows 上继续完成访问密钥登录页的登出吊销和登录限流\n</USER_REQUEST>",
        },
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "created_at": "2026-04-02T10:10:00Z",
            "content": "已补充登出令牌吊销逻辑，反代 X-Forwarded-For 限流待验证。",
            "tool_calls": [
                {"name": "edit_file", "args": {"Path": '"D:\\code\\kifu\\kifu\\auth.py"'}},
            ],
        },
    ]
    agy_transcript.write_text("\n".join(json.dumps(r) for r in agy_records) + "\n", encoding="utf-8")

    dev_b_cline = tmp_path / "dev_b" / "cline"
    (dev_b_cline / "tasks" / "1775").mkdir(parents=True)
    (dev_b_cline / "state").mkdir()
    (dev_b_cline / "state" / "taskHistory.json").write_text(
        json.dumps([{"id": "1775", "cwdOnTaskInitialization": r"D:\code\kifu"}]), encoding="utf-8"
    )
    (dev_b_cline / "tasks" / "1775" / "ui_messages.json").write_text(
        json.dumps([
            {"ts": 1775116800000, "type": "say", "say": "task", "text": "Windows 端验证 CSV 导出编码"},
            {"ts": 1775116860000, "type": "say", "say": "text", "text": "已添加 UTF-8 BOM。"},
        ]),
        encoding="utf-8",
    )

    # Device C (Linux): Codex CLI (UUID) + Gemini CLI (projectHash recovery!) + DSH (.jsonl)
    codex_uuid = "cccccccc-1111-2222-3333-444444444444"
    dev_c_codex = tmp_path / "dev_c" / "codex" / "2026" / "04" / "03"
    dev_c_codex.mkdir(parents=True)
    (dev_c_codex / f"rollout-2026-04-03T11-00-00-{codex_uuid}.jsonl").write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {"timestamp": "2026-04-03T11:00:00Z", "type": "session_meta",
                 "payload": {"id": codex_uuid, "cwd": "/home/ada/code/kifu", "git": {"branch": "feat/auth"}}},
                {"timestamp": "2026-04-03T11:01:00Z", "type": "event_msg",
                 "payload": {"type": "user_message", "message": "在 Linux 服务器上验证访问密钥登录鉴权与 X-Forwarded-For 限流"}},
                {"timestamp": "2026-04-03T11:05:00Z", "type": "response_item",
                 "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "已补齐反代限流测试并全部通过。"}]}},
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    dev_c_gemini = tmp_path / "dev_c" / "gemini" / hashlib.sha256(b"/home/ada/code/kifu").hexdigest() / "chats"
    dev_c_gemini.mkdir(parents=True)
    (dev_c_gemini / "session-2026-04-03.json").write_text(
        json.dumps({
            "sessionId": "g-1",
            "projectHash": hashlib.sha256(b"/home/ada/code/kifu").hexdigest(),
            "messages": [
                {"id": "m1", "timestamp": "2026-04-03T12:00:00Z", "type": "user", "content": "测试外部向量接口连通性"},
                {"id": "m2", "timestamp": "2026-04-03T12:02:00Z", "type": "gemini", "content": "已通过 probe-embed 校验。"},
            ],
        }),
        encoding="utf-8",
    )
    dev_c_dsh = tmp_path / "dev_c" / "dsh"
    dev_c_dsh.mkdir(parents=True)
    (dev_c_dsh / "d-1.jsonl").write_text(
        "\n".join(
            json.dumps(r)
            for r in [
                {"role": "user", "ts": "2026-04-03T13:00:00Z", "cwd": "/home/ada/code/kifu", "branch": "main", "content": "检查同步脚本零漂移"},
                {"role": "assistant", "ts": "2026-04-03T13:02:00Z", "content": "校验通过。"},
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    state_a = str(tmp_path / "state_a.json")
    state_b = str(tmp_path / "state_b.json")
    state_c = str(tmp_path / "state_c.json")

    # ---- Stage 1: Multi-device collect via kifu_push.py ----
    def _run_push(argv: list[str]) -> dict:
        push.main(["--url", "http://127.0.0.1:8765", "--key", "ingest-only-key", *argv])
        return json.loads(capsys.readouterr().out)

    # Device A pushes Claude + Cline
    assert _run_push(["collect", "--tool", "claude", "--path", str(tmp_path / "dev_a" / "claude"), "--host", "macbook-pro", "--state", state_a])["total_pushed"] == 1
    assert _run_push(["collect", "--tool", "cline", "--path", str(dev_a_cline), "--host", "macbook-pro", "--state", state_a])["total_pushed"] == 1
    # Re-running Device A collect is a no-op (incremental pre-filter)
    assert _run_push(["collect", "--tool", "claude", "--path", str(tmp_path / "dev_a" / "claude"), "--host", "macbook-pro", "--state", state_a])["collected"] == 0

    # Device B pushes Antigravity + Cline (same task ID 1775, different host!)
    assert _run_push(["collect", "--tool", "antigravity", "--path", str(tmp_path / "dev_b" / "agy"), "--host", "win-pc", "--state", state_b])["total_pushed"] == 1
    assert _run_push(["collect", "--tool", "cline", "--path", str(dev_b_cline), "--host", "win-pc", "--state", state_b])["total_pushed"] == 1

    # Device C runs `--tool all` via monkeypatched default_tool_paths -> exercises cross-tool known_cwds recovery for Gemini!
    monkeypatch.setattr(
        push,
        "default_tool_paths",
        lambda: {
            "claude": [],
            "codex": [str(tmp_path / "dev_c" / "codex")],
            "gemini": [str(tmp_path / "dev_c" / "gemini")],
            "antigravity": [],
            "dsh": [str(dev_c_dsh)],
            "cline": [],
            "hermes": [],
            "opencode": [],
        },
    )
    res_c = _run_push(["collect", "--tool", "all", "--host", "ubuntu-dev", "--state", state_c])
    assert res_c["total_pushed"] == 3

    # Verify all 7 sessions exist, have zero ID collisions, share project='kifu', and secret was redacted!
    stored = {r["id"]: dict(r) for r in con.execute("SELECT id, host, tool, project FROM sessions").fetchall()}
    assert set(stored) == {
        claude_uuid,
        "cline-macbook-pro-1775",
        f"antigravity-{agy_uuid}",
        "cline-win-pc-1775",
        f"codex-{codex_uuid}",
        "gemini-ubuntu-dev-g-1",
        "dsh-ubuntu-dev-d-1",
    }
    assert all(r["project"] == "kifu" for r in stored.values()), f"Cross-OS project mismatch: {stored}"
    claude_prompt = con.execute("SELECT prompt FROM turns WHERE session_id=?", (claude_uuid,)).fetchone()[0]
    assert "SECRETTOKEN" not in claude_prompt and "[redacted:" in claude_prompt

    # Archiving a session on Web UI excludes it from Agent pull-pending!
    r_arch = client.put(
        "/api/sessions/dsh-ubuntu-dev-d-1/mark",
        json={"state": "archived"},
        headers={"Authorization": "Bearer mgmt-secret-key"},
    )
    assert r_arch.status_code == 200

    # ---- Stage 2: Cross-device Agent distillation (pull-pending -> push-analysis, zero server LLM!) ----
    pend = _run_push(["pull-pending", "--limit", "20"])
    assert pend["total_pending"] == 6
    pend_ids = {s["session_id"] for s in pend["sessions"]}
    assert "dsh-ubuntu-dev-d-1" not in pend_ids
    assert {claude_uuid, f"antigravity-{agy_uuid}", f"codex-{codex_uuid}"} <= pend_ids

    analysis_file = tmp_path / "analyses.json"
    analysis_file.write_text(
        json.dumps({
            "analyses": [
                {
                    "session_id": claude_uuid,
                    "threads": [{
                        "title": "访问密钥登录页与 Cookie 鉴权",
                        "kind": "feature",
                        "status": "started",
                        "summary": "在 macOS Claude Code 中完成登录页与 HMAC Cookie 签发，待补登出吊销与限流。",
                        "first_move": 1,
                        "last_move": 1,
                        "quote": "实现访问密钥登录页和 Cookie 鉴权",
                        "loose_ends": ["补充登出令牌吊销", "补充反代 X-Forwarded-For 限流"],
                        "next_step": "在 auth.py 实现登出吊销",
                        "keywords": ["auth", "login", "cookie"],
                    }],
                    "decisions": [{"text": "使用访问密钥登录页替代 HTTP Basic", "because": "避免浏览器弹窗并支持 Bearer", "quote": "实现访问密钥登录页"}],
                    "promises": [{"text": "补充反代限流与登出吊销", "because": "首轮先完成登录主流程", "quote": "后续再补登出吊销和限流"}],
                },
                {
                    "session_id": f"antigravity-{agy_uuid}",
                    "threads": [{
                        "title": "访问密钥登录登出吊销与限流",
                        "kind": "feature",
                        "status": "started",
                        "summary": "在 Windows Antigravity IDE 中继续推进登出吊销逻辑，反代限流待验证。",
                        "first_move": 1,
                        "last_move": 1,
                        "quote": "在 Windows 上继续完成访问密钥登录页的登出吊销和登录限流",
                        "loose_ends": ["补充反代 X-Forwarded-For 限流验证"],
                        "next_step": "在 Linux 服务器验证限流测试",
                        "keywords": ["auth", "login", "cookie", "限流"],
                    }],
                },
                {
                    "session_id": f"codex-{codex_uuid}",
                    "threads": [{
                        "title": "访问密钥登录鉴权与反代限流验证",
                        "kind": "feature",
                        "status": "started",
                        "summary": "在 Linux Codex CLI 中完成反代 X-Forwarded-For 限流验证，剩文档更新。",
                        "first_move": 1,
                        "last_move": 1,
                        "quote": "在 Linux 服务器上验证访问密钥登录鉴权与 X-Forwarded-For 限流",
                        "loose_ends": ["更新多设备部署安全文档"],
                        "next_step": "更新 SECURITY.md 与 README",
                        "keywords": ["auth", "login", "限流"],
                    }],
                },
            ]
        }),
        encoding="utf-8",
    )
    ana_res = _run_push(["push-analysis", str(analysis_file), "--analyzer", "agent:antigravity"])
    assert ana_res["processed"] == 3 and ana_res["threads_embedded"] == 3 and ana_res["linked"] is True

    # Immediately visible on Web UI as ONE unified cross-device, cross-agent line!
    rep = client.get("/api/report", headers={"Authorization": "Bearer mgmt-secret-key"}).json()
    assert len(rep["lines"]) == 1
    line = rep["lines"][0]
    assert line["n_sessions"] == 3
    assert set(line["tools"]) == {"claude", "antigravity", "codex"}
    assert [step["tool"] for step in line["journey"]] == ["claude", "antigravity", "codex"]
    assert line["areas"] == ["kifu"]
    assert len(line["decisions"]) == 1 and len(line["promises"]) == 1

    # ---- Stage 3: Cross-device cluster consolidation (pull-links -> push-links) ----
    links_pend = _run_push(["pull-links", "--limit", "10"])
    assert links_pend["total_pending"] == 1
    cluster = links_pend["clusters"][0]
    assert {m["host"] for m in cluster["members"]} == {"macbook-pro", "win-pc", "ubuntu-dev"}
    assert {m["tool"] for m in cluster["members"]} == {"claude", "antigravity", "codex"}

    links_file = tmp_path / "links.json"
    links_file.write_text(
        json.dumps({
            "consolidations": [{
                "input_hash": cluster["input_hash"],
                "same_idea": True,
                "title": "访问密钥登录、Cookie 吊销与反代限流（跨三端协同）",
                "summary": "从 macOS Claude Code 启动，经 Windows Antigravity 补齐登出吊销，在 Linux Codex 完成反代限流测试，仅剩文档收尾。",
                "status": "started",
                "loose_ends": ["更新多设备部署安全文档"],
                "next_step": "更新 SECURITY.md 与 README",
                "verdict": "核心代码与测试均已落地，仅剩最后一步文档收尾，非常值得立即完成。",
            }]
        }),
        encoding="utf-8",
    )
    link_res = _run_push(["push-links", str(links_file)])
    assert link_res["applied"] == 1 and link_res["lines"] == 1

    # Consolidated text persists on board and pull-links is now idempotently empty.
    rep2 = client.get("/api/report", headers={"Authorization": "Bearer mgmt-secret-key"}).json()
    assert rep2["lines"][0]["title"] == "访问密钥登录、Cookie 吊销与反代限流（跨三端协同）"
    assert rep2["lines"][0]["loose"] == ["更新多设备部署安全文档"]
    assert _run_push(["pull-links", "--limit", "10"])["total_pending"] == 0

    # Rebuilding lines again preserves Agent consolidation (no regression to fallback).
    link.build_lines(con, backend="agent", log=lambda _m: None)
    assert con.execute("SELECT title FROM lines").fetchone()[0] == "访问密钥登录、Cookie 吊销与反代限流（跨三端协同）"

    # ---- Stage 4: Incremental session growth triggers re-distillation + one-shot push-bundle ----
    agy_records.append({
        "step_index": 2,
        "type": "USER_INPUT",
        "source": "USER_EXPLICIT",
        "created_at": "2026-04-04T09:00:00Z",
        "content": "<USER_REQUEST>\n已更新 SECURITY.md 和 README 文档\n</USER_REQUEST>",
    })
    agy_transcript.write_text("\n".join(json.dumps(r) for r in agy_records) + "\n", encoding="utf-8")
    res_b2 = _run_push(["collect", "--tool", "antigravity", "--path", str(tmp_path / "dev_b" / "agy"), "--host", "win-pc", "--state", state_b])
    assert res_b2["total_pushed"] == 1
    pend_after_growth = _run_push(["pull-pending", "--limit", "20"])
    assert f"antigravity-{agy_uuid}" in {s["session_id"] for s in pend_after_growth["sessions"]}

    bundle_file = tmp_path / "bundle.json"
    bundle_file.write_text(
        json.dumps({
            "tool": "custom",
            "host": "ipad-web",
            "sessions": [{
                "id": "web-01",
                "project": "kifu",
                "title": "一站式打包提交验证",
                "turns": [{"ts": "2026-04-04T10:00:00Z", "prompt": "测试 bundle 一站式提交", "reply": "已入库并自动上墙。"}],
                "threads": [{
                    "title": "验证 push-bundle 一站式提炼",
                    "kind": "feature",
                    "status": "proposed",
                    "summary": "测试单次请求完成会话入库与提炼上墙。",
                    "first_move": 1,
                    "last_move": 1,
                    "quote": "测试 bundle 一站式提交",
                    "loose_ends": ["补充线上监控指标"],
                    "next_step": "查看看板卡片",
                    "keywords": ["bundle"],
                }],
            }],
        }),
        encoding="utf-8",
    )
    b_res = _run_push(["push-bundle", str(bundle_file)])
    assert b_res["sessions"]["ingested"] == 1 and b_res["analysis"]["linked"] is True
    rep3 = client.get("/api/report", headers={"Authorization": "Bearer mgmt-secret-key"}).json()
    assert any(x["title"] == "验证 push-bundle 一站式提炼" for x in rep3["lines"])


def test_dsh_v4_zstd_parsing_noise_filtering_and_warnings(tmp_path, monkeypatch):
    import shutil
    import subprocess

    from kifu.parsers import common, tools

    dsh_root = tmp_path / "dsh_sessions"
    sess_uuid = "e15af1f4-650e-430e-ba2d-51bcdb150f72"
    sess_dir = dsh_root / "D-DSH-Common" / f"session-{sess_uuid}"
    sess_dir.mkdir(parents=True)

    records = [
        {"type": "session/meta", "timestamp": "2026-12-07T02:00:00Z", "data": {"cwd": "D:/DSH/Common", "title": "DSH v4 审计"}},
        # Harness noise without source -> must be filtered
        {"type": "user/message", "timestamp": "2026-12-07T02:00:01Z", "data": {"content": "<system-reminder>Internal prompt</system-reminder>"}},
        {"type": "user/message", "timestamp": "2026-12-07T02:00:02Z", "data": {"content": "Time sampled while preparing turn 1: 2026-12-07"}},
        {"type": "user/message", "timestamp": "2026-12-07T02:00:03Z", "data": {"content": "This is an automatically generated checkpoint condensing an earlier span of the conversation"}},
        # Non-user source -> must be skipped
        {"type": "user/message", "timestamp": "2026-12-07T02:00:04Z", "data": {"source": {"kind": "system"}, "content": "Policy reminder"}},
        # Turn 1: real user message + DSH v4 assistant/message with data.message.content (data.content is None!)
        {"type": "user/message", "timestamp": "2026-12-07T02:01:00Z", "data": {"source": {"kind": "user"}, "content": "帮我排查 DSH zstd 解析问题"}},
        {
            "type": "assistant/message",
            "timestamp": "2026-12-07T02:01:15Z",
            "data": {
                "content": None,
                "turn": 1,
                "step": 1,
                "message": {
                    "role": "assistant",
                    "content": [
                        {"type": "thinking", "text": "hidden reasoning"},
                        {"type": "text", "text": "已定位根因：assistant 正文位于 data.message.content。"},
                    ],
                },
            },
        },
        # Turn 2: real user message where only assistant/attempt exists -> must fallback instead of empty reply
        {"type": "user/message", "timestamp": "2026-12-07T02:02:00Z", "data": {"source": {"kind": "user"}, "content": "顺便看看空回复原因"}},
        {
            "type": "assistant/attempt",
            "timestamp": "2026-12-07T02:02:10Z",
            "data": {"turn": 2, "step": 1, "message": {"content": [{"type": "text", "text": "部分轮次只有 assistant/attempt 记录，需兜底提取。"}]}},
        },
        # Turn 3: agent/inbox/spliced user prompt + streaming assistant chunks
        {
            "type": "agent/inbox/spliced",
            "timestamp": "2026-12-07T02:03:00Z",
            "data": {"inserted": [{"source": {"kind": "user"}, "role": "user", "content": "测试流式输出合并"}]},
        },
        {"type": "assistant/message", "timestamp": "2026-12-07T02:03:05Z", "data": {"turn": 3, "step": 1, "stream": True, "message": {"content": [{"type": "text", "text": "第一段，"}]}}},
        {"type": "assistant/message", "timestamp": "2026-12-07T02:03:06Z", "data": {"turn": 3, "step": 1, "stream": True, "message": {"content": [{"type": "text", "text": "第二段完成。"}]}}},
    ]
    jsonl_text = "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n"

    # Write plain .jsonl first to verify parsing unconditionally, plus .jsonl.zstd when zstd is available
    plain_path = sess_dir / "session.v4.jsonl"
    plain_path.write_text(jsonl_text, encoding="utf-8")

    warns: list[str] = []
    items = tools.collect_dsh(str(dsh_root), "cmiebim-win", warnings=warns)
    assert len(items) == 1
    assert warns == []
    _, _, _, wire = items[0]
    assert wire["id"] == sess_uuid  # bare UUID from session-<uuid> parent directory
    assert wire["cwd"] == "D:/DSH/Common"
    assert len(wire["turns"]) == 3
    assert wire["turns"][0]["prompt"] == "帮我排查 DSH zstd 解析问题"
    assert "data.message.content" in wire["turns"][0]["reply"]
    assert "hidden reasoning" not in wire["turns"][0]["reply"]
    assert "assistant/attempt" in wire["turns"][1]["reply"]
    assert wire["turns"][2]["prompt"] == "测试流式输出合并"
    assert wire["turns"][2]["reply"] == "第一段，第二段完成。"

    # Verify .jsonl.zstd compression path when a backend is present
    plain_path.unlink()
    zstd_path = sess_dir / "session.v4.jsonl.zstd"
    if shutil.which("zstd"):
        subprocess.run(["zstd", "-q", "-o", str(zstd_path)], input=jsonl_text.encode("utf-8"), check=True)
        z_items = tools.collect_dsh(str(dsh_root), "cmiebim-win", warnings=[])
        assert len(z_items) == 1 and z_items[0][3]["id"] == sess_uuid and len(z_items[0][3]["turns"]) == 3
    else:
        zstd_path.write_bytes(b"fake-zstd")

    # Verify explicit warning (never silent skip) when zstd backend is unavailable
    def _boom(_path):
        raise common.ZstdUnavailableError("no zstd")

    monkeypatch.setattr(tools, "open_text_stream", _boom)
    miss_warns: list[str] = []
    assert tools.collect_dsh(str(dsh_root), "cmiebim-win", warnings=miss_warns) == []
    assert any("compressed .zst/.zstd" in w for w in miss_warns)

    # Verify explicit warning when directory is non-empty but matches 0 known session patterns
    weird_dir = tmp_path / "dsh_unknown"
    weird_dir.mkdir()
    (weird_dir / "notes.bin").write_bytes(b"123")
    empty_warns: list[str] = []
    assert tools.collect_dsh(str(weird_dir), "cmiebim-win", warnings=empty_warns) == []
    assert any("matched 0 known session files" in w for w in empty_warns)


def test_kifu_push_status_ingest_key_global_flags_and_mcp_local(tmp_path, monkeypatch, capsys):
    import sys

    from kifu import db, ingest, report

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        f'data_dir = "{data_dir.as_posix()}"\n'
        f'language = "简体中文"\n'
        f'embed_url = "http://mock-embed.local/v1"\n'
        f'allowed_hosts = ["127.0.0.1", "localhost"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("KIFU_CONFIG", str(cfg_file))
    monkeypatch.setenv("KIFU_AUTH_KEY", "mgmt-secret-key")
    monkeypatch.setenv("KIFU_INGEST_KEY", "ingest-only-key")
    config.set_current(config.load(str(cfg_file)))
    with db.managed() as con:
        assert con.execute("SELECT 1").fetchone()[0] == 1
    api._invalidate()
    monkeypatch.setattr(embed, "embed_texts", _deterministic_embed)
    monkeypatch.setattr(ingest.embed, "embed_texts", _deterministic_embed)
    monkeypatch.setattr(report, "habits", type("H", (), {"compute": staticmethod(lambda _c: {})})())

    client = TestClient(api.app, base_url="http://127.0.0.1")
    push = _load_push_cli()

    def _bridge_http(base_url, api_key, method, path, body=None, timeout=120, no_proxy=False):
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        r = client.request(method, path, json=body, headers=headers)
        if r.status_code >= 400:
            raise push.KifuHttpError(f"HTTP {r.status_code}: {r.text}", status=r.status_code)
        return r.json()

    monkeypatch.setattr(push, "_http", _bridge_http)

    # 1. P5 + P6: status with least-privilege KIFU_INGEST_KEY AND global flags AFTER subcommand
    push.main(["status", "--url", "http://127.0.0.1", "--key", "ingest-only-key", "--no-proxy"])
    st_out = json.loads(capsys.readouterr().out)
    assert st_out["health"]["authenticated"] is False
    assert st_out["health"]["ingest_authenticated"] is True
    assert st_out["ingest_authenticated"] is True
    assert st_out["ingest"]["pending_sessions"] == 0

    # Also works with global flags BEFORE subcommand
    push.main(["--url", "http://127.0.0.1", "--key", "ingest-only-key", "status"])
    st_out2 = json.loads(capsys.readouterr().out)
    assert st_out2["ingest_authenticated"] is True

    # 2. mcp-local stdio MCP server: initialize -> tools/list -> kifu_local_status -> kifu_collect_local
    dsh_dir = tmp_path / "dsh_local"
    sdir = dsh_dir / "demo" / "session-11111111-2222-3333-4444-555555555555"
    sdir.mkdir(parents=True)
    (sdir / "session.v4.jsonl").write_text(
        json.dumps({"type": "user/message", "timestamp": "2026-12-07T03:00:00Z", "data": {"source": {"kind": "user"}, "content": "通过 mcp-local 采集本地 DSH 会话"}})
        + "\n"
        + json.dumps({"type": "assistant/message", "timestamp": "2026-12-07T03:00:05Z", "data": {"message": {"content": [{"type": "text", "text": "已完成本地采集。"}]}}})
        + "\n",
        encoding="utf-8",
    )

    state_file = str(tmp_path / "mcp_local_state.json")
    rpc_lines = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "kifu_local_status", "arguments": {}}},
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "kifu_collect_local", "arguments": {"tool": "dsh", "path": str(dsh_dir)}},
        },
    ]
    import io as _io

    monkeypatch.setattr(sys, "stdin", _io.StringIO("\n".join(json.dumps(x) for x in rpc_lines) + "\n"))
    push.main(["mcp-local", "--url", "http://127.0.0.1", "--key", "ingest-only-key", "--host", "win-box", "--state", state_file])
    resps = [json.loads(ln) for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    assert [r["id"] for r in resps] == [1, 2, 3, 4]
    assert resps[0]["result"]["serverInfo"]["name"] == "kifu-local"
    assert [t["name"] for t in resps[1]["result"]["tools"]] == ["kifu_local_status", "kifu_collect_local", "kifu_context_local"]
    loc_st = json.loads(resps[2]["result"]["content"][0]["text"])
    assert loc_st["remote"]["ingest_authenticated"] is True
    col_out = json.loads(resps[3]["result"]["content"][0]["text"])
    assert col_out["total_pushed"] == 1
    assert col_out["by_tool"] == {"dsh": 1}

    # Verify session landed in Kifu DB (non-claude sessions are stored as '<tool>-<uuid>')
    with db.managed() as con:
        row = con.execute("SELECT id, tool, host FROM sessions WHERE id=?", ("dsh-11111111-2222-3333-4444-555555555555",)).fetchone()
        assert row is not None and row["tool"] == "dsh" and row["host"] == "win-box"


def test_skill_frontmatter_yaml_validation():
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_skill_push", REPO / "scripts" / "build_skill_push.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    assert mod.check_skill_frontmatter() == []
