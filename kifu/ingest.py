"""Agent-native ingestion & distillation pipeline.

Allows external agents (Gemini CLI, DSH, Claude Code, Codex, Antigravity, custom skills/scripts) to:
  1. Push normalized sessions over HTTP (stored with secret redaction + incremental vectorization).
  2. Pull pending session digests so the Agent itself can distill threads/decisions/promises without
     needing a separate paid server-side LLM API key.
  3. Submit distilled threads, notes (decisions/promises), and cross-session cluster consolidations
     directly into Kifu so they are embedded, clustered, scored, and published to the web UI.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import threading
import time

from . import agents, analyze, config, embed, extract, link, notes
from .redact import redact

_VALID_STATUSES = set(analyze.STATUSES)
_VALID_KINDS = set(analyze.KINDS)
_ingest_lock = threading.Lock()


def _now_iso() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _to_utc_iso(value) -> str | None:
    """Normalize any ISO-8601 timestamp (including +09:00/+08:00 offsets) to UTC Z for consistent SQLite ordering."""
    raw = agents.iso(value)
    if not raw:
        return None
    try:
        parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return raw
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)
    else:
        parsed = parsed.astimezone(dt.UTC)
    return parsed.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _build_session_parse(item: dict, *, default_host: str, default_tool: str) -> tuple[extract.SessionParse, str, str | None]:
    tool = (item.get("tool") or default_tool or "custom").strip().lower()
    host = (item.get("host") or default_host or "agent").strip()
    raw_id = str(item.get("id") or item.get("session_id") or "").strip()
    if not raw_id:
        basis = json.dumps({
            "tool": tool, "host": host, "cwd": item.get("cwd"), "title": item.get("title"),
            "started": item.get("started"), "turns": item.get("turns") or item.get("messages") or [],
        }, sort_keys=True, ensure_ascii=False)
        raw_id = hashlib.sha1(basis.encode()).hexdigest()[:16]
    synthetic_path = f"agent://{host}/{tool}/{raw_id}"
    normalized = {**item, "tool": tool, "id": raw_id}
    sp = agents._parse_structured_session(tool, raw_id, synthetic_path, normalized)
    if not sp.started:
        sp.started = _now_iso()
    if not sp.ended:
        sp.ended = sp.started
    explicit_project = (item.get("project") or "").strip() or None
    return sp, host, explicit_project


def ingest_sessions(con, items: list[dict], *, auto_embed: bool = True,
                    default_host: str = "agent", default_tool: str = "custom") -> dict:
    """Store one or more agent-submitted sessions, redact secrets, build moves, and optionally embed."""
    if not isinstance(items, list) or not items:
        raise ValueError("sessions must be a non-empty list")
    with _ingest_lock:
        session_ids = []
        now = time.time()
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("each session must be a JSON object")
            sp, host, explicit_project = _build_session_parse(item, default_host=default_host, default_tool=default_tool)
            payload_bytes = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
            extract.store(con, sp, n_subagents=0, size=payload_bytes, mtime=now, host=host)
            if explicit_project:
                clean_proj = redact(explicit_project)
                if not sp.cwds:
                    con.execute("UPDATE sessions SET project=? WHERE id=?", (clean_proj, sp.id))
                else:
                    now_iso = _now_iso()
                    con.execute("""INSERT INTO projects(name, archived, note, created, updated) VALUES (?,0,'',?,?)
                                   ON CONFLICT(name) DO NOTHING""", (clean_proj, now_iso, now_iso))
                    con.execute("INSERT OR REPLACE INTO session_projects(session_id, project, updated) VALUES (?,?,?)",
                                (sp.id, clean_proj, now_iso))
            session_ids.append(sp.id)
        con.commit()

        moves_built = embed.build_moves(con, session_ids=session_ids)
        moves_embedded = 0
        embed_error = None
        if auto_embed:
            try:
                moves_embedded = embed.embed_moves(con, log=lambda _m: None, session_ids=session_ids)
            except Exception as exc:
                embed_error = str(exc)
    return {
        "ingested": len(session_ids),
        "session_ids": session_ids,
        "moves_built": moves_built,
        "moves_embedded": moves_embedded,
        "embed_error": embed_error,
    }


def _is_analyzed(row) -> bool:
    """Whether a session row already has an up-to-date analysis (server LLM or external Agent)."""
    if not row["analyzed_hash"]:
        return False
    digest = row["digest_hash"] or ""
    backend = row["analyzed_backend"] or ""
    if backend.startswith("agent:") and row["analyzed_hash"] == f"agent:{digest}":
        return True
    base_backend = backend.split(":", 1)[0]
    if base_backend and row["analyzed_hash"] == analyze.cache_key(digest, base_backend):
        return True
    return False


def pending_sessions(con, *, limit: int = 10, tool: str | None = None, session_id: str | None = None) -> dict:
    """Return unanalyzed (or changed) sessions with move digests ready for an external Agent to distill."""
    q = """SELECT s.*, a.digest_hash AS analyzed_hash, a.backend AS analyzed_backend
           FROM sessions s
           LEFT JOIN analyzed a ON a.session_id=s.id
           LEFT JOIN session_marks sm ON sm.session_id=s.id
           WHERE s.automated=0"""
    params: list = []
    if not session_id:
        q += " AND COALESCE(sm.state, '') != 'archived'"
    if tool:
        q += " AND COALESCE(s.tool, 'claude') = ?"
        params.append(tool)
    if session_id:
        q += " AND s.id = ?"
        params.append(session_id)
    q += " ORDER BY s.ended DESC"
    candidates = [r for r in con.execute(q, params).fetchall() if not _is_analyzed(r)]

    # Ensure moves exist for sessions that need digests.
    need_moves = [r["id"] for r in candidates[:limit]
                  if not con.execute("SELECT 1 FROM moves WHERE session_id=? LIMIT 1", (r["id"],)).fetchone()]
    if need_moves:
        embed.build_moves(con, session_ids=need_moves)

    sessions = []
    for s in candidates[:limit]:
        moves, blocks = analyze.digest_moves(con, s["id"])
        sessions.append({
            "session_id": s["id"],
            "tool": s["tool"] or "claude",
            "host": s["host"] or "",
            "project": s["project"],
            "title": s["title"] or s["ai_title"] or "",
            "started": s["started"],
            "ended": s["ended"],
            "n_turns": s["n_turns"],
            "n_moves": len(moves),
            "digest": "\n\n".join(blocks),
        })
    return {
        "total_pending": len(candidates),
        "returned": len(sessions),
        "language": config.get().language,
        "sessions": sessions,
        "thread_schema": analyze.THREAD_SCHEMA,
        "notes_schema": {
            "decisions": [{"text": "string", "because": "string", "quote": "string", "turn_idx": "integer (optional)"}],
            "promises": [{"text": "string", "because": "string", "quote": "string", "turn_idx": "integer (optional)"}],
        },
    }


def _normalize_thread(raw: dict, n_moves: int) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("each thread must be an object")
    title = redact((raw.get("title") or "").strip())
    if not title:
        raise ValueError("thread missing title")
    kind = (raw.get("kind") or "idea").strip().lower()
    if kind not in _VALID_KINDS:
        kind = "idea"
    status = (raw.get("status") or "proposed").strip().lower()
    if status not in _VALID_STATUSES:
        status = "proposed"
    first_move = int(raw.get("first_move") or 1)
    last_move = int(raw.get("last_move") or max(first_move, n_moves or 1))
    loose = [redact(str(x).strip()) for x in (raw.get("loose_ends") or []) if str(x).strip()]
    keywords = [redact(str(x).strip()) for x in (raw.get("keywords") or []) if str(x).strip()]
    return {
        "title": title,
        "kind": kind,
        "summary": redact((raw.get("summary") or "").strip()),
        "status": status,
        "first_move": max(1, first_move),
        "last_move": max(1, last_move),
        "quote": redact((raw.get("quote") or "").strip())[:240],
        "loose_ends": loose,
        "next_step": redact((raw.get("next_step") or "").strip()),
        "keywords": keywords,
    }


def _infer_tool_from_analyzer(analyzer: str) -> str:
    """Infer a default session tool name from an analyzer tag (defaults to 'gemini' for generic MCP/skill)."""
    tag = (analyzer or "").strip().lower()
    if tag.startswith("agent:"):
        tag = tag.split(":", 1)[1].strip()
    if tag and tag not in ("mcp", "skill", "agent", "custom"):
        return tag
    return "gemini"


def _build_turn_rows(sid: str, item: dict, *, title: str, started: str, ended: str,
                     raw_threads: list[dict], synthesize: bool = True) -> list[tuple]:
    raw_turns = item.get("turns") or item.get("messages") or []
    turn_rows = []
    if isinstance(raw_turns, list) and raw_turns:
        for idx, t in enumerate(raw_turns):
            if not isinstance(t, dict):
                continue
            prompt = redact((t.get("prompt") or t.get("user") or "").strip())
            reply = redact((t.get("reply") or t.get("assistant") or "").strip())
            if not prompt and not reply:
                continue
            ts = _to_utc_iso(t.get("ts")) or started
            t_end = _to_utc_iso(t.get("ended")) or ended
            files_json = json.dumps([redact(str(f)) for f in (t.get("files") or []) if str(f).strip()])
            turn_rows.append((sid, idx, ts, t_end, f"{sid}:{idx}", prompt or title, reply, 0, files_json, 0, None, None, None))
    if not turn_rows and synthesize:
        # Synthesize one concise turn from the distilled threads so Web UI inspection & digest_hash work cleanly.
        prompt_parts = [redact((t.get("quote") or t.get("title") or "").strip()) for t in raw_threads]
        reply_parts = [redact((t.get("summary") or "").strip()) for t in raw_threads]
        syn_prompt = "\n".join(p for p in prompt_parts if p)[:1000] or title
        syn_reply = "\n\n".join(r for r in reply_parts if r)[:2000]
        turn_rows = [(sid, 0, started, ended, f"{sid}:0", syn_prompt, syn_reply, 0, "[]", 0, None, None, None)]
    return turn_rows


def _create_missing_session(con, sid: str, item: dict, *, analyzer: str, default_host: str = "") -> dict:
    """Auto-create a parent session record when archiving a live AI chat (e.g. @Kifu in Gemini) directly."""
    tool = (item.get("tool") or "").strip().lower() or _infer_tool_from_analyzer(analyzer)
    host = (item.get("host") or item.get("account") or default_host or "").strip() or "mcp"
    raw_threads = [t for t in (item.get("threads") or []) if isinstance(t, dict)]
    first_title = (raw_threads[0].get("title") or "").strip() if raw_threads else ""
    title = redact((item.get("title") or first_title or f"{tool} 对话归档").strip())
    started = _to_utc_iso(item.get("started")) or _now_iso()
    ended = _to_utc_iso(item.get("ended")) or started
    project = redact((item.get("project") or "").strip()) or "?"
    cwd = (item.get("cwd") or "").strip() or None
    if project == "?" and cwd:
        project = extract.project_name(cwd)

    turn_rows = _build_turn_rows(sid, item, title=title, started=started, ended=ended,
                                 raw_threads=raw_threads, synthesize=True)
    digest = extract.digest_hash([{"uuid": r[4], "prompt": r[5], "reply": r[6]} for r in turn_rows])
    synthetic_path = f"agent://{host}/{tool}/{sid}"
    payload_bytes = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))

    con.execute(
        """INSERT INTO sessions(id, path, project, cwd, branch, entrypoint, started, ended, title,
           ai_title, agent_name, n_prompts, n_turns, n_tool_calls, n_subagents, n_compactions, bytes, automated,
           digest_hash, host, tool, tokens_in, tokens_out, tokens_cache, model)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (sid, synthetic_path, project, cwd, None, "mcp", started, ended, title,
         None, analyzer, len(turn_rows), len(turn_rows), 0, 0, 0, payload_bytes, 0,
         digest, host, tool, None, None, None, None),
    )
    con.executemany(
        """INSERT INTO turns(session_id, idx, ts, ended, uuid, prompt, reply, n_tools, files, queued,
           tokens_in, tokens_out, tokens_cache) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        turn_rows,
    )
    con.execute(
        "INSERT OR REPLACE INTO files(path, size, mtime, session_id, kind) VALUES (?,?,?,?,?)",
        (synthetic_path, payload_bytes, time.time(), sid, "session"),
    )
    return con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()


def _update_existing_mcp_session(con, s, sid: str, item: dict, *, default_host: str = "") -> dict:
    """When re-archiving the same session via MCP with updated turns/title/ended/project/host, refresh stored fields."""
    raw_turns = item.get("turns") or item.get("messages")
    new_title = redact((item.get("title") or "").strip()) if item.get("title") else s["title"]
    new_started = _to_utc_iso(item.get("started")) or s["started"] or _now_iso()
    new_ended = _to_utc_iso(item.get("ended")) or s["ended"] or new_started
    new_project = redact((item.get("project") or "").strip()) if item.get("project") else s["project"]
    explicit_host = (item.get("host") or item.get("account") or "").strip()
    new_host = explicit_host or (default_host if (default_host and (s["host"] or "") in ("", "mcp")) else (s["host"] or ""))

    updated_turns = False
    if isinstance(raw_turns, list) and raw_turns:
        turn_rows = _build_turn_rows(sid, item, title=new_title or sid, started=new_started, ended=new_ended,
                                     raw_threads=[], synthesize=False)
        if turn_rows:
            digest = extract.digest_hash([{"uuid": r[4], "prompt": r[5], "reply": r[6]} for r in turn_rows])
            payload_bytes = len(json.dumps(item, ensure_ascii=False).encode("utf-8"))
            con.execute("DELETE FROM turns WHERE session_id=?", (sid,))
            con.executemany(
                """INSERT INTO turns(session_id, idx, ts, ended, uuid, prompt, reply, n_tools, files, queued,
                   tokens_in, tokens_out, tokens_cache) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                turn_rows,
            )
            con.execute("DELETE FROM moves WHERE session_id=?", (sid,))
            con.execute("DELETE FROM moved_sessions WHERE session_id=?", (sid,))
            con.execute(
                """UPDATE sessions SET title=?, project=?, started=?, ended=?, host=?, n_prompts=?, n_turns=?,
                   bytes=?, digest_hash=? WHERE id=?""",
                (new_title, new_project, new_started, new_ended, new_host, len(turn_rows), len(turn_rows),
                 payload_bytes, digest, sid),
            )
            updated_turns = True

    if not updated_turns and (new_title != s["title"] or new_ended != s["ended"] or new_project != s["project"] or new_host != (s["host"] or "")):
        con.execute(
            "UPDATE sessions SET title=?, project=?, ended=?, host=? WHERE id=?",
            (new_title, new_project, new_ended, new_host, sid),
        )
    return con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()


def _store_one_analysis(con, item: dict, *, default_analyzer: str, create_missing: bool = False, default_host: str = "") -> dict:
    if not isinstance(item, dict):
        raise ValueError("each analysis item must be a JSON object")
    analyzer = (item.get("analyzer") or default_analyzer or "agent:skill").strip()
    if not analyzer.startswith("agent:"):
        analyzer = f"agent:{analyzer}"

    sid = (item.get("session_id") or "").strip()
    if not sid:
        if not create_missing:
            raise ValueError("analysis item missing session_id")
        tool_tag = (item.get("tool") or "").strip().lower() or _infer_tool_from_analyzer(analyzer)
        basis = json.dumps(item, sort_keys=True, ensure_ascii=False)
        day = dt.datetime.now(dt.UTC).strftime("%Y%m%d")
        sid = f"{tool_tag}-{day}-{hashlib.sha1(basis.encode()).hexdigest()[:10]}"

    s = con.execute("SELECT * FROM sessions WHERE id=?", (sid,)).fetchone()
    created_session = False
    updated_session = False
    old_digest = s["digest_hash"] if s else None
    if not s:
        if not create_missing:
            raise ValueError(f"session not found: {sid}")
        s = _create_missing_session(con, sid, item, analyzer=analyzer, default_host=default_host)
        created_session = True
    elif create_missing and (item.get("turns") or item.get("messages") or item.get("title") or item.get("ended") or item.get("project") or item.get("host") or item.get("account") or (default_host and (s["host"] or "") in ("", "mcp"))):
        s = _update_existing_mcp_session(con, s, sid, item, default_host=default_host)
        updated_session = True
    moves = con.execute("SELECT * FROM moves WHERE session_id=? ORDER BY first_idx", (sid,)).fetchall()
    if not moves:
        embed.build_moves(con, session_ids=[sid])
        moves = con.execute("SELECT * FROM moves WHERE session_id=? ORDER BY first_idx", (sid,)).fetchall()
    turns = con.execute("SELECT idx, ts FROM turns WHERE session_id=? ORDER BY idx", (sid,)).fetchall()

    agent_key = f"agent:{s['digest_hash']}"

    raw_threads = item.get("threads") or []
    normalized = [_normalize_thread(t, len(moves)) for t in raw_threads]

    con.execute("DELETE FROM threads WHERE session_id=?", (sid,))
    con.execute("INSERT OR REPLACE INTO analyzed VALUES (?,?,?,?)", (sid, agent_key, analyzer, len(normalized)))
    for t in normalized:
        if moves:
            first = max(1, min(len(moves), t["first_move"])) - 1
            last = max(1, min(len(moves), t["last_move"])) - 1
            first_turn, last_turn = moves[first]["first_idx"], moves[last]["last_idx"]
            first_ts, last_ts = moves[first]["ts_first"], moves[last]["ts_last"]
        elif turns:
            first_turn, last_turn = turns[0]["idx"], turns[-1]["idx"]
            first_ts, last_ts = turns[0]["ts"], turns[-1]["ts"]
        else:
            first_turn, last_turn = 0, 0
            first_ts, last_ts = s["started"] or _now_iso(), s["ended"] or _now_iso()
        con.execute(
            """INSERT INTO threads(session_id, title, summary, kind, status, first_turn, last_turn, first_ts,
               last_ts, quote, next_step, keywords, backend, digest_hash, loose_ends)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (sid, t["title"], t["summary"], t["kind"], t["status"], first_turn, last_turn, first_ts, last_ts,
             t["quote"], t["next_step"], json.dumps(t["keywords"], ensure_ascii=False), analyzer, agent_key,
             json.dumps(t["loose_ends"], ensure_ascii=False)),
        )

    notes_count = 0
    if "decisions" in item or "promises" in item or "notes" in item:
        con.execute("DELETE FROM notes WHERE session_id=?", (sid,))
        note_rows = []
        default_turn = turns[-1]["idx"] if turns else 0
        default_ts = s["ended"] or s["started"] or _now_iso()
        for kind, key_name in (("decision", "decisions"), ("promise", "promises")):
            raw_list = item.get(key_name) or []
            if not isinstance(raw_list, list):
                raise ValueError(f"{key_name} must be a list")
            for n in raw_list:
                if not isinstance(n, dict):
                    raise ValueError(f"each {kind} item must be a JSON object")
                text = redact((n.get("text") or "").strip())
                if not text:
                    continue
                t_idx = int(n["turn_idx"]) if n.get("turn_idx") is not None else default_turn
                ts = _to_utc_iso(n.get("ts")) or default_ts
                note_rows.append((sid, t_idx, ts, kind, text, redact((n.get("because") or "").strip()),
                                  redact((n.get("quote") or "").strip())[:300]))
        raw_notes = item.get("notes") or []
        if not isinstance(raw_notes, list):
            raise ValueError("notes must be a list")
        for n in raw_notes:
            if not isinstance(n, dict):
                raise ValueError("each note item must be a JSON object")
            kind = n.get("kind")
            text = redact((n.get("text") or "").strip())
            if kind in ("decision", "promise") and text:
                t_idx = int(n["turn_idx"]) if n.get("turn_idx") is not None else default_turn
                ts = _to_utc_iso(n.get("ts")) or default_ts
                note_rows.append((sid, t_idx, ts, kind, text, redact((n.get("because") or "").strip()),
                                  redact((n.get("quote") or "").strip())[:300]))
        con.executemany(
            "INSERT INTO notes(session_id, turn_idx, ts, kind, text, because, quote) VALUES (?,?,?,?,?,?,?)",
            note_rows,
        )
        con.execute("INSERT OR REPLACE INTO noted VALUES (?,?,?)", (sid, notes._key(s["digest_hash"]), len(note_rows)))
        notes_count = len(note_rows)
    elif updated_session and s["digest_hash"] != old_digest:
        existing_noted = con.execute("SELECT n FROM noted WHERE session_id=?", (sid,)).fetchone()
        if existing_noted is not None:
            con.execute("INSERT OR REPLACE INTO noted VALUES (?,?,?)",
                        (sid, notes._key(s["digest_hash"]), existing_noted["n"]))

    out = {"session_id": sid, "threads": len(normalized), "notes": notes_count}
    if created_session:
        out["created_session"] = True
    if updated_session:
        out["updated_session"] = True
    return out


def ingest_analysis(con, payload: dict, *, auto_embed: bool = True, auto_link: bool = True,
                    link_backend: str = "agent", create_missing: bool = False, default_host: str = "") -> dict:
    """Store agent-distilled threads/notes for one or more sessions, embed threads, and optionally relink."""
    default_analyzer = (payload.get("analyzer") or "agent:skill").strip()
    effective_host = (payload.get("host") or default_host or "").strip()
    create_missing = bool(payload.get("create_missing", create_missing))
    items = payload.get("analyses")
    if items is None:
        if "session_id" not in payload and not create_missing:
            raise ValueError("provide session_id or analyses[]")
        items = [payload]
    if not isinstance(items, list) or not items:
        raise ValueError("analyses must be a non-empty list")

    with _ingest_lock:
        if con.execute("PRAGMA user_version").fetchone()[0] == 0:
            con.executescript(notes.SCHEMA_SQL)
        with con:
            results = [
                _store_one_analysis(
                    con, item, default_analyzer=default_analyzer,
                    create_missing=create_missing, default_host=effective_host,
                )
                for item in items
            ]

        threads_embedded = 0
        embed_error = None
        linked = False
        if auto_embed:
            try:
                threads_embedded = link.embed_threads(con)
            except Exception as exc:
                embed_error = str(exc)
        if auto_link and embed_error is None:
            try:
                link.build_lines(con, backend=link_backend, log=lambda _m: None)
                linked = True
            except Exception as exc:
                embed_error = str(exc)
    return {
        "processed": len(results),
        "results": results,
        "threads_embedded": threads_embedded,
        "linked": linked,
        "embed_error": embed_error,
    }


def ingest_links(con, payload: dict) -> dict:
    """Apply agent-provided cross-session cluster consolidations and rebuild lines."""
    items = payload.get("consolidations")
    if not isinstance(items, list) or not items:
        raise ValueError("consolidations must be a non-empty list")
    overrides = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("each consolidation item must be a JSON object")
        h = (item.get("input_hash") or "").strip()
        if not h:
            raise ValueError("consolidation item missing input_hash")
        cleaned = {
            "same_idea": bool(item.get("same_idea", True)),
            "title": redact((item.get("title") or "").strip()),
            "summary": redact((item.get("summary") or "").strip()),
            "status": (item.get("status") or "proposed").strip().lower(),
            "loose_ends": [redact(str(x).strip()) for x in (item.get("loose_ends") or []) if str(x).strip()],
            "next_step": redact((item.get("next_step") or "").strip()),
            "verdict": redact((item.get("verdict") or "").strip()),
        }
        if cleaned["status"] not in _VALID_STATUSES:
            cleaned["status"] = "proposed"
        analyze._validate_output(cleaned, link.LINE_SCHEMA)
        overrides[h] = cleaned
    with _ingest_lock:
        link.build_lines(con, backend="agent", log=lambda _m: None, overrides=overrides)
        count = con.execute("SELECT COUNT(*) FROM lines").fetchone()[0]
    return {"applied": len(overrides), "lines": count}


def ingest_bundle(con, payload: dict) -> dict:
    """One-shot agent submission: sessions + optional inline or separate analyses -> embed -> link."""
    sessions_in = payload.get("sessions") or []
    if not isinstance(sessions_in, list):
        raise ValueError("sessions must be a list")
    raw_explicit_analyses = payload.get("analyses") or []
    if not isinstance(raw_explicit_analyses, list):
        raise ValueError("analyses must be a list")
    auto_embed = bool(payload.get("auto_embed", True))
    auto_link = bool(payload.get("auto_link", True))
    default_host = (payload.get("host") or "agent").strip()
    default_tool = (payload.get("tool") or "custom").strip()
    analyzer = (payload.get("analyzer") or f"agent:{default_tool}").strip()

    sess_res = {"ingested": 0, "session_ids": [], "moves_built": 0, "moves_embedded": 0, "embed_error": None}
    inline_analyses = []
    if sessions_in:
        sess_res = ingest_sessions(con, sessions_in, auto_embed=auto_embed,
                                   default_host=default_host, default_tool=default_tool)
        for raw, sid in zip(sessions_in, sess_res["session_ids"]):
            if any(k in raw for k in ("threads", "decisions", "promises", "notes")):
                inline_analyses.append({
                    "session_id": sid,
                    "analyzer": raw.get("analyzer") or analyzer,
                    "threads": raw.get("threads") or [],
                    **({k: raw[k] for k in ("decisions", "promises", "notes") if k in raw}),
                })

    explicit_analyses = list(payload.get("analyses") or [])
    all_analyses = inline_analyses + explicit_analyses
    ana_res = {"processed": 0, "results": [], "threads_embedded": 0, "linked": False, "embed_error": None}
    if all_analyses:
        link_backend = config.get().backend if payload.get("use_server_llm") else "agent"
        ana_res = ingest_analysis(
            con,
            {"analyzer": analyzer, "analyses": all_analyses},
            auto_embed=auto_embed,
            auto_link=auto_link,
            link_backend=link_backend,
        )
    elif auto_link and sess_res["embed_error"] is None:
        # If no analyses were supplied but threads already exist, keep lines fresh.
        with _ingest_lock:
            if con.execute("SELECT COUNT(*) FROM threads").fetchone()[0]:
                try:
                    link.build_lines(con, backend="agent", log=lambda _m: None)
                    ana_res["linked"] = True
                except Exception as exc:
                    ana_res["embed_error"] = str(exc)

    return {"sessions": sess_res, "analysis": ana_res}
