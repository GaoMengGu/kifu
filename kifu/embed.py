"""Stage 2: group each session's turns into moves and embed them.

A move is one substantive prompt plus the short confirmations that follow it
("go on", "yes do both"), with the end of the assistant's reply. Moves are what
the analyzer reads; their embeddings let `habits` tell a topic switch from a
follow-up when no analyzed thread covers a turn.
"""
import collections
import datetime as dt
import hashlib
import re
import time

import httpx
import numpy as np

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS moves(
  id INTEGER PRIMARY KEY, session_id TEXT, first_idx INT, last_idx INT, ts_first TEXT, ts_last TEXT,
  prompts TEXT, reply_tail TEXT, n_writes INT, n_commits INT, text_hash TEXT);
CREATE INDEX IF NOT EXISTS moves_session_idx ON moves(session_id, first_idx);
CREATE TABLE IF NOT EXISTS moved_sessions(session_id TEXT PRIMARY KEY, digest_hash TEXT);
CREATE TABLE IF NOT EXISTS vectors(text_hash TEXT PRIMARY KEY, vec BLOB);
"""

CONFIRMATIONS = ["ok", "okay", "yes", "yep", "yeah", "sure", "go", "go on", "go ahead", "continue", "proceed",
                 "do it", "next", "sounds good", "looks good", "lgtm", "perfect", "great", "thanks", "thank you"]

# Claude Code's own commands: they steer the tool, not the work.
BUILTIN_COMMAND = re.compile(
    r"^/(model|clear|compact|config|login|logout|resume|fast|effort|cost|status|mcp|ide|permissions|memory|context|"
    r"usage|exit|rename|remote-control|add-dir|agents|hooks|doctor|theme|plugin|statusline|vim|export|rewind|tasks|"
    r"todos|output-style|upgrade|workflows|artifacts|color|release-notes|terminal-setup|privacy-settings|feedback|"
    r"bug)\b")

QUEUED_MARK = "[sent while the assistant was working]"

_confirm_cache = (None, None)


def _confirm_pattern():
    global _confirm_cache
    extra = tuple(config.get().confirmations)
    if _confirm_cache[0] != extra or _confirm_cache[1] is None:
        words = sorted({w.lower() for w in CONFIRMATIONS + list(extra)}, key=len, reverse=True)
        alternatives = "|".join(re.escape(w) for w in words)
        # A lone option pick ("a", "2") also just confirms a choice the assistant offered.
        _confirm_cache = (extra, re.compile(rf"^\W*(?:{alternatives}|[a-d]|[1-9])(?:\W|$)", re.I))
    return _confirm_cache[1]


def is_continuation(prompt):
    """A short follow-up that carries no topic of its own. A short question still counts as a prompt."""
    p = prompt.strip()
    if not p or len(p) > 90 or "\n" in p:
        return False
    if _confirm_pattern().match(p):
        return True
    return len(p) < 25 and "?" not in p


def move_text(prompts, reply_tail):
    return f"{prompts[:2000]}\n---\n{reply_tail[-900:]}"


def record_signature(con, dim: int) -> None:
    """Persist the active embedding model & vector dimension so model switches are detected safely."""
    if dim <= 0:
        return
    sig = f"{config.get().embed_model}:{dim}"
    now = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    try:
        con.execute("INSERT OR REPLACE INTO settings(key, value, updated) VALUES ('embed_signature', ?, ?)", (sig, now))
    except Exception:
        pass


def dominant_dim(con, vecs: list[np.ndarray]) -> int:
    """Pick the active vector dimension (prefers recorded embed_signature when present, else majority)."""
    if not vecs:
        return 0
    counts = collections.Counter(v.shape[0] for v in vecs if v.ndim == 1 and v.shape[0] > 0)
    if not counts:
        return 0
    try:
        row = con.execute("SELECT value FROM settings WHERE key='embed_signature'").fetchone()
        if row and row["value"] and ":" in row["value"]:
            rec_dim = int(row["value"].rsplit(":", 1)[1])
            if rec_dim in counts:
                return rec_dim
    except Exception:
        pass
    return counts.most_common(1)[0][0]


def build_moves(con, session_ids=None):
    if con.execute("PRAGMA user_version").fetchone()[0] == 0:
        con.executescript(SCHEMA)
    if session_ids is None:
        all_sessions = {
            r["id"]: r["digest_hash"] or ""
            for r in con.execute("SELECT id, digest_hash FROM sessions WHERE automated=0 ORDER BY started")
        }
        tracked = {r["session_id"]: r["digest_hash"] or "" for r in con.execute("SELECT session_id, digest_hash FROM moved_sessions")}
        have_moves = {r["session_id"] for r in con.execute("SELECT DISTINCT session_id FROM moves")}
        # Remove moves for deleted or now-automated sessions.
        stale_ids = [sid for sid in (set(tracked) | have_moves) if sid not in all_sessions]
        if stale_ids:
            ph = ",".join("?" * len(stale_ids))
            con.execute(f"DELETE FROM moves WHERE session_id IN ({ph})", stale_ids)
            con.execute(f"DELETE FROM moved_sessions WHERE session_id IN ({ph})", stale_ids)
        # Incrementally rebuild only sessions whose digest changed or whose moves were cleared/missing.
        dirty = [
            sid for sid, dig in all_sessions.items()
            if tracked.get(sid) != dig or (sid not in have_moves and sid not in tracked)
        ]
        if not dirty:
            if stale_ids:
                con.commit()
            return con.execute("SELECT COUNT(*) FROM moves").fetchone()[0]
        ph = ",".join("?" * len(dirty))
        con.execute(f"DELETE FROM moves WHERE session_id IN ({ph})", dirty)
        sessions = dirty
        digests = {sid: all_sessions[sid] for sid in dirty}
        ev_rows = con.execute(
            f"SELECT session_id, turn_idx, kind FROM evidence "
            f"WHERE turn_idx IS NOT NULL AND kind IN ('write','commit') AND session_id IN ({ph})", dirty)
    else:
        ids = list(dict.fromkeys(session_ids))
        if not ids:
            return 0
        ph = ",".join("?" * len(ids))
        con.execute(f"DELETE FROM moves WHERE session_id IN ({ph})", ids)
        con.execute(f"DELETE FROM moved_sessions WHERE session_id IN ({ph})", ids)
        rows = con.execute(
            f"SELECT id, digest_hash FROM sessions WHERE automated=0 AND id IN ({ph}) ORDER BY started", ids).fetchall()
        sessions = [r["id"] for r in rows]
        digests = {r["id"]: r["digest_hash"] or "" for r in rows}
        ev_rows = con.execute(
            f"SELECT session_id, turn_idx, kind FROM evidence "
            f"WHERE turn_idx IS NOT NULL AND kind IN ('write','commit') AND session_id IN ({ph})", ids)
    evidence = {}
    for e in ev_rows:
        evidence.setdefault((e["session_id"], e["turn_idx"]), []).append(e["kind"])
    n = 0
    for sid in sessions:
        cur = None
        turns = con.execute("SELECT * FROM turns WHERE session_id=? AND dup_of IS NULL ORDER BY idx", (sid,)).fetchall()
        for t in turns:
            if BUILTIN_COMMAND.match(t["prompt"]):
                continue
            kinds = evidence.get((sid, t["idx"]), [])
            prompt = f"{QUEUED_MARK} {t['prompt']}" if t["queued"] else t["prompt"]
            if cur is None or t["queued"] or not is_continuation(t["prompt"]):
                if cur:
                    _insert_move(con, cur)
                    n += 1
                cur = {"session_id": sid, "first_idx": t["idx"], "prompts": [], "reply": "", "writes": 0,
                       "commits": 0, "ts_first": t["ts"]}
            cur["prompts"].append(prompt)
            cur["last_idx"] = t["idx"]
            cur["ts_last"] = t["ts"]
            if t["reply"]:
                cur["reply"] = t["reply"]
            cur["writes"] += kinds.count("write")
            cur["commits"] += kinds.count("commit")
        if cur:
            _insert_move(con, cur)
            n += 1
        con.execute("INSERT OR REPLACE INTO moved_sessions(session_id, digest_hash) VALUES (?,?)", (sid, digests[sid]))
    con.commit()
    return con.execute("SELECT COUNT(*) FROM moves").fetchone()[0] if session_ids is None else n


def _insert_move(con, m):
    prompts = "\n• ".join(m["prompts"])
    text = move_text(prompts, m["reply"])
    h = hashlib.sha1(text.encode()).hexdigest()[:20]
    con.execute("""INSERT INTO moves(session_id, first_idx, last_idx, ts_first, ts_last, prompts, reply_tail,
                   n_writes, n_commits, text_hash) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (m["session_id"], m["first_idx"], m["last_idx"], m["ts_first"], m["ts_last"], prompts,
                 m["reply"][-900:], m["writes"], m["commits"], h))


# Tests and the demo replace this with a deterministic function.
embedder = None


def _retry_delay(resp, default: float = 2.0) -> float:
    raw = resp.headers.get("retry-after") if getattr(resp, "headers", None) else None
    if raw:
        try:
            return max(0.5, min(30.0, float(raw)))
        except ValueError:
            pass
    return default


def embed_texts(texts, batch=32, client=None):
    """Vectors from any user-deployed OpenAI-compatible /v1/embeddings endpoint (Ollama, vLLM, LiteLLM, OpenAI, etc.)."""
    if not texts:
        return np.zeros((0, 0), dtype=np.float32)
    cfg = config.get()
    if embedder is None and cfg.demo:
        from . import demo  # the demo store embeds with its hashing function, in whichever process opens it
        demo.install()
    if embedder is not None:
        return np.asarray(embedder(texts), dtype=np.float32)
    if not cfg.embed_configured():
        raise RuntimeError(
            "未配置外部向量化服务：请在 config.toml 的 [embeddings] 段或环境变量 "
            "KIFU_EMBED_URL / KIFU_EMBED_MODEL / KIFU_EMBED_API_KEY 中设置自行部署的向量接口。"
        )
    out = []
    api_key = cfg.embed_api_key_value()
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    owns_client = client is None
    if owns_client:
        client = httpx.Client(timeout=120, headers=headers)
    try:
        for i in range(0, len(texts), batch):
            chunk = texts[i:i + batch]
            last_exc = None
            for attempt in range(2):
                try:
                    r = client.post(cfg.embed_url, json={"model": cfg.embed_model, "input": chunk}, headers=headers)
                    if attempt == 0 and r.status_code in {429, 500, 502, 503, 504}:
                        time.sleep(_retry_delay(r, 2.0))
                        continue
                    if r.is_error:
                        from .analyze import http_error_summary
                        raise httpx.HTTPStatusError(http_error_summary(r), request=r.request, response=r)
                    data = r.json().get("data")
                    if not isinstance(data, list) or len(data) != len(chunk):
                        raise ValueError("embeddings response missing data items")
                    out.extend(d["embedding"] for d in sorted(data, key=lambda d: d["index"]))
                    last_exc = None
                    break
                except (httpx.HTTPError, ValueError, KeyError) as exc:
                    last_exc = exc
                    if attempt == 0 and isinstance(exc, httpx.TransportError):
                        time.sleep(2)
                        continue
                    break
            if last_exc is not None:
                raise RuntimeError(
                    f"外部向量化接口 {cfg.embed_url} (model={cfg.embed_model}) 调用失败：{last_exc}；"
                    f"请检查自行部署的向量服务地址、模型名与密钥（{config.default_path()} 或 KIFU_EMBED_* 环境变量）。"
                ) from last_exc
    finally:
        if owns_client:
            client.close()
    return np.asarray(out, dtype=np.float32)


def probe():
    """Verify the configured user-deployed embeddings endpoint with a tiny test input."""
    t0 = time.time()
    vecs = embed_texts(["kifu embedding health check"])
    dims = int(vecs.shape[1]) if vecs.ndim == 2 and vecs.shape[0] else 0
    return {"ok": dims > 0, "dimensions": dims, "latency_ms": round((time.time() - t0) * 1000),
            "model": config.get().embed_model}


def embed_moves(con, log=print, session_ids=None):
    if session_ids is not None:
        ids = list(dict.fromkeys(session_ids))
        if not ids:
            return 0
        ph = ",".join("?" * len(ids))
        missing = con.execute(
            f"""SELECT m.text_hash, m.prompts, m.reply_tail FROM moves m
                LEFT JOIN vectors v ON v.text_hash=m.text_hash
                WHERE v.text_hash IS NULL AND m.session_id IN ({ph})
                GROUP BY m.text_hash""", ids).fetchall()
    else:
        missing = con.execute("""SELECT m.text_hash, m.prompts, m.reply_tail FROM moves m
                                 LEFT JOIN vectors v ON v.text_hash=m.text_hash WHERE v.text_hash IS NULL
                                 GROUP BY m.text_hash""").fetchall()
    log(f"embedding {len(missing)} new moves")
    if missing:
        cfg = config.get()
        api_key = cfg.embed_api_key_value()
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        with httpx.Client(timeout=120, headers=headers) as client:
            for i in range(0, len(missing), 256):
                chunk = missing[i:i + 256]
                vecs = embed_texts([move_text(r["prompts"], r["reply_tail"]) for r in chunk], client=client)
                if vecs.ndim == 2 and vecs.shape[0]:
                    record_signature(con, int(vecs.shape[1]))
                con.executemany("INSERT OR REPLACE INTO vectors VALUES (?,?)",
                                [(r["text_hash"], v.tobytes()) for r, v in zip(chunk, vecs)])
                con.commit()
    if session_ids is None:
        # Prune unreferenced orphan vectors left behind after moves were rebuilt or sessions removed.
        con.execute("DELETE FROM vectors WHERE text_hash NOT IN (SELECT DISTINCT text_hash FROM moves)")
        con.commit()
    return len(missing)
