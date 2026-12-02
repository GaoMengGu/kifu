"""Phase 4 frontend tests: modular JS assembly, hashed /assets, strict CSP, offline export safety, CSS & a11y."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

from fastapi.testclient import TestClient

from kifu import api, report

REPO = Path(__file__).resolve().parent.parent


def test_legacy_template_removed_and_modular_js_syntax_valid(tmp_path):
    assert not (REPO / "kifu" / "report.html").exists(), "legacy kifu/report.html must be deleted"
    assert not (REPO / "kifu" / "web" / "app.js").exists(), "monolithic kifu/web/app.js must be replaced by kifu/web/js/*"
    js_dir = REPO / "kifu" / "web" / "js"
    for name in report.JS_MODULES:
        assert (js_dir / name).is_file(), f"missing JS module {name}"

    pyproject = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    pkg_data = pyproject["tool"]["setuptools"]["package-data"]["kifu"]
    assert "report.html" not in pkg_data and "web/js/*" in pkg_data

    assembled = report.assemble_js()
    assert assembled.startswith("(async () => {") and assembled.rstrip().endswith("})();")
    for name in report.JS_MODULES:
        assert f"/* ==== {name} ==== */" in assembled

    if shutil.which("node"):
        check_js = tmp_path / "kifu-app-check.js"
        check_js.write_text(assembled, encoding="utf-8")
        res = subprocess.run(["node", "--check", str(check_js)], capture_output=True, text=True)
        assert res.returncode == 0, res.stderr


def test_live_shell_uses_hashed_assets_immutable_cache_and_strict_csp(store, monkeypatch):
    monkeypatch.setenv("KIFU_AUTH_KEY", "phase4-secret-key")
    client = TestClient(api.app, base_url="http://127.0.0.1:8765")

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert len(r_root.text) < 20_000, f"Live HTML shell should stay lightweight (<20KB), got {len(r_root.text)}"
    assert "<style>" not in r_root.text
    assert "<script>" not in r_root.text

    csp = r_root.headers.get("content-security-policy", "")
    assert "script-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp

    m_css = re.search(r'<link rel="stylesheet" href="(assets/styles\.[0-9a-f]{12}\.css)">', r_root.text)
    m_js = re.search(r'<script src="(assets/app\.[0-9a-f]{12}\.js)" defer></script>', r_root.text)
    assert m_css and m_js, "Live HTML must reference fingerprinted CSS and JS assets"

    # Both hashed assets are reachable before login (needed by auth gate) and carry immutable cache headers.
    r_css = client.get("/" + m_css.group(1))
    assert r_css.status_code == 200
    assert "text/css" in r_css.headers["content-type"]
    assert "immutable" in r_css.headers["cache-control"]
    assert client.get("/" + m_css.group(1), headers={"If-None-Match": r_css.headers["etag"]}).status_code == 304

    r_js = client.get("/" + m_js.group(1))
    assert r_js.status_code == 200
    assert "javascript" in r_js.headers["content-type"]
    assert "immutable" in r_js.headers["cache-control"]
    assert client.get("/" + m_js.group(1), headers={"If-None-Match": r_js.headers["etag"]}).status_code == 304

    # Unknown/stale hash returns 404.
    assert client.get("/assets/styles.000000000000.css").status_code == 404
    assert client.get("/assets/app.000000000000.js").status_code == 404

    # Protected API still rejects unauthenticated access.
    assert client.get("/api/report").status_code == 401


def test_offline_export_inlines_assets_and_escapes_script_closing_tags(store, tmp_path):
    _, con = store
    out_file = tmp_path / "offline.html"
    report.render(con, str(out_file))
    html = out_file.read_text(encoding="utf-8")
    assert "<style>" in html and "<script>" in html
    assert "assets/app." not in html and "assets/styles." not in html

    # Script breakout payload inside data_json must be safely escaped.
    evil = json.dumps({"title": "</script><script>alert(1)</script>"})
    rendered = report.render_html(evil)
    assert "</script><script>alert(1)" not in rendered
    assert "<\\/script><script>alert(1)<\\/script>" in rendered


def test_css_deduplication_and_a11y_guarantees():
    css = report.assemble_css()
    assert "@media (prefers-color-scheme: dark)" not in css, "dark-mode tokens must be deduplicated via light-dark()"
    assert "light-dark(" in css
    assert ":focus-visible" in css
    for dead_sel in ("#detail {", ".card-edit-bar", ".grid2 {", ".hub-grid {"):
        assert dead_sel not in css, f"dead CSS selector still present: {dead_sel}"

    js = report.assemble_js()
    assert "onclick=" not in js, "inline onclick handlers must not exist"
    assert "function trapFocusIn(" in js
    assert "new AbortController()" in js
    assert "onClose:" in js
    assert 'role="button" tabindex="0"' in js
    assert 'setAttribute("aria-current", "page")' in js
    assert "t.replaceChildren()" in js
    assert 'habitsEl.addEventListener("pointermove"' in js
    assert 'document.addEventListener("pointermove"' not in js

    html = (REPO / "kifu" / "web" / "index.html").read_text(encoding="utf-8")
    assert 'id="detail"' not in html
    assert 'aria-current="page"' in html
