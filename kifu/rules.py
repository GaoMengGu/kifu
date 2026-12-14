"""`kifu rules`: what you keep telling the assistant, as rules it could read instead.

A correction that comes back session after session ("keine shims", "English file names", "stop pausing") belongs in
CLAUDE.md or memory, where every session reads it. This finds them:

  1. prompts that read like corrections or standing preferences (cue words in English and German)
  2. one model call groups the ones that say the same thing, words each group as a rule, and checks it against the
     rules that already exist (the global CLAUDE.md, project CLAUDE.md files, memory indexes)
  3. a group counts only with at least MIN_TIMES prompts from MIN_SESSIONS sessions: checked here from the prompt
     ids the model returns, not taken from its word

The answer is cached until the candidates or the existing rules change. Nothing is written: each suggestion names
the file it would go in.
"""
import datetime as dt
import glob
import hashlib
import json
import os
import re

from . import analyze, config
from .claude_code import claude_dir

MIN_TIMES = 3
MIN_SESSIONS = 2
MAX_CANDIDATES = 400
RULES_CHARS = 12000

STARTS = ["no", "nope", "nein", "don't", "dont", "do not", "never", "always", "stop", "please don't", "please do not",
          "please never", "please always", "please use", "i said", "i told you", "i asked", "again", "wrong",
          "not like that", "why did you", "why do you", "why are you", "nicht", "kein", "keine", "immer", "nie",
          "bitte nicht", "bitte kein", "bitte keine", "bitte immer", "bitte nie", "hab ich doch", "hab ich dir",
          "schon wieder", "warum hast du", "warum machst du", "ich hatte gesagt", "ich hatte doch gesagt", "lass das",
          "hör auf", "stopp", "use", "nutze", "benutze", "only", "nur"]
ANYWHERE = ["you always", "every time", "each time", "from now on", "in future", "in the future", "i told you",
            "how often", "remember to", "remember that", "keep in mind", "ab jetzt", "in zukunft", "merk dir", "wie oft",
            "jedes mal", "schon wieder", "hatte ich gesagt", "hatte ich doch gesagt", "not again", "i said", "again and again",
            "immer wieder", "nicht mehr", "no more"]
ZH_STARTS = ["不要", "别再", "请勿", "请不要", "禁止", "严禁", "切忌", "永远不要", "绝对不要", "停止", "错了", "不对", "为什么又", "怎么又"]
ZH_ANYWHERE = ["每次都", "每一次都", "以后都", "今后", "下次别", "下次不要", "不要再", "记住", "请记住", "务必",
               "必须", "跟你说过", "和你说过", "说了多少次", "强调过", "一律使用", "只允许",
               "不要为了", "不要直接", "不要随意", "不要引入", "不要新增", "不要把", "不要用", "不要写",
               "别用", "别写", "别加", "严禁", "切忌", "禁止", "请勿", "请不要", "一律"]
CUE = re.compile(
    r"^\W*(?:(?:" + "|".join(re.escape(w) for w in STARTS) + r")\b|" + "|".join(re.escape(w) for w in ZH_STARTS) + r")"
    r"|\b(?:" + "|".join(re.escape(w) for w in ANYWHERE) + r")\b"
    r"|(?:" + "|".join(re.escape(w) for w in ZH_ANYWHERE) + r")",
    re.I,
)
PREFERENCE_CUE = re.compile(
    r"(?:请保持|保持(?:中英|双语|一致|简洁|克制|纯标准库|零新增|零依赖|原有)|"
    r"优先(?:使用|选择|采用|放|以)|统一(?:使用|采用|改用|折叠|风格|格式)|"
    r"默认(?:使用|采用|开启|关闭|隐藏|展开)|始终(?:使用|采用|保持)|"
    r"尽量(?:不要|避免|保持|使用)|避免(?:引入|新增|污染|覆盖|漂移|重复|泄漏|泄露|破坏|展开)|"
    r"不用重复|不要重复|遵循.{0,8}(?:规范|原则|约定|风格)|"
    r"(?:作为|写成|沉淀|形成).{0,6}(?:规范|规则|原则|约束|习惯)|"
    r"\b(?:prefer|by default|instead of|avoid\s+\w+|always\s+(?:use|keep|run|include|prefer|write)|"
    r"never\s+(?:use|add|write|commit|push|skip)|strictly\s+(?:avoid|forbid|require)|standing\s+(?:rule|preference))\b)",
    re.I,
)

SCHEMA = {"type": "object", "required": ["rules"], "properties": {"rules": {"type": "array", "items": {
    "type": "object", "required": ["rule", "prompts", "scope", "covered_by", "why"],
    "properties": {
        "rule": {"type": "string"},
        "prompts": {"type": "array", "items": {"type": "integer"}},
        "scope": {"type": "string"},
        "covered_by": {"type": ["string", "null"]},
        "why": {"type": "string"}}}}}}

SYSTEM = """You read short messages {user} typed to coding assistants and find the corrections and standing preferences {user} keeps repeating.

Each message has a number. Group messages that ask for the same thing, even when worded differently or in another language ("keine shims" and "no compatibility shims" are the same). A group is a rule only if it would still apply in a future session: a lasting preference about how to work, write, name, build or communicate. Leave out one-off decisions about a single task, bug reports, chat, and moods.

For each rule:
- rule: one imperative sentence in {language}, the way it would be written in CLAUDE.md
- prompts: the numbers of every message in the group
- scope: "global", or "project:<name>" when all its messages come from one project, or "tool:<name>" when they come from one tool other than claude
- covered_by: the path of the existing rules file that already says this (from the list below), or null when no file does. Covered means the file states the same rule, not a related one.
- why: one short sentence on what keeps happening, for {user} to decide whether to add it

Only groups with at least {min_times} messages. Existing rules:

{existing}

JSON only."""


_INJECTED_PREFIXES = (
    "<send_user_message_question_reply",
    "<system-reminder>",
    "time sampled while preparing",
    "<skill_content",
    "<context_summary>",
    "[message]",
)
_PASTED_PREFIXES = ("### ", "## ", "# ", "```", "traceback (most recent", "diff --git")
_RHETORICAL_CORRECTION = re.compile(
    r"(?:为什么又|怎么又|说了多少次|以后都|今后|每次都|下次别|下次不要|记住|请记住|"
    r"\b(?:why did you|why do you|why are you|how often|from now on|remember to|keep in mind)\b)",
    re.I,
)


def _is_pure_question(text: str) -> bool:
    s = text.strip()
    if not s:
        return True
    if "吗？" in s or "吗?" in s or "要不要" in s or "是否需要" in s or "是不是必须" in s:
        return True
    if s.endswith(("?", "？")) and not _RHETORICAL_CORRECTION.search(s):
        return True
    return False


def _is_pasted_noise(raw: str) -> bool:
    s = (raw or "").lstrip()
    low = s.lower()
    if low.startswith(_INJECTED_PREFIXES) or low.startswith(_PASTED_PREFIXES):
        return True
    if len(s) > 160 and s.startswith(("{", "[")):
        return True
    if len(s) > 500 and s.count("|---") >= 2:
        return True
    return False


def _extract_window(text: str, match: re.Match, max_len: int = 340) -> str:
    if len(text) <= max_len:
        return text
    half = max_len // 2
    start = max(0, match.start() - half // 2)
    end = min(len(text), start + max_len)
    if end - start < max_len:
        start = max(0, end - max_len)
    snippet = text[start:end].strip()
    if start > 0:
        snippet = "…" + snippet
    if end < len(text):
        snippet = snippet + "…"
    return snippet


def candidates(con, limit=MAX_CANDIDATES, *, include_preferences: bool = True):
    rows = con.execute("""SELECT t.session_id, t.idx, t.ts, t.prompt, s.project, s.tool FROM turns t
                          JOIN sessions s ON s.id=t.session_id
                          WHERE s.automated=0 AND t.dup_of IS NULL AND LENGTH(t.prompt) BETWEEN 8 AND 4000
                          ORDER BY t.ts DESC""").fetchall()
    strong_out, pref_out, seen = [], [], set()
    for r in rows:
        raw = r["prompt"] or ""
        if _is_pasted_noise(raw):
            continue
        text = " ".join(raw.split())
        low = text.lower()
        if low in seen:
            continue
        m_strong = CUE.search(text)
        m_pref = None if m_strong else (PREFERENCE_CUE.search(text) if include_preferences else None)
        match = m_strong or m_pref
        if not match:
            continue
        snippet = _extract_window(text, match)
        if _is_pure_question(snippet if len(text) <= 340 else text[:300]):
            continue
        seen.add(low)
        entry = {
            "session": r["session_id"],
            "turn": r["idx"],
            "ts": r["ts"],
            "project": r["project"],
            "tool": r["tool"] or "claude",
            "signal": "strong" if m_strong else "preference",
            "text": snippet,
        }
        if m_strong:
            strong_out.append(entry)
        else:
            pref_out.append(entry)
    return (strong_out + pref_out)[:limit]


def rule_files(root=None):
    """The rules sessions already read: global CLAUDE.md, project CLAUDE.md files, memory indexes."""
    root = root or claude_dir()
    files = [os.path.join(root, "CLAUDE.md")]
    for base in config.get().project_roots:
        base = os.path.expanduser(base)
        files += sorted(glob.glob(os.path.join(base, "*", "CLAUDE.md")))
    files += sorted(glob.glob(os.path.join(root, "projects", "*", "memory", "MEMORY.md")))
    return [f for f in files if os.path.isfile(f)]


def existing_rules(files):
    parts, budget = [], RULES_CHARS
    for f in files:
        with open(f, encoding="utf-8", errors="replace") as fh:
            text = fh.read().strip()
        if not text:
            continue
        chunk = f"## {f}\n{text[:max(0, min(len(text), budget // 2 if len(files) > 1 else budget))]}"
        parts.append(chunk)
        budget -= len(chunk)
        if budget <= 0:
            break
    return "\n\n".join(parts) or "(none)"


SCHEMA_SQL = "CREATE TABLE IF NOT EXISTS rule_runs(input_hash TEXT PRIMARY KEY, created TEXT, result TEXT)"


def suggest(con, backend=None, refresh=False, root=None, log=print):
    cfg = config.get()
    backend = "openai" if backend == "local" else (backend or cfg.backend)
    if con.execute("PRAGMA user_version").fetchone()[0] == 0:
        con.execute(SCHEMA_SQL)
    cands = candidates(con)
    if not cands:
        return {"rules": [], "candidates": 0, "cached": False}
    files = rule_files(root)
    existing = existing_rules(files)
    listing = "\n".join(f"{n}. [{c['ts'][:10]} · {c['tool']} · {c['project']}] {c['text']}" for n, c in enumerate(cands, 1))
    system = (SYSTEM.format(user=cfg.user, min_times=MIN_TIMES, existing=existing, language=cfg.language)
              + f"\n\nRefer to {cfg.user} by name or as they/them; never assume pronouns.")
    key = hashlib.sha1(f"{system}\n{listing}\n{backend}".encode()).hexdigest()[:16]
    row = con.execute("SELECT result, created FROM rule_runs WHERE input_hash=?", (key,)).fetchone()
    if row and not refresh:
        result = json.loads(row["result"])
        cached = True
    elif backend in ("agent", "none"):
        return {"rules": [], "candidates": len(cands), "cached": False, "files": files}
    else:
        log(f"asking {backend} about {len(cands)} correction-like prompts against {len(files)} rules files")
        result = analyze.BACKENDS[backend](system, listing, schema=SCHEMA)
        con.execute("INSERT OR REPLACE INTO rule_runs VALUES (?,?,?)",
                    (key, dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), json.dumps(result)))
        con.commit()
        cached = False
    return {"rules": _checked(result.get("rules", []), cands, files), "candidates": len(cands), "cached": cached,
            "files": files}


def _checked(rules, cands, files):
    """Keep groups the prompts really support, with the evidence attached; uncovered rules first, most sessions first."""
    out = []
    known = set(files)
    for r in rules:
        members = [cands[n - 1] for n in dict.fromkeys(r.get("prompts") or []) if isinstance(n, int) and 1 <= n <= len(cands)]
        sessions = {m["session"] for m in members}
        if len(members) < MIN_TIMES or len(sessions) < MIN_SESSIONS:
            continue
        covered = r.get("covered_by")
        out.append({"rule": r["rule"], "scope": r.get("scope") or "global", "why": r.get("why") or "",
                    "covered_by": covered if covered in known else None,
                    "times": len(members), "sessions": len(sessions),
                    "first": min(m["ts"] for m in members)[:10], "last": max(m["ts"] for m in members)[:10],
                    "target": target_file(r.get("scope") or "global", members),
                    "examples": [{k: m[k] for k in ("ts", "project", "tool", "text", "session")}
                                 for m in sorted(members, key=lambda m: m["ts"], reverse=True)[:5]]})
    return sorted(out, key=lambda r: (r["covered_by"] is not None, -r["sessions"], -r["times"]))


def target_file(scope, members):
    """Where the rule would be read: the global CLAUDE.md, or the project's own CLAUDE.md when it is one project's."""
    if scope.startswith("project:"):
        name = scope.split(":", 1)[1].split("/")[0]
        for base in config.get().project_roots:
            folder = os.path.join(os.path.expanduser(base), name)
            if os.path.isdir(folder):
                return os.path.join(folder, "CLAUDE.md")
    if scope.startswith("tool:"):
        return None                         # another tool's own instructions file: kifu does not know where it is
    return os.path.join(claude_dir(), "CLAUDE.md")


def format_text(result):
    if not result["rules"]:
        return f"no repeated corrections found among {result['candidates']} correction-like prompts"
    out = []
    for r in result["rules"]:
        head = "already in " + r["covered_by"] if r["covered_by"] else "missing: add to " + (r["target"] or r["scope"])
        out.append(f"\n{r['rule']}\n  {r['times']} times in {r['sessions']} sessions, {r['first']} .. {r['last']} · {head}")
        out.append(f"  {r['why']}")
        for e in r["examples"][:3]:
            out.append(f"  - {e['ts'][:10]} {e['project']}: “{e['text'][:140]}”")
    missing = sum(1 for r in result["rules"] if not r["covered_by"])
    out.append(f"\n{missing} rule(s) not written down yet, {len(result['rules']) - missing} already covered"
               + (" (cached answer; --refresh asks again)" if result["cached"] else ""))
    return "\n".join(out)
