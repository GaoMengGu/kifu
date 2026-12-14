"""Tests for Remote Streamable HTTP MCP (/mcp), OAuth 2.1 + PKCE + DCR, and unified unassigned project filtering."""
from __future__ import annotations

import base64
import hashlib
import json
import urllib.parse

import numpy as np
from fastapi.testclient import TestClient

from kifu import api, auth, config, db, domain, embed, extract, ingest, oauth
from kifu.server import cache as server_cache


def _pkce_pair(verifier: str = "a" * 64) -> tuple[str, str]:
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _setup_env(tmp_path, monkeypatch, *, auth_key="super-secret-kifu-key", ingest_key="ingest-only-key",
               allowed_hosts=None):
    db_path = tmp_path / "kifu.db"
    cfg = config.Config(
        data_dir=str(tmp_path),
        backend="none",
        embed_url="http://mock-embed.local/v1/embeddings",
        embed_model="mock-embed",
        language="简体中文",
        allowed_hosts=list(allowed_hosts or []),
    )
    monkeypatch.setattr(config, "get", lambda: cfg)
    if auth_key is not None:
        monkeypatch.setenv("KIFU_AUTH_KEY", auth_key)
    else:
        monkeypatch.delenv("KIFU_AUTH_KEY", raising=False)
    if ingest_key is not None:
        monkeypatch.setenv("KIFU_INGEST_KEY", ingest_key)
    else:
        monkeypatch.delenv("KIFU_INGEST_KEY", raising=False)
    monkeypatch.delenv("KIFU_PUBLIC_URL", raising=False)
    auth.reset_rate_limits()
    oauth.reset_state()
    server_cache.invalidate()

    def fake_embed(texts, **_kw):
        # Deterministic vectors: "oauth"/"mcp" cluster together; "脚本" vs "正则" stay distinct.
        out = []
        for t in texts:
            low = (t or "").lower()
            if "oauth" in low or "mcp" in low or "认证" in low:
                vec = np.array([0.98, 0.14, 0.05, 0.02], dtype=np.float32)
            elif "正则" in low or "临时目录" in low:
                vec = np.array([0.05, 0.08, 0.96, 0.12], dtype=np.float32)
            else:
                vec = np.array([0.05, 0.95, 0.08, 0.10], dtype=np.float32)
            out.append(vec / np.linalg.norm(vec))
        return np.stack(out, axis=0) if out else np.zeros((0, 4), dtype=np.float32)

    monkeypatch.setattr(embed, "embed_texts", fake_embed)
    return db_path


def _rpc(client: TestClient, method: str, params: dict | None = None, *, req_id=1, headers: dict | None = None):
    body = {"jsonrpc": "2.0", "method": method}
    if req_id is not None:
        body["id"] = req_id
    if params is not None:
        body["params"] = params
    return client.post("/mcp", json=body, headers=headers or {})


def test_unassigned_project_classification_and_filter(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch, auth_key=None, ingest_key=None)

    assert extract.is_project("kifu") is True
    assert extract.is_project("~") is False
    assert extract.is_project("?") is False
    assert extract.is_project("/tmp/scratch") is False
    assert extract.is_project("/etc/nginx") is False
    assert extract.is_project("D:/scratch") is False
    assert extract.is_project("D:") is False
    assert extract.area_of("/etc/nginx") == "/etc/nginx"
    assert extract.area_of("") == "?"

    with db.managed() as con:
        ing = ingest.ingest_sessions(
            con,
            [
                {
                    "id": "s-proj",
                    "tool": "claude",
                    "cwd": "/home/ada/code/kifu",
                    "turns": [{"ts": "2026-12-01T10:00:00Z", "prompt": "为 kifu 增加 OAuth 支持", "reply": "好的"}],
                },
                {
                    "id": "s-home",
                    "tool": "codex",
                    "cwd": "/home/ada",
                    "turns": [{"ts": "2026-12-01T11:00:00Z", "prompt": "临时整理一下主机目录脚本", "reply": "已完成"}],
                },
                {
                    "id": "s-tmp",
                    "tool": "gemini",
                    "cwd": "/tmp/play",
                    "turns": [{"ts": "2026-12-01T12:00:00Z", "prompt": "在临时目录测一个正则", "reply": "搞定"}],
                },
            ],
            auto_embed=True,
        )
        sid_proj, sid_home, sid_tmp = ing["session_ids"]
        ingest.ingest_analysis(
            con,
            {
                "analyzer": "agent:test",
                "analyses": [
                    {
                        "session_id": sid_proj,
                        "threads": [
                            {
                                "title": "OAuth 支持",
                                "kind": "feature",
                                "status": "started",
                                "summary": "在 kifu 中增加远程 OAuth。",
                                "quote": "为 kifu 增加 OAuth 支持",
                                "loose_ends": ["补测试"],
                                "next_step": "跑 pytest",
                            }
                        ],
                    },
                    {
                        "session_id": sid_home,
                        "threads": [
                            {
                                "title": "家目录脚本整理",
                                "kind": "chore",
                                "status": "proposed",
                                "summary": "整理 ~ 下杂项脚本。",
                                "quote": "临时整理一下主机目录脚本",
                                "loose_ends": ["归类脚本"],
                                "next_step": "建立 bin 目录",
                            }
                        ],
                    },
                    {
                        "session_id": sid_tmp,
                        "threads": [
                            {
                                "title": "临时目录正则测试",
                                "kind": "research",
                                "status": "proposed",
                                "summary": "测试一个路径匹配正则。",
                                "quote": "在临时目录测一个正则",
                                "loose_ends": ["验证边界"],
                                "next_step": "写单测",
                            }
                        ],
                    },
                ],
            },
            auto_embed=True,
            auto_link=True,
        )

    client = TestClient(api.app, base_url="http://127.0.0.1")
    rep = client.get("/api/report").json()
    assert rep["stats"]["unassigned_ideas"] == 2
    assert rep["stats"]["unassigned_sessions"] == 2
    assert "kifu" in rep["stats"]["areas"]

    unassigned = client.get(f"/api/lines?area={domain.UNASSIGNED_AREA}&open=true").json()
    titles = {item["title"] for item in unassigned["items"]}
    assert titles == {"家目录脚本整理", "临时目录正则测试"}

    # Explicit area=~ remains backward compatible
    home_only = client.get("/api/lines?area=~&open=true").json()
    assert {item["title"] for item in home_only["items"]} == {"家目录脚本整理"}

    # MCP kifu_ideas supports project="__unassigned__"
    r = _rpc(client, "tools/call", {"name": "kifu_ideas", "arguments": {"project": domain.UNASSIGNED_AREA}})
    assert r.status_code == 200
    payload = json.loads(r.json()["result"]["content"][0]["text"])
    assert payload["total_open"] == 2
    assert {i["title"] for i in payload["ideas"]} == {"家目录脚本整理", "临时目录正则测试"}


def test_oauth_21_pkce_dcr_and_mcp_streamable_http_flow(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch, allowed_hosts=["kifu.example.com"])
    client = TestClient(api.app, base_url="http://127.0.0.1")

    # 1. Protocol HTTP methods & unauthenticated 401 RFC 9728 challenge
    assert client.get("/mcp").status_code == 405
    assert client.delete("/mcp").status_code == 204
    assert client.options("/mcp").status_code == 204

    unauth = _rpc(client, "initialize", {"protocolVersion": "2025-11-25"})
    assert unauth.status_code == 401
    www_auth = unauth.headers.get("www-authenticate", "")
    assert "resource_metadata=" in www_auth
    assert "/.well-known/oauth-protected-resource" in www_auth

    # Proxy headers produce https origin in metadata and WWW-Authenticate
    proxied = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        headers={"Host": "kifu.example.com", "X-Forwarded-Proto": "https"},
    )
    assert proxied.status_code == 401
    assert 'resource_metadata="https://kifu.example.com/.well-known/oauth-protected-resource"' in proxied.headers["www-authenticate"]

    # Cookie-only session MUST NOT authenticate /mcp (CSRF immunity for non-cookie endpoint)
    login = client.post("/api/auth/login", json={"key": "super-secret-kifu-key"})
    assert login.status_code == 200
    cookie_only = _rpc(client, "ping")
    assert cookie_only.status_code == 401

    # 2. Metadata discovery (RFC 9728 + RFC 8414) — including multi-domain coexistence with KIFU_PUBLIC_URL
    monkeypatch.setenv("KIFU_PUBLIC_URL", "https://kifu.example.com:9390")
    pr = client.get("/.well-known/oauth-protected-resource", headers={"Host": "kifu.example.com", "X-Forwarded-Proto": "https"})
    assert pr.status_code == 200
    assert pr.json()["resource"] == "https://kifu.example.com:9390/mcp"
    assert pr.json()["authorization_servers"] == ["https://kifu.example.com:9390"]

    # Another allowed host (e.g. Tailscale Funnel *.ts.net) keeps its own origin instead of being overridden
    monkeypatch.setattr(config.get(), "allowed_hosts", ["kifu.example.com", "node.tail.ts.net", "100.64.1.2"])
    pr_ts = client.get("/.well-known/oauth-protected-resource", headers={"Host": "node.tail.ts.net", "X-Forwarded-Proto": "https"})
    assert pr_ts.status_code == 200
    assert pr_ts.json()["resource"] == "https://node.tail.ts.net/mcp"
    # Reverse proxy rewriting Host to a private/CGNAT backend IP falls back to KIFU_PUBLIC_URL
    pr_priv = client.get("/.well-known/oauth-protected-resource/mcp", headers={"Host": "100.64.1.2:18765", "X-Forwarded-Proto": "https"})
    assert pr_priv.status_code == 200
    assert pr_priv.json()["resource"] == "https://kifu.example.com:9390/mcp"
    # X-Forwarded-Host overrides rewritten Host even for another public domain
    pr_xfh = client.get(
        "/.well-known/oauth-authorization-server/mcp",
        headers={"Host": "100.64.1.2:18765", "X-Forwarded-Host": "node.tail.ts.net", "X-Forwarded-Proto": "https"},
    )
    assert pr_xfh.status_code == 200
    assert pr_xfh.json()["issuer"] == "https://node.tail.ts.net"
    monkeypatch.delenv("KIFU_PUBLIC_URL", raising=False)

    as_meta = client.get("/.well-known/oauth-authorization-server", headers={"Host": "kifu.example.com", "X-Forwarded-Proto": "https"})
    assert as_meta.status_code == 200
    meta = as_meta.json()
    assert meta["authorization_endpoint"] == "https://kifu.example.com/oauth/authorize"
    assert meta["token_endpoint"] == "https://kifu.example.com/oauth/token"
    assert meta["registration_endpoint"] == "https://kifu.example.com/oauth/register"
    assert meta["authorization_response_iss_parameter_supported"] is True
    assert "S256" in meta["code_challenge_methods_supported"]

    # 3. Dynamic Client Registration (RFC 7591)
    bad_dcr = client.post("/oauth/register", json={"client_name": "Evil", "redirect_uris": ["http://evil.example/cb"]})
    assert bad_dcr.status_code == 400

    dcr = client.post(
        "/oauth/register",
        json={
            "client_name": "Google Gemini",
            "redirect_uris": ["https://gemini.google.com/oauth/callback"],
            "token_endpoint_auth_method": "none",
        },
    )
    assert dcr.status_code == 201
    reg = dcr.json()
    cid = reg["client_id"]
    assert cid.startswith("kifu_")
    assert "client_secret" not in reg

    # DB schema upgraded to version 4 and persisted oauth_clients
    with db.managed() as con:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 4
        assert con.execute("SELECT client_name FROM oauth_clients WHERE client_id=?", (cid,)).fetchone()["client_name"] == "Google Gemini"

    # 4. Authorization consent page (GET) & key verification (POST)
    verifier, challenge = _pkce_pair("gemini-pkce-verifier-" + "x" * 40)
    auth_qs = {
        "response_type": "code",
        "client_id": cid,
        "redirect_uri": "https://gemini.google.com/oauth/callback",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "st-123",
        "resource": "http://127.0.0.1/mcp",
        "scope": "mcp",
    }
    consent = client.get("/oauth/authorize", params=auth_qs)
    assert consent.status_code == 200
    assert "Google Gemini" in consent.text
    assert "<script" not in consent.text.lower()
    # Pressing Enter inside the password input submits the first submit button in DOM order: must be approve, not deny!
    assert consent.text.index('value="approve"') < consent.text.index('value="deny"')

    # Wrong key -> 401
    bad_approve = client.post("/oauth/authorize", data={**auth_qs, "key": "wrong-key", "action": "approve"}, follow_redirects=False)
    assert bad_approve.status_code == 401

    # Deny -> 302 with access_denied
    denied = client.post("/oauth/authorize", data={**auth_qs, "action": "deny"}, follow_redirects=False)
    assert denied.status_code == 302
    assert "error=access_denied" in denied.headers["location"]
    assert "state=st-123" in denied.headers["location"]

    # Approve with management key -> 302 with code (including browser `Origin: null` sent under Referrer-Policy: no-referrer)
    ok_approve = client.post(
        "/oauth/authorize",
        data={**auth_qs, "key": "super-secret-kifu-key", "action": "approve"},
        headers={"Origin": "null"},
        follow_redirects=False,
    )
    assert ok_approve.status_code == 302
    loc = urllib.parse.urlsplit(ok_approve.headers["location"])
    loc_qs = urllib.parse.parse_qs(loc.query)
    assert loc_qs["state"] == ["st-123"]
    assert loc_qs["iss"] == ["http://127.0.0.1"]
    code = loc_qs["code"][0]

    # Wrong PKCE verifier -> 400 invalid_grant (and code is single-use, now burned)
    bad_tok = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": cid,
            "code": code,
            "redirect_uri": "https://gemini.google.com/oauth/callback",
            "code_verifier": "wrong-verifier-" + "y" * 40,
        },
    )
    assert bad_tok.status_code == 400
    assert bad_tok.json()["error"] == "invalid_grant"

    # Re-issue code & exchange with valid PKCE verifier
    ok_approve2 = client.post("/oauth/authorize", data={**auth_qs, "key": "super-secret-kifu-key", "action": "approve"}, follow_redirects=False)
    code2 = urllib.parse.parse_qs(urllib.parse.urlsplit(ok_approve2.headers["location"]).query)["code"][0]
    tok_res = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": cid,
            "code": code2,
            "redirect_uri": "https://gemini.google.com/oauth/callback",
            "code_verifier": verifier,
        },
    )
    assert tok_res.status_code == 200
    assert tok_res.headers.get("cache-control") == "no-store"
    tokens = tok_res.json()
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]
    assert tokens["token_type"] == "Bearer"

    # 5. Call /mcp with OAuth Bearer token (including cross-origin header from external MCP client)
    oauth_headers = {"Authorization": f"Bearer {access_token}", "Origin": "https://gemini.google.com"}
    init = _rpc(client, "initialize", {"protocolVersion": "2025-11-25"}, headers=oauth_headers)
    assert init.status_code == 200
    assert init.json()["result"]["serverInfo"]["name"] == "kifu"

    notif = _rpc(client, "notifications/initialized", req_id=None, headers=oauth_headers)
    assert notif.status_code == 202

    tools_res = _rpc(client, "tools/list", headers=oauth_headers)
    assert tools_res.status_code == 200
    tool_names = {t["name"] for t in tools_res.json()["result"]["tools"]}
    assert {
        "kifu_ideas",
        "kifu_idea",
        "kifu_brief",
        "kifu_session",
        "kifu_decisions",
        "kifu_why",
        "kifu_mark",
        "kifu_ingest_status",
        "kifu_pull_pending",
        "kifu_push_analysis",
        "kifu_pull_links",
        "kifu_push_links",
    }.issubset(tool_names)

    # 6. Refresh token flow
    refreshed = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "client_id": cid, "refresh_token": refresh_token},
    )
    assert refreshed.status_code == 200
    new_at = refreshed.json()["access_token"]
    assert _rpc(client, "ping", headers={"Authorization": f"Bearer {new_at}"}).status_code == 200

    # 7. Revoke all sessions immediately revokes OAuth access & refresh tokens!
    auth.revoke_session_token(None, revoke_all=True)
    assert _rpc(client, "ping", headers={"Authorization": f"Bearer {new_at}"}).status_code == 401
    revoked_ref = client.post(
        "/oauth/token",
        data={"grant_type": "refresh_token", "client_id": cid, "refresh_token": refresh_token},
    )
    assert revoked_ref.status_code == 400

    # 8. Direct Bearer (KIFU_INGEST_KEY) still works without OAuth
    direct = _rpc(client, "ping", headers={"Authorization": "Bearer ingest-only-key"})
    assert direct.status_code == 200


def test_remote_mcp_distillation_and_consolidation_e2e(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    client = TestClient(api.app, base_url="http://127.0.0.1")
    mcp_headers = {"Authorization": "Bearer ingest-only-key"}
    web_headers = {"Authorization": "Bearer super-secret-kifu-key"}

    # Seed two sessions on two different devices/tools working on the same idea
    with db.managed() as con:
        ing = ingest.ingest_sessions(
            con,
            [
                {
                    "id": "mac-sess-1",
                    "tool": "claude",
                    "host": "macbook-pro",
                    "cwd": "~/code/kifu",
                    "turns": [
                        {
                            "ts": "2026-12-01T10:00:00Z",
                            "prompt": "给 Kifu 设计远程 MCP OAuth 2.1 认证，让 Gemini 网页端可以接入",
                            "reply": "先完成 RFC 9728 和 PKCE 授权码流程草案。",
                            "files": ["~/code/kifu/kifu/oauth.py"],
                        }
                    ],
                },
                {
                    "id": "win-sess-2",
                    "tool": "antigravity",
                    "host": "win-pc",
                    "cwd": "D:/code/kifu",
                    "turns": [
                        {
                            "ts": "2026-12-02T09:00:00Z",
                            "prompt": "继续完善 Kifu 远程 MCP OAuth 认证，补充 Streamable HTTP /mcp 端点",
                            "reply": "已完成 /mcp 端点和 11 个工具接入，还差端到端测试。",
                            "files": ["D:/code/kifu/kifu/server/routers/mcp_http.py"],
                        }
                    ],
                },
            ],
            auto_embed=True,
        )
    sid_mac, sid_win = ing["session_ids"]

    # Prime /api/report cache BEFORE MCP analysis so we verify cache invalidation works
    before_report = client.get("/api/report", headers=web_headers).json()
    assert len(before_report["lines"]) == 0

    # Step 1: kifu_ingest_status
    st_res = _rpc(client, "tools/call", {"name": "kifu_ingest_status", "arguments": {}}, headers=mcp_headers)
    assert st_res.status_code == 200
    st = json.loads(st_res.json()["result"]["content"][0]["text"])
    assert st["pending_sessions"] == 2
    assert st["language"] == "简体中文"

    # Step 2: kifu_pull_pending
    pend_res = _rpc(client, "tools/call", {"name": "kifu_pull_pending", "arguments": {"limit": 5}}, headers=mcp_headers)
    pend = json.loads(pend_res.json()["result"]["content"][0]["text"])
    assert pend["total_pending"] == 2
    assert {s["session_id"] for s in pend["sessions"]} == {sid_mac, sid_win}

    # Step 3: kifu_push_analysis (simulating Gemini distilling both sessions)
    push_res = _rpc(
        client,
        "tools/call",
        {
            "name": "kifu_push_analysis",
            "arguments": {
                "analyzer": "agent:gemini",
                "analyses": [
                    {
                        "session_id": sid_mac,
                        "threads": [
                            {
                                "title": "远程 MCP OAuth 2.1 认证设计",
                                "kind": "idea",
                                "status": "started",
                                "summary": "为 Kifu 设计 OAuth 2.1 + PKCE 以便 Gemini 接入。",
                                "first_move": 1,
                                "last_move": 1,
                                "quote": "给 Kifu 设计远程 MCP OAuth 2.1 认证",
                                "loose_ends": ["实现 /mcp 端点"],
                                "next_step": "编写 Streamable HTTP 路由",
                                "keywords": ["mcp", "oauth"],
                            }
                        ],
                        "decisions": [
                            {
                                "text": "内置零依赖单用户 OAuth 2.1 而非引入第三方 OAuth 库",
                                "because": "保持容器轻量并直接复用 KIFU_AUTH_KEY",
                                "quote": "给 Kifu 设计远程 MCP OAuth 2.1 认证",
                            }
                        ],
                    },
                    {
                        "session_id": sid_win,
                        "threads": [
                            {
                                "title": "完善远程 MCP OAuth 与 /mcp 端点",
                                "kind": "idea",
                                "status": "partial",
                                "summary": "实现了 /mcp 与 11 个工具，待补全测试。",
                                "first_move": 1,
                                "last_move": 1,
                                "quote": "继续完善 Kifu 远程 MCP OAuth 认证",
                                "loose_ends": ["补充 OAuth 与 MCP 端到端测试"],
                                "next_step": "运行 pytest 验证全流程",
                                "keywords": ["mcp", "oauth"],
                            }
                        ],
                    },
                ],
            },
        },
        headers=mcp_headers,
    )
    assert push_res.json()["result"]["isError"] is False
    push_out = json.loads(push_res.json()["result"]["content"][0]["text"])
    assert push_out["processed"] == 2
    assert push_out["linked"] is True

    # Report cache MUST have been invalidated immediately
    mid_report = client.get("/api/report", headers=web_headers).json()
    assert len(mid_report["lines"]) == 1
    assert mid_report["lines"][0]["n_sessions"] == 2

    # Step 4: kifu_pull_links
    links_res = _rpc(client, "tools/call", {"name": "kifu_pull_links", "arguments": {"limit": 10}}, headers=mcp_headers)
    links_data = json.loads(links_res.json()["result"]["content"][0]["text"])
    assert links_data["total_pending"] == 1
    cluster = links_data["clusters"][0]
    assert {m["host"] for m in cluster["members"]} == {"macbook-pro", "win-pc"}

    # Step 5: kifu_push_links
    cons_res = _rpc(
        client,
        "tools/call",
        {
            "name": "kifu_push_links",
            "arguments": {
                "consolidations": [
                    {
                        "input_hash": cluster["input_hash"],
                        "same_idea": True,
                        "title": "Kifu 远程 MCP 与 OAuth 2.1 接入",
                        "summary": "跨 Mac 与 Windows 完成了远程 MCP Streamable HTTP 端点及零依赖 OAuth 2.1 实现。",
                        "status": "partial",
                        "loose_ends": ["补充 OAuth 与 MCP 端到端测试"],
                        "next_step": "运行 pytest 并验证 Gemini 授权连接",
                        "verdict": "核心协议已就绪，补齐测试即可上线。",
                    }
                ]
            },
        },
        headers=mcp_headers,
    )
    assert cons_res.json()["result"]["isError"] is False
    cons_out = json.loads(cons_res.json()["result"]["content"][0]["text"])
    assert cons_out["applied"] == 1

    # Verify board & kifu_ideas & kifu_decisions immediately reflect consolidated output
    after_report = client.get("/api/report", headers=web_headers).json()
    assert after_report["lines"][0]["title"] == "Kifu 远程 MCP 与 OAuth 2.1 接入"
    assert after_report["lines"][0]["verdict"] == "核心协议已就绪，补齐测试即可上线。"

    ideas_res = _rpc(client, "tools/call", {"name": "kifu_ideas", "arguments": {}}, headers=mcp_headers)
    ideas_data = json.loads(ideas_res.json()["result"]["content"][0]["text"])
    assert ideas_data["total_open"] == 1
    assert ideas_data["ideas"][0]["title"] == "Kifu 远程 MCP 与 OAuth 2.1 接入"

    dec_res = _rpc(client, "tools/call", {"name": "kifu_decisions", "arguments": {"query": "OAuth"}}, headers=mcp_headers)
    dec_data = json.loads(dec_res.json()["result"]["content"][0]["text"])
    assert len(dec_data["items"]) == 1
    assert "零依赖" in dec_data["items"][0]["text"]


def test_mcp_push_analysis_auto_creates_missing_gemini_session(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    client = TestClient(api.app, base_url="http://127.0.0.1")
    mcp_headers = {"Authorization": "Bearer ingest-only-key"}
    web_headers = {"Authorization": "Bearer super-secret-kifu-key"}

    # 1. Direct @Kifu live Gemini chat archive with brand-new session_id (no prior ingest_sessions!)
    res = _rpc(
        client,
        "tools/call",
        {
            "name": "kifu_push_analysis",
            "arguments": {
                "analyzer": "agent:mcp",
                "analyses": [
                    {
                        "session_id": "gemini-live-20261205-01",
                        "title": "NAS 部署 MCP 网关选型讨论",
                        "project": "kifu",
                        "threads": [
                            {
                                "title": "在 NAS 上部署 MCP 聚合网关",
                                "kind": "idea",
                                "status": "proposed",
                                "summary": "对比 MCPHub 与 Bifrost，决定在 NAS 上统一托管多个 MCP 给 Gemini 使用。",
                                "quote": "是否可以安装到 nas 上而不是开发机 ubuntu 上",
                                "loose_ends": ["编写 hnas 上的 mcphub compose.yml"],
                                "next_step": "配置 mcphub oauthServer 与 Kifu 内网接入",
                                "keywords": ["mcp", "gateway", "nas"],
                            }
                        ],
                        "decisions": [
                            {
                                "text": "MCP 网关部署在 NAS 而非开发机",
                                "because": "NAS 7x24 稳定在线且与 Lucky 同机低延迟",
                                "quote": "是否可以安装到 nas 上",
                            }
                        ],
                    }
                ],
            },
        },
        headers=mcp_headers,
    )
    assert res.status_code == 200
    body = res.json()["result"]
    assert body["isError"] is False
    out = json.loads(body["content"][0]["text"])
    assert out["processed"] == 1
    assert out["results"][0]["session_id"] == "gemini-live-20261205-01"
    assert out["results"][0]["created_session"] is True
    assert out["linked"] is True

    # Verify DB session metadata, synthetic turn, and Web API visibility
    with db.managed() as con:
        row = con.execute("SELECT * FROM sessions WHERE id=?", ("gemini-live-20261205-01",)).fetchone()
        assert row is not None
        assert row["tool"] == "gemini"
        assert row["project"] == "kifu"
        assert row["automated"] == 0
        assert row["n_turns"] == 1

    sess_detail = client.get("/api/sessions/gemini-live-20261205-01", headers=web_headers)
    assert sess_detail.status_code == 200
    assert len(sess_detail.json()["turns"]) == 1

    # Should NOT appear back in pending_sessions
    pend = json.loads(_rpc(client, "tools/call", {"name": "kifu_pull_pending", "arguments": {}}, headers=mcp_headers).json()["result"]["content"][0]["text"])
    assert pend["total_pending"] == 0

    # Appears immediately in kifu_ideas and /api/report
    ideas = json.loads(_rpc(client, "tools/call", {"name": "kifu_ideas", "arguments": {"project": "kifu"}}, headers=mcp_headers).json()["result"]["content"][0]["text"])
    assert ideas["total_open"] == 1
    assert ideas["ideas"][0]["title"] == "在 NAS 上部署 MCP 聚合网关"

    # 2. Updating the same session_id later succeeds idempotently without re-creating session
    res2 = _rpc(
        client,
        "tools/call",
        {
            "name": "kifu_push_analysis",
            "arguments": {
                "analyses": [
                    {
                        "session_id": "gemini-live-20261205-01",
                        "threads": [
                            {
                                "title": "在 NAS 上部署 MCP 聚合网关（已启动）",
                                "kind": "idea",
                                "status": "started",
                                "summary": "已拉取 mcphub 镜像并准备配置。",
                                "quote": "已拉取 mcphub",
                                "loose_ends": ["测试 Gemini OAuth 连接"],
                                "next_step": "验证 mcphub DCR",
                            }
                        ],
                    }
                ]
            },
        },
        headers=mcp_headers,
    )
    out2 = json.loads(res2.json()["result"]["content"][0]["text"])
    assert out2["results"][0].get("created_session") is None

    # 3. Direct HTTP POST /api/ingest/analysis keeps strict missing-session check unless create_missing=true
    strict_http = client.post(
        "/api/ingest/analysis",
        json={"analyses": [{"session_id": "missing-id", "threads": []}]},
        headers=mcp_headers,
    )
    assert strict_http.status_code == 422


def test_same_session_threads_do_not_merge_and_kifu_session_returns_full_turns(tmp_path, monkeypatch):
    _setup_env(tmp_path, monkeypatch)
    client = TestClient(api.app, base_url="http://127.0.0.1")
    mcp_headers = {"Authorization": "Bearer ingest-only-key"}
    web_headers = {"Authorization": "Bearer super-secret-kifu-key"}

    long_reply = "详细代码审计报告：\n" + ("P0/P1/P2 逐项分析与修复建议。" * 60)
    assert len(long_reply) > 800

    # 1. Push a live Gemini archive with +09:00 timestamps and 3 semantically close threads (P0, P1, P2)
    push1 = _rpc(
        client,
        "tools/call",
        {
            "name": "kifu_push_analysis",
            "arguments": {
                "analyzer": "agent:gemini",
                "analyses": [
                    {
                        "session_id": "gemini-20261206-audit-p012",
                        "title": "MikeConverterTools 代码架构审计",
                        "project": "MikeConverterTools",
                        "started": "2026-12-06T21:00:00+09:00",
                        "ended": "2026-12-06T21:29:00+09:00",
                        "turns": [
                            {
                                "ts": "2026-12-06T21:05:00+09:00",
                                "prompt": "审计 MikeConverterTools 架构与代码问题",
                                "reply": "第一轮摘要回复",
                            }
                        ],
                        "threads": [
                            {
                                "title": "MikeConverterTools 架构重构 P0：核心模块解耦与状态修复",
                                "kind": "idea",
                                "status": "proposed",
                                "summary": "MikeConverterTools 架构重构 P0 关键阻塞问题与模块解耦。",
                                "quote": "P0 必须先解耦核心状态",
                                "loose_ends": ["修复 P0 核心阻塞"],
                                "next_step": "拆分核心转换器状态",
                                "keywords": ["MikeConverterTools", "重构", "架构"],
                            },
                            {
                                "title": "MikeConverterTools 架构重构 P1：核心模块解耦与测试补齐",
                                "kind": "idea",
                                "status": "proposed",
                                "summary": "MikeConverterTools 架构重构 P1 关键阻塞问题与模块测试。",
                                "quote": "P1 需要补齐核心单元测试",
                                "loose_ends": ["补齐 P1 单元测试"],
                                "next_step": "增加核心转换器单测",
                                "keywords": ["MikeConverterTools", "重构", "架构"],
                            },
                            {
                                "title": "MikeConverterTools 架构重构 P2：文档与 CLI 体验优化",
                                "kind": "idea",
                                "status": "proposed",
                                "summary": "MikeConverterTools 架构重构 P2 命令行输出和文档体验。",
                                "quote": "P2 改进文档与错误提示",
                                "loose_ends": ["优化 CLI 提示"],
                                "next_step": "完善 README 使用示例",
                                "keywords": ["MikeConverterTools", "重构", "架构"],
                            },
                        ],
                        "decisions": [
                            {
                                "text": "按 P0 -> P1 -> P2 分三阶段重构 MikeConverterTools",
                                "because": "避免一次性大改导致回归",
                                "quote": "分三阶段稳步推进",
                            }
                        ],
                    }
                ],
            },
        },
        headers=mcp_headers,
    )
    assert push1.status_code == 200
    assert push1.json()["result"]["isError"] is False

    # Verify UTC normalization (+09:00 -> .000Z)
    with db.managed() as con:
        srow = con.execute("SELECT started, ended, n_turns FROM sessions WHERE id=?", ("gemini-20261206-audit-p012",)).fetchone()
        assert srow["started"] == "2026-12-06T12:00:00.000Z"
        assert srow["ended"] == "2026-12-06T12:29:00.000Z"
        assert srow["n_turns"] == 1
        trow = con.execute("SELECT ts FROM turns WHERE session_id=?", ("gemini-20261206-audit-p012",)).fetchone()
        assert trow["ts"] == "2026-12-06T12:05:00.000Z"

    # Verify ALL THREE same-session threads remain 3 distinct lines on both Web report and kifu_ideas!
    rep = client.get("/api/report", headers=web_headers).json()
    titles = [ln["title"] for ln in rep["lines"]]
    assert len(titles) == 3, titles
    assert any("P0" in t for t in titles)
    assert any("P1" in t for t in titles)
    assert any("P2" in t for t in titles)

    ideas = json.loads(_rpc(client, "tools/call", {"name": "kifu_ideas", "arguments": {"project": "MikeConverterTools"}}, headers=mcp_headers).json()["result"]["content"][0]["text"])
    assert ideas["total_open"] == 3

    # 2. Re-archive the same session_id with updated multi-turn full content (>800 chars)
    push2 = _rpc(
        client,
        "tools/call",
        {
            "name": "kifu_push_analysis",
            "arguments": {
                "analyses": [
                    {
                        "session_id": "gemini-20261206-audit-p012",
                        "title": "MikeConverterTools 代码架构审计（完整版）",
                        "ended": "2026-12-06T21:45:00+09:00",
                        "turns": [
                            {
                                "ts": "2026-12-06T21:05:00+09:00",
                                "prompt": "审计 MikeConverterTools 架构与代码问题",
                                "reply": long_reply,
                            },
                            {
                                "ts": "2026-12-06T21:40:00+09:00",
                                "prompt": "整理 P0/P1/P2 行动清单",
                                "reply": "已输出分阶段清单，准备开 PR。",
                            },
                        ],
                        "threads": [
                            {
                                "title": "MikeConverterTools 架构重构 P0：核心模块解耦与状态修复",
                                "kind": "idea",
                                "status": "proposed",
                                "summary": "MikeConverterTools 架构重构 P0 关键阻塞问题与模块解耦。",
                                "quote": "P0 必须先解耦核心状态",
                                "loose_ends": ["修复 P0 核心阻塞"],
                                "next_step": "拆分核心转换器状态",
                            },
                            {
                                "title": "MikeConverterTools 架构重构 P1：核心模块解耦与测试补齐",
                                "kind": "idea",
                                "status": "proposed",
                                "summary": "MikeConverterTools 架构重构 P1 关键阻塞问题与模块测试。",
                                "quote": "P1 需要补齐核心单元测试",
                                "loose_ends": ["补齐 P1 单元测试"],
                                "next_step": "增加核心转换器单测",
                            },
                            {
                                "title": "MikeConverterTools 架构重构 P2：文档与 CLI 体验优化",
                                "kind": "idea",
                                "status": "proposed",
                                "summary": "MikeConverterTools 架构重构 P2 命令行输出和文档体验。",
                                "quote": "P2 改进文档与错误提示",
                                "loose_ends": ["优化 CLI 提示"],
                                "next_step": "完善 README 使用示例",
                            },
                        ],
                    }
                ]
            },
        },
        headers=mcp_headers,
    )
    assert push2.status_code == 200
    out2 = json.loads(push2.json()["result"]["content"][0]["text"])
    assert out2["results"][0]["updated_session"] is True

    # 3. Verify kifu_session retrieves full untruncated turns, threads, and notes by session_id
    sess_res = _rpc(
        client,
        "tools/call",
        {"name": "kifu_session", "arguments": {"session_id": "gemini-20261206-audit-p012"}},
        headers=mcp_headers,
    )
    assert sess_res.json()["result"]["isError"] is False
    sess_out = json.loads(sess_res.json()["result"]["content"][0]["text"])
    assert sess_out["session"]["title"] == "MikeConverterTools 代码架构审计（完整版）"
    assert sess_out["session"]["ended"] == "2026-12-06T12:45:00.000Z"
    assert sess_out["session"]["n_turns"] == 2
    assert len(sess_out["turns"]) == 2
    assert sess_out["turns"][0]["reply"] == long_reply
    assert len(sess_out["threads"]) == 3
    assert len(sess_out["notes"]) == 1

    # 4. Verify kifu_session search by query + project works without knowing session_id
    by_query = _rpc(
        client,
        "tools/call",
        {"name": "kifu_session", "arguments": {"query": "架构审计", "project": "MikeConverterTools"}},
        headers=mcp_headers,
    )
    assert by_query.json()["result"]["isError"] is False
    q_out = json.loads(by_query.json()["result"]["content"][0]["text"])
    assert q_out["session"]["session_id"] == "gemini-20261206-audit-p012"
    assert q_out["turns"][0]["reply"] == long_reply

    # 5. Missing session returns clean MCP isError=True
    miss = _rpc(
        client,
        "tools/call",
        {"name": "kifu_session", "arguments": {"session_id": "does-not-exist"}},
        headers=mcp_headers,
    )
    assert miss.json()["result"]["isError"] is True


def test_mcp_modes_work_ingest_all_and_parked_mark_calibration(tmp_path, monkeypatch):
    from kifu import oauth
    from kifu import report as kifu_report

    _setup_env(tmp_path, monkeypatch)
    client = TestClient(api.app, base_url="http://127.0.0.1")
    mcp_headers = {"Authorization": "Bearer ingest-only-key"}
    web_headers = {"Authorization": "Bearer super-secret-kifu-key"}

    # 1. Verify /mcp mode presets (all=13, work=8, ingest=5, invalid=400)
    r_all = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=mcp_headers)
    assert r_all.status_code == 200
    assert len(r_all.json()["result"]["tools"]) == 13

    r_work = client.post("/mcp?mode=work", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers=mcp_headers)
    assert r_work.status_code == 200
    work_tools = r_work.json()["result"]["tools"]
    assert [t["name"] for t in work_tools] == [
        "kifu_ideas",
        "kifu_idea",
        "kifu_brief",
        "kifu_session",
        "kifu_decisions",
        "kifu_why",
        "kifu_mark",
        "kifu_rules",
    ]
    assert len(json.dumps(work_tools, ensure_ascii=False)) < 5600

    # Ingest tool rejected cleanly in work mode
    blocked = client.post(
        "/mcp?mode=work",
        json={"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "kifu_pull_pending", "arguments": {}}},
        headers=mcp_headers,
    )
    assert blocked.status_code == 200 and blocked.json()["result"]["isError"] is True

    r_ingest = client.post("/mcp?mode=ingest", json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"}, headers=mcp_headers)
    assert r_ingest.status_code == 200
    assert [t["name"] for t in r_ingest.json()["result"]["tools"]] == [
        "kifu_ingest_status",
        "kifu_pull_pending",
        "kifu_push_analysis",
        "kifu_pull_links",
        "kifu_push_links",
    ]

    r_bad = client.post("/mcp?mode=bogus", json={"jsonrpc": "2.0", "id": 5, "method": "ping"}, headers=mcp_headers)
    assert r_bad.status_code == 400

    # OAuth audience matching ignores ?mode=... query string
    tok = oauth.issue_tokens("cid-test", resource="http://127.0.0.1/mcp?mode=work")["access_token"]
    r_oauth_work = client.post(
        "/mcp?mode=work",
        json={"jsonrpc": "2.0", "id": 6, "method": "ping"},
        headers={"Authorization": f"Bearer {tok}"},
    )
    assert r_oauth_work.status_code == 200

    # 2. Seed an idea and mark it 'parked' via REST API and MCP kifu_mark
    _rpc(
        client,
        "tools/call",
        {
            "name": "kifu_push_analysis",
            "arguments": {
                "analyses": [
                    {
                        "session_id": "gemini-parked-test",
                        "project": "kifu",
                        "threads": [
                            {
                                "title": "未来再考虑的扩展想法",
                                "kind": "idea",
                                "status": "proposed",
                                "summary": "当前不急，先暂缓。",
                                "loose_ends": ["后续再评估"],
                                "next_step": "下季度复盘",
                            }
                        ],
                    }
                ]
            },
        },
        headers=mcp_headers,
    )
    rep = client.get("/api/report", headers=web_headers).json()
    anchor = rep["lines"][0]["anchor"]

    # Mark parked via REST
    m_res = client.put(f"/api/lines/{anchor}/mark", json={"state": "parked", "note": "下个月再做"}, headers=web_headers)
    assert m_res.status_code == 200
    assert m_res.json()["mark"]["state"] == "parked"

    # Parked idea is excluded from default open ideas
    ideas = json.loads(_rpc(client, "tools/call", {"name": "kifu_ideas", "arguments": {"scope": "all"}}, headers=mcp_headers).json()["result"]["content"][0]["text"])
    assert ideas["total_open"] == 0

    # Re-open then park again via MCP kifu_mark
    open_res = _rpc(client, "tools/call", {"name": "kifu_mark", "arguments": {"anchor": anchor, "state": "open"}}, headers=mcp_headers)
    assert open_res.json()["result"]["isError"] is False
    park_res = _rpc(client, "tools/call", {"name": "kifu_mark", "arguments": {"anchor": anchor, "state": "parked"}}, headers=mcp_headers)
    assert park_res.json()["result"]["isError"] is False
    assert json.loads(park_res.json()["result"]["content"][0]["text"])["mark"] == "parked"

    # 3. Verify parked marks are neutral in report.calibrate() and classify as 'parked or gone quiet' in outcome()
    synthetic_lines = [
        {"anchor": f"p-{i}", "mark": {"state": "parked"}, "status": "proposed", "kinds": ["idea"], "areas": ["kifu"], "score": 5.0, "last": "2026-12-07T00:00:00Z"}
        for i in range(12)
    ]
    open_probe = {"anchor": "open-1", "mark": None, "status": "proposed", "kinds": ["idea"], "areas": ["kifu"], "score": 10.0, "last": "2026-12-07T00:00:00Z"}
    synthetic_lines.append(open_probe)
    assert kifu_report.outcome(synthetic_lines[0], "2026-12-07T00:00:00Z") == "parked or gone quiet"
    kifu_report.calibrate(synthetic_lines)
    assert open_probe["score"] == 10.0  # parked marks must NOT shift calibration scores!


