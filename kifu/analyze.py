"""Stage 3: read each session's moves with an LLM and list its threads and loose ends.

Backends:
  claude   headless `claude -p` without session persistence, on the user's own Claude login (default)
  openai   any OpenAI-compatible chat endpoint: vLLM, Ollama, LiteLLM, a hosted API
  fixture  a Python function set by tests and `kifu demo`; no model involved
"""
import concurrent.futures as cf
import contextlib
import hashlib
import json
import random
import re
import subprocess
import time

import httpx

from . import config
from .db import prefix_range

_http_client: httpx.Client | None = None
_ORIG_HTTPX_POST = httpx.post


def _post_json(url: str, **kwargs) -> httpx.Response:
    global _http_client
    if httpx.post is not _ORIG_HTTPX_POST:
        return httpx.post(url, **kwargs)
    if _http_client is None:
        _http_client = httpx.Client(timeout=1800)
    return _http_client.post(url, **kwargs)


def _strip_json_fences(raw: str) -> str:
    if not isinstance(raw, str):
        return raw
    s = raw.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
        s = re.sub(r"\s*```$", "", s)
    return s

CHUNK_CHARS = 110_000     # ~35k tokens of digest per request
PROMPT_VERSION = "3"      # bump when the prompt changes enough to justify re-reading every session

STATUSES = ["shipped", "started", "proposed", "parked", "dropped", "answered"]
KINDS = ["project", "feature", "idea", "research", "question", "fix", "ops", "chore", "personal"]

THREAD_SCHEMA = {
    "type": "object",
    "properties": {
        "session_gist": {"type": "string"},
        "threads": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "kind": {"type": "string", "enum": KINDS},
                    "summary": {"type": "string"},
                    "status": {"type": "string", "enum": STATUSES},
                    "first_move": {"type": "integer"},
                    "last_move": {"type": "integer"},
                    "quote": {"type": "string"},
                    "loose_ends": {"type": "array", "items": {"type": "string"}},
                    "next_step": {"type": "string"},
                    "keywords": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["title", "kind", "summary", "status", "first_move", "last_move", "quote",
                             "loose_ends", "next_step", "keywords"],
            },
        },
    },
    "required": ["session_gist", "threads"],
}

SYSTEM = """You read the digest of one work session between {user} and an AI coding assistant.
{user_cap} thinks out loud{writing_note}. Ideas get raised, half-started, pushed aside by the next idea,
and forgotten. Your job is to recover them.

The digest is a list of moves. Each move is {user}'s prompt(s) and the end of the assistant's reply,
with counts of files written and commits made during that move. A prompt marked
"[sent while the assistant was working]" was typed mid-task: it often raises a separate idea that the
assistant only half noticed — give it its own thread when it does, and a loose end when nothing came of it.

List the threads of the session: each distinct idea, feature, project, investigation or decision.
- Merge moves that serve the same goal into one thread. Do not make a thread per move.
- Routine chores (commit and push, update the docs, restart a service) are not threads unless they are the point of the session.
- A question that was answered and led nowhere is kind "question", status "answered".
- Private or social conversation — plans with family or friends, greetings, small talk, feelings, the
  assistant's persona — is kind "personal": note it briefly, it is not work to pick up again.
- status: shipped = built and committed or deployed; started = work began but did not finish;
  proposed = raised or agreed but no work happened; parked = explicitly postponed ("later", "not now");
  dropped = explicitly abandoned or replaced.
- Base status on what the digest shows. Writes and commits are evidence of work; a reply saying
  "done" after zero writes is not.
- loose_ends: concrete things that were proposed, promised, offered or agreed and are NOT done by the end
  of the digest. Include assistant offers {user} accepted but that were never carried out, items from a
  list where only some were done, and "later" items. Be specific ("add the retry to the upload client",
  not "more work").
- quote: {user}'s own words that best capture the idea, verbatim, max 200 characters, original language.
- title, summary, loose_ends, next_step: {language}. Titles name the idea briefly.
- first_move / last_move: move numbers from the digest.
Return JSON only."""


def system_prompt(template=SYSTEM):
    cfg = config.get()
    note = f", {cfg.writing_note}" if cfg.writing_note else ", sometimes in another language, sometimes dictated"
    text = template.format(user=cfg.user, user_cap=cfg.user[:1].upper() + cfg.user[1:],
                           writing_note=note, language=cfg.language)
    # Summaries are read by the person they describe: a name does not tell anyone's pronouns.
    return text + (f"\n\nWrite all human-readable output in {cfg.language}; preserve original quotes, JSON keys "
                   f"and enum values. Refer to {cfg.user} by name or as they/them; never assume pronouns.")


def digest_moves(con, session_id):
    moves = con.execute("SELECT * FROM moves WHERE session_id=? ORDER BY first_idx", (session_id,)).fetchall()
    blocks = []
    for n, m in enumerate(moves, 1):
        work = []
        if m["n_writes"]:
            work.append(f"{m['n_writes']} writes")
        if m["n_commits"]:
            work.append(f"{m['n_commits']} commits")
        head = f"[M{n} {m['ts_first'][:16].replace('T', ' ')}{' | ' + ', '.join(work) if work else ''}]"
        reply = re.sub(r"\n{3,}", "\n\n", m["reply_tail"] or "").strip()
        blocks.append(f"{head}\nUSER: {m['prompts'][:3000]}\nASSISTANT (end of reply): {reply[-700:]}")
    return moves, blocks


def chunks(blocks):
    cur, size = [], 0
    for b in blocks:
        if cur and size + len(b) > CHUNK_CHARS:
            yield cur
            cur, size = [], 0
        cur.append(b)
        size += len(b)
    if cur:
        yield cur


def http_error_summary(r, limit=260):
    """Build a concise single-line summary of an HTTP error response including upstream JSON/text body."""
    detail = ""
    try:
        payload = r.json()
        if isinstance(payload, dict):
            err = payload.get("error")
            if isinstance(err, dict):
                parts = [str(err[k]).strip() for k in ("type", "code", "message") if err.get(k)]
                detail = ": ".join(parts)
            elif err:
                detail = str(err).strip()
            else:
                for key in ("detail", "message"):
                    if payload.get(key):
                        detail = str(payload[key]).strip()
                        break
    except Exception:
        pass
    if not detail:
        detail = " ".join((r.text or "").split())
    if len(detail) > limit:
        detail = detail[:limit - 1] + "…"
    status = f"HTTP {r.status_code}" + (f" {r.reason_phrase}" if r.reason_phrase else "")
    url = str(getattr(r, "url", "") or "")
    head = f"{status} ({url})" if url else status
    return f"{head}: {detail}" if detail else head


def call_openai(system, user, schema=THREAD_SCHEMA):
    cfg = config.get()
    headers = {}
    key = cfg.openai_api_key_value()
    if cfg.openai_api_key_env and not key:
        raise RuntimeError(f"请先设置分析模型密钥：{cfg.openai_api_key_env}")
    if key:
        headers["Authorization"] = f"Bearer {key}"
    # Some gateways drop response_format; the model must also see the required fields in its prompt.
    system += "\n\nReturn one JSON object matching this schema, with every required field:\n" + json.dumps(schema, ensure_ascii=False)
    body = {"model": cfg.openai_model, "temperature": 0.2, "max_tokens": 6000,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "result", "schema": schema}},
            # Qwen-style servers: skip hidden reasoning, the schema does the structuring.
            "chat_template_kwargs": {"enable_thinking": False}}
    if cfg.openai_model.rsplit("/", 1)[-1].lower().startswith(("gpt-", "o1", "o3", "o4")):
        body["max_completion_tokens"] = body.pop("max_tokens")
        body.pop("temperature")
        body.pop("chat_template_kwargs")
    for attempt in range(2):
        try:
            r = _post_json(cfg.openai_url, json=body, headers=headers, timeout=1800)
        except (httpx.TransportError, httpx.TimeoutException):
            if attempt == 0:
                time.sleep(2 + random.random())
                continue
            raise
        if attempt == 0 and r.status_code in {429, 500, 502, 503, 504}:
            if "reasoning" in r.text.lower() and "max_tokens" in r.text.lower():
                body["max_completion_tokens" if "max_completion_tokens" in body else "max_tokens"] = 18000
            time.sleep(3)
            continue
        if r.is_error:
            raise httpx.HTTPStatusError(http_error_summary(r), request=r.request, response=r)
        choice = r.json()["choices"][0]
        if choice.get("finish_reason") != "length":
            break
        if attempt == 0:
            # Reasoning tokens share the output budget, even when little visible JSON was produced.
            body["max_completion_tokens" if "max_completion_tokens" in body else "max_tokens"] = 18000
            continue
        raise ValueError("Model output was truncated after retrying with 18000 tokens; use smaller session chunks")
    try:
        result = json.loads(_strip_json_fences(choice["message"]["content"]))
    except (json.JSONDecodeError, TypeError) as exc:
        raise ValueError("Model did not return a complete JSON object") from exc
    _validate_output(result, schema)
    return result


def _validate_output(value, schema, path="result"):
    """Validate the types, required fields and enums used by Kifu's model response schemas."""
    types = {"object": dict, "array": list, "string": str, "integer": int, "boolean": bool, "number": (int, float)}
    kind = schema.get("type")
    if kind in types and (not isinstance(value, types[kind]) or kind in {"integer", "number"} and isinstance(value, bool)):
        raise ValueError(f"Model output {path}: expected {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"Model output {path}: value outside the allowed enum")
    if kind == "object":
        missing = set(schema.get("required", [])) - value.keys()
        if missing:
            raise ValueError(f"Model output {path}: missing fields {', '.join(sorted(missing))}")
        for key, spec in schema.get("properties", {}).items():
            if key in value:
                _validate_output(value[key], spec, f"{path}.{key}")
    elif kind == "array":
        for n, item in enumerate(value):
            _validate_output(item, schema.get("items", {}), f"{path}[{n}]")


def call_claude(system, user, schema=THREAD_SCHEMA):
    cfg = config.get()
    # No MCP servers, settings or skills: otherwise every call carries ~7k tokens of tool listings and setup.
    cmd = ["claude", "-p", "--model", cfg.model, "--no-session-persistence", "--output-format", "json",
           "--json-schema", json.dumps(schema), "--tools", "", "--system-prompt", system,
           "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--setting-sources=",
           "--disable-slash-commands", "--effort", cfg.effort]
    for attempt in range(3):
        try:
            r = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=1800)
        except subprocess.TimeoutExpired as exc:
            if attempt == 2:
                raise RuntimeError("claude CLI timed out after 1800s") from exc
            time.sleep(20 * (attempt + 1))
            continue
        if r.returncode == 0:
            break
        try:
            out = json.loads(r.stdout)
            error = f"{out.get('subtype')}: {str(out.get('result'))[:300]}"
        except json.JSONDecodeError:
            error = (r.stderr or r.stdout)[-300:]
        if REFUSAL.search(error):
            raise Refused(error)            # asking again gets the same answer and costs again
        if attempt == 2:
            raise RuntimeError(error)
        time.sleep(20 * (attempt + 1))      # usually rate limiting when several run in parallel
    out = json.loads(r.stdout)
    result = out.get("structured_output") or out.get("result")
    if isinstance(result, str) and REFUSAL.search(result):
        raise Refused(result[:200])
    parsed = result if isinstance(result, dict) else json.loads(_strip_json_fences(result))
    _validate_output(parsed, schema)
    return parsed


class Refused(Exception):
    """The model declined the content. Recorded as analyzed, never retried."""


REFUSAL = re.compile(r"can't help with this|cannot help with this|unable to help with this|content policy", re.I)


# `kifu demo` and the tests install a function (system, user, schema) -> dict here.
fixture = None


def call_fixture(system, user, schema=THREAD_SCHEMA):
    if fixture is None and config.get().demo:
        from . import demo  # a demo store analyzes with scripted answers, in whichever process opens it
        demo.install()
    if fixture is None:
        raise RuntimeError("the fixture backend needs kifu.analyze.fixture to be set")
    return fixture(system, user, schema)


BACKENDS = {"claude": call_claude, "openai": call_openai, "fixture": call_fixture}


def cache_key(session_digest, backend):
    """Re-read a session only when its turns change, the prompt changes, or the backend changes."""
    return hashlib.sha1(f"{session_digest}|{PROMPT_VERSION}|{backend}|{config.get().language}".encode()).hexdigest()[:16]


def analyze_session(con_factory, session_id, backend):
    with contextlib.closing(con_factory()) as con:
        s = con.execute("SELECT * FROM sessions WHERE id=?", (session_id,)).fetchone()
        if not s:
            return session_id, 0, "missing"
        key = cache_key(s["digest_hash"], backend)
        agent_key = f"agent:{s['digest_hash']}"
        if con.execute(
            "SELECT 1 FROM analyzed WHERE session_id=? AND (digest_hash=? OR (backend LIKE 'agent:%' AND digest_hash=?))",
            (session_id, key, agent_key),
        ).fetchone():
            return session_id, 0, "cached"
        moves, blocks = digest_moves(con, session_id)
        if not moves:
            with con:
                con.execute("INSERT OR REPLACE INTO analyzed VALUES (?,?,?,?)", (session_id, key, backend, 0))
            return session_id, 0, "empty"

    call = BACKENDS[backend]
    system = system_prompt()
    results, earlier = [], []
    t0 = time.time()
    for part in chunks(blocks):
        context = ""
        if earlier:
            context = ("Threads already found in earlier parts of this session (continue them if they come back, "
                       "reuse the exact title):\n" + "\n".join(f"- {t}" for t in earlier) + "\n\n")
        user = (f"Session: {s['title'] or s['ai_title'] or ''} | project {s['project']} | "
                f"{(s['started'] or '')[:10]} .. {(s['ended'] or '')[:10]}\n\n{context}" + "\n\n".join(part))
        try:
            out = call(system, user)
        except Refused:
            with contextlib.closing(con_factory()) as con, con:
                con.execute("INSERT OR REPLACE INTO analyzed VALUES (?,?,?,?)", (session_id, key, f"{backend}:refused", 0))
            return session_id, 0, "refused by the model (recorded, not retried)"
        for t in out.get("threads", []):
            results.append(t)
            earlier.append(t["title"])

    merged = merge_same_title(results)
    rows = []
    for t in merged:
        first = max(1, min(len(moves), t["first_move"])) - 1
        last = max(1, min(len(moves), t["last_move"])) - 1
        rows.append((session_id, t["title"], t["summary"], t["kind"], t["status"], moves[first]["first_idx"],
                     moves[last]["last_idx"], moves[first]["ts_first"], moves[last]["ts_last"], t["quote"],
                     t["next_step"], json.dumps(t["keywords"]), backend, key, json.dumps(t["loose_ends"])))
    with contextlib.closing(con_factory()) as con, con:
        con.execute("DELETE FROM threads WHERE session_id=?", (session_id,))
        con.execute("INSERT OR REPLACE INTO analyzed VALUES (?,?,?,?)", (session_id, key, backend, len(merged)))
        con.executemany("""INSERT INTO threads(session_id, title, summary, kind, status, first_turn, last_turn, first_ts,
                           last_ts, quote, next_step, keywords, backend, digest_hash, loose_ends)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows)
    return session_id, len(merged), f"{time.time() - t0:.0f}s"


def merge_same_title(threads):
    """Chunked sessions report a continued thread again under the same title.
    Move markers [M1..Mn] in digest_moves are already global 1-based indices across the session."""
    by_title = {}
    for t in threads:
        t = dict(t)
        key = t["title"].strip().lower()
        if key not in by_title:
            by_title[key] = t
            continue
        old = by_title[key]
        old["last_move"] = max(old["last_move"], t["last_move"])
        old["first_move"] = min(old["first_move"], t["first_move"])
        old["status"], old["summary"], old["next_step"] = t["status"], t["summary"], t["next_step"]
        old["loose_ends"] = t["loose_ends"]
    return list(by_title.values())


def analyze(con_factory, backend=None, workers=None, only=None, log=print):
    cfg = config.get()
    backend = backend or cfg.backend
    if backend == "local":          # the name before 1.0
        backend = "openai"
    if backend in ("agent", "none"):
        log(f"analysis skipped: backend is '{backend}'")
        return 0
    workers = workers or cfg.workers
    with contextlib.closing(con_factory()) as con:
        q = "SELECT id FROM sessions WHERE automated=0"
        params = []
        if only:
            q += " AND id >= ? AND id < ?"
            params += prefix_range(only)
        ids = [r["id"] for r in con.execute(q + " ORDER BY bytes", params)]
    log(f"analyzing {len(ids)} sessions with {backend}, {workers} in parallel")
    done = failed = 0
    with cf.ThreadPoolExecutor(workers) as pool:
        futures = {pool.submit(analyze_session, con_factory, sid, backend): sid for sid in ids}
        for f in cf.as_completed(futures):
            done += 1
            try:
                sid, n, note = f.result()
                if note != "cached":
                    log(f"  {done}/{len(ids)} {sid[:8]} {n} threads {note}")
            except Exception as e:  # keep going; a rerun picks up what failed
                failed += 1
                msg = " ".join(str(e).split())[:360]
                log(f"  {done}/{len(ids)} {futures[f][:8]} FAILED {msg}")
    return failed
