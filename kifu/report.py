"""Stage 5: the data behind the web app, and a static self-contained export of it."""
import datetime as dt
import hashlib
import json
import os
import shlex
import socket

from . import analyze, config, habits, notes, verify
from .extract import area_of, is_project
from .link import thread_key

WEB_DIR = os.path.join(os.path.dirname(__file__), "web")
JS_DIR = os.path.join(WEB_DIR, "js")
JS_MODULES = (
    "00-core.js",
    "01-api.js",
    "02-format.js",
    "03-aji.js",
    "04-timeline.js",
    "05-sessions.js",
    "06-habits.js",
    "06b-rules.js",
    "07-drawer.js",
    "08-modals-settings.js",
    "09-jobs-boot.js",
)


def _session_pipeline(s, move_stats, analyzed_map, thread_stats, sess_marks=None):
    sid = s["id"]
    n_moves, n_emb = move_stats.get(sid, (0, 0))
    embed_state = "done" if (n_moves > 0 and n_emb >= n_moves) else ("partial" if n_emb > 0 else "pending")

    ana = analyzed_map.get(sid)
    digest = s["digest_hash"] or ""
    if not ana:
        analyze_state, analyzer = "pending", None
    else:
        analyzer = ana["backend"] or ""
        base_backend = analyzer.split(":", 1)[0]
        up_to_date = (
            (analyzer.startswith("agent:") and ana["digest_hash"] == f"agent:{digest}")
            or (base_backend and ana["digest_hash"] == analyze.cache_key(digest, base_backend))
        )
        if analyzer.endswith(":refused") and up_to_date:
            analyze_state = "refused"
        elif up_to_date:
            analyze_state = "done"
        else:
            analyze_state = "stale"

    n_threads, n_linked = thread_stats.get(sid, (0, 0))
    if n_threads > 0:
        link_state = "linked" if n_linked >= n_threads else "pending"
    elif analyze_state in ("done", "refused"):
        link_state = "none"
    else:
        link_state = "pending"

    mark = (sess_marks or {}).get(sid)
    if mark and mark.get("state") == "archived":
        stage = "archived"
    elif analyze_state == "refused":
        stage = "refused"
    elif analyze_state in ("pending", "stale"):
        stage = "pending_analyze" if embed_state == "done" else "pending_embed"
    elif n_threads > 0 and n_linked >= n_threads:
        stage = "linked"
    elif n_threads > 0:
        stage = "pending_link"
    else:
        stage = "no_threads"

    return {
        "synced": True,
        "moves": n_moves,
        "embedded": n_emb,
        "embed_state": embed_state,
        "analyze_state": analyze_state,
        "analyzer": analyzer,
        "threads": n_threads,
        "linked_threads": n_linked,
        "link_state": link_state,
        "stage": stage,
    }


def collect(con, habits_data=None):
    # A source without ssh is read from this machine, so its sessions resume here.
    local_hosts = {src.host for src in config.get().source_list() if not src.ssh} or {socket.gethostname()}
    proj_rows = {r["name"]: dict(r) for r in con.execute("SELECT * FROM projects")}
    sess_proj_ov = {r["session_id"]: r["project"] for r in con.execute("SELECT session_id, project FROM session_projects")}
    sess_marks = {r["session_id"]: dict(r) for r in con.execute("SELECT session_id, state, note, updated FROM session_marks")}
    move_stats = {
        r["session_id"]: (r["n_moves"], r["n_emb"])
        for r in con.execute("""SELECT m.session_id, COUNT(*) n_moves, COUNT(v.text_hash) n_emb
                                FROM moves m LEFT JOIN vectors v ON v.text_hash=m.text_hash
                                GROUP BY m.session_id""")
    }
    analyzed_map = {r["session_id"]: r for r in con.execute("SELECT * FROM analyzed")}
    thread_stats = {
        r["session_id"]: (r["n_threads"], r["n_linked"] or 0)
        for r in con.execute("""SELECT session_id, COUNT(*) n_threads,
                                SUM(CASE WHEN line_id IS NOT NULL THEN 1 ELSE 0 END) n_linked
                                FROM threads GROUP BY session_id""")
    }

    sess = []
    for s in con.execute("SELECT * FROM sessions WHERE automated=0 ORDER BY started"):
        override = sess_proj_ov.get(s["id"])
        proj = override or s["project"]
        smark = sess_marks.get(s["id"])
        sess.append({"id": s["id"], "project": proj, "area": area_of(proj),
                     "auto_project": s["project"] if override else None,
                     "mark": smark if (smark and smark.get("state")) else None,
                     "cwd": s["cwd"], "host": s["host"] or "",
                     "local": not s["host"] or s["host"] in local_hosts,
                     "tool": s["tool"] or "claude",
                     "title": s["title"] or s["ai_title"] or "", "started": s["started"], "ended": s["ended"],
                     "turns": s["n_turns"],
                     "pipeline": _session_pipeline(s, move_stats, analyzed_map, thread_stats, sess_marks)})
    for s in sess:
        s["resume"] = resume_command(s)
    by_id = {s["id"]: s for s in sess}
    turn_cost = _turn_costs(con)
    threads = con.execute("SELECT * FROM threads ORDER BY first_ts").fetchall()
    by_line = {}
    for t in threads:
        by_line.setdefault(t["line_id"], []).append(t)
    share = _turn_shares(by_line)
    marks = {m["anchor"]: dict(m) for m in con.execute("SELECT anchor, state, note, updated, title, project FROM marks")}
    checks = {c["anchor"]: c for c in con.execute("SELECT * FROM checks")}
    lines = []
    for l in con.execute("SELECT * FROM lines ORDER BY score DESC, last_ts DESC"):
        members = by_line.get(l["id"], [])
        m = marks.get(l["anchor"]) or {}
        custom_project = m.get("project")
        if custom_project:
            line_project = custom_project
            line_areas = [area_of(custom_project)]
        else:
            # Respect session-level project override when all member sessions were reassigned.
            member_areas = sorted({by_id[t["session_id"]]["area"] for t in members if t["session_id"] in by_id})
            latest_sess = by_id.get(members[-1]["session_id"]) if members else None
            line_project = latest_sess["project"] if (latest_sess and latest_sess.get("auto_project")) else l["project"]
            line_areas = member_areas or json.loads(l["areas"] or "[]")
        primary_area = next((a for a in line_areas if a in proj_rows or is_project(a)), line_areas[0] if line_areas else "")
        is_archived = bool(proj_rows.get(primary_area, {}).get("archived"))
        lines.append({
            "id": l["id"], "anchor": l["anchor"],
            "mark": marks[l["anchor"]] if m.get("state") else None,
            "title": m.get("title") or l["title"],
            "analyzed_title": l["title"] if m.get("title") else None,
            "check": verify.summarize(checks.get(l["anchor"]), json.loads(l["loose_ends"] or "[]")),
            "summary": l["summary"], "status": l["status"],
            "project": line_project,
            "analyzed_project": l["project"] if custom_project else None,
            "areas": line_areas, "archived": is_archived,
            "first": l["first_ts"], "last": l["last_ts"],
            "n_sessions": l["n_sessions"], "score": l["score"], "verdict": l["verdict"] or "",
            "loose": json.loads(l["loose_ends"] or "[]"), "next": l["next_step"] or "",
            "kinds": sorted({t["kind"] for t in members}),
            "tools": sorted({by_id[t["session_id"]]["tool"] for t in members if t["session_id"] in by_id}),
            "hosts": sorted({by_id[t["session_id"]]["host"] for t in members if t["session_id"] in by_id and by_id[t["session_id"]]["host"]}),
            "journey": journey(members, by_id),
            "effort": effort(members, turn_cost, share),
            "threads": [{"session": t["session_id"], "title": t["title"], "status": t["status"], "kind": t["kind"],
                         "first": t["first_ts"], "last": t["last_ts"], "quote": t["quote"],
                         "first_turn": t["first_turn"], "last_turn": t["last_turn"],
                         "loose": json.loads(t["loose_ends"] or "[]"), "key": thread_key(t),
                         "project": by_id[t["session_id"]]["project"] if t["session_id"] in by_id else "",
                         "resume": by_id[t["session_id"]]["resume"] if t["session_id"] in by_id else None}
                        for t in members],
        })
    notes.for_lines(con, lines)
    calibrate(lines)
    for line in lines:
        # Every loose end looks settled by later commits: probably done outside the sessions.
        if line["check"] and line["check"]["likely_done"] and line["score"] > 0:
            line["score"] = round(line["score"] * verify.LIKELY_DONE_FACTOR, 2)
    lines.sort(key=lambda l: l["last"], reverse=True)           # among equal scores, most recent first
    lines.sort(key=lambda l: l["score"], reverse=True)

    # Single-pass O(S + L) project directory aggregation (custom + discovered from sessions & lines).
    proj_names = set(proj_rows)
    sess_counts: dict[str, int] = {}
    other_areas: set[str] = set()
    for s in sess:
        a = s["area"]
        sess_counts[a] = sess_counts.get(a, 0) + 1
        if is_project(a):
            proj_names.add(a)
        elif a:
            other_areas.add(a)
    line_total_counts: dict[str, int] = {}
    line_open_counts: dict[str, int] = {}
    for l in lines:
        is_open = l["score"] > 0 and not l["mark"]
        for a in l["areas"]:
            line_total_counts[a] = line_total_counts.get(a, 0) + 1
            if is_open:
                line_open_counts[a] = line_open_counts.get(a, 0) + 1
            if is_project(a):
                proj_names.add(a)
            elif a:
                other_areas.add(a)
    projects = []
    for name in sorted(proj_names):
        pr = proj_rows.get(name)
        projects.append({
            "name": name,
            "archived": bool(pr and pr["archived"]),
            "note": (pr or {}).get("note") or "",
            "custom": pr is not None,
            "sessions": sess_counts.get(name, 0),
            "open_ideas": line_open_counts.get(name, 0),
            "total_ideas": line_total_counts.get(name, 0),
        })
    projects.sort(key=lambda p: (p["archived"], -p["open_ideas"], -p["sessions"], p["name"]))

    # Pipeline summary across all non-automated sessions.
    latest_mtime = con.execute("SELECT MAX(mtime) FROM files").fetchone()[0]
    latest_sync = (dt.datetime.fromtimestamp(latest_mtime, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                   if latest_mtime else None)
    pipeline = {
        "sessions_total": len(sess),
        "sessions_embedded": sum(1 for s in sess if s["pipeline"]["embed_state"] == "done"),
        "sessions_analyzed": sum(1 for s in sess if s["pipeline"]["analyze_state"] in ("done", "refused")),
        "sessions_pending_analyze": sum(1 for s in sess if s["pipeline"]["stage"] in ("pending_analyze", "pending_embed")),
        "sessions_linked": sum(1 for s in sess if s["pipeline"]["stage"] == "linked"),
        "sessions_pending_link": sum(1 for s in sess if s["pipeline"]["stage"] == "pending_link"),
        "sessions_no_threads": sum(1 for s in sess if s["pipeline"]["stage"] == "no_threads"),
        "sessions_archived": sum(1 for s in sess if s["pipeline"]["stage"] == "archived"),
        "threads_pending_link": sum(1 for t in threads if t["line_id"] is None),
        "latest_sync": latest_sync,
    }

    archived_set = {p["name"] for p in projects if p["archived"]}
    known_proj_set = {p["name"] for p in projects}
    active_areas = sorted(
        ({a for l in lines if l["score"] > 0 for a in l["areas"] if is_project(a)}
         | {p["name"] for p in projects if not p["archived"]})
        - archived_set
    )
    other_areas = sorted(other_areas - set(active_areas) - archived_set)
    unassigned_ideas = sum(1 for l in lines if not any(a in known_proj_set for a in l["areas"]))
    unassigned_sessions = sum(1 for s in sess if s["area"] not in known_proj_set)
    now_ended = con.execute("SELECT MAX(ended) FROM sessions").fetchone()[0]
    stats = {
        "sessions": len(sess),
        "turns": sum(s["turns"] for s in sess),
        "threads": len(threads),
        "lines": len(lines),
        "open": sum(1 for l in lines if l["score"] > 0 and not l["mark"] and not l["archived"]),
        "loose": sum(len(l["loose"]) for l in lines if l["score"] > 0 and not l["mark"] and not l["archived"]),
        "marked": sum(1 for l in lines if l["mark"]),
        "areas": active_areas,
        "archived_areas": sorted(p["name"] for p in projects if p["archived"]),
        "other_areas": other_areas,
        "unassigned_ideas": unassigned_ideas,
        "unassigned_sessions": unassigned_sessions,
        "tools": sorted({t for l in lines if l["score"] > 0 for t in l["tools"]}),
        "hosts": sorted({s["host"] for s in sess if s["host"]}),
        "handoffs": handoffs(lines),
        "effort": effort_by_outcome(lines, now_ended),
        "now": now_ended,
        "timezone": config.get().timezone or "",
        "pipeline": pipeline,
    }
    return {"lines": lines, "sessions": sess, "projects": projects, "stats": stats,
            "habits": habits_data if habits_data is not None else habits.compute(con)}


def journey(members, by_id):
    """The tools an idea went through, in order: consecutive sessions in the same tool are one step.
    Empty when the idea stayed in one tool."""
    steps = []
    for t in members:
        s = by_id.get(t["session_id"])
        if not s:
            continue
        if steps and steps[-1]["tool"] == s["tool"]:
            steps[-1]["until"] = max(steps[-1]["until"], t["last_ts"] or t["first_ts"])
            steps[-1]["sessions"].add(s["id"])
        else:
            steps.append({"tool": s["tool"], "from": t["first_ts"], "until": t["last_ts"] or t["first_ts"],
                          "sessions": {s["id"]}})
    if len(steps) < 2:
        return []
    return [{**step, "sessions": len(step["sessions"])} for step in steps]


def _minutes(a, b):
    try:
        x = dt.datetime.fromisoformat(a.replace("Z", "+00:00"))
        y = dt.datetime.fromisoformat(b.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return 0.0
    return max(0.0, (y - x).total_seconds() / 60)


def _turn_costs(con):
    """{(session, turn): (active minutes, tokens in, out, cache reads)} for sessions a person typed in."""
    return {(t["session_id"], t["idx"]): (_minutes(t["ts"], t["ended"]), t["tokens_in"] or 0, t["tokens_out"] or 0,
                                          t["tokens_cache"] or 0)
            for t in con.execute("""SELECT t.session_id, t.idx, t.ts, t.ended, t.tokens_in, t.tokens_out, t.tokens_cache
                                    FROM turns t JOIN sessions s ON s.id=t.session_id
                                    WHERE s.automated=0 AND t.dup_of IS NULL""")}


def _covered(members):
    return {(t["session_id"], i) for t in members if t["first_turn"] is not None
            for i in range(t["first_turn"], (t["last_turn"] if t["last_turn"] is not None else t["first_turn"]) + 1)}


def _turn_shares(by_line):
    """How many ideas each turn belongs to: a turn serving three ideas gives each a third of its time and tokens,
    so the ideas' effort adds up to the effort spent."""
    counts = {}
    for line_id, members in by_line.items():
        if line_id is None:
            continue
        for key in _covered(members):
            counts[key] = counts.get(key, 0) + 1
    return counts


def effort(members, turn_cost, share=None):
    """Active minutes and tokens of the turns an idea's threads cover, each turn split evenly among the ideas it
    belongs to. Tokens are known for Claude Code sessions only."""
    minutes = tin = tout = tcache = 0.0
    n = 0
    for key in _covered(members):
        if key not in turn_cost:
            continue
        part = 1 / max(1, (share or {}).get(key, 1))
        m, i, o, c = turn_cost[key]
        minutes, tin, tout, tcache, n = minutes + m * part, tin + i * part, tout + o * part, tcache + c * part, n + 1
    return {"minutes": round(minutes), "tokens_in": round(tin), "tokens_out": round(tout), "tokens_cache": round(tcache),
            "turns": n}


QUIET_OPEN_DAYS = 30


def outcome(line, now):
    mark = (line["mark"] or {}).get("state")
    if mark == "done" or line["status"] == "shipped":
        return "shipped or done"
    if mark == "dismissed" or line["status"] == "dropped":
        return "dropped or dismissed"
    if line["status"] == "answered":
        return "answered"
    if mark == "parked" or line["status"] == "parked" or (now and quiet_days(line, now) > QUIET_OPEN_DAYS):
        return "parked or gone quiet"
    return "still open"


def effort_by_outcome(lines, now):
    """Where the time went: hours and tokens by what became of the ideas, and the costliest ideas never finished."""
    buckets = {}
    for l in lines:
        e = l["effort"]
        b = buckets.setdefault(outcome(l, now), {"outcome": outcome(l, now), "ideas": 0, "minutes": 0, "tokens_out": 0,
                                                 "tokens_in": 0, "tokens_cache": 0})
        b["ideas"] += 1
        for k in ("minutes", "tokens_out", "tokens_in", "tokens_cache"):
            b[k] += e[k]
    unfinished = [l for l in lines if outcome(l, now) in ("dropped or dismissed", "parked or gone quiet")]
    sunk = sorted(unfinished, key=lambda l: -l["effort"]["minutes"])[:10]
    order = ["shipped or done", "answered", "still open", "parked or gone quiet", "dropped or dismissed"]
    return {"by_outcome": sorted(buckets.values(), key=lambda b: order.index(b["outcome"])),
            "unfinished": [{"anchor": l["anchor"], "title": l["title"], "status": l["status"], "last": l["last"],
                            "outcome": outcome(l, now), **l["effort"]} for l in sunk if l["effort"]["minutes"]]}


def handoffs(lines):
    """How often an idea moved from one tool to the next (a chat to a coding agent, one agent to another), and
    what became of those ideas."""
    pairs = {}
    for l in lines:
        seen = set()
        for a, b in zip(l["journey"], l["journey"][1:]):
            key = (a["tool"], b["tool"])
            if key in seen:
                continue
            seen.add(key)
            p = pairs.setdefault(key, {"from": a["tool"], "to": b["tool"], "ideas": 0, "shipped": 0, "open": 0,
                                       "examples": []})
            p["ideas"] += 1
            p["shipped"] += l["status"] == "shipped" or (l["mark"] or {}).get("state") == "done"
            p["open"] += l["score"] > 0 and not l["mark"]
            p["examples"].append({"anchor": l["anchor"], "title": l["title"], "last": l["last"], "at": b["from"]})
    for p in pairs.values():
        p["examples"] = sorted(p["examples"], key=lambda e: e["at"], reverse=True)[:5]
    return sorted(pairs.values(), key=lambda p: p["ideas"], reverse=True)


CALIBRATE_AFTER = 10       # marks before the user's own verdicts start to shift scores
PRIOR_DISMISSED = 0.25     # what a dismissal rate is assumed to be before there is evidence
PRIOR_WEIGHT = 4


def calibrate(lines):
    """Learn from marks: ideas of a kind or project the user keeps dismissing score lower, ones they finish higher.

    Each kind and each project gets a dismissal rate, smoothed toward a prior so two dismissals do not bury a
    whole category. The factor stays within [0.5, 1.2], applies to open unmarked ideas, and says why.
    """
    marked = [l for l in lines if l["mark"] and l["mark"].get("state") in ("done", "dismissed")]
    if len(marked) < CALIBRATE_AFTER:
        return
    stats = {}
    for l in marked:
        dismissed = l["mark"]["state"] == "dismissed"
        for dim, value in (("kind", l["kinds"][0] if l["kinds"] else "?"), ("project", l["areas"][0] if l["areas"] else "?")):
            n, d = stats.get((dim, value), (0, 0))
            stats[(dim, value)] = (n + 1, d + dismissed)
    for l in lines:
        if l["mark"] or l["score"] <= 0:
            continue
        factor, reasons = 1.0, []
        for dim, value in (("kind", l["kinds"][0] if l["kinds"] else "?"), ("project", l["areas"][0] if l["areas"] else "?")):
            n, d = stats.get((dim, value), (0, 0))
            if n < 3:
                continue
            rate = (d + PRIOR_DISMISSED * PRIOR_WEIGHT) / (n + PRIOR_WEIGHT)
            f = 1 - (rate - PRIOR_DISMISSED) * 0.8
            factor *= f
            if abs(f - 1) >= 0.05:
                what = f"{value} ideas" if dim == "project" else f"{value}s" if not value.endswith("s") else value
                reasons.append(f"you dismissed {d} of {n} marked {what}")
        factor = max(0.5, min(1.2, factor))
        if abs(factor - 1) >= 0.05:
            l["score"] = round(l["score"] * factor, 2)
            l["calibration"] = {"factor": round(factor, 2), "reason": "; ".join(reasons)}


def resume_command(session):
    """How to reopen a session in the tool it came from: locally, or through ssh on the machine it ran on."""
    from . import agents
    cmd = agents.resume_command(session)
    if not cmd:
        return None
    return cmd if session["local"] else f"ssh -t {shlex.quote(str(session['host']))} {shlex.quote(cmd)}"


def quiet_days(line, now):
    a = dt.datetime.fromisoformat(line["last"].replace("Z", "+00:00"))
    b = dt.datetime.fromisoformat(now.replace("Z", "+00:00"))
    return max(0, (b - a).days)


def compact(line, data, sessions_by_id=None):
    """An idea in a few hundred bytes: what an agent tool or a notification needs."""
    sessions = sessions_by_id if sessions_by_id is not None else {s["id"]: s for s in data["sessions"]}
    latest = sessions.get(line["threads"][-1]["session"]) if line["threads"] else None
    return {"anchor": line["anchor"], "title": line["title"], "status": line["status"], "project": line["project"],
            "tools": line["tools"], "kinds": line["kinds"],
            "journey": " → ".join(step["tool"] for step in line["journey"]) or None,
            "effort": {k: line["effort"][k] for k in ("minutes", "tokens_out", "tokens_in", "tokens_cache")},
            "decisions": [{k: d[k] for k in ("text", "because")} for d in line["decisions"][-3:]],
            "open_promises": [p["text"] for p in line["promises"] if p.get("open")][:3],
            "areas": line["areas"], "first": line["first"][:10], "last": line["last"][:10],
            "quiet_days": quiet_days(line, data["stats"]["now"]), "sessions": line["n_sessions"],
            "score": line["score"], "open": line["score"] > 0 and not line["mark"],
            "mark": (line["mark"] or {}).get("state"), "verdict": line["verdict"], "next": line["next"],
            "loose_ends": line["loose"][:3], "more_loose_ends": max(0, len(line["loose"]) - 3),
            "quote": line["threads"][0]["quote"] if line["threads"] else "",
            "resume": resume_command(latest) if latest else None,
            "activity": _activity(line["check"])}


def _activity(check):
    """None when git could not look (no repository, host unreachable): silence, not "no commits"."""
    if not check or (check["error"] and not check["commits_since"]):
        return None
    return {k: check[k] for k in ("commits_since", "commits_capped", "latest_commit", "settled", "likely_done", "note",
                                  "missing_files")}


def web_asset_files() -> list[str]:
    """Return all web template/CSS/JS source file paths in deterministic order."""
    return [
        os.path.join(WEB_DIR, "index.html"),
        os.path.join(WEB_DIR, "styles.css"),
        *[os.path.join(JS_DIR, name) for name in JS_MODULES],
    ]


def assemble_css() -> str:
    with open(os.path.join(WEB_DIR, "styles.css"), encoding="utf-8") as fh:
        return fh.read()


def assemble_js() -> str:
    """Concatenate ordered zero-build JS modules inside one top-level async IIFE."""
    parts = ["(async () => {"]
    for name in JS_MODULES:
        with open(os.path.join(JS_DIR, name), encoding="utf-8") as fh:
            parts.append(f"/* ==== {name} ==== */\n{fh.read().rstrip()}")
    parts.append("})();\n")
    return "\n\n".join(parts)


def web_assets() -> dict[str, str]:
    """Assemble CSS/JS bundles and compute short SHA-256 content fingerprints."""
    css = assemble_css()
    js = assemble_js()
    return {
        "css": css,
        "css_hash": hashlib.sha256(css.encode("utf-8")).hexdigest()[:12],
        "js": js,
        "js_hash": hashlib.sha256(js.encode("utf-8")).hexdigest()[:12],
    }


def render_html(
    data_json: str | None = None,
    *,
    external_assets: tuple[str, str] | None = None,
) -> str:
    """Assemble the web UI HTML.

    - Live server mode (`external_assets=(css_href, js_src)`): links fingerprinted
      `/assets/*` files so HTML stays ~11KB and satisfies strict `script-src 'self'` CSP.
    - Offline export mode (`data_json` provided or `external_assets=None`): inlines CSS
      and assembled JS into a standalone single-file HTML document.
    """
    with open(os.path.join(WEB_DIR, "index.html"), encoding="utf-8") as fh:
        html = fh.read()
    if external_assets is not None and data_json is None:
        css_href, js_src = external_assets
        html = html.replace("<style>\n/*__KIFU_CSS__*/\n</style>", f'<link rel="stylesheet" href="{css_href}">', 1)
        html = html.replace("<script>\n/*__KIFU_JS__*/\n</script>", f'<script src="{js_src}" defer></script>', 1)
        return html
    html = html.replace("/*__KIFU_CSS__*/", assemble_css(), 1)
    html = html.replace("/*__KIFU_JS__*/", assemble_js(), 1)
    if data_json is not None:
        safe_json = data_json.replace("</", "<\\/")
        html = html.replace("/*__KIFU_DATA__*/null", safe_json, 1)
    return html


def render(con, out_path):
    data = json.dumps(collect(con), ensure_ascii=False)
    html = render_html(data)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(html)
    return out_path
