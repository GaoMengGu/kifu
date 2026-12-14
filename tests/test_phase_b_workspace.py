"""Phase B tests: cross-device /api/context, rule approval & AGENTS/SKILL/Obsidian export, Webhooks, Cursor & web chat import."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sqlite3
import sys
import zipfile
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient

from kifu import api, config, db, embed, ingest, report
from kifu.parsers import tools as parser_tools
from kifu.server import notify

REPO = Path(__file__).resolve().parent.parent


def _load_push_cli():
    script = REPO / "skills" / "kifu-sync" / "scripts" / "kifu_push.py"
    spec = importlib.util.spec_from_file_location("kifu_push_phase_b", str(script))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _fake_embed(texts: list[str], **_kw) -> np.ndarray:
    vecs = []
    for text in texts:
        v = np.zeros(16, dtype=np.float32)
        h = int(hashlib.sha256((text or "").encode()).hexdigest()[:8], 16)
        v[h % 16] = 1.0
        vecs.append(v)
    return np.vstack(vecs)


def _setup_env(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        f'data_dir = "{data_dir.as_posix()}"\n'
        f'language = "简体中文"\n'
        f'project_roots = ["~/code", "D:/code"]\n'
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
    monkeypatch.setattr(embed, "embed_texts", _fake_embed)
    monkeypatch.setattr(ingest.embed, "embed_texts", _fake_embed)
    monkeypatch.setattr(report, "habits", type("H", (), {"compute": staticmethod(lambda _c: {})})())
    return TestClient(api.app, base_url="http://127.0.0.1")


def test_context_rules_approval_export_and_cli_sync(tmp_path, monkeypatch, capsys):
    client = _setup_env(tmp_path, monkeypatch)
    mgmt = {"Authorization": "Bearer mgmt-secret-key"}
    ing = {"Authorization": "Bearer ingest-only-key"}

    # Seed one session + thread + decision + promise via MCP kifu_push_analysis
    push_res = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "kifu_push_analysis",
                "arguments": {
                    "analyses": [
                        {
                            "session_id": "gemini-phaseb-ctx",
                            "project": "kifu",
                            "title": "Phase B 架构评审",
                            "threads": [
                                {
                                    "title": "实现跨设备开局 3 秒简报与规则审批",
                                    "kind": "idea",
                                    "status": "started",
                                    "summary": "为多设备编码 Agent 提供 300 Token 以内的开局简报与人工审批规则导出。",
                                    "loose_ends": ["落地 sync-rules 到 AGENTS.md"],
                                    "next_step": "编写 workspace 路由与测试",
                                }
                            ],
                            "decisions": [
                                {
                                    "text": "kifu/parsers 必须保持纯标准库可静态导入",
                                    "because": "保证单文件 kifu_push.py 零依赖运行",
                                }
                            ],
                            "promises": [{"text": "补充 Cursor 与 ChatGPT 导入单测"}],
                        }
                    ]
                },
            },
        },
        headers=ing,
    )
    assert push_res.status_code == 200 and push_res.json()["result"]["isError"] is False

    # 1. Propose a candidate rule via MCP kifu_rules (must stay 'candidate', never auto-approved!)
    prop = client.post(
        "/mcp?mode=work",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "kifu_rules",
                "arguments": {
                    "action": "propose",
                    "scope": "kifu",
                    "rule": "修改 parsers 后必须运行 build_skill_push.py",
                    "why": "避免单文件漂移",
                },
            },
        },
        headers=ing,
    )
    assert prop.status_code == 200 and prop.json()["result"]["isError"] is False
    proposed = json.loads(prop.json()["result"]["content"][0]["text"])["proposed"]
    assert proposed["status"] == "candidate" and proposed["scope"] == "project:kifu"

    # Candidate rule must NOT appear in /api/context or approved export before human approval
    ctx_before = client.get("/api/context", params={"cwd": "D:/code/kifu"}, headers=ing)
    assert ctx_before.status_code == 200
    assert ctx_before.json()["area"] == "kifu"
    assert ctx_before.json()["rules"] == []
    assert len(ctx_before.json()["ideas"]) == 1
    assert len(ctx_before.json()["promises"]) == 1
    assert len(ctx_before.json()["decisions"]) == 1

    # 2. Preview candidates must NOT dump one-off ADR decisions into AGENTS.md;
    # verify high-recall 3-channel pull_candidates (strong directives + positive preferences +
    # long-message window + standing decisions + pagination, while rejecting questions/pasted noise)!
    long_prompt = ("背景说明与上下文铺垫。" * 85) + "另外在写提交前务必保持零新增运行时依赖并先跑完整测试门禁。"
    with db.managed() as dcon:
        dcon.executemany(
            "INSERT INTO turns (session_id, idx, ts, prompt, reply) VALUES (?, ?, ?, ?, ?)",
            [
                ("gemini-phaseb-ctx", 10, "2026-04-01T10:00:00Z", "不要为了单次迁移新增一次性开关参数，保持架构克制", "收到"),
                ("gemini-phaseb-ctx", 11, "2026-04-01T10:05:00Z", "不要在这里增加临时参数吗？", "说明"),
                ("gemini-phaseb-ctx", 12, "2026-04-01T10:06:00Z", "<send_user_message_question_reply>不要这样</send_user_message_question_reply>", "收到"),
                ("gemini-phaseb-ctx", 13, "2026-04-01T10:07:00Z", "更新概要请保持中英双语说明，中文放前面，英文折叠", "收到"),
                ("gemini-phaseb-ctx", 14, "2026-04-01T10:08:00Z", long_prompt, "收到"),
                ("gemini-phaseb-ctx", 15, "2026-04-01T10:09:00Z", "### 排查日志摘录\n必须先交换信令再打洞，这是别人贴出来的文档。", "收到"),
            ],
        )
        dcon.commit()

    cand_prev = client.get("/api/approved-rules/candidates-preview", params={"project": "kifu"}, headers=mgmt).json()
    assert cand_prev["total"] == 0
    assert cand_prev["raw_corrections_count"] == 3
    assert cand_prev["standing_decisions_count"] == 1

    pull_p1 = client.post(
        "/mcp?mode=work",
        json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "kifu_rules", "arguments": {"action": "pull_candidates", "scope": "kifu", "limit": 2, "offset": 0}}},
        headers=ing,
    )
    assert pull_p1.status_code == 200 and pull_p1.json()["result"]["isError"] is False
    p1 = json.loads(pull_p1.json()["result"]["content"][0]["text"])
    assert p1["total_available"] == 3 and p1["has_more"] is True and p1["next_offset"] == 2
    assert len(p1["corrections"]) == 2
    assert all(c["signal"] == "strong" for c in p1["corrections"])
    assert any("零新增运行时依赖" in c["text"] for c in p1["corrections"])
    assert len(p1["standing_decisions"]) == 1 and "纯标准库" in p1["standing_decisions"][0]["text"]

    pull_p2 = client.post(
        "/mcp?mode=work",
        json={"jsonrpc": "2.0", "id": 31, "method": "tools/call", "params": {"name": "kifu_rules", "arguments": {"action": "pull_candidates", "scope": "kifu", "limit": 2, "offset": 2}}},
        headers=ing,
    )
    assert pull_p2.status_code == 200 and pull_p2.json()["result"]["isError"] is False
    p2 = json.loads(pull_p2.json()["result"]["content"][0]["text"])
    assert p2["has_more"] is False and p2["standing_decisions"] == []
    assert len(p2["corrections"]) == 1
    assert p2["corrections"][0]["signal"] == "preference" and "中英双语" in p2["corrections"][0]["text"]

    batch_prop = client.post(
        "/mcp?mode=work",
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "kifu_rules",
                "arguments": {
                    "action": "propose",
                    "rules": [
                        {"rule": "不要为了单次历史迁移引入一次性兼容开关", "scope": "global", "why": "避免遗留技术债"},
                    ],
                },
            },
        },
        headers=ing,
    )
    assert batch_prop.status_code == 200 and batch_prop.json()["result"]["isError"] is False
    batch_body = json.loads(batch_prop.json()["result"]["content"][0]["text"])
    assert batch_body["proposed_count"] == 1 and batch_body["proposed"][0]["status"] == "candidate"

    assert client.post("/api/approved-rules/seed", json={"project": "kifu"}, headers=ing).status_code == 401

    listed = client.get("/api/approved-rules", headers=mgmt).json()
    assert listed["total"] == 2
    assert listed["counts"]["candidate"] == 2 and listed["counts"]["approved"] == 0

    approve = client.put(f"/api/approved-rules/{proposed['id']}", json={"status": "approved"}, headers=mgmt)
    assert approve.status_code == 200 and approve.json()["status"] == "approved"

    # Batch dismiss remaining candidate then batch delete dismissed
    bd = client.post("/api/approved-rules/batch", json={"action": "dismiss", "status_filter": "candidate"}, headers=mgmt).json()
    assert bd["affected"] == 1
    bp = client.post("/api/approved-rules/batch", json={"action": "delete", "status_filter": "dismissed"}, headers=mgmt).json()
    assert bp["affected"] == 1

    # Now /api/context includes the approved rule and stays ultra-compact
    ctx_after = client.get("/api/context", params={"project": "kifu"}, headers=ing).json()
    assert len(ctx_after["rules"]) == 1
    assert "build_skill_push.py" in ctx_after["text"]
    assert ctx_after["approx_tokens"] < 300

    # Export as fenced AGENTS.md and valid quoted SKILL.md (must exclude human-only review rationale `why`!)
    exp_agents = client.get("/api/approved-rules/export", params={"scope": "kifu", "format": "agents_md"}, headers=ing).json()
    assert "<!-- kifu:rules:start -->" in exp_agents["content"] and exp_agents["count"] == 1
    assert "build_skill_push.py" in exp_agents["content"] and "避免单文件漂移" not in exp_agents["content"]
    exp_skill = client.get("/api/approved-rules/export", params={"scope": "kifu", "format": "skill_md"}, headers=ing).json()
    assert 'description: "' in exp_skill["content"] and "build_skill_push.py" in exp_skill["content"]
    assert "避免单文件漂移" not in exp_skill["content"]

    # Export Obsidian Markdown (.zip and JSON)
    zip_res = client.get("/api/export/markdown", params={"project": "kifu", "format": "zip"}, headers=ing)
    assert zip_res.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_res.content), "r") as zf:
        names = set(zf.namelist())
        assert "Index.md" in names
        assert "Rules/AGENTS-rules.md" in names
        assert any(n.startswith("Projects/kifu/Ideas/") for n in names)
        assert "Projects/kifu/Decisions.md" in names

    # 3. Verify standalone kifu_push.py context, sync-rules (idempotent!), export-md, and mcp-local kifu_context_local
    push = _load_push_cli()

    def _bridge_http(base_url, api_key, method, path, body=None, timeout=120, no_proxy=False):
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        r = client.request(method, path, json=body, headers=headers)
        if r.status_code >= 400:
            raise push.KifuHttpError(f"HTTP {r.status_code}: {r.text}", status=r.status_code)
        return r.json()

    monkeypatch.setattr(push, "_http", _bridge_http)

    push.main(["context", "--project", "kifu", "--url", "http://127.0.0.1", "--key", "ingest-only-key"])
    assert "Kifu 上下文简报 · kifu" in capsys.readouterr().out

    # sync-rules preserves user-written content and updates fenced block idempotently
    repo_dir = tmp_path / "myrepo"
    repo_dir.mkdir()
    agents_file = repo_dir / "AGENTS.md"
    agents_file.write_text("# My Custom Rules\n\nKeep tests fast.\n", encoding="utf-8")
    push.main(["sync-rules", "--cwd", str(repo_dir), "--project", "kifu", "--url", "http://127.0.0.1", "--key", "ingest-only-key"])
    capsys.readouterr()
    first_sync = agents_file.read_text(encoding="utf-8")
    assert "# My Custom Rules" in first_sync and "build_skill_push.py" in first_sync
    # Run twice -> no duplicate fence blocks!
    push.main(["sync-rules", "--cwd", str(repo_dir), "--project", "kifu", "--url", "http://127.0.0.1", "--key", "ingest-only-key"])
    capsys.readouterr()
    assert agents_file.read_text(encoding="utf-8") == first_sync

    # export-md writes vault to disk
    vault_dir = tmp_path / "vault"
    push.main(["export-md", "--out", str(vault_dir), "--project", "kifu", "--url", "http://127.0.0.1", "--key", "ingest-only-key"])
    capsys.readouterr()
    assert (vault_dir / "Index.md").is_file()

    # mcp-local kifu_context_local
    rpc = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "kifu_context_local", "arguments": {"project": "kifu"}}}) + "\n"
    monkeypatch.setattr(sys, "stdin", io.StringIO(rpc))
    push.main(["mcp-local", "--url", "http://127.0.0.1", "--key", "ingest-only-key"])
    resp = json.loads(capsys.readouterr().out.strip())
    assert resp["result"]["isError"] is False
    assert json.loads(resp["result"]["content"][0]["text"])["area"] == "kifu"


def test_webhook_config_masking_provider_formats_and_test_send(tmp_path, monkeypatch):
    client = _setup_env(tmp_path, monkeypatch)
    mgmt = {"Authorization": "Bearer mgmt-secret-key"}

    # Reject non-http(s) URL
    bad = client.put("/api/webhook", json={"enabled": True, "url": "file:///etc/passwd"}, headers=mgmt)
    assert bad.status_code == 422

    # Save Feishu webhook with HMAC secret & public_url -> GET must mask secret & URL
    saved = client.put(
        "/api/webhook",
        json={
            "enabled": True,
            "url": "https://open.feishu.cn/open-apis/bot/v2/hook/secret-token-12345",
            "secret": "feishu-sign-secret",
            "public_url": "https://kifu.example.com",
            "top_ideas": 5,
            "only_when_actionable": True,
            "sections": {"ideas": True, "promises": True, "rules": True, "pending": False},
            "provider": "auto",
        },
        headers=mgmt,
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["url_configured"] is True and body["secret_configured"] is True
    assert "secret-token-12345" not in body["url_masked"]
    assert "feishu-sign-secret" not in json.dumps(body)
    assert body["top_ideas"] == 5 and body["only_when_actionable"] is True
    assert body["sections"]["pending"] is False

    # Live preview endpoint reflects overrides
    prev = client.post(
        "/api/webhook/preview",
        json={"provider": "bark", "public_url": "https://kifu.example.com"},
        headers=mgmt,
    )
    assert prev.status_code == 200
    prev_body = prev.json()
    assert prev_body["provider"] == "bark"
    assert prev_body["payload"]["url"] == "https://kifu.example.com"
    assert prev_body["payload"]["group"] == "Kifu"

    # Provider payload & HMAC signing checks (Feishu, WeCom, DingTalk, Telegram)
    kind_f, pay_f = notify.format_payload("feishu", "https://open.feishu.cn/open-apis/bot/v2/hook/x", "T", "B", secret="sec", now_ts=1700000000)
    assert kind_f == "feishu" and pay_f["msg_type"] == "text" and pay_f["timestamp"] == "1700000000" and pay_f["sign"]
    kind_w, pay_w = notify.format_payload("auto", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x", "T", "B")
    assert kind_w == "wecom" and pay_w["msgtype"] == "markdown"
    kind_d, pay_d = notify.format_payload("auto", "https://oapi.dingtalk.com/robot/send?access_token=x", "T", "B")
    assert kind_d == "dingtalk" and pay_d["msgtype"] == "markdown"
    signed_dt = notify._dingtalk_signed_url("https://oapi.dingtalk.com/robot/send?access_token=x", "dt-sec", 1700000000000)
    assert "&timestamp=1700000000000&sign=" in signed_dt
    kind_tg, pay_tg = notify.format_payload("telegram", "https://api.telegram.org/bot123/sendMessage", "T", "B", chat_id="-10099")
    assert kind_tg == "telegram" and pay_tg["chat_id"] == "-10099"
    assert pay_tg["link_preview_options"] == {"is_disabled": True}
    assert notify._normalize_target_url("bark", "https://api.day.app/mykey/", "", 1700000000) == "https://api.day.app/mykey"

    # Official vendor JSON error-code verification (catches HTTP 200 silent failures!)
    assert notify.check_vendor_response("feishu", '{"code":0,"msg":"success"}') is None
    assert "19021" in (notify.check_vendor_response("feishu", '{"code":19021,"msg":"sign match fail"}') or "")
    assert notify.check_vendor_response("wecom", '{"errcode":0,"errmsg":"ok"}') is None
    assert "93000" in (notify.check_vendor_response("wecom", '{"errcode":93000,"errmsg":"invalid"}') or "")
    assert notify.check_vendor_response("dingtalk", '{"errcode":0,"errmsg":"ok"}') is None
    assert "310000" in (notify.check_vendor_response("dingtalk", '{"errcode":310000,"errmsg":"sign not match"}') or "")
    assert notify.check_vendor_response("telegram", '{"ok":true,"result":{}}') is None
    assert "chat not found" in (notify.check_vendor_response("telegram", '{"ok":false,"description":"Bad Request: chat not found"}') or "")
    assert notify.check_vendor_response("bark", '{"code":200,"message":"success"}') is None
    assert "400" in (notify.check_vendor_response("bark", '{"code":400,"message":"device token empty"}') or "")

    # Mock outbound POST: first verify Feishu HTTP 200 business error is caught as 502 error
    monkeypatch.setattr(notify, "_post_json", lambda url, payload, timeout=10: (200, '{"code":19021,"msg":"sign match fail"}'))
    fail_res = client.post("/api/webhook/test", headers=mgmt)
    assert fail_res.status_code == 502 and "19021" in fail_res.json()["detail"]

    # Then verify valid Feishu HTTP 200 code=0 succeeds and records history
    sent_calls = []

    def _fake_post(url, payload, timeout=10):
        sent_calls.append((url, payload))
        return 200, '{"code":0,"msg":"success"}'

    monkeypatch.setattr(notify, "_post_json", _fake_post)
    test_res = client.post("/api/webhook/test", headers=mgmt)
    assert test_res.status_code == 200
    assert test_res.json()["sent"] is True and test_res.json()["provider"] == "feishu"
    assert len(sent_calls) == 1 and sent_calls[0][0].endswith("secret-token-12345")
    assert "sign" in sent_calls[0][1]

    # Quiet mode skips scheduled digest when DB has nothing actionable
    with db.managed() as dcon:
        quiet_res = notify.send_digest(dcon, trigger="schedule", job_status="done", force=False)
        assert quiet_res["skipped"] is True and quiet_res["reason"] == "nothing_actionable"

    after = client.get("/api/webhook", headers=mgmt).json()
    assert after["last_status"] == "ok" and after["last_sent"] is not None
    assert len(after["history"]) == 2 and after["history"][0]["status"] == "ok" and after["history"][1]["status"] == "error"


def test_cursor_sqlite_collector_and_web_chat_export_import(tmp_path, monkeypatch):
    client = _setup_env(tmp_path, monkeypatch)
    ing = {"Authorization": "Bearer ingest-only-key"}

    # 1. Build a real Cursor state.vscdb with cursorDiskKV (composerData + bubbleId)
    db_path = tmp_path / "state.vscdb"
    con = sqlite3.connect(db_path)
    con.execute("CREATE TABLE cursorDiskKV (key TEXT PRIMARY KEY, value TEXT)")
    cid = "22222222-3333-4444-5555-666666666666"
    composer = {
        "composerId": cid,
        "name": "Cursor 架构优化会话",
        "createdAt": 1796601600000,
        "lastUpdatedAt": 1796601900000,
        "workspaceUris": ["file:///D:/code/kifu"],
        "fullConversationHeadersOnly": [
            {"bubbleId": "b1", "type": 1},
            {"bubbleId": "b2", "type": 2},
        ],
    }
    con.execute("INSERT INTO cursorDiskKV VALUES (?, ?)", (f"composerData:{cid}", json.dumps(composer)))
    con.execute(
        "INSERT INTO cursorDiskKV VALUES (?, ?)",
        (f"bubbleId:{cid}:b1", json.dumps({"bubbleId": "b1", "type": 1, "text": "帮我给 Kifu 增加 Cursor 解析器", "createdAt": 1796601600000})),
    )
    con.execute(
        "INSERT INTO cursorDiskKV VALUES (?, ?)",
        (
            f"bubbleId:{cid}:b2",
            json.dumps({
                "bubbleId": "b2",
                "type": 2,
                "text": "已实现基于 state.vscdb cursorDiskKV 的纯标准库解析器。",
                "createdAt": 1796601900000,
                "relevantFiles": ["file:///D:/code/kifu/kifu/parsers/tools.py"],
            }),
        ),
    )
    con.commit()
    con.close()

    collected = parser_tools.collect_cursor(str(db_path), "win-dev")
    assert len(collected) == 1
    state_key, sig, _, wire = collected[0]
    assert wire["id"] == cid and wire["tool"] == "cursor" and wire["cwd"] == "D:/code/kifu"
    assert len(wire["turns"]) == 1 and "Cursor 解析器" in wire["turns"][0]["prompt"]
    assert "cursorDiskKV" in wire["turns"][0]["reply"]
    # Incremental skip when state matches
    assert parser_tools.collect_cursor(str(db_path), "win-dev", state={state_key: sig}) == []

    # 2. Import ChatGPT (.zip with conversations.json) and Claude.ai (.json) via /api/ingest/import
    chatgpt_export = [
        {
            "id": "cgpt-conv-001",
            "title": "ChatGPT 导出测试",
            "create_time": 1796601600,
            "current_node": "n3",
            "mapping": {
                "n1": {"id": "n1", "parent": None, "message": None},
                "n2": {"id": "n2", "parent": "n1", "message": {"id": "m1", "author": {"role": "user"}, "create_time": 1796601610, "content": {"parts": ["如何设计离线优先架构？"]}}},
                "n3": {"id": "n3", "parent": "n2", "message": {"id": "m2", "author": {"role": "assistant"}, "create_time": 1796601620, "content": {"parts": ["优先使用 SQLite + Markdown 导出。"]}}},
            },
        }
    ]
    zpath = tmp_path / "chatgpt_export.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("conversations.json", json.dumps(chatgpt_export, ensure_ascii=False))

    parsed_zip = parser_tools.load_web_export_file(str(zpath), host="web", project="kifu")
    assert len(parsed_zip) == 1 and parsed_zip[0]["tool"] == "chatgpt" and len(parsed_zip[0]["turns"]) == 1

    claude_web_export = [
        {
            "uuid": "33333333-4444-5555-6666-777777777777",
            "name": "Claude.ai 导出测试",
            "created_at": "2026-12-07T08:00:00Z",
            "chat_messages": [
                {"uuid": "cm1", "sender": "human", "text": "对比 MCP 与 CLI 方案", "created_at": "2026-12-07T08:00:05Z"},
                {"uuid": "cm2", "sender": "assistant", "text": "本地内环走 CLI/stdio，远程外环走精简 MCP。", "created_at": "2026-12-07T08:00:15Z"},
            ],
        }
    ]
    imp_res = client.post(
        "/api/ingest/import",
        json={"source": "auto", "project": "kifu", "conversations": [*chatgpt_export, *claude_web_export]},
        headers=ing,
    )
    assert imp_res.status_code == 200
    imp_out = imp_res.json()
    assert imp_out["parsed"] == 2 and imp_out["ingested"] == 2
    with db.managed() as dcon:
        tools_found = {r[0] for r in dcon.execute("SELECT tool FROM sessions WHERE tool IN ('chatgpt', 'claude-web')")}
        assert tools_found == {"chatgpt", "claude-web"}


def test_device_and_gemini_oauth_account_tagging_and_report_hosts(tmp_path, monkeypatch):
    import base64
    import urllib.parse

    from kifu import oauth

    oauth.reset_state()
    client = _setup_env(tmp_path, monkeypatch)
    ing = {"Authorization": "Bearer ingest-only-key"}
    mgmt = {"Authorization": "Bearer mgmt-secret-key"}

    # 1. OAuth 2.1 consent page pre-fills source_label from resource?source=, binds it into access + refresh tokens!
    dcr = client.post(
        "/oauth/register",
        json={"client_name": "Gemini Web", "redirect_uris": ["https://gemini.google.com/oauth/callback"]},
    )
    assert dcr.status_code == 201
    cid = dcr.json()["client_id"]
    verifier = "v" * 48
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")

    get_consent = client.get(
        "/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": cid,
            "redirect_uri": "https://gemini.google.com/oauth/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "st1",
            "resource": "http://127.0.0.1/mcp?source=gemini-prefill",
        },
    )
    assert get_consent.status_code == 200 and 'value="gemini-prefill"' in get_consent.text

    post_consent = client.post(
        "/oauth/authorize",
        data={
            "response_type": "code",
            "client_id": cid,
            "redirect_uri": "https://gemini.google.com/oauth/callback",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "state": "st1",
            "resource": "http://127.0.0.1/mcp",
            "scope": "mcp",
            "key": "mgmt-secret-key",
            "source_label": "gemini-工作",
            "action": "approve",
        },
        follow_redirects=False,
    )
    assert post_consent.status_code == 302
    code = urllib.parse.parse_qs(urllib.parse.urlsplit(post_consent.headers["location"]).query)["code"][0]

    tok = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": cid,
            "redirect_uri": "https://gemini.google.com/oauth/callback",
            "code": code,
            "code_verifier": verifier,
        },
    ).json()
    oa_headers = {"Authorization": f"Bearer {tok['access_token']}"}

    # Archive via OAuth token WITHOUT explicit host -> automatically tagged 'gemini-工作'
    r1 = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "kifu_push_analysis",
                "arguments": {
                    "analyzer": "agent:gemini",
                    "analyses": [
                        {
                            "session_id": "gem-work-01",
                            "project": "kifu",
                            "title": "Gemini 工作账号归档",
                            "threads": [{"title": "多账号来源自动标记", "kind": "idea", "status": "started", "summary": "测试 OAuth 令牌账号标签。"}],
                        }
                    ],
                },
            },
        },
        headers=oa_headers,
    )
    assert r1.status_code == 200 and r1.json()["result"]["isError"] is False

    # Refresh token MUST preserve source_label='gemini-工作'!
    refreshed = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "client_id": cid, "refresh_token": tok["refresh_token"]},
    ).json()
    oa_headers2 = {"Authorization": f"Bearer {refreshed['access_token']}"}
    r2 = client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "kifu_push_analysis",
                "arguments": {
                    "analyzer": "agent:gemini",
                    "analyses": [
                        {
                            "session_id": "gem-work-02",
                            "project": "kifu",
                            "title": "刷新令牌后续期归档",
                            "threads": [{"title": "刷新续期保留账号标签", "kind": "idea", "status": "proposed", "summary": "确认 refresh_token 透传 src。"}],
                        }
                    ],
                },
            },
        },
        headers=oa_headers2,
    )
    assert r2.status_code == 200 and r2.json()["result"]["isError"] is False

    # 2. Bearer key + ?source= URL query fallback AND explicit item.host override
    r3 = client.post(
        "/mcp?source=win-office",
        json={
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "kifu_push_analysis",
                "arguments": {
                    "analyses": [
                        {
                            "session_id": "win-sess-01",
                            "project": "kifu",
                            "title": "URL source 兜底",
                            "threads": [{"title": "设备标签筛选验证", "kind": "idea", "status": "started", "summary": "来自 ?source=win-office"}],
                        },
                        {
                            "session_id": "mac-sess-01",
                            "host": "mac-pro",
                            "project": "kifu",
                            "title": "显式 host 覆盖",
                            "threads": [{"title": "显式覆盖设备标签", "kind": "idea", "status": "started", "summary": "显式 host 优先"}],
                        },
                    ]
                },
            },
        },
        headers=ing,
    )
    assert r3.status_code == 200 and r3.json()["result"]["isError"] is False

    # 3. Verify SQLite hosts + /api/report stats.hosts & line.hosts
    with db.managed() as dcon:
        host_map = dict(dcon.execute("SELECT id, host FROM sessions").fetchall())
    assert host_map["gem-work-01"] == "gemini-工作"
    assert host_map["gem-work-02"] == "gemini-工作"
    assert host_map["win-sess-01"] == "win-office"
    assert host_map["mac-sess-01"] == "mac-pro"

    rep = client.get("/api/report", headers=mgmt).json()
    assert {"gemini-工作", "win-office", "mac-pro"}.issubset(set(rep["stats"]["hosts"]))
    assert any("gemini-工作" in (l.get("hosts") or []) for l in rep["lines"])

    # 4. Verify kifu_push.py _resolve_host precedence (CLI > KIFU_HOST/KIFU_DEVICE > config > hostname)
    push = _load_push_cli()
    monkeypatch.delenv("KIFU_HOST", raising=False)
    monkeypatch.delenv("KIFU_DEVICE", raising=False)
    assert push._resolve_host(None, {"host": "cfg-box"}) == "cfg-box"
    monkeypatch.setenv("KIFU_DEVICE", "env-dev")
    assert push._resolve_host(None, {"host": "cfg-box"}) == "env-dev"
    monkeypatch.setenv("KIFU_HOST", "env-host")
    assert push._resolve_host(None, {"host": "cfg-box"}) == "env-host"
    assert push._resolve_host("cli-host", {"host": "cfg-box"}) == "cli-host"
