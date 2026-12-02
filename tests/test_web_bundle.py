"""Phase 5 web bundle, offline static export, and CI workflow verification tests."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from kifu import report

REPO = Path(__file__).resolve().parent.parent


def test_assembled_web_js_and_hermes_dashboard_parse_cleanly(tmp_path):
    if not shutil.which("node"):
        return
    out = tmp_path / "kifu-app.js"
    out.write_text(report.assemble_js(), encoding="utf-8")
    for target in (out, REPO / "hermes-plugin" / "dashboard" / "dist" / "index.js", REPO / "scripts" / "web_render_check.js"):
        res = subprocess.run(["node", "--check", str(target)], capture_output=True, text=True)
        assert res.returncode == 0, f"node --check failed for {target}:\n{res.stderr}"


def test_web_render_check_runs_when_jsdom_available(store, tmp_path):
    _, con = store
    if not shutil.which("node"):
        return
    has_jsdom = any(
        Path(d, "jsdom").exists()
        for d in (
            os.environ.get("KIFU_NODE_MODULES", ""),
            str(REPO / "node_modules"),
            os.path.join(os.environ.get("HOME", ""), ".hermes/hermes-agent/node_modules"),
        )
        if d
    )
    if not has_jsdom:
        return
    demo_html = tmp_path / "demo.html"
    report.render(con, str(demo_html))
    res = subprocess.run(
        ["node", str(REPO / "scripts" / "web_render_check.js")],
        env={**os.environ, "KIFU_DEMO_HTML": str(demo_html)},
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, f"web_render_check failed:\n{res.stdout}\n{res.stderr}"


def test_ci_workflows_have_no_stale_app_js_and_enforce_quality_gates():
    docker_yml = (REPO / ".github" / "workflows" / "docker.yml").read_text(encoding="utf-8")
    test_yml = (REPO / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    release_yml = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

    for name, content in (("docker.yml", docker_yml), ("test.yml", test_yml), ("release.yml", release_yml)):
        assert "kifu/web/app.js" not in content, f"{name} still references deleted kifu/web/app.js"
        assert "scripts/build_skill_push.py --check" in content, f"{name} missing build_skill_push.py --check"
        assert "scripts" in content and "skills/kifu-sync/scripts/kifu_push.py" in content, f"{name} missing ruff coverage"

    assert "assemble_js()" in docker_yml
    assert "assemble_js()" in test_yml
    assert "scripts/web_render_check.js" in test_yml
    assert "cache: pip" in test_yml
    assert "needs: [test]" in docker_yml
