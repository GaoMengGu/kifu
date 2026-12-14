"""`kifu mcp`: an MCP server usable over both stdio (`kifu mcp`) and Streamable HTTP (`POST /mcp`).

A tools-only server with no extra dependencies: JSON-RPC 2.0 over stdio or HTTP.
Exposes both query/review tools (`kifu_ideas`, `kifu_brief`, `kifu_decisions`, `kifu_why`, `kifu_mark`)
and AI distillation/consolidation tools (`kifu_ingest_status`, `kifu_pull_pending`, `kifu_push_analysis`,
`kifu_pull_links`, `kifu_push_links`) so any MCP client (Gemini Web/Desktop, Claude, Cursor, Antigravity)
can analyze and consolidate multi-device coding sessions without a paid server LLM API.
"""
import json
import os
import sys

from . import brief, config, db, ingest, knowledge, link, marks, report
from .extract import area_of, project_name

SUPPORTED = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

INSTRUCTIONS = (
    "kifu archives the user's coding-agent sessions across devices/tools and distills open ideas, loose ends, "
    "decisions, and promises.\n"
    "- Query & review: use kifu_ideas to list open ideas (pass project or scope='all'), kifu_idea / kifu_brief "
    "for full trail & resume context, kifu_session to retrieve full archived session turns/content by session_id "
    "or search words, kifu_decisions for past design decisions or unfulfilled promises, kifu_why "
    "for code intent, and kifu_mark only when the user explicitly asks to mark an idea done/parked/dismissed/open.\n"
    "- Session distillation & cross-session consolidation (when the user asks to analyze/sync/organize sessions):\n"
    "  1. Call kifu_ingest_status to see pending_sessions, pending_links, and the target language.\n"
    "  2. Call kifu_pull_pending(limit=3..5) to fetch unanalyzed session digests.\n"
    "  3. Distill each session into threads + decisions + promises following the target language and schema, "
    "then submit via kifu_push_analysis (set analyzer to e.g. 'agent:gemini' or your client name).\n"
    "  4. Call kifu_pull_links(limit=10) to check multi-session clusters; consolidate and submit via kifu_push_links.\n"
    "- Archiving the current live conversation directly: when the user asks to archive/save this chat into Kifu, "
    "call kifu_push_analysis directly (do NOT call kifu_ingest_status or kifu_pull_pending first) with a descriptive "
    "session_id (e.g. 'gemini-20261205-topic'), optional title/project/turns, and distilled threads/decisions/promises; "
    "to preserve full conversation details/reports for later retrieval via kifu_session, include the complete key "
    "prompt/reply turns in turns[] (untruncated). Re-calling kifu_push_analysis with the same session_id updates turns "
    "and threads in place."
)

INSTRUCTIONS_WORK = (
    "kifu recalls open ideas, archived sessions, design decisions, unfulfilled promises, and code intent across the "
    "user's devices and coding tools. Use kifu_ideas to list open ideas, kifu_idea / kifu_brief for resume context, "
    "kifu_session for full archived turns, kifu_decisions for past decisions/promises, kifu_why for code intent, and "
    "kifu_mark only when the user explicitly asks to mark an idea done/parked/dismissed/open."
)

INSTRUCTIONS_INGEST = (
    "kifu ingestion & distillation pipeline: call kifu_ingest_status, pull unanalyzed digests with kifu_pull_pending, "
    "submit distilled threads/decisions/promises with kifu_push_analysis (or call kifu_push_analysis directly to "
    "archive the current live conversation), then pull and submit cross-session consolidations via kifu_pull_links "
    "and kifu_push_links."
)

MODES = ("all", "work", "ingest")
WORK_TOOL_NAMES = frozenset({
    "kifu_ideas",
    "kifu_idea",
    "kifu_brief",
    "kifu_session",
    "kifu_decisions",
    "kifu_why",
    "kifu_mark",
    "kifu_rules",
})
INGEST_TOOL_NAMES = frozenset({
    "kifu_ingest_status",
    "kifu_pull_pending",
    "kifu_push_analysis",
    "kifu_pull_links",
    "kifu_push_links",
})


def _schema(props, required=()):
    return {"type": "object", "properties": props, "required": list(required)}


_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_WRITE_SAFE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}


_THREAD_SCHEMA = _schema({
    "title": {"type": "string", "description": "Short descriptive title of the idea/thread"},
    "kind": {"type": "string", "enum": ["idea", "bug", "task", "question", "research"]},
    "summary": {"type": "string", "description": "1-3 sentence summary of what was discussed/done"},
    "status": {"type": "string", "enum": ["proposed", "started", "partial", "parked", "shipped", "dropped", "answered"]},
    "first_move": {"type": "integer", "description": "1-based move index where this thread started"},
    "last_move": {"type": "integer", "description": "1-based move index where this thread ended"},
    "quote": {"type": "string", "description": "Short verbatim quote from the user's prompt (<=240 chars)"},
    "loose_ends": {"type": "array", "items": {"type": "string"}, "description": "Unfinished follow-up items"},
    "next_step": {"type": "string", "description": "Concrete next action to pick this idea up"},
    "keywords": {"type": "array", "items": {"type": "string"}},
}, ["title", "summary", "status"])

_NOTE_SCHEMA = _schema({
    "text": {"type": "string", "description": "The decision made or promise given"},
    "because": {"type": "string", "description": "Reason/rationale (mainly for decisions)"},
    "quote": {"type": "string", "description": "Short supporting quote"},
    "turn_idx": {"type": "integer", "description": "Optional turn index"},
}, ["text"])


TOOLS = [
    {"name": "kifu_ideas",
     "description": "Open ideas from the user's earlier coding sessions, most potential first, with loose ends "
                    "and what git shows happened since. Use project='__unassigned__' for unclassified items.",
     "annotations": _READ_ONLY,
     "inputSchema": _schema({"query": {"type": "string", "description": "words that must all appear"},
                             "project": {"type": "string", "description": "optional project/area filter (or '__unassigned__')"},
                             "scope": {"type": "string", "enum": ["project", "all"], "description": "default project (local) or all (remote)"},
                             "limit": {"type": "integer", "description": "1-20, default 8"}})},
    {"name": "kifu_idea",
     "description": "One idea's trail through sessions: quotes, all loose ends, git activity, resume commands.",
     "annotations": _READ_ONLY,
     "inputSchema": _schema({"anchor": {"type": "string"}}, ["anchor"])},
    {"name": "kifu_brief",
     "description": "A compact brief to continue an idea in this session: open loose ends, what changed since, "
                    "files to look at. Accepts an anchor or search words.",
     "annotations": _READ_ONLY,
     "inputSchema": _schema({"idea": {"type": "string", "description": "anchor or words from the title"}}, ["idea"])},
    {"name": "kifu_session",
     "description": "Retrieve full archived session content (metadata, complete turns with prompts & replies, "
                    "distilled threads, and decisions/promises). Pass an exact session_id, or search by query/project/tool.",
     "annotations": _READ_ONLY,
     "inputSchema": _schema({
         "session_id": {"type": "string", "description": "Exact session_id (e.g. from kifu_idea trail or kifu_pull_pending)"},
         "query": {"type": "string", "description": "Optional keywords to search session titles/turns when session_id is unknown"},
         "project": {"type": "string", "description": "Optional project filter"},
         "tool": {"type": "string", "description": "Optional tool filter (gemini, claude, codex, antigravity, etc.)"},
         "limit_turns": {"type": "integer", "description": "Max turns to return (1-100, default 50)"},
     })},
    {"name": "kifu_decisions",
     "description": "Decisions made in the user's earlier sessions and why (\"SQLite instead of Postgres, because…\"), "
                    "or what the assistant promised to do later and never did. Use before reversing a design choice, "
                    "or when the user asks why something was done a certain way.",
     "annotations": _READ_ONLY,
     "inputSchema": _schema({"query": {"type": "string", "description": "words that must all appear"},
                             "kind": {"type": "string", "enum": ["decision", "promise"], "description": "default decision"},
                             "limit": {"type": "integer", "description": "1-30, default 10"}})},
    {"name": "kifu_why",
     "description": "Why code exists: for lines of a file, the earlier session and the user's own prompt that "
                    "wrote them, the idea they belonged to, and the commit. Use before changing code whose intent "
                    "is unclear, or when the user asks why something is the way it is.",
     "annotations": _READ_ONLY,
     "inputSchema": _schema({"file": {"type": "string", "description": "path, absolute or relative to the project"},
                             "start": {"type": "integer"}, "end": {"type": "integer"}}, ["file"])},
    {"name": "kifu_mark",
     "description": "Mark an idea done, parked (snoozed without penalizing future scoring), dismissed, or open again. Only when the user says so.",
     "annotations": _WRITE_SAFE,
     "inputSchema": _schema({"anchor": {"type": "string"}, "state": {"type": "string", "enum": ["done", "parked", "dismissed", "open"]},
                             "note": {"type": "string"}}, ["anchor", "state"])},
    {"name": "kifu_rules",
     "description": "Manage standing AGENTS.md/global rules: 'list' approved rules, 'pull_candidates' to fetch cleaned recurring user corrections for AI rule distillation, or 'propose' distilled candidate rules (single or batch) for human approval.",
     "annotations": _WRITE_SAFE,
     "inputSchema": _schema({
         "action": {"type": "string", "enum": ["list", "pull_candidates", "propose"], "description": "default 'list'"},
         "scope": {"type": "string", "description": "Optional 'global' or project name"},
         "rule": {"type": "string", "description": "Single imperative standing rule (for action='propose')"},
         "why": {"type": "string", "description": "Optional rationale for single rule"},
         "rules": {
             "type": "array",
             "description": "Optional batch of {rule, scope, why} items when action='propose'",
             "items": _schema({"rule": {"type": "string"}, "scope": {"type": "string"}, "why": {"type": "string"}}, ["rule"]),
         },
         "limit": {"type": "integer", "description": "Page size for pull_candidates (default 60)"},
         "offset": {"type": "integer", "description": "Pagination offset for pull_candidates (default 0)"},
     })},
    {"name": "kifu_ingest_status",
     "description": "Check Kifu's multi-device session inventory, pending unanalyzed sessions count, pending "
                    "multi-session consolidation clusters count, embedding status, and target output language.",
     "annotations": _READ_ONLY,
     "inputSchema": _schema({})},
    {"name": "kifu_pull_pending",
     "description": "Fetch unanalyzed session digests (moves/prompts/files) for AI distillation. Recommend limit=3..5 per batch.",
     "annotations": _READ_ONLY,
     "inputSchema": _schema({"limit": {"type": "integer", "description": "1-10, default 5"},
                             "tool": {"type": "string", "description": "optional tool filter (claude, codex, antigravity, etc.)"},
                             "session_id": {"type": "string", "description": "optional exact session_id to re-fetch"}})},
    {"name": "kifu_push_analysis",
     "description": "Submit AI-distilled threads, decisions, and promises for one or more sessions; automatically "
                    "embeds threads and rebuilds the Kifu board. Also supports directly archiving the current live "
                    "conversation: if session_id does not exist yet, Kifu automatically creates the parent session "
                    "record (default tool='gemini').",
     "annotations": _WRITE_SAFE,
     "inputSchema": _schema({
         "analyzer": {"type": "string", "description": "analyzer tag, e.g. 'agent:gemini' or 'agent:mcp'"},
         "auto_embed": {"type": "boolean", "description": "default true"},
         "auto_link": {"type": "boolean", "description": "default true"},
         "analyses": {
             "type": "array",
             "description": "List of per-session distillation results",
             "items": _schema({
                 "session_id": {"type": "string", "description": "Existing session_id from kifu_pull_pending, or a new id (e.g. 'gemini-20261205-topic') to archive the current chat"},
                 "title": {"type": "string", "description": "Optional session title when archiving a new chat"},
                 "project": {"type": "string", "description": "Optional project name (e.g. 'kifu'); omit if unclassified"},
                 "tool": {"type": "string", "description": "Optional tool name when creating a new session (default 'gemini')"},
                 "host": {"type": "string", "description": "Optional source/device label (default 'mcp')"},
                 "started": {"type": "string", "description": "Optional ISO-8601 start timestamp"},
                 "ended": {"type": "string", "description": "Optional ISO-8601 end timestamp"},
                 "turns": {
                     "type": "array",
                     "description": "Key prompt/reply turns (stored untruncated for full later retrieval via kifu_session; pass full discussion/reports when archiving a chat)",
                     "items": _schema({
                         "prompt": {"type": "string"},
                         "reply": {"type": "string"},
                     }),
                 },
                 "threads": {"type": "array", "items": _THREAD_SCHEMA},
                 "decisions": {"type": "array", "items": _NOTE_SCHEMA},
                 "promises": {"type": "array", "items": _NOTE_SCHEMA},
             }, ["session_id", "threads"]),
         },
     }, ["analyses"])},
    {"name": "kifu_pull_links",
     "description": "Fetch multi-session thread clusters waiting for cross-session consolidation.",
     "annotations": _READ_ONLY,
     "inputSchema": _schema({"limit": {"type": "integer", "description": "1-20, default 10"}})},
    {"name": "kifu_push_links",
     "description": "Submit consolidated multi-session ideas (same_idea, title, summary, status, loose_ends, next_step, verdict) "
                    "and rebuild the Kifu board.",
     "annotations": _WRITE_SAFE,
     "inputSchema": _schema({
         "consolidations": {
             "type": "array",
             "description": "List of cluster consolidation results keyed by input_hash from kifu_pull_links",
             "items": _schema({
                 "input_hash": {"type": "string"},
                 "same_idea": {"type": "boolean", "description": "false to split unrelated threads"},
                 "title": {"type": "string"},
                 "summary": {"type": "string"},
                 "status": {"type": "string", "enum": ["proposed", "started", "partial", "parked", "shipped", "dropped", "answered"]},
                 "loose_ends": {"type": "array", "items": {"type": "string"}},
                 "next_step": {"type": "string"},
                 "verdict": {"type": "string", "description": "1-sentence synthesis of where this idea stands"},
             }, ["input_hash", "same_idea", "title", "summary", "status", "loose_ends", "next_step", "verdict"]),
         },
     }, ["consolidations"])},
]


def _invalidate_server_cache():
    cache_mod = sys.modules.get("kifu.server.cache")
    if cache_mod is not None:
        cache_mod.invalidate()


def _project():
    return project_name(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())


def call(name, args, *, remote: bool = False, default_host: str = ""):
    with db.managed() as con:
        if name == "kifu_ingest_status":
            tools = [
                {"tool": r["tool"], "sessions": r["n"], "latest": r["latest"]}
                for r in con.execute(
                    """SELECT COALESCE(tool, 'claude') AS tool, COUNT(*) n, MAX(ended) latest
                       FROM sessions WHERE automated=0 GROUP BY COALESCE(tool, 'claude') ORDER BY n DESC"""
                )
            ]
            pend = ingest.pending_sessions(con, limit=1)
            cfg = config.get()
            pending_links = 0
            links_error = None
            try:
                with ingest._ingest_lock:
                    pl = link.pending_consolidations(con, limit=1)
                pending_links = pl["total_pending"]
            except Exception as exc:
                links_error = str(exc)
            out = {
                "tools": tools,
                "pending_sessions": pend["total_pending"],
                "pending_links": pending_links,
                "embed_configured": cfg.embed_configured(),
                "embed_model": cfg.embed_model,
                "language": cfg.language,
            }
            if links_error:
                out["pending_links_error"] = links_error
            return out

        if name == "kifu_pull_pending":
            limit = max(1, min(int(args.get("limit") or 5), 10))
            return ingest.pending_sessions(
                con,
                limit=limit,
                tool=(args.get("tool") or "").strip() or None,
                session_id=(args.get("session_id") or "").strip() or None,
            )

        if name == "kifu_push_analysis":
            payload = {
                "analyzer": (args.get("analyzer") or "agent:mcp").strip() or "agent:mcp",
                "analyses": args.get("analyses"),
            }
            if payload["analyses"] is None and ("session_id" in args or "threads" in args):
                payload = dict(args)
                payload.setdefault("analyzer", "agent:mcp")
            res = ingest.ingest_analysis(
                con,
                payload,
                auto_embed=bool(args.get("auto_embed", True)),
                auto_link=bool(args.get("auto_link", True)),
                link_backend="agent",
                create_missing=bool(args.get("create_missing", True)),
                default_host=default_host,
            )
            _invalidate_server_cache()
            return res

        if name == "kifu_pull_links":
            limit = max(1, min(int(args.get("limit") or 10), 20))
            with ingest._ingest_lock:
                return link.pending_consolidations(con, limit=limit)

        if name == "kifu_push_links":
            res = ingest.ingest_links(con, {"consolidations": args.get("consolidations")})
            _invalidate_server_cache()
            return res

        if name == "kifu_rules":
            action = (args.get("action") or "list").strip().lower()
            if action == "pull_candidates":
                return knowledge.pull_correction_candidates(
                    con,
                    project=args.get("scope") or args.get("project"),
                    limit=int(args.get("limit") or 60),
                    offset=int(args.get("offset") or 0),
                )
            if action == "propose":
                batch = args.get("rules")
                if isinstance(batch, list) and batch:
                    created_list = [
                        knowledge.create_rule(
                            con,
                            rule=item.get("rule") or "",
                            scope=item.get("scope") or args.get("scope") or "global",
                            why=item.get("why") or "",
                            source="agent:mcp",
                            status="candidate",
                        )
                        for item in batch
                        if isinstance(item, dict) and (item.get("rule") or "").strip()
                    ]
                    return {"proposed_count": len(created_list), "proposed": created_list}
                created = knowledge.create_rule(
                    con,
                    rule=args.get("rule") or "",
                    scope=args.get("scope") or "global",
                    why=args.get("why") or "",
                    source="agent:mcp",
                    status="candidate",
                )
                return {"proposed": created}
            items = knowledge.list_rules(con, status="approved", scope=args.get("scope"), check_paths=False)
            return {"total": len(items), "rules": items}
        if name == "kifu_session":
            return _session_detail(con, args)

        if name == "kifu_why":
            return _why(con, args)
        if name == "kifu_decisions":
            from . import notes
            kind = args.get("kind") or "decision"
            items = notes.search(con, kind, args.get("query"), open_only=kind == "promise",
                                 limit=max(1, min(int(args.get("limit") or 10), 30)))
            return {"kind": kind, "items": items}
        data = report.collect(con, habits_data={})
        if name == "kifu_ideas":
            from . import domain
            limit = max(1, min(int(args.get("limit") or 8), 20))
            sessions_by_id = {s["id"]: s for s in data["sessions"]}
            items = [l for l in data["lines"] if domain.is_open_idea(l)]
            explicit_project = (args.get("project") or "").strip()
            project = _project()
            scope = args.get("scope") or ("all" if (remote or explicit_project) else "project")
            if explicit_project:
                known_projects = set(data["stats"].get("areas") or []) | set(data["stats"].get("archived_areas") or [])
                if explicit_project == domain.UNASSIGNED_AREA:
                    items = [l for l in items if domain.is_unassigned_line(l, known_projects)]
                else:
                    items = [l for l in items if explicit_project in l["areas"]]
            elif scope == "project" and project not in ("~", "?") and not project.startswith("/"):
                items = [l for l in items if area_of(project) in l["areas"]]
            if args.get("query"):
                words = args["query"].lower().split()
                items = [l for l in items if all(w in json.dumps(report.compact(l, data, sessions_by_id=sessions_by_id)).lower() for w in words)]
            out = {"project": explicit_project or ("all" if scope == "all" else area_of(project)), "scope": scope,
                   "total_open": len(items),
                   "ideas": [report.compact(l, data, sessions_by_id=sessions_by_id) for l in items[:limit]]}
            if not items and scope == "project" and not explicit_project:
                out["note"] = "No open ideas for this project; call again with scope=all."
            return out
        if name in ("kifu_idea", "kifu_brief"):
            line = brief.find_line(data, args.get("anchor") or args.get("idea") or "")
            if not line:
                raise ValueError("no idea matches that anchor or those words")
            if name == "kifu_brief":
                return {"anchor": line["anchor"], "brief": brief.build(con, line, data, with_instruction=False)}
            return {k: line[k] for k in ("anchor", "title", "status", "summary", "verdict", "next", "loose", "check",
                                         "first", "last", "n_sessions")} | {
                "mark": (line["mark"] or {}).get("state"),
                "trail": [{k: t[k] for k in ("first", "project", "title", "status", "quote", "resume")} for t in line["threads"]]}
        if name == "kifu_mark":
            state = args.get("state")
            if state not in ("done", "parked", "dismissed", "open"):
                raise ValueError(f"invalid mark state {state!r}; expected 'done', 'parked', 'dismissed', or 'open'")
            line = brief.find_line(data, args["anchor"])
            if not line or line["anchor"] != args["anchor"]:
                raise ValueError("kifu_mark needs an exact anchor from kifu_ideas")
            marks.set_mark(con, line["anchor"], state, args.get("note") or "")
            _invalidate_server_cache()
            return {"anchor": line["anchor"], "title": line["title"], "mark": state}
        raise ValueError(f"unknown tool {name}")


def _session_detail(con, args):
    """kifu_session: fetch full stored turns, threads, and notes for one session (by exact id or search)."""
    sid = (args.get("session_id") or "").strip()
    query = (args.get("query") or "").strip()
    project = (args.get("project") or "").strip()
    tool = (args.get("tool") or "").strip()
    limit_turns = max(1, min(int(args.get("limit_turns") or 50), 100))

    row = None
    if sid:
        row = con.execute(
            """SELECT s.*, COALESCE(sp.project, s.project) AS effective_project
               FROM sessions s LEFT JOIN session_projects sp ON sp.session_id=s.id
               WHERE s.id=?""",
            (sid,),
        ).fetchone()
        if not row:
            raise ValueError(f"session not found: {sid}")
    else:
        sql = """SELECT s.*, COALESCE(sp.project, s.project) AS effective_project
                 FROM sessions s LEFT JOIN session_projects sp ON sp.session_id=s.id
                 WHERE s.automated=0"""
        params: list = []
        if project:
            sql += " AND (COALESCE(sp.project, s.project) = ? OR COALESCE(sp.project, s.project) LIKE ?)"
            params.extend([project, f"{project}/%"])
        if tool:
            sql += " AND COALESCE(s.tool, 'claude') = ?"
            params.append(tool)
        sql += " ORDER BY s.ended DESC LIMIT 80"
        candidates = con.execute(sql, params).fetchall()
        if query:
            words = query.lower().split()
            matched = []
            for c in candidates:
                hay = f"{c['id']} {c['title'] or ''} {c['ai_title'] or ''} {c['effective_project'] or ''}".lower()
                if all(w in hay for w in words):
                    matched.append(c)
                    continue
                turn_text = " ".join(
                    f"{t['prompt'] or ''} {t['reply'] or ''}"
                    for t in con.execute("SELECT prompt, reply FROM turns WHERE session_id=? LIMIT 20", (c["id"],))
                ).lower()
                if all(w in (hay + " " + turn_text) for w in words):
                    matched.append(c)
            candidates = matched
        if not candidates:
            raise ValueError("no session matches the given criteria")
        row = candidates[0]
        if len(candidates) > 1 and not sid:
            other_matches = [
                {"session_id": c["id"], "title": c["title"] or c["ai_title"] or "", "project": c["effective_project"],
                 "tool": c["tool"] or "claude", "ended": c["ended"], "n_turns": c["n_turns"]}
                for c in candidates[1:6]
            ]
        else:
            other_matches = []
    if sid:
        other_matches = []

    turns = [
        {
            "idx": t["idx"],
            "ts": t["ts"],
            "prompt": t["prompt"] or "",
            "reply": t["reply"] or "",
            "files": json.loads(t["files"] or "[]"),
        }
        for t in con.execute(
            "SELECT idx, ts, prompt, reply, files FROM turns WHERE session_id=? ORDER BY idx LIMIT ?",
            (row["id"], limit_turns),
        )
    ]
    threads = [
        {
            "title": t["title"],
            "kind": t["kind"],
            "status": t["status"],
            "summary": t["summary"] or "",
            "quote": t["quote"] or "",
            "loose_ends": json.loads(t["loose_ends"] or "[]"),
            "next_step": t["next_step"] or "",
        }
        for t in con.execute(
            "SELECT title, kind, status, summary, quote, loose_ends, next_step FROM threads WHERE session_id=? ORDER BY id",
            (row["id"],),
        )
    ]
    notes_rows = [
        {"kind": n["kind"], "text": n["text"], "because": n["because"] or "", "quote": n["quote"] or ""}
        for n in con.execute(
            "SELECT kind, text, because, quote FROM notes WHERE session_id=? ORDER BY id",
            (row["id"],),
        )
    ]
    out = {
        "session": {
            "session_id": row["id"],
            "title": row["title"] or row["ai_title"] or "",
            "project": row["effective_project"],
            "tool": row["tool"] or "claude",
            "host": row["host"] or "",
            "started": row["started"],
            "ended": row["ended"],
            "n_turns": row["n_turns"],
        },
        "turns_returned": len(turns),
        "turns": turns,
        "threads": threads,
        "notes": notes_rows,
    }
    if other_matches:
        out["other_matches"] = other_matches
    return out


def _why(con, args):
    """kifu_why: blame for a line range, or for a whole file the sessions whose work it holds, most lines first."""
    from . import blame
    file = os.path.expanduser(args["file"])
    if not os.path.isabs(file):
        file = os.path.join(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd(), file)
    start = args.get("start")
    result = blame.blame(con, f"{file}:{start}-{args.get('end') or start}" if start else file)
    if start:
        return result
    return {"file": result["file"], "sessions_that_wrote_it": result["sessions_that_wrote_it"],
            "sessions": blame.by_session(result)[:10]}


def tools_for_mode(mode: str = "all") -> list[dict]:
    m = (mode or "all").strip().lower()
    if m == "work":
        return [t for t in TOOLS if t["name"] in WORK_TOOL_NAMES]
    if m == "ingest":
        return [t for t in TOOLS if t["name"] in INGEST_TOOL_NAMES]
    if m == "all":
        return TOOLS
    raise ValueError(f"invalid MCP mode {mode!r}; expected 'all', 'work', or 'ingest'")


def instructions_for_mode(mode: str = "all") -> str:
    m = (mode or "all").strip().lower()
    if m == "work":
        return INSTRUCTIONS_WORK
    if m == "ingest":
        return INSTRUCTIONS_INGEST
    return INSTRUCTIONS


def handle(msg, *, remote: bool = False, mode: str = "all", default_host: str = ""):
    """One JSON-RPC message in, one response out (None for notifications)."""
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:
        return None
    try:
        if method == "initialize":
            asked = (msg.get("params") or {}).get("protocolVersion")
            from . import __version__
            result = {"protocolVersion": asked if asked in SUPPORTED else SUPPORTED[0],
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": {"name": "kifu", "version": __version__},
                      "instructions": instructions_for_mode(mode)}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": tools_for_mode(mode)}
        elif method == "tools/call":
            params = msg.get("params") or {}
            tname = params.get("name")
            allowed_names = {t["name"] for t in tools_for_mode(mode)}
            try:
                if tname not in allowed_names:
                    raise ValueError(f"tool {tname!r} is not enabled in MCP mode {mode!r}")
                payload = call(tname, params.get("arguments") or {}, remote=remote, default_host=default_host)
                result = {"content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}], "isError": False}
            except Exception as exc:  # a tool error is a result the model can read, not a protocol error
                result = {"content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}], "isError": True}
        else:
            return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}
        return {"jsonrpc": "2.0", "id": mid, "result": result}
    except Exception as exc:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32603, "message": str(exc)}}


def serve(stdin=sys.stdin, stdout=sys.stdout, *, mode: str = "all"):
    tools_for_mode(mode)  # fail fast on invalid mode
    for raw in stdin:
        raw = raw.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except ValueError:
            stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            stdout.flush()
            continue
        response = handle(msg, mode=mode)
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()
