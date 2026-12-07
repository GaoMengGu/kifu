"""Lightweight Webhook push notifications (Feishu / WeCom / DingTalk / Telegram / Bark / Generic JSON)."""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
import urllib.error
import urllib.parse
import urllib.request

from .. import domain, knowledge, report

log = logging.getLogger("kifu")
_webhook_lock = threading.Lock()

VALID_PROVIDERS = ("auto", "feishu", "wecom", "dingtalk", "bark", "telegram", "generic")
_DEFAULT_WEBHOOK = {
    "enabled": False,
    "url": "",
    "provider": "auto",
    "last_sent": None,
    "last_status": None,
    "last_error": None,
    "updated": None,
}


def _now_iso() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def mask_url(url: str) -> str:
    s = (url or "").strip()
    if not s:
        return ""
    p = urllib.parse.urlsplit(s)
    if not p.scheme or not p.netloc:
        return "***"
    segs = [x for x in p.path.split("/") if x]
    masked_path = "/" + segs[0] + "/..." if len(segs) > 1 else ("/" + segs[0][:6] + "..." if segs else "")
    return f"{p.scheme}://{p.netloc}{masked_path}"


def _validate_url(url: str) -> str:
    s = (url or "").strip()
    if not s:
        return ""
    p = urllib.parse.urlsplit(s)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError("Webhook URL 必须以 http:// 或 https:// 开头且包含有效主机名")
    return s


def _load_raw(con) -> dict:
    row = con.execute("SELECT value, updated FROM settings WHERE key='webhook'").fetchone()
    cfg = dict(_DEFAULT_WEBHOOK)
    if row:
        try:
            saved = json.loads(row["value"] or "{}")
            if isinstance(saved, dict):
                cfg.update(saved)
        except ValueError:
            pass
        if row["updated"]:
            cfg["updated"] = row["updated"]
    return cfg


def load_webhook(con, *, mask: bool = True) -> dict:
    with _webhook_lock:
        cfg = _load_raw(con)
    if not mask:
        return cfg
    url = cfg.get("url") or ""
    return {
        "enabled": bool(cfg.get("enabled")),
        "provider": cfg.get("provider") or "auto",
        "url_configured": bool(url),
        "url_masked": mask_url(url),
        "last_sent": cfg.get("last_sent"),
        "last_status": cfg.get("last_status"),
        "last_error": cfg.get("last_error"),
        "updated": cfg.get("updated"),
    }


def update_webhook(
    con,
    *,
    enabled: bool,
    url: str | None = None,
    provider: str = "auto",
    clear_url: bool = False,
) -> dict:
    prov = (provider or "auto").strip().lower()
    if prov not in VALID_PROVIDERS:
        raise ValueError(f"unsupported webhook provider {provider!r}")
    with _webhook_lock:
        cfg = _load_raw(con)
        if clear_url:
            cfg["url"] = ""
        elif url is not None:
            cfg["url"] = _validate_url(url)
        cfg["enabled"] = bool(enabled)
        cfg["provider"] = prov
        now = _now_iso()
        cfg["updated"] = now
        con.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated) VALUES ('webhook', ?, ?)",
            (json.dumps(cfg, ensure_ascii=False), now),
        )
        con.commit()
    return load_webhook(con, mask=True)


def detect_provider(provider: str, url: str) -> str:
    p = (provider or "auto").strip().lower()
    if p != "auto":
        return p
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if "feishu.cn" in host or "larksuite.com" in host:
        return "feishu"
    if "qyapi.weixin.qq.com" in host:
        return "wecom"
    if "oapi.dingtalk.com" in host:
        return "dingtalk"
    if "api.day.app" in host:
        return "bark"
    if "api.telegram.org" in host:
        return "telegram"
    return "generic"


def format_payload(provider: str, url: str, title: str, body: str) -> tuple[str, dict]:
    kind = detect_provider(provider, url)
    if kind == "feishu":
        return kind, {"msg_type": "text", "content": {"text": f"{title}\n\n{body}"}}
    if kind == "wecom":
        return kind, {"msgtype": "markdown", "markdown": {"content": f"### {title}\n{body}"}}
    if kind == "dingtalk":
        return kind, {"msgtype": "markdown", "markdown": {"title": title, "text": f"### {title}\n{body}"}}
    if kind == "bark":
        return kind, {"title": title, "body": body}
    if kind == "telegram":
        return kind, {"text": f"{title}\n\n{body}"}
    return "generic", {"title": title, "text": body, "source": "kifu"}


def build_digest(con, *, trigger: str = "schedule", job_status: str = "done") -> dict:
    data = report.collect(con, habits_data={})
    open_ideas = [l for l in data["lines"] if domain.is_open_idea(l)]
    now_ts = data["stats"].get("now")
    quiet_ideas = [l for l in open_ideas if now_ts and report.quiet_days(l, now_ts) >= 7]
    open_promises = con.execute("SELECT COUNT(*) FROM notes WHERE kind='promise'").fetchone()[0]
    candidate_rules = len(knowledge.list_rules(con, status="candidate", check_paths=False))
    pending_sessions = data["stats"].get("pipeline", {}).get("sessions_pending_analyze", 0)

    tag = "测试推送" if trigger == "test" else ("定时整理完成" if job_status == "done" else f"定时任务状态：{job_status}")
    title = f"Kifu 摘要 · {tag}"
    lines = [
        f"- 待继续想法：{len(open_ideas)} 条（沉寂 ≥7 天：{len(quiet_ideas)} 条）",
        f"- 未兑现承诺：{open_promises} 条 · 待审批规则：{candidate_rules} 条 · 待提炼会话：{pending_sessions} 条",
    ]
    if open_ideas:
        lines.append("- Top 想法：" + " / ".join(l["title"][:32] for l in open_ideas[:3]))
    pub = (os.environ.get("KIFU_PUBLIC_URL") or "").strip().rstrip("/")
    if pub:
        lines.append(f"- 面板地址：{pub}")
    return {
        "title": title,
        "body": "\n".join(lines),
        "counts": {
            "open_ideas": len(open_ideas),
            "quiet_ideas": len(quiet_ideas),
            "open_promises": open_promises,
            "candidate_rules": candidate_rules,
            "pending_sessions": pending_sessions,
        },
    }


def _post_json(url: str, payload: dict, timeout: int = 10) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return getattr(resp, "status", 200), resp.read(512).decode("utf-8", errors="replace")


def send_digest(con, *, trigger: str = "schedule", job_status: str = "done", force: bool = False) -> dict:
    with _webhook_lock:
        cfg = _load_raw(con)
    url = (cfg.get("url") or "").strip()
    if not url:
        return {"sent": False, "skipped": True, "reason": "webhook_url_empty"}
    if not force and not cfg.get("enabled"):
        return {"sent": False, "skipped": True, "reason": "webhook_disabled"}

    digest = build_digest(con, trigger=trigger, job_status=job_status)
    kind, payload = format_payload(cfg.get("provider") or "auto", url, digest["title"], digest["body"])
    now = _now_iso()
    status_str = "ok"
    err_msg = None
    http_code = None
    try:
        http_code, _ = _post_json(url, payload, timeout=10)
    except urllib.error.HTTPError as exc:
        status_str = "error"
        http_code = exc.code
        err_msg = f"HTTP {exc.code}: {exc.read(200).decode('utf-8', errors='replace')}"
    except Exception as exc:
        status_str = "error"
        err_msg = f"{type(exc).__name__}: {exc}"

    with _webhook_lock:
        latest = _load_raw(con)
        latest["last_sent"] = now
        latest["last_status"] = status_str
        latest["last_error"] = err_msg
        latest["updated"] = now
        con.execute(
            "INSERT OR REPLACE INTO settings(key, value, updated) VALUES ('webhook', ?, ?)",
            (json.dumps(latest, ensure_ascii=False), now),
        )
        con.commit()

    return {
        "sent": status_str == "ok",
        "provider": kind,
        "status": status_str,
        "http_status": http_code,
        "error": err_msg,
        "digest": digest,
    }
