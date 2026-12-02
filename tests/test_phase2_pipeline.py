"""Phase 2 tests: pure-NumPy clustering, incremental pipeline, FTS5, GZip/ETag, ~ filter & workflows."""
from __future__ import annotations

import pathlib
import tomllib

import numpy as np
from fastapi.testclient import TestClient

from kifu import api, db, dejavu, embed, extract, habits, link, marks, notes, report

ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_pure_numpy_upgma_clustering_and_no_sklearn_dependency():
    # Two tight pairs (0,1) and (2,3) far apart from each other and from singleton 4
    dist = np.array([
        [0.0, 0.10, 0.85, 0.88, 0.90],
        [0.10, 0.0, 0.84, 0.86, 0.92],
        [0.85, 0.84, 0.0, 0.15, 0.80],
        [0.88, 0.86, 0.15, 0.0, 0.82],
        [0.90, 0.92, 0.80, 0.82, 0.0],
    ], dtype=np.float64)
    labels = link._upgma_cluster(dist, threshold=0.30)
    assert labels[0] == labels[1]
    assert labels[2] == labels[3]
    assert len({labels[0], labels[2], labels[4]}) == 3

    pp = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert all("scikit-learn" not in d for d in pp["project"]["dependencies"])
    assert pp["project"]["version"] == "0.0.1"
    req_txt = (ROOT / "deploy" / "requirements.txt").read_text(encoding="utf-8")
    assert "scikit-learn" not in req_txt and "scipy" not in req_txt


def test_mixed_embedding_dimensions_do_not_crash_pipeline(store):
    _, con = store
    # Insert a stale thread embedding with an incompatible 16-d vector alongside 256-d demo embeddings
    stale_vec = np.ones(16, dtype=np.float32).tobytes()
    sid = con.execute("SELECT id FROM sessions WHERE automated=0 LIMIT 1").fetchone()[0]
    con.execute(
        """INSERT INTO threads(session_id, title, summary, kind, status, first_turn, last_turn,
           first_ts, last_ts, quote, next_step, keywords, backend, digest_hash, loose_ends, embedding)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, "Stale dim idea", "mixed dim test", "idea", "proposed", 0, 0,
         "2026-06-01T00:00:00Z", "2026-06-01T00:00:00Z", "q", "", '["dim"]', "fixture", "d1", "[]", stale_vec),
    )
    con.commit()

    labels, _ = link.group(con)
    assert labels
    marks.reattach(con, log=lambda _m: None)
    mat, rows = dejavu.index(con)
    assert mat.ndim == 2 and len(rows) == mat.shape[0]
    h = habits.compute(con)
    assert "summary" in h


def test_incremental_build_moves_and_orphan_vector_pruning(store):
    _, con = store
    first_total = embed.build_moves(con)
    assert first_total > 0
    sids = [r[0] for r in con.execute("SELECT id FROM sessions WHERE automated=0 ORDER BY id LIMIT 2")]
    before_ids_s0 = [r[0] for r in con.execute("SELECT id FROM moves WHERE session_id=? ORDER BY id", (sids[0],))]
    before_ids_s1 = [r[0] for r in con.execute("SELECT id FROM moves WHERE session_id=? ORDER BY id", (sids[1],))]

    # Second call with no changes keeps existing move rows untouched
    assert embed.build_moves(con) == first_total
    assert [r[0] for r in con.execute("SELECT id FROM moves WHERE session_id=? ORDER BY id", (sids[0],))] == before_ids_s0

    # Changing digest_hash of s1 rebuilds ONLY s1, preserving s0 rowids
    con.execute("UPDATE sessions SET digest_hash='updated-digest-1' WHERE id=?", (sids[1],))
    con.commit()
    embed.build_moves(con)
    assert [r[0] for r in con.execute("SELECT id FROM moves WHERE session_id=? ORDER BY id", (sids[0],))] == before_ids_s0
    after_ids_s1 = [r[0] for r in con.execute("SELECT id FROM moves WHERE session_id=? ORDER BY id", (sids[1],))]
    assert after_ids_s1 and after_ids_s1 != before_ids_s1

    # Orphan vector is pruned during full embed_moves(con)
    con.execute("INSERT OR REPLACE INTO vectors VALUES ('orphan-hash-xyz', ?)", (np.ones(8, dtype=np.float32).tobytes(),))
    con.commit()
    embed.embed_moves(con, log=lambda _m: None)
    assert con.execute("SELECT 1 FROM vectors WHERE text_hash='orphan-hash-xyz'").fetchone() is None


def test_fts5_search_and_direct_notes_search_without_report_collect(store, monkeypatch):
    _, con = store
    db.sync_ideas_fts(con)
    con.commit()
    anchors = db.search_ideas_fts(con, "offline")
    assert anchors is not None and len(anchors) >= 1

    # notes.search must NOT invoke report.collect()
    monkeypatch.setattr(report, "collect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("report.collect called")))
    decs = notes.search(con, "decision", q="svelte")
    assert decs and decs[0]["because"] == "the bundle stays small on a phone at the beach"
    proms = notes.search(con, "promise", open_only=True)
    assert isinstance(proms, list)


def test_gzip_etag_304_on_index_report_and_overview(store):
    with TestClient(api.app, base_url="http://127.0.0.1:8765") as client:
        r_idx = client.get("/")
        assert r_idx.status_code == 200 and r_idx.headers.get("etag")
        assert client.get("/", headers={"If-None-Match": r_idx.headers["etag"]}).status_code == 304

        r_rep = client.get("/api/report", headers={"Accept-Encoding": "gzip"})
        assert r_rep.status_code == 200 and r_rep.headers.get("etag")
        assert r_rep.headers.get("content-encoding") == "gzip"
        assert client.get("/api/report", headers={"If-None-Match": r_rep.headers["etag"]}).status_code == 304

        r_ov = client.get("/api/overview")
        assert r_ov.status_code == 200 and r_ov.headers.get("etag")
        assert client.get("/api/overview", headers={"If-None-Match": r_ov.headers["etag"]}).status_code == 304


def test_tilde_project_filterable_and_timeline_shift_wheel_hint(store):
    _, con = store
    # Insert a session & line whose project is "~"
    con.execute(
        """INSERT OR REPLACE INTO sessions(id, path, project, cwd, started, ended, title, n_prompts, n_turns,
           n_tool_calls, n_subagents, n_compactions, bytes, automated, digest_hash, host, tool)
           VALUES ('sess-tilde', '/tmp/tilde.jsonl', '~', '/home/ada',
                   '2026-06-01T10:00:00Z', '2026-06-01T10:30:00Z', 'Home dir scratch', 1, 1, 0, 0, 0, 500, 0, 'tdig', 'laptop', 'claude')"""
    )
    con.execute(
        """INSERT INTO lines(title, summary, project, status, first_ts, last_ts, n_sessions, score, verdict,
           loose_ends, next_step, areas, input_hash, thread_ids, anchor)
           VALUES ('Home scratch idea', 'idea in home dir', '~', 'proposed', '2026-06-01T10:00:00Z',
                   '2026-06-01T10:30:00Z', 1, 1.5, '', '["follow up"]', '', '["~"]', 'thash', '[]', 'sess-tilde:0:abc123')"""
    )
    con.commit()

    with TestClient(api.app, base_url="http://127.0.0.1:8765") as client:
        st = client.get("/api/stats").json()
        assert "~" in st["other_areas"]
        assert all(extract.is_project(a) for a in st["areas"])

        filtered = client.get("/api/lines", params={"area": "~"}).json()
        assert filtered["total"] == 1 and filtered["items"][0]["anchor"] == "sess-tilde:0:abc123"
        unassigned = client.get("/api/lines", params={"area": "__unassigned__"}).json()
        assert any(i["anchor"] == "sess-tilde:0:abc123" for i in unassigned["items"])

        html = client.get("/").text
        assert "Shift+滚轮" in html
        import re
        m_js = re.search(r'src="(assets/app\.[0-9a-f]+\.js)"', html)
        assert m_js, "Live HTML must link fingerprinted app JS"
        assert "未归类项目" in client.get("/" + m_js.group(1)).text


def test_offline_static_report_render_and_ci_workflow_rules(store, tmp_path):
    _, con = store
    out_file = tmp_path / "demo.html"
    report.render(con, str(out_file))
    html = out_file.read_text(encoding="utf-8")
    assert "/*__KIFU_CSS__*/" not in html
    assert "/*__KIFU_JS__*/" not in html
    assert "/*__KIFU_DATA__*/null" not in html
    assert "Shift+滚轮" in html

    docker_wf = (ROOT / ".github" / "workflows" / "docker.yml").read_text(encoding="utf-8")
    assert "pull_request" not in docker_wf
    assert 'branches: ["main"]' in docker_wf
    assert (ROOT / ".github" / "workflows" / "release.yml").is_file()
    assert (ROOT / ".github" / "workflows" / "pages.yml").is_file()
