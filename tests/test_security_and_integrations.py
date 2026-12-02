"""Phase 5 security, CLI/MCP/Hermes integration, and container hardening verification tests."""
from __future__ import annotations

import importlib.util
import io
import sys
import urllib.error
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kifu import api, auth, cli, mcp

REPO = Path(__file__).resolve().parent.parent


def _load_hermes_client():
    plugin_dir = str(REPO / "hermes-plugin")
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)
    spec = importlib.util.spec_from_file_location("kifu_client_p5", REPO / "hermes-plugin" / "kifu_client.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_auth_login_rate_limit_https_cookie_and_revoke_all(store, monkeypatch):
    monkeypatch.setenv("KIFU_AUTH_KEY", "phase5-master-key")
    with auth._fail_lock:
        auth._fail_log.clear()

    client = TestClient(api.app, base_url="http://127.0.0.1:8765")

    # 1. HTTPS proxy header produces Secure cookie flag
    r_login = client.post(
        "/api/auth/login",
        json={"key": "phase5-master-key", "remember": True},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert r_login.status_code == 200
    sc = r_login.headers.get("set-cookie", "").lower()
    assert "httponly" in sc and "secure" in sc

    # Issue a second session token and verify revoke_all invalidates both
    t1, _ = auth.issue_session_token(remember=True)
    t2, _ = auth.issue_session_token(remember=True)
    assert auth.verify_session_token(t1) and auth.verify_session_token(t2)
    auth.revoke_session_token(t1, revoke_all=True)
    assert not auth.verify_session_token(t1) and not auth.verify_session_token(t2)

    # 2. Failed login attempts trigger 429 rate limiting for that forwarded IP
    fwd = {"X-Forwarded-For": "203.0.113.55"}
    for _ in range(auth._MAX_FAILS):
        resp = client.post("/api/auth/login", json={"key": "wrong-key"}, headers=fwd)
        assert resp.status_code == 401
    assert client.post("/api/auth/login", json={"key": "phase5-master-key"}, headers=fwd).status_code == 429

    # 3. Failed Bearer attempts on API also trigger 429 for another IP
    fwd_api = {"X-Forwarded-For": "203.0.113.56", "Authorization": "Bearer bad-token"}
    for _ in range(auth._MAX_FAILS):
        assert client.get("/api/stats", headers=fwd_api).status_code == 401
    assert client.get("/api/stats", headers={**fwd_api, "Authorization": "Bearer phase5-master-key"}).status_code == 429


def test_cli_config_masks_keys_and_mcp_rejects_bad_mark_state(store, monkeypatch, capsys):
    cfg, con = store
    monkeypatch.setenv("KIFU_LLM_API_KEY", "sk-ant-super-secret-value-123456")
    cli.cmd_config(type("Args", (), {})(), con)
    out = capsys.readouterr().out
    assert "super-secret-value" not in out

    # MCP rejects invalid mark state cleanly
    with pytest.raises(ValueError, match="invalid mark state"):
        mcp.call("kifu_mark", {"anchor": "nonexistent", "state": "invalid_state"})


def test_hermes_plugin_client_sends_bearer_auth_end_to_end(store, monkeypatch):
    monkeypatch.setenv("KIFU_AUTH_KEY", "hermes-e2e-key")
    monkeypatch.setenv("KIFU_URL", "http://127.0.0.1:8765")
    kc = _load_hermes_client()
    client = TestClient(api.app, base_url="http://127.0.0.1:8765")

    class _Resp:
        def __init__(self, status: int, body: bytes):
            self.status = status
            self._body = body

        def read(self):
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake_urlopen(req, timeout=20):
        headers = dict(req.header_items())
        path = req.full_url.removeprefix("http://127.0.0.1:8765")
        resp = client.request(req.get_method(), path, content=req.data, headers=headers)
        if resp.status_code >= 400:
            raise urllib.error.HTTPError(req.full_url, resp.status_code, "error", resp.headers, io.BytesIO(resp.content))
        return _Resp(resp.status_code, resp.content)

    monkeypatch.setattr(kc.urllib.request, "urlopen", _fake_urlopen)
    status, overview = kc.get("/api/overview", top=2)
    assert status == 200 and "stats" in overview and "top" in overview

    # Wrong Bearer key returns HTTP 401 tuple cleanly
    monkeypatch.setenv("KIFU_AUTH_KEY", "wrong-key")
    monkeypatch.setattr(auth, "management_key", lambda: "hermes-e2e-key")
    bad_status, _ = kc.get("/api/overview")
    assert bad_status == 401


def test_dockerfile_and_compose_security_hardening():
    dockerfile = (REPO / "Dockerfile").read_text(encoding="utf-8")
    assert "openssh-client" in dockerfile
    assert "/home/kifu" in dockerfile and "HOME=/home/kifu" in dockerfile
    assert "--require-hashes" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "USER 1000:1000" in dockerfile

    reqs = (REPO / "deploy" / "requirements.txt").read_text(encoding="utf-8")
    assert "--hash=sha256:" in reqs

    compose = (REPO / "compose.yml").read_text(encoding="utf-8")
    assert "cap_drop:" in compose and "- ALL" in compose
    assert "no-new-privileges:true" in compose
    assert "tmpfs:" in compose and "- /tmp" in compose
    assert "required: false" in compose
