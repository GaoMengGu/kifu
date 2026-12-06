"""Stage 4: follow the same idea across sessions.

Threads are embedded (title, summary, keywords) and grouped by average-linkage
clustering. Hard links from forks and resumes pull threads of related sessions
closer. Lines that span several sessions are consolidated by the LLM, which also
decides which loose ends from earlier sessions were settled later.
"""
import concurrent.futures as cf
import hashlib
import json

import numpy as np

from . import analyze, config, embed, marks
from .extract import area_of

DISTANCE = 0.30           # cosine distance for "same idea"; the LLM splits groups that are only related
FORK_BONUS = 0.08         # threads of forked/resumed sessions count as closer
OPEN = ("proposed", "started", "parked")
KIND_WEIGHT = {"project": 1.0, "feature": 1.0, "idea": 1.2, "research": 0.9, "fix": 0.6, "ops": 0.5,
               "question": 0.3, "chore": 0.1,
               "personal": 0.05}     # the classification can be wrong: kept findable at the bottom, hidden by default

LINE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "status": {"type": "string", "enum": analyze.STATUSES},
        "loose_ends": {"type": "array", "items": {"type": "string"}},
        "next_step": {"type": "string"},
        "verdict": {"type": "string"},
        "same_idea": {"type": "boolean"},
    },
    "required": ["same_idea", "title", "summary", "status", "loose_ends", "next_step", "verdict"],
}

LINE_SYSTEM = """You get one idea as it appeared across several work sessions between {user} and an AI coding
assistant, in time order. Each entry is what an earlier reader found in one session: status, summary and the
loose ends open at the end of that session.

First decide same_idea: true if the entries are one idea and its continuation, false if they are only
related topics (same project or theme, different goals). If false, fill the other fields briefly; they are discarded.

Otherwise consolidate them into the current state of the idea:
- status: the state after the latest session (shipped, started, proposed, parked, dropped, answered).
- loose_ends: only what is still open after the latest session. Drop loose ends a later session settled.
  Keep the ones nobody came back to, and say where they came from when it helps ("from Jul 7: ...").
- summary: 2-3 sentences, the story of the idea: where it started, where it moved, where it stopped.
- verdict: one sentence for {user} on whether this is worth picking up again and why.
- next_step: the concrete first move when picking it up again.
Write in {language}. JSON only."""


def thread_text(t):
    kw = ", ".join(json.loads(t["keywords"] or "[]"))
    return f"{t['title']}. {t['summary']} Keywords: {kw}"


def embed_threads(con):
    rows = con.execute("SELECT * FROM threads WHERE embedding IS NULL").fetchall()
    for i in range(0, len(rows), 128):
        chunk = rows[i:i + 128]
        vecs = embed.embed_texts([thread_text(t) for t in chunk])
        if vecs.ndim == 2 and vecs.shape[0]:
            embed.record_signature(con, int(vecs.shape[1]))
        con.executemany("UPDATE threads SET embedding=? WHERE id=?",
                        [(v.tobytes(), t["id"]) for t, v in zip(chunk, vecs)])
        con.commit()
    return len(rows)


def thread_key(t):
    """session:turn:title hash, the same shape as an anchor: stable until the session is analyzed again."""
    return f"{t['session_id']}:{t['first_turn']}:{hashlib.sha1(t['title'].encode()).hexdigest()[:6]}"


def apply_corrections(con, rows, labels):
    """The user's merges and detaches, in the order they were made, on top of the clustering.

    Returns the corrected labels and the labels of groups a merge put together (their consolidation has no veto).
    """
    labels = [int(x) for x in labels]
    index = {}
    for i, r in enumerate(rows):
        index.setdefault(thread_key(r), []).append(i)
    forced = set()
    fresh = max(labels, default=0) + 1
    for c in con.execute("SELECT kind, keys FROM corrections ORDER BY id"):
        members = [i for k in json.loads(c["keys"]) for i in index.get(k, [])]
        if c["kind"] == "detach":
            for i in members:
                old_label = labels[i]
                labels[i], fresh = fresh, fresh + 1
                forced.discard(old_label)
        elif c["kind"] == "merge" and len(members) > 1:
            target = labels[members[0]]
            old_set = {labels[i] for i in members}
            if len(old_set) > 1:
                labels = [target if x in old_set else x for x in labels]
                for old in old_set:
                    if old != target:
                        forced.discard(old)
            forced.add(target)
    return labels, forced


def _upgma_cluster(dist: np.ndarray, threshold: float) -> list[int]:
    """Exact average-linkage (UPGMA) agglomerative clustering on a symmetric distance matrix.

    Produces the same clusters as sklearn.cluster.AgglomerativeClustering(
        n_clusters=None, metric="precomputed", linkage="average", distance_threshold=threshold
    ) using pure NumPy in O(N^2) time with incremental per-row minima.
    """
    n = dist.shape[0]
    if n < 2:
        return [0] * n
    d = np.array(dist, dtype=np.float64, copy=True)
    d = 0.5 * (d + d.T)
    np.fill_diagonal(d, np.inf)
    active = np.ones(n, dtype=bool)
    sizes = np.ones(n, dtype=np.int64)
    members = [[i] for i in range(n)]
    row_min_idx = np.argmin(d, axis=1)
    row_min_val = d[np.arange(n), row_min_idx]

    while True:
        i = int(np.argmin(row_min_val))
        min_dist = float(row_min_val[i])
        if not np.isfinite(min_dist) or min_dist >= threshold:
            break
        j = int(row_min_idx[i])
        if not active[j] or i == j:
            # Refresh stale pointer
            row_min_idx[i] = int(np.argmin(d[i]))
            row_min_val[i] = d[i, row_min_idx[i]]
            continue
        if i > j:
            i, j = j, i
        si, sj = int(sizes[i]), int(sizes[j])
        new_size = si + sj
        merged = (si * d[i] + sj * d[j]) / new_size
        merged[i] = np.inf
        merged[j] = np.inf
        merged[~active] = np.inf
        d[i] = merged
        d[:, i] = merged
        d[j, :] = np.inf
        d[:, j] = np.inf
        active[j] = False
        row_min_val[j] = np.inf
        sizes[i] = new_size
        members[i].extend(members[j])
        members[j] = []

        # Recompute argmin only for cluster i and active rows whose previous nearest neighbor was i or j.
        row_min_idx[i] = int(np.argmin(merged))
        row_min_val[i] = merged[row_min_idx[i]]
        stale = active & ((row_min_idx == i) | (row_min_idx == j))
        stale[i] = False
        for k in np.flatnonzero(stale):
            idx_k = int(np.argmin(d[k]))
            row_min_idx[k] = idx_k
            row_min_val[k] = d[k, idx_k]
        better = active & (merged < row_min_val)
        better[i] = False
        if np.any(better):
            row_min_idx[better] = i
            row_min_val[better] = merged[better]

    labels = [0] * n
    cid = 0
    for i in range(n):
        if active[i]:
            for idx in members[i]:
                labels[idx] = cid
            cid += 1
    return labels


def _connected_components(
    mat: np.ndarray,
    related_pairs: list[tuple[int, int]],
    threshold: float,
    sessions: list[str] | None = None,
    block: int = 512,
) -> list[list[int]]:
    """Exact connected components of the threshold graph {(u, v) : dist(u, v) < threshold}.

    Any two components with zero cross-edges below `threshold` can never merge under average linkage,
    so clustering each component independently is mathematically exact and avoids O(N^2) dense memory.
    Distinct threads extracted from the same session are never linked directly (cannot-link).
    """
    n = mat.shape[0]
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            if ra < rb:
                parent[rb] = ra
            else:
                parent[ra] = rb

    min_sim = 1.0 - threshold
    for start in range(0, n, block):
        end = min(n, start + block)
        sims = mat[start:end] @ mat.T
        rows_i, cols_j = np.where(sims > min_sim)
        for ri, cj in zip(rows_i.tolist(), cols_j.tolist()):
            u = start + ri
            if u < cj:
                if sessions is not None and sessions[u] == sessions[cj]:
                    continue
                union(u, cj)
    for u, v in related_pairs:
        if sessions is not None and sessions[u] == sessions[v]:
            continue
        union(u, v)

    comps: dict[int, list[int]] = {}
    for i in range(n):
        comps.setdefault(find(i), []).append(i)
    return list(comps.values())


def group(con):
    rows = con.execute("SELECT id, session_id, first_turn, title, embedding FROM threads "
                       "WHERE embedding IS NOT NULL ORDER BY id").fetchall()
    if len(rows) < 2:
        return {r["id"]: 0 for r in rows}, set()
    raw_vecs = [np.frombuffer(r["embedding"], dtype=np.float32) for r in rows]
    target_dim = embed.dominant_dim(con, raw_vecs)
    valid_idx = [i for i, v in enumerate(raw_vecs) if v.shape[0] == target_dim]
    if len(valid_idx) < 2:
        labels = list(range(len(rows)))
        labels, forced = apply_corrections(con, rows, labels)
        return {r["id"]: lab for r, lab in zip(rows, labels)}, forced

    mat = np.vstack([raw_vecs[i] for i in valid_idx])
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    mat = np.divide(mat, norms, out=np.zeros_like(mat), where=norms > 0)

    valid_rows = [rows[i] for i in valid_idx]
    sessions = [r["session_id"] for r in valid_rows]
    related = {}
    for l in con.execute("SELECT src, dst FROM links WHERE kind='fork'"):
        related.setdefault(l["src"], set()).add(l["dst"])
        related.setdefault(l["dst"], set()).add(l["src"])
    sess_index = {}
    for i, s in enumerate(sessions):
        sess_index.setdefault(s, []).append(i)
    fork_edges: list[tuple[int, int]] = []
    fork_set: set[tuple[int, int]] = set()
    for s, others in related.items():
        for o in others:
            for i in sess_index.get(s, []):
                for j in sess_index.get(o, []):
                    if i < j and (i, j) not in fork_set:
                        fork_set.add((i, j))
                        fork_edges.append((i, j))

    # Exact component decomposition keeps memory tiny even for 10k+ threads.
    # Distinct threads from the same session have a cannot-link constraint: an extractor
    # already separated them into distinct items (e.g. P0 vs P1), so auto-clustering
    # should only link threads across sessions. Manual user merges still apply afterwards.
    comps = _connected_components(mat, fork_edges, DISTANCE + FORK_BONUS, sessions=sessions)
    valid_labels = [0] * len(valid_idx)
    next_cid = 0
    for comp in comps:
        if len(comp) == 1:
            valid_labels[comp[0]] = next_cid
            next_cid += 1
            continue
        sub = mat[comp]
        dist = np.clip(1.0 - sub @ sub.T, 0.0, 2.0).astype(np.float64, copy=False)
        if fork_set:
            pos = {g: li for li, g in enumerate(comp)}
            for g1 in comp:
                for g2 in comp:
                    if g1 < g2 and (g1, g2) in fork_set:
                        l1, l2 = pos[g1], pos[g2]
                        dval = max(0.0, float(dist[l1, l2]) - FORK_BONUS)
                        dist[l1, l2] = dist[l2, l1] = dval
        # Enforce transitive same-session cannot-link in UPGMA via +inf pairwise distance.
        comp_sess_pos: dict[str, list[int]] = {}
        for li, g in enumerate(comp):
            comp_sess_pos.setdefault(sessions[g], []).append(li)
        for idxs in comp_sess_pos.values():
            if len(idxs) > 1:
                for a_i in range(len(idxs)):
                    for b_i in range(a_i + 1, len(idxs)):
                        l1, l2 = idxs[a_i], idxs[b_i]
                        dist[l1, l2] = dist[l2, l1] = np.inf
        sub_labels = _upgma_cluster(dist, DISTANCE)
        for li, lab in enumerate(sub_labels):
            valid_labels[comp[li]] = next_cid + lab
        next_cid += (max(sub_labels) + 1)

    labels = [0] * len(rows)
    valid_map = {orig_i: lab for orig_i, lab in zip(valid_idx, valid_labels)}
    for i in range(len(rows)):
        if i in valid_map:
            labels[i] = valid_map[i]
        else:
            labels[i] = next_cid
            next_cid += 1
    labels, forced = apply_corrections(con, rows, labels)
    return {r["id"]: lab for r, lab in zip(rows, labels)}, forced


def tool_weight(tools):
    """A line keeps the highest weight among its tools: an idea also worked on in Claude Code is not a chat idea."""
    weights = config.get().tool_weights
    return max((weights.get(t or "claude", 1.0) for t in tools), default=1.0)


def score_line(status, kinds, n_loose, n_sessions, last_ts, now_ts, tools=("claude",)):
    """Aji: how much potential is left on the board. Open, substantial, spread out, quietly forgotten."""
    if status not in OPEN:
        return 0.0
    days_quiet = (np.datetime64(now_ts[:19]) - np.datetime64(last_ts[:19])) / np.timedelta64(1, "D")
    quiet = min(days_quiet, 45) / 45                      # longer silence, more buried
    weight = max(KIND_WEIGHT.get(k, 0.5) for k in kinds)
    return round(weight * tool_weight(tools) * (1 + min(n_loose, 6) * 0.5) * (1 + 0.6 * min(n_sessions - 1, 4))
                 * (0.5 + quiet) * (0.7 if status == "parked" else 1.0), 2)


def group_key(members):
    """Content-based cache key for a cluster of threads (stable across rowid changes)."""
    if members and not isinstance(members[0], int):
        sig = sorted(
            f"{thread_key(t)}|{t['status']}|{hashlib.sha1(((t['summary'] or '') + (t['loose_ends'] or '')).encode()).hexdigest()[:8]}"
            for t in members
        )
    else:
        sig = sorted(members)
    return hashlib.sha1(json.dumps([sig, config.get().language]).encode()).hexdigest()[:16]


def _legacy_group_key(thread_ids):
    return hashlib.sha1(json.dumps([sorted(thread_ids), config.get().language]).encode()).hexdigest()[:16]


def _fallback_consolidate(row, members):
    """Deterministic consolidation when no LLM backend is used (e.g. agent/none mode or failed LLM call)."""
    latest = members[-1]
    seen_loose, merged_loose = set(), []
    for t in members:
        for item in json.loads(t["loose_ends"] or "[]"):
            norm = item.strip()
            if norm and norm.lower() not in seen_loose:
                seen_loose.add(norm.lower())
                merged_loose.append(norm)
    # Keep latest thread's loose ends if it already finished/shipped/dropped; otherwise combine open loose ends.
    if latest["status"] in ("shipped", "dropped", "answered"):
        loose = json.loads(latest["loose_ends"] or "[]")
    else:
        loose = merged_loose[:8]
    row.update(
        title=latest["title"],
        summary=latest["summary"],
        status=latest["status"],
        loose_ends=loose,
        next_step=latest["next_step"],
        verdict="",
    )


def pending_consolidations(con, limit=20):
    """Multi-session clusters that need consolidation by an external Agent (or LLM), without calling any LLM."""
    embed_threads(con)
    labels, forced = group(con)
    threads = {t["id"]: t for t in con.execute(
        "SELECT t.*, s.project, s.cwd, s.tool, s.host FROM threads t JOIN sessions s ON s.id=t.session_id")}
    groups = {}
    for tid, lab in labels.items():
        groups.setdefault(lab, []).append(threads[tid])
    old = {r["input_hash"]: r for r in con.execute("SELECT * FROM lines WHERE input_hash IS NOT NULL")}
    pending = []
    total_pending = 0
    for label, members in groups.items():
        if len(members) < 2:
            continue
        members.sort(key=lambda t: t["first_ts"])
        h = group_key(members)
        legacy_h = _legacy_group_key([t["id"] for t in members])
        if ((h in old and old[h]["title"]) or (legacy_h in old and old[legacy_h]["title"])
                or ((h + ":split" in old or legacy_h + ":split" in old) and label not in forced)):
            continue
        total_pending += 1
        if len(pending) < limit:
            pending.append({
                "input_hash": h,
                "forced": label in forced,
                "thread_ids": [t["id"] for t in members],
                "members": [
                    {
                        "id": t["id"],
                        "session_id": t["session_id"],
                        "host": t["host"] or "",
                        "project": t["project"],
                        "tool": t["tool"] or "claude",
                        "first_ts": t["first_ts"],
                        "last_ts": t["last_ts"],
                        "title": t["title"],
                        "kind": t["kind"],
                        "status": t["status"],
                        "summary": t["summary"],
                        "quote": t["quote"],
                        "loose_ends": json.loads(t["loose_ends"] or "[]"),
                        "next_step": t["next_step"],
                    }
                    for t in members
                ],
            })
    return {"total_pending": total_pending, "clusters": pending, "schema": LINE_SCHEMA}


def build_lines(con, backend=None, workers=None, log=print, overrides=None):
    cfg = config.get()
    backend = "openai" if backend == "local" else (backend or cfg.backend)
    no_llm = backend in ("none", "agent")
    workers = workers or cfg.workers
    log(f"embedded {embed_threads(con)} new threads")
    labels, forced = group(con)
    threads = {t["id"]: t for t in con.execute(
        "SELECT t.*, s.project, s.cwd, s.tool FROM threads t JOIN sessions s ON s.id=t.session_id")}
    groups = {}
    for tid, lab in labels.items():
        groups.setdefault(lab, []).append(threads[tid])
    old = {r["input_hash"]: r for r in con.execute("SELECT * FROM lines")}
    overrides = overrides or {}
    now_ts = con.execute("SELECT MAX(ended) FROM sessions").fetchone()[0]
    jobs, rows = [], []
    for label, members in groups.items():
        members.sort(key=lambda t: t["first_ts"])
        row = {"thread_ids": [t["id"] for t in members], "forced": label in forced,
               "areas": sorted({area_of(t["project"]) for t in members}),
               "project": members[-1]["project"],
               "first_ts": members[0]["first_ts"], "last_ts": max(t["last_ts"] for t in members),
               "n_sessions": len({t["session_id"] for t in members}),
               "kinds": [t["kind"] for t in members], "tools": sorted({t["tool"] or "claude" for t in members})}
        latest = members[-1]
        if row["n_sessions"] == 1 and len(members) == 1:
            row.update(title=latest["title"], summary=latest["summary"], status=latest["status"],
                       loose_ends=json.loads(latest["loose_ends"] or "[]"), next_step=latest["next_step"], verdict="")
        else:
            h = group_key(members)
            legacy_h = _legacy_group_key([t["id"] for t in members])
            row["input_hash"] = h
            hit_override = overrides.get(h) if h in overrides else overrides.get(legacy_h)
            hit_old = old.get(h) if (h in old and old[h]["title"]) else (old.get(legacy_h) if (legacy_h in old and old[legacy_h]["title"]) else None)
            if hit_override is not None:
                out = hit_override
                if not out.get("same_idea", True) and not row["forced"]:
                    row["split"] = True
                else:
                    row.update(title=out["title"], summary=out["summary"], status=out["status"],
                               loose_ends=out["loose_ends"], next_step=out["next_step"], verdict=out["verdict"])
            elif hit_old is not None:
                o = hit_old
                row.update(title=o["title"], summary=o["summary"], status=o["status"],
                           loose_ends=json.loads(o["loose_ends"] or "[]"), next_step=o["next_step"], verdict=o["verdict"])
            elif (h + ":split" in old or legacy_h + ":split" in old) and not row["forced"]:
                row["split"] = True
            elif not no_llm:
                jobs.append((row, members))
        rows.append(row)
    log(f"{len(threads)} threads -> {len(rows)} lines, {sum(1 for r in rows if r['n_sessions'] > 1)} across sessions, "
        f"{len(jobs)} to consolidate with {backend}")

    if jobs:
        system = analyze.system_prompt(LINE_SYSTEM)

        def consolidate(job):
            row, members = job
            parts = []
            for t in members:
                loose = "\n".join(f"    - {x}" for x in json.loads(t["loose_ends"] or "[]"))
                parts.append(f"[{t['first_ts'][:10]} .. {t['last_ts'][:10]} | session {t['session_id'][:8]} | {t['project']}]"
                             f"\n  {t['title']} ({t['kind']}, {t['status']})\n  {t['summary']}\n  In their words: “{t['quote']}”"
                             + (f"\n  loose ends:\n{loose}" if loose else ""))
            out = analyze.BACKENDS[backend](system, "\n\n".join(parts), schema=LINE_SCHEMA)
            if not out.get("same_idea", True) and not row["forced"]:     # the user said these belong together
                row["split"] = True
                return
            row.update(title=out["title"], summary=out["summary"], status=out["status"], loose_ends=out["loose_ends"],
                       next_step=out["next_step"], verdict=out["verdict"])

        with cf.ThreadPoolExecutor(workers) as pool:
            for n, f in enumerate(cf.as_completed([pool.submit(consolidate, j) for j in jobs]), 1):
                try:
                    f.result()
                except Exception as e:
                    log(f"  consolidation failed: {str(e)[:200]}")
                if n % 10 == 0 or n == len(jobs):
                    log(f"  {n}/{len(jobs)}")

    expanded_rows = []
    for row in rows:
        if not row.pop("split", False):
            expanded_rows.append(row)
            continue
        for tid in row["thread_ids"]:
            t = threads[tid]
            expanded_rows.append({"thread_ids": [tid], "areas": [area_of(t["project"])], "project": t["project"],
                                  "first_ts": t["first_ts"], "last_ts": t["last_ts"], "n_sessions": 1, "kinds": [t["kind"]],
                                  "tools": [t["tool"] or "claude"],
                                  "title": t["title"], "summary": t["summary"], "status": t["status"],
                                  "loose_ends": json.loads(t["loose_ends"] or "[]"), "next_step": t["next_step"], "verdict": "",
                                  "input_hash": row.get("input_hash") + ":split" if row.get("input_hash") else None})
    rows = expanded_rows

    con.execute("DELETE FROM lines")
    con.execute("UPDATE threads SET line_id=NULL")
    for row in rows:
        if "title" not in row:        # consolidation skipped (agent/none mode) or failed: fallback without caching hash
            _fallback_consolidate(row, [threads[tid] for tid in row["thread_ids"]])
            row.pop("input_hash", None)
        score = score_line(row["status"], row["kinds"], len(row["loose_ends"]), row["n_sessions"], row["last_ts"], now_ts,
                           row["tools"])
        first = min((threads[tid] for tid in row["thread_ids"]), key=lambda t: t["first_ts"])
        # session:turn alone collides when one move holds two ideas; the title hash tells them apart.
        anchor = f"{first['session_id']}:{first['first_turn']}:{hashlib.sha1(first['title'].encode()).hexdigest()[:6]}"
        cur = con.execute("""INSERT INTO lines(title, summary, project, status, first_ts, last_ts, n_sessions, score,
                             verdict, loose_ends, next_step, areas, input_hash, thread_ids, anchor)
                             VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                          (row["title"], row["summary"], row["project"], row["status"], row["first_ts"], row["last_ts"],
                           row["n_sessions"], score, row["verdict"], json.dumps(row["loose_ends"]), row["next_step"],
                           json.dumps(row["areas"]), row.get("input_hash"), json.dumps(row["thread_ids"]), anchor))
        con.executemany("UPDATE threads SET line_id=? WHERE id=?", [(cur.lastrowid, tid) for tid in row["thread_ids"]])
    from . import db as _db
    _db.sync_ideas_fts(con)
    con.commit()
    marks.reattach(con, log=log)
