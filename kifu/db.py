"""SQLite store: one file, rebuilt incrementally. Session files are only ever read."""
import contextlib
import os
import re
import sqlite3
import threading

from . import config

SCHEMA_VERSION = 4
_init_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS files(
  path TEXT PRIMARY KEY, size INT, mtime REAL, session_id TEXT, kind TEXT);
CREATE INDEX IF NOT EXISTS files_kind_path ON files(kind, path);

-- One session of a coding agent (tool: claude, codex, gemini, cline, hermes, opencode). digest_hash changes
-- when its turns change.
CREATE TABLE IF NOT EXISTS sessions(
  id TEXT PRIMARY KEY, path TEXT, project TEXT, cwd TEXT, branch TEXT, entrypoint TEXT,
  started TEXT, ended TEXT, title TEXT, ai_title TEXT, agent_name TEXT,
  n_prompts INT, n_turns INT, n_tool_calls INT, n_subagents INT, n_compactions INT,
  bytes INT, automated INT, digest_hash TEXT, host TEXT, tool TEXT,
  tokens_in INT, tokens_out INT, tokens_cache INT, model TEXT);
CREATE INDEX IF NOT EXISTS sessions_started ON sessions(started);

-- A prompt the user typed and what the assistant did until the next one.
-- ended: the last activity before a long silence; dup_of: the session a forked copy came from;
-- queued: typed while the assistant was still working on the previous prompt.
CREATE TABLE IF NOT EXISTS turns(
  session_id TEXT, idx INT, ts TEXT, ended TEXT, uuid TEXT, prompt TEXT, reply TEXT,
  n_tools INT, files TEXT, dup_of TEXT, queued INT, tokens_in INT, tokens_out INT, tokens_cache INT,
  PRIMARY KEY(session_id, idx));
CREATE INDEX IF NOT EXISTS turns_uuid ON turns(uuid);

-- Work that left the conversation: write, commit, push, pr, card, deploy, artifact; ask = a question dialog.
CREATE TABLE IF NOT EXISTS evidence(
  session_id TEXT, turn_idx INT, ts TEXT, kind TEXT, value TEXT, source TEXT);
CREATE INDEX IF NOT EXISTS evidence_session ON evidence(session_id);
CREATE INDEX IF NOT EXISTS evidence_kind ON evidence(kind, session_id, turn_idx);

CREATE TABLE IF NOT EXISTS links(
  src TEXT, dst TEXT, kind TEXT, weight REAL, detail TEXT,
  PRIMARY KEY(src, dst, kind));

-- A prompt and its short follow-ups, as the analyzer reads them.
CREATE TABLE IF NOT EXISTS moves(
  id INTEGER PRIMARY KEY, session_id TEXT, first_idx INT, last_idx INT, ts_first TEXT, ts_last TEXT,
  prompts TEXT, reply_tail TEXT, n_writes INT, n_commits INT, text_hash TEXT);
CREATE INDEX IF NOT EXISTS moves_session_idx ON moves(session_id, first_idx);
CREATE TABLE IF NOT EXISTS moved_sessions(session_id TEXT PRIMARY KEY, digest_hash TEXT);
CREATE TABLE IF NOT EXISTS vectors(text_hash TEXT PRIMARY KEY, vec BLOB);

-- Ideas found in one session by the analyzer.
CREATE TABLE IF NOT EXISTS threads(
  id INTEGER PRIMARY KEY, session_id TEXT, title TEXT, summary TEXT, kind TEXT, status TEXT,
  first_turn INT, last_turn INT, first_ts TEXT, last_ts TEXT, quote TEXT, next_step TEXT,
  keywords TEXT, loose_ends TEXT, backend TEXT, digest_hash TEXT, line_id INT, embedding BLOB, reviewed INT);
CREATE INDEX IF NOT EXISTS threads_session ON threads(session_id);
CREATE INDEX IF NOT EXISTS threads_line ON threads(line_id);

-- Sessions already read by the analyzer, including those that yielded no threads.
CREATE TABLE IF NOT EXISTS analyzed(
  session_id TEXT PRIMARY KEY, digest_hash TEXT, backend TEXT, n_threads INT);

-- Decisions and promises extracted from session turns (notes.py).
CREATE TABLE IF NOT EXISTS notes(
  id INTEGER PRIMARY KEY, session_id TEXT, turn_idx INT, ts TEXT, kind TEXT, text TEXT, because TEXT, quote TEXT);
CREATE INDEX IF NOT EXISTS notes_session ON notes(session_id, turn_idx);
CREATE TABLE IF NOT EXISTS noted(session_id TEXT PRIMARY KEY, digest_hash TEXT, n INT);

-- Cached recurring correction rule suggestions (rules.py).
CREATE TABLE IF NOT EXISTS rule_runs(
  input_hash TEXT PRIMARY KEY, created TEXT, result TEXT);

-- Lines: the same idea followed across sessions. anchor = session_id:first_turn:title hash of its first thread.
CREATE TABLE IF NOT EXISTS lines(
  id INTEGER PRIMARY KEY, title TEXT, summary TEXT, project TEXT, status TEXT,
  first_ts TEXT, last_ts TEXT, n_sessions INT, score REAL, verdict TEXT,
  loose_ends TEXT, next_step TEXT, areas TEXT, input_hash TEXT, thread_ids TEXT, anchor TEXT);
CREATE INDEX IF NOT EXISTS lines_anchor ON lines(anchor);

-- The user's own verdict on an idea, kept across rebuilds of lines.
-- git evidence for open ideas (verify.py): commits after an idea went quiet, and which loose ends they settle.
CREATE TABLE IF NOT EXISTS checks(
  anchor TEXT PRIMARY KEY, checked TEXT, host TEXT, repo TEXT, files INT, missing INT,
  commits TEXT, settled TEXT, note TEXT, error TEXT);
CREATE TABLE IF NOT EXISTS judged(input_hash TEXT PRIMARY KEY, settled TEXT, note TEXT);

-- sessions and vec let a mark find its idea again when a rebuild moves the anchor (see marks.py).
-- state: done | dismissed | NULL (a row that only renames or overrides project).
-- title: the user's own name for the idea. project: user-assigned project override.
CREATE TABLE IF NOT EXISTS marks(
  anchor TEXT PRIMARY KEY, state TEXT, note TEXT, updated TEXT, sessions TEXT, vec BLOB, title TEXT, project TEXT);

-- User-managed project registry (explicitly created projects and archived flags; survives scans & rebuilds).
CREATE TABLE IF NOT EXISTS projects(
  name TEXT PRIMARY KEY, archived INT DEFAULT 0, note TEXT DEFAULT '', created TEXT, updated TEXT);

-- User-assigned project override for individual sessions (survives rescans).
CREATE TABLE IF NOT EXISTS session_projects(
  session_id TEXT PRIMARY KEY, project TEXT, updated TEXT);

-- User-managed session status (e.g. archived/dismissed no-thread or refused sessions).
CREATE TABLE IF NOT EXISTS session_marks(
  session_id TEXT PRIMARY KEY, state TEXT, note TEXT DEFAULT '', updated TEXT);

-- Persistent application settings (e.g. scheduled sync/organize policy).
CREATE TABLE IF NOT EXISTS settings(
  key TEXT PRIMARY KEY, value TEXT, updated TEXT);

-- The user's corrections to how threads are grouped into ideas. keys: thread keys (session:turn:title hash).
-- merge: these threads are one idea. detach: this thread is an idea of its own.
CREATE TABLE IF NOT EXISTS corrections(
  id INTEGER PRIMARY KEY, kind TEXT, keys TEXT, created TEXT);

-- Dynamically registered OAuth 2.1 MCP clients (e.g. Gemini Web/Desktop, Claude Remote MCP).
CREATE TABLE IF NOT EXISTS oauth_clients(
  client_id TEXT PRIMARY KEY, client_secret TEXT, client_name TEXT, redirect_uris TEXT, created TEXT);

-- Human-approved coding/workflow rules & candidates exported to AGENTS.md / SKILL.md / Obsidian.
CREATE TABLE IF NOT EXISTS approved_rules(
  id INTEGER PRIMARY KEY, rule TEXT NOT NULL, scope TEXT DEFAULT 'global', why TEXT DEFAULT '',
  source TEXT DEFAULT 'manual', status TEXT DEFAULT 'candidate', created TEXT, updated TEXT);
CREATE INDEX IF NOT EXISTS approved_rules_status_scope ON approved_rules(status, scope);
"""

# Superseded objects from before 1.0.
DROP = ["DROP TABLE IF EXISTS topics", "DROP INDEX IF EXISTS moves_session"]


def _migrate(con):
    """Bring a database created by an older version up to SCHEMA: add missing columns, drop dead objects."""
    for table, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)\((.*?)\);", SCHEMA, re.S):
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col in body.replace("\n", " ").split(","):
            parts = col.split()
            if len(parts) >= 2 and not col.strip().startswith("PRIMARY KEY") and parts[0] not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {parts[0]} {parts[1]}")
    for stmt in DROP:
        con.execute(stmt)


def _ensure_fts(con):
    """Create optional SQLite FTS5 virtual table for fast full-text idea search (trigram supports CJK & substrings)."""
    try:
        con.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS ideas_fts USING fts5(
            anchor UNINDEXED, title, summary, loose_ends, verdict, next_step, project, quotes, tokenize='trigram')""")
    except sqlite3.OperationalError:
        try:
            con.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS ideas_fts USING fts5(
                anchor UNINDEXED, title, summary, loose_ends, verdict, next_step, project, quotes, tokenize='unicode61')""")
        except sqlite3.OperationalError:
            pass


def sync_ideas_fts(con):
    """Rebuild ideas_fts from lines + marks + thread quotes when FTS5 is available."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ideas_fts'").fetchone():
        return
    try:
        con.execute("DELETE FROM ideas_fts")
        con.execute("""INSERT INTO ideas_fts(anchor, title, summary, loose_ends, verdict, next_step, project, quotes)
                       SELECT l.anchor, COALESCE(m.title, l.title, ''), COALESCE(l.summary, ''),
                              COALESCE(l.loose_ends, ''), COALESCE(l.verdict, ''), COALESCE(l.next_step, ''),
                              COALESCE(m.project, l.project, ''),
                              COALESCE((SELECT GROUP_CONCAT(t.quote, ' ') FROM threads t WHERE t.line_id=l.id), '')
                       FROM lines l LEFT JOIN marks m ON m.anchor=l.anchor""")
    except sqlite3.OperationalError:
        pass


def search_ideas_fts(con, query: str) -> set[str] | None:
    """Return matching idea anchors via FTS5 when every query token is >=3 chars; otherwise None (fallback)."""
    words = [w.strip() for w in (query or "").split() if w.strip()]
    if not words or any(len(w) < 3 for w in words):
        return None
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='ideas_fts'").fetchone():
        return None
    try:
        fts_count = con.execute("SELECT COUNT(*) FROM ideas_fts").fetchone()[0]
        line_count = con.execute("SELECT COUNT(*) FROM lines").fetchone()[0]
        if fts_count != line_count:
            sync_ideas_fts(con)
            con.commit()
        expr = " AND ".join('"' + w.replace('"', '""') + '"' for w in words)
        rows = con.execute("SELECT anchor FROM ideas_fts WHERE ideas_fts MATCH ?", (expr,)).fetchall()
        return {r[0] for r in rows}
    except sqlite3.OperationalError:
        return None


def connect(path=None):
    path = path or config.get().db_path
    if path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    # The web service, scheduled pulls and jobs write concurrently: wait for the lock instead of failing.
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA synchronous=NORMAL")
    if con.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
        with _init_lock:
            if con.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:
                con.execute("PRAGMA journal_mode=WAL")
                tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if tables:
                    # Old databases lack columns that SCHEMA's indexes need: create tables, migrate, then index.
                    con.executescript("\n".join(re.findall(r"CREATE TABLE IF NOT EXISTS \w+\(.*?\);", SCHEMA, re.S)))
                    _migrate(con)
                con.executescript(SCHEMA)
                _ensure_fts(con)
                con.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                con.commit()
    return con


@contextlib.contextmanager
def managed(path=None):
    """Open a SQLite connection and guarantee it is closed when leaving the block."""
    con = connect(path)
    try:
        yield con
    finally:
        con.close()


def prefix_range(prefix):
    """WHERE col >= ? AND col < ? matches a prefix and, unlike LIKE, uses the index."""
    return prefix, prefix + "￿"
