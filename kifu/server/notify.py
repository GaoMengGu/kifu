"""Lightweight Webhook push notifications (Feishu / WeCom / DingTalk / Telegram / Bark / Generic JSON).

Supports official HMAC-SHA256 signing for Feishu & DingTalk, chat_id for Telegram, clickable jump links
for Bark/Markdown channels, live digest preview, anti-spam quiet mode, and rolling push history.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .. import domain, knowledge, report

log = logging.getLogger("kifu")
_webhook_lock = threading.Lock()

VALID_PROVIDERS = ("auto", "feishu", "wecom", "dingtalk", "bark", "telegram", "generic")
DEFAULT_SECTIONS = {"ideas": True, "promises": True, "rules": True, "pending": True}
_DEFAULT_WEBHOOK = {
    "enabled": False,
    "url": "",
    "secret": "",
    "chat_id": "",
    "public_url": "",
    "provider": "auto",
    "only_when_actionable": False,
    "top_ideas": 3,
    "sections": dict(DEFAULT_SECTIONS),
    "last_sent": None,
    "last_status": None,
    "last_error": None,
    "history": [],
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


def _validate_url(url: str, label: str = "Webhook URL") -> str:
    s = (url or "").strip()
    if not s:
        return ""
    p = urllib.parse.urlsplit(s)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError(f"{label} 必须以 http:// 或 https:// 开头且包含有效主机名")
    return s


def _normalize_sections(raw) -> dict[str, bool]:
    out = dict(DEFAULT_SECTIONS)
    if isinstance(raw, dict):
        for k in DEFAULT_SECTIONS:
            if k in raw:
                out[k] = bool(raw[k])
    return out


def _load_raw(con) -> dict:
    row = con.execute("SELECT value, updated FROM settings WHERE key='webhook'").fetchone()
    cfg = dict(_DEFAULT_WEBHOOK)
    cfg["sections"] = dict(DEFAULT_SECTIONS)
    cfg["history"] = []
    if row:
        try:
            saved = json.loads(row["value"] or "{}")
            if isinstance(saved, dict):
                cfg.update(saved)
                cfg["sections"] = _normalize_sections(saved.get("sections"))
                if not isinstance(cfg.get("history"), list):
                    cfg["history"] = []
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
    secret = cfg.get("secret") or ""
    return {
        "enabled": bool(cfg.get("enabled")),
        "provider": cfg.get("provider") or "auto",
        "detected_provider": detect_provider(cfg.get("provider") or "auto", url) if url else (cfg.get("provider") or "auto"),
        "url_configured": bool(url),
        "url_masked": mask_url(url),
        "secret_configured": bool(secret),
        "chat_id": cfg.get("chat_id") or "",
        "public_url": cfg.get("public_url") or "",
        "only_when_actionable": bool(cfg.get("only_when_actionable", False)),
        "top_ideas": max(1, min(8, int(cfg.get("top_ideas") or 3))),
        "sections": _normalize_sections(cfg.get("sections")),
        "last_sent": cfg.get("last_sent"),
        "last_status": cfg.get("last_status"),
        "last_error": cfg.get("last_error"),
        "history": (cfg.get("history") or [])[:5],
        "updated": cfg.get("updated"),
    }


def update_webhook(
    con,
    *,
    enabled: bool,
    url: str | None = None,
    provider: str = "auto",
    clear_url: bool = False,
    secret: str | None = None,
    clear_secret: bool = False,
    chat_id: str | None = None,
    public_url: str | None = None,
    only_when_actionable: bool | None = None,
    top_ideas: int | None = None,
    sections: dict | None = None,
) -> dict:
    prov = (provider or "auto").strip().lower()
    if prov not in VALID_PROVIDERS:
        raise ValueError(f"unsupported webhook provider {provider!r}")
    with _webhook_lock:
        cfg = _load_raw(con)
        if clear_url:
            cfg["url"] = ""
        elif url is not None:
            cfg["url"] = _validate_url(url, "Webhook 地址")
        if clear_secret:
            cfg["secret"] = ""
        elif secret is not None:
            cfg["secret"] = secret.strip()
        if chat_id is not None:
            cfg["chat_id"] = chat_id.strip()
        if public_url is not None:
            cfg["public_url"] = _validate_url(public_url, "面板跳转地址").rstrip("/") if public_url.strip() else ""
        if only_when_actionable is not None:
            cfg["only_when_actionable"] = bool(only_when_actionable)
        if top_ideas is not None:
            cfg["top_ideas"] = max(1, min(8, int(top_ideas)))
        if sections is not None:
            cfg["sections"] = _normalize_sections(sections)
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


def _feishu_sign(secret: str, ts_sec: int) -> str:
    string_to_sign = f"{ts_sec}\n{secret}".encode()
    digest = hmac.new(string_to_sign, b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def _dingtalk_signed_url(url: str, secret: str, ts_ms: int) -> str:
    string_to_sign = f"{ts_ms}\n{secret}".encode()
    digest = hmac.new(secret.encode(), string_to_sign, digestmod=hashlib.sha256).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(digest).decode())
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}timestamp={ts_ms}&sign={sign}"


def format_payload(
    provider: str,
    url: str,
    title: str,
    body: str,
    *,
    secret: str = "",
    chat_id: str = "",
    jump_url: str = "",
    now_ts: float | None = None,
) -> tuple[str, dict]:
    """Build provider-specific payload (plus optional Feishu signature fields)."""
    kind = detect_provider(provider, url)
    ts_now = time.time() if now_ts is None else now_ts
    if kind == "feishu":
        payload: dict = {"msg_type": "text", "content": {"text": f"{title}\n\n{body}"}}
        if secret:
            ts_sec = int(ts_now)
            payload["timestamp"] = str(ts_sec)
            payload["sign"] = _feishu_sign(secret, ts_sec)
        return kind, payload
    if kind == "wecom":
        return kind, {"msgtype": "markdown", "markdown": {"content": f"### {title}\n{body}"}}
    if kind == "dingtalk":
        return kind, {"msgtype": "markdown", "markdown": {"title": title, "text": f"### {title}\n{body}"}}
    if kind == "bark":
        payload = {"title": title, "body": body, "group": "Kifu"}
        if jump_url:
            payload["url"] = jump_url
        return kind, payload
    if kind == "telegram":
        payload = {"text": f"{title}\n\n{body}", "link_preview_options": {"is_disabled": True}}
        if chat_id:
            payload["chat_id"] = chat_id
        return kind, payload
    return "generic", {"title": title, "text": body, "url": jump_url or None, "source": "kifu"}


def build_digest(
    con,
    *,
    trigger: str = "schedule",
    job_status: str = "done",
    sections: dict | None = None,
    top_ideas: int = 3,
    public_url: str = "",
) -> dict:
    sec = _normalize_sections(sections)
    limit = max(1, min(8, int(top_ideas or 3)))
    data = report.collect(con, habits_data={})
    open_ideas = [l for l in data["lines"] if domain.is_open_idea(l)]
    now_ts = data["stats"].get("now")
    quiet_ideas = [l for l in open_ideas if now_ts and report.quiet_days(l, now_ts) >= 7]
    open_promises = con.execute("SELECT COUNT(*) FROM notes WHERE kind='promise'").fetchone()[0]
    candidate_rules = len(knowledge.list_rules(con, status="candidate", check_paths=False))
    pending_sessions = data["stats"].get("pipeline", {}).get("sessions_pending_analyze", 0)

    tag = (
        "测试推送"
        if trigger == "test"
        else ("预览" if trigger == "preview" else ("定时整理完成" if job_status == "done" else f"定时任务：{job_status}"))
    )
    title = f"Kifu 摘要 · {tag}"
    lines: list[str] = []
    if sec["ideas"]:
        lines.append(f"- 待继续想法：{len(open_ideas)} 条（沉寂 ≥7 天：{len(quiet_ideas)} 条）")
    summary_parts: list[str] = []
    if sec["promises"]:
        summary_parts.append(f"未兑现承诺 {open_promises} 条")
    if sec["rules"]:
        summary_parts.append(f"待审批规则 {candidate_rules} 条")
    if sec["pending"]:
        summary_parts.append(f"待提炼会话 {pending_sessions} 条")
    if summary_parts:
        lines.append("- " + " · ".join(summary_parts))
    if sec["ideas"] and open_ideas:
        lines.append("- 优先捡起：")
        for idx, idea in enumerate(open_ideas[:limit], 1):
            qd = report.quiet_days(idea, now_ts) if now_ts else 0
            proj = f"[{idea['project']}] " if idea.get("project") and idea["project"] != "?" else ""
            lines.append(f"  {idx}. {proj}{idea['title'][:42]}（沉寂 {qd} 天）")
    jump = (public_url or os.environ.get("KIFU_PUBLIC_URL") or "").strip().rstrip("/")
    if jump:
        lines.append(f"- 打开看板：{jump}")
    if not lines:
        lines.append("- 当前无启用中的摘要板块")

    actionable = bool(
        (sec["ideas"] and open_ideas)
        or (sec["promises"] and open_promises)
        or (sec["rules"] and candidate_rules)
        or (sec["pending"] and pending_sessions)
    )
    return {
        "title": title,
        "body": "\n".join(lines),
        "jump_url": jump,
        "actionable": actionable,
        "counts": {
            "open_ideas": len(open_ideas),
            "quiet_ideas": len(quiet_ideas),
            "open_promises": open_promises,
            "candidate_rules": candidate_rules,
            "pending_sessions": pending_sessions,
        },
    }


def preview_digest(con, *, overrides: dict | None = None) -> dict:
    with _webhook_lock:
        cfg = _load_raw(con)
    ov = overrides or {}
    provider = ov.get("provider") or cfg.get("provider") or "auto"
    url = (ov.get("url") if ov.get("url") is not None else cfg.get("url")) or ""
    chat_id = (ov.get("chat_id") if ov.get("chat_id") is not None else cfg.get("chat_id")) or ""
    public_url = (ov.get("public_url") if ov.get("public_url") is not None else cfg.get("public_url")) or ""
    sections = ov.get("sections") if ov.get("sections") is not None else cfg.get("sections")
    top_ideas = ov.get("top_ideas") if ov.get("top_ideas") is not None else cfg.get("top_ideas", 3)

    digest = build_digest(
        con,
        trigger="preview",
        sections=sections,
        top_ideas=top_ideas,
        public_url=public_url,
    )
    kind, payload = format_payload(
        provider,
        url,
        digest["title"],
        digest["body"],
        chat_id=chat_id,
        jump_url=digest["jump_url"],
    )
    return {
        "provider": kind,
        "digest": digest,
        "payload": payload,
    }


def check_vendor_response(kind: str, raw_body: str) -> str | None:
    """Validate vendor JSON status fields because Feishu/WeCom/DingTalk return HTTP 200 even on auth/sign errors."""
    text = (raw_body or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if kind == "feishu":
        code = data.get("code")
        if code is None:
            code = data.get("StatusCode")
        if code is not None and int(code) != 0:
            return f"Feishu error {code}: {data.get('msg') or data.get('StatusMessage') or 'unknown'}"
    elif kind in ("wecom", "dingtalk"):
        errcode = data.get("errcode")
        if errcode is not None and int(errcode) != 0:
            return f"{kind} error {errcode}: {data.get('errmsg') or 'unknown'}"
    elif kind == "telegram":
        if data.get("ok") is False:
            return f"Telegram error: {data.get('description') or 'unknown'}"
    elif kind == "bark":
        code = data.get("code")
        if code is not None and int(code) != 200:
            return f"Bark error {code}: {data.get('message') or 'unknown'}"
    return None


def _normalize_target_url(kind: str, url: str, secret: str, now_ts: float) -> str:
    if kind == "dingtalk" and secret:
        return _dingtalk_signed_url(url, secret, int(now_ts * 1000))
    if kind == "bark":
        return url.rstrip("/")
    return url


def _post_json(url: str, payload: dict, timeout: int = 10) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return getattr(resp, "status", 200), resp.read(1024).decode("utf-8", errors="replace")


def send_digest(con, *, trigger: str = "schedule", job_status: str = "done", force: bool = False) -> dict:
    with _webhook_lock:
        cfg = _load_raw(con)
    url = (cfg.get("url") or "").strip()
    if not url:
        return {"sent": False, "skipped": True, "reason": "webhook_url_empty"}
    if not force and not cfg.get("enabled"):
        return {"sent": False, "skipped": True, "reason": "webhook_disabled"}

    digest = build_digest(
        con,
        trigger=trigger,
        job_status=job_status,
        sections=cfg.get("sections"),
        top_ideas=cfg.get("top_ideas", 3),
        public_url=cfg.get("public_url") or "",
    )
    if not force and cfg.get("only_when_actionable") and not digest["actionable"]:
        return {"sent": False, "skipped": True, "reason": "nothing_actionable"}

    secret = cfg.get("secret") or ""
    chat_id = cfg.get("chat_id") or ""
    now_ts = time.time()
    kind, payload = format_payload(
        cfg.get("provider") or "auto",
        url,
        digest["title"],
        digest["body"],
        secret=secret,
        chat_id=chat_id,
        jump_url=digest["jump_url"],
        now_ts=now_ts,
    )
    if kind == "telegram" and not chat_id:
        return {"sent": False, "skipped": False, "provider": kind, "status": "error", "error": "Telegram 通道需要填写 chat_id"}

    target_url = _normalize_target_url(kind, url, secret, now_ts)
    now = _now_iso()
    status_str = "ok"
    err_msg = None
    http_code = None
    try:
        http_code, resp_body = _post_json(target_url, payload, timeout=10)
        vendor_err = check_vendor_response(kind, resp_body)
        if vendor_err:
            status_str = "error"
            err_msg = vendor_err
    except urllib.error.HTTPError as exc:
        status_str = "error"
        http_code = exc.code
        err_msg = f"HTTP {exc.code}: {exc.read(200).decode('utf-8', errors='replace')}"
    except Exception as exc:
        status_str = "error"
        err_msg = f"{type(exc).__name__}: {exc}"

    hist_entry = {
        "at": now,
        "trigger": trigger,
        "provider": kind,
        "status": status_str,
        "http_status": http_code,
        "error": err_msg,
    }
    with _webhook_lock:
        latest = _load_raw(con)
        latest["last_sent"] = now
        latest["last_status"] = status_str
        latest["last_error"] = err_msg
        latest["history"] = [hist_entry, *(latest.get("history") or [])][:5]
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
