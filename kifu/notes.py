"""Decisions and promises: why things are the way they are, and what the assistant said it would do later.

Loose ends are what the analyzer saw left open. Two things slip through that net:

  decision  a choice with its reason ("SQLite instead of Postgres, because it runs on the Pi"). Months later the
            reason is the part nobody remembers, and the part a new session needs before undoing the choice.
  promise   the assistant deferring something itself ("I'll add the cache later", "out of scope for now"). These
            are easy to lose: the user never typed them, so no prompt carries them.

Replies are searched for the wording decisions and deferrals use; only those turns are read, as excerpts around the
wording, many sessions per model call. Results are cached per session and only new or changed sessions cost a call.

A promise is open when it was made in the last session of its idea and the idea is not shipped or done: when later
sessions continued the idea, the promise was most likely dealt with there.
"""
import concurrent.futures as cf
import contextlib
import datetime as dt
import hashlib
import re

from . import analyze, config

DECISION = re.compile(r"\b(decided|decision|chose|chosen|went with|going with|opted|instead of|rather than|trade-?offs?|"
                      r"settled on|entschieden|anstatt|stattdessen|wir nehmen|the reason|because)\b|决定|选择|改用|采用|而不是|因为|原因", re.I)
PROMISE = re.compile(r"\b(out of scope|follow-?up|for later|later(?=[,.;: ])|deferred|for now|not yet|skipped|TODO|"
                     r"in a (?:later|future|separate|follow-up)|next session|später|vorerst|erst ?mal nicht|noch nicht|"
                     r"im nächsten schritt)\b|稍后|之后再|下次|后续|暂缓|暂不|暂时不|以后再|还没|尚未|待办|先跳过", re.I)

WINDOW = 320
EXCERPT_CHARS = 900
BATCH_CHARS = 60000

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS notes(
  id INTEGER PRIMARY KEY, session_id TEXT, turn_idx INT, ts TEXT, kind TEXT, text TEXT, because TEXT, quote TEXT);
CREATE INDEX IF NOT EXISTS notes_session ON notes(session_id, turn_idx);
CREATE TABLE IF NOT EXISTS noted(session_id TEXT PRIMARY KEY, digest_hash TEXT, n INT);
"""

SCHEMA = {"type": "object", "required": ["notes"], "properties": {"notes": {"type": "array", "items": {
    "type": "object", "required": ["excerpt", "kind", "text", "because", "quote"],
    "properties": {
        "excerpt": {"type": "integer"},
        "kind": {"type": "string", "enum": ["decision", "promise"]},
        "text": {"type": "string"},
        "because": {"type": "string"},
        "quote": {"type": "string"}}}}}}

SYSTEM = """You read excerpts of conversations between {user} and a coding assistant. Each excerpt is one turn: what {user} asked, and parts of the assistant's reply.

Find two things, and nothing else:

decision: a real choice between alternatives that shapes the work beyond this turn, with the reason if one is given. "Use SQLite instead of Postgres because it runs on the Pi" is one. Routine steps, "I fixed the typo", or restating the task are not.
  text: the decision in one short sentence, {language}
  because: the reason as given, {language}, without a leading conjunction; empty when none is given

promise: the assistant deferring or leaving out something itself, meaning to come back to it: "I'll add caching later", "error handling is out of scope for now", "skipped the migration for now". Not the user's own plans, not a question offered as an option, not something done in the same reply.
  text: what was deferred, one short sentence, {language}, as a task
  because: why it was deferred, if said, written to follow the word "because"; else empty

For both: excerpt is the excerpt number; quote is the exact words from the excerpt (at most 200 characters), in their original language.
Most excerpts contain neither: return only what clearly qualifies. JSON only."""


def excerpt(reply):
    """The parts of a reply around decision and promise wording, merged, at most EXCERPT_CHARS."""
    spans = sorted([max(0, m.start() - WINDOW), min(len(reply), m.end() + WINDOW)]
                   for m in list(DECISION.finditer(reply)) + list(PROMISE.finditer(reply)))
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    text = " … ".join(reply[a:b].strip() for a, b in merged)
    return text[:EXCERPT_CHARS]


def pending(con, only=None):
    """Sessions whose turns changed since their notes were taken, with their candidate turns."""
    if con.execute("PRAGMA user_version").fetchone()[0] == 0:
        con.executescript(SCHEMA_SQL)
    q = """SELECT s.id, s.digest_hash, s.project, n.digest_hash AS noted FROM sessions s
           LEFT JOIN noted n ON n.session_id=s.id WHERE s.automated=0"""
    expected_suffix = hashlib.sha1(analyze.system_prompt(SYSTEM).encode()).hexdigest()[:8]
    out = []
    for s in con.execute(q):
        if only is not None and s["id"] not in only:
            continue
        digest_key = hashlib.sha1(f"{s['digest_hash']}|{expected_suffix}".encode()).hexdigest()[:16]
        if s["noted"] == digest_key:
            continue
        turns = [dict(t) for t in con.execute("SELECT idx, ts, prompt, reply FROM turns WHERE session_id=? "
                                              "AND dup_of IS NULL AND reply != '' ORDER BY idx", (s["id"],))
                 if DECISION.search(t["reply"]) or PROMISE.search(t["reply"])]
        out.append({"session": s["id"], "digest": s["digest_hash"], "project": s["project"], "turns": turns})
    return out


def _key(digest):
    prompt = analyze.system_prompt(SYSTEM)
    return hashlib.sha1(f"{digest}|{hashlib.sha1(prompt.encode()).hexdigest()[:8]}".encode()).hexdigest()[:16]


def batches(sessions):
    batch, size = [], 0
    for s in sessions:
        for t in s["turns"]:
            item = {"session": s["session"], "project": s["project"], "idx": t["idx"], "ts": t["ts"],
                    "text": f"{' '.join(t['prompt'].split())[:300]}\nASSISTANT: {excerpt(t['reply'])}"}
            if batch and size + len(item["text"]) > BATCH_CHARS:
                yield batch
                batch, size = [], 0
            batch.append(item)
            size += len(item["text"])
    if batch:
        yield batch


def take(con_factory, backend=None, workers=None, only=None, log=print):
    """Read decisions and promises from new or changed sessions. Returns the number of batches that failed."""
    cfg = config.get()
    backend = "openai" if backend == "local" else (backend or cfg.backend)
    if backend == "local":
        backend = "openai"
    if backend in ("agent", "none"):
        log(f"notes skipped: backend is '{backend}'")
        return 0
    with contextlib.closing(con_factory()) as con:
        todo = pending(con, only)
        with_turns = [s for s in todo if s["turns"]]
        parts = list(batches(with_turns))
        log(f"notes: {len(todo)} sessions to read, {sum(len(s['turns']) for s in with_turns)} turns in {len(parts)} calls")
        system = analyze.system_prompt(SYSTEM)
        digests = {s["session"]: s["digest"] for s in todo}
        waiting = {}                            # session -> batches not answered yet
        for n, batch in enumerate(parts):
            for b in batch:
                waiting.setdefault(b["session"], set()).add(n)
        found = {}                              # session -> [(turn, ts, note)]
        written = 0

        def write(sid):
            rows = found.pop(sid, [])
            con.execute("DELETE FROM notes WHERE session_id=?", (sid,))
            con.executemany("INSERT INTO notes(session_id, turn_idx, ts, kind, text, because, quote) VALUES (?,?,?,?,?,?,?)",
                            [(sid, idx, ts, note["kind"], note["text"].strip(), (note.get("because") or "").strip(),
                              (note.get("quote") or "")[:300]) for idx, ts, note in rows])
            con.execute("INSERT OR REPLACE INTO noted VALUES (?,?,?)", (sid, _key(digests[sid]), len(rows)))
            return len(rows)

        for s in todo:
            if not s["turns"]:
                write(s["session"])
        con.commit()

        def run(batch):
            user = "\n\n".join(f"[E{n}] {b['ts'][:10]} · {b['project']}\nUSER: {b['text']}" for n, b in enumerate(batch, 1))
            return analyze.BACKENDS[backend](system, user, schema=SCHEMA)

        failed = 0
        with cf.ThreadPoolExecutor(workers or cfg.workers) as pool:
            futures = {pool.submit(run, batch): n for n, batch in enumerate(parts)}
            for done, f in enumerate(cf.as_completed(futures), 1):
                n = futures[f]
                batch = parts[n]
                try:
                    out = f.result()
                except analyze.Refused:
                    out = {"notes": []}                 # recorded as read, like a refused analysis
                except Exception as exc:  # its sessions stay pending: the next run asks again
                    failed += 1
                    msg = " ".join(str(exc).split())[:360]
                    log(f"  {done}/{len(parts)} FAILED {msg}")
                    for b in batch:
                        waiting.pop(b["session"], None)
                        found.pop(b["session"], None)
                    continue
                for note in out.get("notes", []):
                    i = note.get("excerpt")
                    if isinstance(i, int) and 1 <= i <= len(batch) and (note.get("text") or "").strip():
                        b = batch[i - 1]
                        if b["session"] in waiting:
                            found.setdefault(b["session"], []).append((b["idx"], b["ts"], note))
                # A session is written as soon as every batch holding its turns has answered.
                for sid in {b["session"] for b in batch}:
                    if sid in waiting:
                        waiting[sid].discard(n)
                        if not waiting[sid]:
                            del waiting[sid]
                            written += write(sid)
                con.commit()
                log(f"  {done}/{len(parts)}")
        log(f"notes: {written} decisions and promises")
        return failed


def for_lines(con, lines):
    """Attach each line's decisions and promises (by the turns its threads cover), and whether a promise is open."""
    if con.execute("PRAGMA user_version").fetchone()[0] == 0:
        con.executescript(SCHEMA_SQL)
    notes = {}
    for n in con.execute("SELECT * FROM notes ORDER BY ts"):
        notes.setdefault(n["session_id"], []).append(dict(n))
    for line in lines:
        found, seen = [], set()
        last_session = line["threads"][-1]["session"] if line["threads"] else None
        finished = line["status"] == "shipped" or (line["mark"] or {}).get("state") in ("done", "dismissed")
        for t in line["threads"]:
            for n in notes.get(t["session"], []):
                if n["id"] in seen or not (t["first_turn"] <= n["turn_idx"] <= t["last_turn"]):
                    continue
                seen.add(n["id"])
                item = {k: n[k] for k in ("id", "kind", "text", "because", "quote", "ts")} | {"session": n["session_id"]}
                if n["kind"] == "promise":
                    item["open"] = not finished and n["session_id"] == last_session
                found.append(item)
        line["decisions"] = [n for n in found if n["kind"] == "decision"]
        line["promises"] = [n for n in found if n["kind"] == "promise"]
    return lines


def recent_sessions(con, days=2):
    """Sessions that ended in the last days: what the drain after a session end reads, never a whole backfill."""
    cutoff = (dt.datetime.now(dt.UTC) - dt.timedelta(days=days)).isoformat(timespec="seconds").replace("+00:00", "Z")
    return {r["id"] for r in con.execute("SELECT id FROM sessions WHERE ended >= ?", (cutoff,))}


def search(con, kind, q=None, open_only=False, limit=50):
    """Decisions or promises, newest first, each once, with the first idea whose turns hold it (if any).
    q: words that must all appear. open_only: promises still open (which needs an idea).

    Queries SQLite directly instead of running a full report.collect() scan.
    """
    import socket

    from . import report

    if con.execute("PRAGMA user_version").fetchone()[0] == 0:
        con.executescript(SCHEMA_SQL)
    note_rows = con.execute("SELECT * FROM notes WHERE kind=? ORDER BY ts DESC", (kind,)).fetchall()
    if not note_rows:
        return []

    local_hosts = {s.host for s in config.get().source_list() if not s.ssh} or {socket.gethostname()}
    sess_overrides = {r["session_id"]: r["project"] for r in con.execute("SELECT session_id, project FROM session_projects")}
    sessions = {}
    for s in con.execute("SELECT id, project, cwd, host, tool FROM sessions WHERE automated=0"):
        host = s["host"] or ""
        info = {"id": s["id"], "project": sess_overrides.get(s["id"]) or s["project"], "cwd": s["cwd"],
                "host": host, "local": not host or host in local_hosts, "tool": s["tool"] or "claude"}
        info["resume"] = report.resume_command(info)
        sessions[s["id"]] = info

    # Map line metadata & latest session per line to compute promise openness without full report.collect().
    lines_by_id = {}
    for l in con.execute("""SELECT l.id, l.anchor, COALESCE(m.title, l.title) AS title, l.status,
                                   COALESCE(m.project, l.project) AS project, l.score, l.last_ts, m.state AS mark_state
                            FROM lines l LEFT JOIN marks m ON m.anchor=l.anchor
                            ORDER BY l.score DESC, l.last_ts DESC"""):
        lines_by_id[l["id"]] = dict(l)

    threads_by_sess = {}
    last_sess_of_line = {}
    for t in con.execute("SELECT session_id, first_turn, last_turn, line_id FROM threads WHERE line_id IS NOT NULL ORDER BY first_ts"):
        lid = t["line_id"]
        if lid not in lines_by_id:
            continue
        last_sess_of_line[lid] = t["session_id"]
        threads_by_sess.setdefault(t["session_id"], []).append((t["first_turn"], t["last_turn"], lid))

    # Rank order of lines (higher score, then newer last_ts) determines "first idea" when threads overlap.
    line_rank = {lid: i for i, lid in enumerate(lines_by_id)}

    words = q.lower().split() if q else []
    out = []
    for n in note_rows:
        sid = n["session_id"]
        best_line = None
        is_open = False
        matching_lids = [lid for f, la, lid in threads_by_sess.get(sid, ()) if f <= n["turn_idx"] <= la]
        if matching_lids:
            matching_lids.sort(key=lambda lid: line_rank[lid])
            best_line = lines_by_id[matching_lids[0]]
            if kind == "promise":
                for lid in matching_lids:
                    ln = lines_by_id[lid]
                    finished = ln["status"] == "shipped" or ln["mark_state"] in ("done", "dismissed")
                    if not finished and sid == last_sess_of_line.get(lid):
                        is_open = True
                        break
        if open_only and not is_open:
            continue
        session = sessions.get(sid) or {}
        item = {k: n[k] for k in ("kind", "text", "because", "quote", "ts")} | {
            "session": sid,
            "idea": best_line["title"] if best_line else None,
            "anchor": best_line["anchor"] if best_line else None,
            "project": best_line["project"] if best_line else session.get("project"),
            "status": best_line["status"] if best_line else None,
            "resume": session.get("resume"),
        }
        if kind == "promise":
            item["open"] = is_open
        if words:
            hay = " ".join(str(v) for v in (item["text"], item["because"], item["quote"], item["idea"], item["project"])).lower()
            if not all(w in hay for w in words):
                continue
        out.append(item)
        if len(out) == limit:
            break
    return out
