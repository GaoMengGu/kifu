(async () => {
let DATA = /*__KIFU_DATA__*/null;
const LIVE = !DATA;

const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const days = (a, b) => Math.max(0, Math.round((new Date(b) - new Date(a)) / 864e5));
const MINOR = new Set(["question", "chore", "personal"]);
const LABELS = {
  shipped: "已交付", started: "已开始", proposed: "已提出", parked: "暂缓", dropped: "已放弃", answered: "已回答",
  done: "已完成", dismissed: "已忽略", quiet: "已沉寂", open: "待继续",
  "go on": "继续确认", "answered later": "稍后回答", "switched topic": "切换话题", "session ended": "会话结束",
  pull: "同步", scan: "扫描", embed: "向量化", analyze: "分析", link: "汇总", run: "分析", sync_link: "同步并汇总",
  running: "运行中", failed: "失败", queued: "等待中", skipped: "已跳过", cancelled: "已取消", cancelling: "正在取消",
  linked: "已汇总", pending_link: "待汇总", pending_analyze: "待提炼", pending_embed: "待向量化",
  no_threads: "已提炼·无线索", refused: "已拒答", archived: "已归档",
  "shipped or done": "已交付 / 完成", "dropped or dismissed": "已放弃 / 忽略",
  "parked or gone quiet": "暂缓 / 沉寂", "still open": "仍待继续",
};
const label = v => esc(LABELS[v] || v);

// ---- Configured Timezone Formatters (e.g. Asia/Shanghai) ----
let APP_TZ = "";
function setTimezone(tz) {
  APP_TZ = "";
  if (!tz) return;
  try {
    new Intl.DateTimeFormat("zh-CN", {timeZone: tz}).format(new Date());
    APP_TZ = tz;
  } catch (e) {}
}
const tzOpts = opts => (APP_TZ ? {...opts, timeZone: APP_TZ} : opts);
const fmt = ts => ts ? new Date(ts).toLocaleDateString("zh-CN", tzOpts({month: "short", day: "numeric"})) : "";
const fmtTime = ts => ts ? new Date(ts).toLocaleTimeString("zh-CN", tzOpts({hour: "2-digit", minute: "2-digit", hour12: false})) : "";
const fmtDay = ts => ts ? new Date(ts).toLocaleDateString("zh-CN", tzOpts({weekday: "short", month: "long", day: "numeric"})) : "";
const fmtDateTime = ts => {
  if (!ts) return "";
  const d = new Date(ts);
  const parts = Object.fromEntries(new Intl.DateTimeFormat("zh-CN", tzOpts({
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
  })).formatToParts(d).map(p => [p.type, p.value]));
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`;
};

// ---- Theme ----
function currentTheme() {
  return document.documentElement.getAttribute("data-theme") || "auto";
}
function applyTheme(t) {
  const val = (t === "light" || t === "dark") ? t : "auto";
  if (val === "auto") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", val);
  try { localStorage.setItem("kifu-theme", val); } catch (e) {}
}
applyTheme((() => { try { return localStorage.getItem("kifu-theme") || "auto"; } catch (e) { return "auto"; } })());

// ---- Toast ----
function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = "toast" + (kind ? ` is-${kind}` : "");
  el.textContent = msg;
  $("#toast-stack").appendChild(el);
  setTimeout(() => { el.style.opacity = "0"; el.style.transition = "opacity .2s"; setTimeout(() => el.remove(), 220); }, 2600);
}

// ---- Modal ----
let modalResolver = null;
function openModal({title, bodyHtml, footHtml = "", onOpen = null}) {
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = bodyHtml;
  $("#modal-foot").innerHTML = footHtml;
  $("#modal-foot").hidden = !footHtml;
  $("#modal-backdrop").hidden = false;
  if (onOpen) onOpen();
}
function closeModal(val = null) {
  $("#modal-backdrop").hidden = true;
  if (modalResolver) { const r = modalResolver; modalResolver = null; r(val); }
}
$("#modal-close").addEventListener("click", () => closeModal(null));
$("#modal-backdrop").addEventListener("click", e => { if (e.target === $("#modal-backdrop")) closeModal(null); });
document.addEventListener("keydown", e => {
  if (e.key === "Escape") {
    if (document.querySelector(".card-menu:not([hidden])")) { closeCardMenus(); return; }
    if (!$("#modal-backdrop").hidden) { closeModal(null); return; }
    if (drawerAnchor) { closeIdeaDrawer(); return; }
  }
  if (drawerAnchor && $("#modal-backdrop").hidden) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = (document.activeElement?.tagName || "").toLowerCase();
    if (tag === "input" || tag === "textarea" || tag === "select") return;
    if (e.key === "ArrowLeft") { e.preventDefault(); stepDrawer(-1); return; }
    if (e.key === "ArrowRight") { e.preventDefault(); stepDrawer(1); return; }
    const l = DATA.lines.find(x => x.anchor === drawerAnchor);
    if (!l) return;
    const k = e.key.toLowerCase();
    if (k === "d") {
      e.preventDefault();
      setLineMark(l.anchor, l.mark?.state === "done" ? "open" : "done");
    } else if (k === "x") {
      e.preventDefault();
      setLineMark(l.anchor, l.mark?.state === "dismissed" ? "open" : "dismissed");
    } else if (k === "p") {
      e.preventDefault();
      openAssignProjectModal({
        kind: "line", id: l.anchor, title: l.title,
        currentProject: l.project, autoProject: l.analyzed_project,
      });
    } else if (k === "r") {
      e.preventDefault();
      openRenameModal(l);
    } else if (k === "m") {
      e.preventDefault();
      openMergeModal(l);
    }
  }
});

function confirmDialog(title, message, confirmLabel = "确认") {
  return new Promise(resolve => {
    modalResolver = resolve;
    openModal({
      title,
      bodyHtml: `<p style="margin:0;color:var(--ink-soft)">${esc(message)}</p>`,
      footHtml: `<button type="button" class="btn btn-ghost" id="m-cancel">取消</button>
                 <button type="button" class="btn btn-primary" id="m-ok">${esc(confirmLabel)}</button>`,
      onOpen: () => {
        $("#m-cancel").onclick = () => closeModal(false);
        $("#m-ok").onclick = () => closeModal(true);
      },
    });
  });
}

// ---- API Helper with 401 Gate Handling ----
let AUTH_REQUIRED = false;
let HEALTH_INFO = null;
let jobPollTimer = null;

function stopJobPolling() {
  if (jobPollTimer) {
    clearInterval(jobPollTimer);
    jobPollTimer = null;
  }
}

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  ta.style.pointerEvents = "none";
  document.body.appendChild(ta);
  ta.select();
  try {
    if (!document.execCommand("copy")) throw new Error("copy blocked");
  } finally {
    ta.remove();
  }
}

function showAuthGate(msg = "") {
  stopJobPolling();
  $("#app-shell").hidden = true;
  $("#auth-gate").hidden = false;
  const err = $("#auth-error");
  if (msg) { err.textContent = msg; err.hidden = false; } else { err.hidden = true; }
  setTimeout(() => $("#auth-key")?.focus(), 40);
}

// ---- Client-Side Interactive Demo Sandbox (when opened as static HTML / GitHub Pages Demo) ----
const demoState = {
  schedule: {
    enabled: false, mode: "interval", interval_minutes: 180, daily_time: "03:00", kind: "sync_link",
    next_run: null, last_run: null, last_status: null, last_error: null,
    timezone: "Asia/Shanghai", analysis_configured: true, embed_configured: true,
  },
  jobs: [],
};

function demoRecalcStats() {
  const archivedSet = new Set((DATA.projects || []).filter(p => p.archived).map(p => p.name));
  for (const l of DATA.lines || []) {
    const primary = (l.areas || [])[0] || l.project || "";
    l.archived = archivedSet.has(primary);
  }
  const activeLines = (DATA.lines || []).filter(l => l.score > 0 && !l.mark && !l.archived);
  const st0 = DATA.stats || (DATA.stats = {});
  st0.open = activeLines.length;
  st0.loose = activeLines.reduce((acc, l) => acc + (l.loose || []).length, 0);
  st0.marked = (DATA.lines || []).filter(l => Boolean(l.mark)).length;
  st0.archived_areas = (DATA.projects || []).filter(p => p.archived).map(p => p.name).sort();
  st0.areas = (DATA.projects || []).filter(p => !p.archived).map(p => p.name).sort();
  const sess = DATA.sessions || [];
  if (st0.pipeline) {
    st0.pipeline.sessions_total = sess.length;
    st0.pipeline.sessions_archived = sess.filter(s => s.pipeline?.stage === "archived").length;
    st0.pipeline.sessions_no_threads = sess.filter(s => s.pipeline?.stage === "no_threads").length;
    st0.pipeline.sessions_pending_analyze = sess.filter(s => s.pipeline?.stage === "pending_analyze" || s.pipeline?.stage === "pending_embed").length;
  }
  for (const p of DATA.projects || []) {
    p.sessions = sess.filter(s => s.area === p.name).length;
    const pl = (DATA.lines || []).filter(l => (l.areas || []).includes(p.name));
    p.total_ideas = pl.length;
    p.open_ideas = pl.filter(l => l.score > 0 && !l.mark).length;
  }
}

async function demoApi(url, opts = {}) {
  const method = (opts.method || "GET").toUpperCase();
  const body = opts.body ? JSON.parse(opts.body) : {};
  const u = new URL(url, "http://demo.local/");
  const path = u.pathname.replace(/^\/+/, "");
  const nowIso = new Date().toISOString().slice(0, 19) + "Z";

  if (path === "api/report") return DATA;
  if (path === "api/health") {
    return {
      ok: true, auth_required: false, authenticated: true, demo: true,
      sessions: (DATA.sessions || []).length, latest_session: DATA.stats?.now || nowIso,
      job: null, analysis_configured: true, embed_configured: true,
      embed_model: "demo-hashing-embedder (256d)", embed_endpoint: "离线演示模式 · 浏览器本地内存沙盒",
      backend: "fixture", schedule_enabled: demoState.schedule.enabled,
      schedule_next_run: demoState.schedule.next_run, schedule_kind: demoState.schedule.kind,
    };
  }
  if (path === "api/embeddings/test") return {ok: true, dimensions: 256, latency_ms: 8, model: "demo-hashing-embedder"};
  if (path === "api/ingest/status") {
    const counts = {};
    for (const s of DATA.sessions || []) {
      const k = s.tool || "claude";
      counts[k] = (counts[k] || 0) + 1;
    }
    return {
      tools: Object.entries(counts).map(([tool, sessions]) => ({tool, sessions, latest: DATA.stats?.now || nowIso})),
      pending_sessions: DATA.stats?.pipeline?.sessions_pending_analyze || 0,
      embed_configured: true, embed_model: "demo-hashing-embedder", analysis_configured: true,
      ingest_key_configured: false, language: "简体中文",
    };
  }
  if (path === "api/schedule" && method === "GET") return {...demoState.schedule};
  if (path === "api/schedule" && method === "PUT") {
    const nxt = body.enabled ? new Date(Date.now() + (body.interval_minutes || 180) * 60000).toISOString().slice(0, 19) + "Z" : null;
    demoState.schedule = {...demoState.schedule, ...body, next_run: nxt};
    return {...demoState.schedule};
  }
  if (path === "api/schedule/run-now" || path === "api/jobs") {
    if (method === "GET") return demoState.jobs;
    const kind = body.kind || demoState.schedule.kind || "pull";
    const j = {
      id: "demo-" + Math.random().toString(16).slice(2, 8), kind, status: "done",
      started: nowIso, finished: nowIso, exit_code: 0,
      log: [`[${kind}] 离线演示模式：已模拟执行「${LABELS[kind] || kind}」流程`, `当前共 ${(DATA.sessions || []).length} 个合成会话，${(DATA.lines || []).length} 条想法。`],
    };
    demoState.jobs.unshift(j);
    return {id: j.id, kind: j.kind, status: j.status, started: j.started};
  }
  let m = path.match(/^api\/jobs\/([^/]+)$/);
  if (m) return demoState.jobs.find(j => j.id === m[1]) || {id: m[1], kind: "pull", status: "done", log: ["演示任务已完成"]};

  if (path === "api/projects" && method === "POST") {
    const name = (body.name || "").trim().replace(/^\/+|\/+$/g, "");
    if (!name) throw new Error("项目名称不能为空");
    let p = (DATA.projects || []).find(x => x.name === name);
    if (p) p.note = body.note || "";
    else { p = {name, archived: false, note: body.note || "", custom: true, sessions: 0, open_ideas: 0, total_ideas: 0}; DATA.projects.push(p); }
    demoRecalcStats();
    return p;
  }
  m = path.match(/^api\/projects\/(.+)\/archive$/);
  if (m && method === "PUT") {
    const name = decodeURIComponent(m[1]);
    let p = (DATA.projects || []).find(x => x.name === name);
    if (!p) { p = {name, archived: false, note: "", custom: true, sessions: 0, open_ideas: 0, total_ideas: 0}; DATA.projects.push(p); }
    p.archived = Boolean(body.archived);
    demoRecalcStats();
    return p;
  }
  m = path.match(/^api\/projects\/(.+)$/);
  if (m && method === "DELETE") {
    const name = decodeURIComponent(m[1]);
    DATA.projects = (DATA.projects || []).filter(p => p.name !== name);
    demoRecalcStats();
    return {deleted: name};
  }

  if (path === "api/lines" && method === "GET") {
    const q = (u.searchParams.get("q") || "").trim().toLowerCase();
    const items = (DATA.lines || []).filter(l => !q || `${l.title} ${l.summary} ${l.project}`.toLowerCase().includes(q));
    return {total: items.length, items: items.slice(0, Number(u.searchParams.get("limit") || 50))};
  }
  m = path.match(/^api\/lines\/([^/]+)\/(mark|title|project|merge|detach)$/);
  if (m) {
    const anchor = decodeURIComponent(m[1]), action = m[2];
    const l = (DATA.lines || []).find(x => x.anchor === anchor);
    if (!l) throw new Error("未找到该想法");
    if (action === "mark") {
      l.mark = body.state === "open" ? null : {anchor, state: body.state, note: body.note || "", updated: nowIso};
      demoRecalcStats();
      return l;
    }
    if (action === "title") {
      const t = (body.title || "").trim();
      if (!t && l.analyzed_title) { l.title = l.analyzed_title; l.analyzed_title = null; }
      else if (t) { if (!l.analyzed_title) l.analyzed_title = l.title; l.title = t; }
      return l;
    }
    if (action === "project") {
      const p = (body.project || "").trim();
      if (!p && l.analyzed_project) { l.project = l.analyzed_project; l.areas = [l.project.split("/")[0]]; l.analyzed_project = null; }
      else if (p) {
        if (!l.analyzed_project) l.analyzed_project = l.project;
        l.project = p; l.areas = [p.split("/")[0]];
        if (!(DATA.projects || []).some(x => x.name === l.areas[0])) {
          DATA.projects.push({name: l.areas[0], archived: false, note: "", custom: true, sessions: 0, open_ideas: 0, total_ideas: 0});
        }
      }
      demoRecalcStats();
      return l;
    }
    if (action === "merge") {
      const target = (DATA.lines || []).find(x => x.anchor === body.into);
      if (!target || target.anchor === l.anchor) throw new Error("请选择另一条有效想法");
      target.threads = [...(target.threads || []), ...(l.threads || [])];
      target.loose = [...new Set([...(target.loose || []), ...(l.loose || [])])];
      target.n_sessions = new Set(target.threads.map(t => t.session)).size;
      DATA.lines = DATA.lines.filter(x => x.anchor !== l.anchor);
      demoRecalcStats();
      return {correction: 1, job: null};
    }
    if (action === "detach") {
      const idx = (l.threads || []).findIndex(t => t.key === body.thread);
      if (idx >= 0 && l.threads.length > 1) {
        const [th] = l.threads.splice(idx, 1);
        l.n_sessions = new Set(l.threads.map(t => t.session)).size;
        DATA.lines.push({
          ...l, id: Math.max(...DATA.lines.map(x => x.id), 0) + 1, anchor: th.key,
          title: th.title, status: th.status, n_sessions: 1, threads: [th], loose: th.loose || [],
        });
        demoRecalcStats();
      }
      return {correction: 1, job: null};
    }
  }

  if (path === "api/sessions/archive-no-threads" && method === "POST") {
    const ids = new Set(body.session_ids || []);
    let n = 0;
    for (const s of DATA.sessions || []) {
      if (s.pipeline?.stage === "no_threads" && (!ids.size || ids.has(s.id))) {
        s.mark = {state: "archived", note: "", updated: nowIso};
        s.pipeline = {...s.pipeline, stage: "archived"};
        n += 1;
      }
    }
    demoRecalcStats();
    return {archived: n};
  }
  m = path.match(/^api\/sessions\/([^/]+)(?:\/(project|mark|reanalyze))?$/);
  if (m) {
    const sid = decodeURIComponent(m[1]), sub = m[2];
    const s = (DATA.sessions || []).find(x => x.id === sid);
    if (!s) throw new Error("未找到该会话");
    if (!sub && method === "GET") {
      const turns = [];
      for (const l of DATA.lines || []) {
        for (const t of l.threads || []) {
          if (t.session === sid) {
            turns.push({idx: t.first_turn ?? turns.length, ts: t.first, prompt: t.quote || t.title, reply: `[演示摘要] ${l.summary || t.title}`, n_tools: 1});
          }
        }
      }
      return {session: s, turns: turns.length ? turns : [{idx: 0, ts: s.started, prompt: s.title || "演示会话提问", reply: "当前为离线静态演示数据，部署 Kifu 服务后可查看完整原始对话轮次。", n_tools: 0}]};
    }
    if (sub === "project") {
      const p = (body.project || "").trim();
      if (!p && s.auto_project) { s.project = s.auto_project; s.area = s.project.split("/")[0]; s.auto_project = null; }
      else if (p) {
        if (!s.auto_project) s.auto_project = s.project;
        s.project = p; s.area = p.split("/")[0];
        if (!(DATA.projects || []).some(x => x.name === s.area)) {
          DATA.projects.push({name: s.area, archived: false, note: "", custom: true, sessions: 0, open_ideas: 0, total_ideas: 0});
        }
      }
      demoRecalcStats();
      return s;
    }
    if (sub === "mark") {
      s.mark = body.state === "open" ? null : {state: body.state, note: body.note || "", updated: nowIso};
      s.pipeline = {...(s.pipeline || {}), stage: body.state === "archived" ? "archived" : "no_threads"};
      demoRecalcStats();
      return s;
    }
    if (sub === "reanalyze") {
      s.mark = null;
      s.pipeline = {...(s.pipeline || {}), stage: "pending_analyze", analyze_state: "pending"};
      demoRecalcStats();
      return s;
    }
  }
  return {ok: true};
}

async function apiFetch(url, opts = {}) {
  if (!LIVE) return demoApi(url, opts);
  const r = await fetch(url, opts);
  if (r.status === 401 && LIVE) {
    showAuthGate("登录状态已过期或未授权，请重新输入访问密钥。");
    throw new Error("未授权");
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `请求失败 (${r.status})`);
  return data;
}

async function send(method, url, body) {
  return apiFetch(url, {method, headers: {"content-type": "application/json"}, body: JSON.stringify(body)});
}

// ---- Auth Flow (Access-Key Login Gate) ----
if (LIVE) {
  $("#auth-toggle-vis").addEventListener("click", () => {
    const inp = $("#auth-key");
    inp.type = inp.type === "password" ? "text" : "password";
  });

  $("#auth-form").addEventListener("submit", async e => {
    e.preventDefault();
    const key = $("#auth-key").value.trim();
    const remember = $("#auth-remember").checked;
    const btn = $("#auth-submit"), err = $("#auth-error");
    if (!key) return;
    btn.disabled = true; btn.textContent = "正在验证…"; err.hidden = true;
    try {
      const r = await fetch("api/auth/login", {
        method: "POST",
        headers: {"content-type": "application/json"},
        body: JSON.stringify({key, remember}),
      });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) {
        err.textContent = data.detail || "访问密钥不正确";
        err.hidden = false;
        return;
      }
      $("#auth-key").value = "";
      $("#auth-gate").hidden = true;
      await bootApp();
    } catch (ex) {
      err.textContent = "无法连接到 Kifu 服务：" + ex.message;
      err.hidden = false;
    } finally {
      btn.disabled = false; btn.textContent = "验证并进入控制台";
    }
  });
}

// ---- Main App State & Rendering ----
let sessById = {}, lineById = {}, st = {}, PROJECTS = new Set(), ARCHIVED_PROJECTS = new Set(), OTHER_AREAS = new Set(), PROJECTS_LIST = [], H = {};
let view = "aji";
let sessionStage = "";
let density = (() => { try { return localStorage.getItem("kifu-density") || "compact"; } catch (e) { return "compact"; } })();
let drawerAnchor = null;
let currentIdeaOrder = [];
let appWired = false;
let jobsWired = false;
let followJob = () => {};
let startJobKind = async () => {};
const lineSpecs = {};
let lineId = 0;

function syncIndexes() {
  sessById = Object.fromEntries(DATA.sessions.map(s => [s.id, s]));
  lineById = Object.fromEntries(DATA.lines.map(l => [l.id, l]));
  st = DATA.stats || {};
  H = DATA.habits || {};
  setTimezone(st.timezone || H.timezone || "");
  PROJECTS_LIST = DATA.projects || [];
  PROJECTS = new Set(st.areas || []);
  ARCHIVED_PROJECTS = new Set(st.archived_areas || []);
  OTHER_AREAS = new Set(st.other_areas || []);
  for (const l of DATA.lines || []) {
    for (const a of l.areas || []) {
      if (a && !PROJECTS.has(a) && !ARCHIVED_PROJECTS.has(a)) OTHER_AREAS.add(a);
    }
  }
  for (const s of DATA.sessions || []) {
    if (s.area && !PROJECTS.has(s.area) && !ARCHIVED_PROJECTS.has(s.area)) OTHER_AREAS.add(s.area);
  }

  const areaLabel = a => a === "~" ? "~（主目录 / 未归类）" : a === "?" ? "?（未知目录）" : a;
  const areaSel = $("#area"), curArea = areaSel.value;
  const activeOpts = [...PROJECTS].map(a => `<option value="${esc(a)}">${esc(a)}</option>`).join("");
  const otherOpts = OTHER_AREAS.size
    ? `<optgroup label="其他 / 未归类">${[...OTHER_AREAS].sort().map(a => `<option value="${esc(a)}">${esc(areaLabel(a))}</option>`).join("")}</optgroup>`
    : "";
  const archivedOpts = ARCHIVED_PROJECTS.size
    ? `<optgroup label="已归档项目">${[...ARCHIVED_PROJECTS].map(a => `<option value="${esc(a)}">${esc(a)}（已归档）</option>`).join("")}</optgroup>`
    : "";
  areaSel.innerHTML = '<option value="">全部项目</option>' + activeOpts + otherOpts + archivedOpts;
  if (PROJECTS.has(curArea) || OTHER_AREAS.has(curArea) || ARCHIVED_PROJECTS.has(curArea)) areaSel.value = curArea;

  const archWrap = $("#archived-toggle-wrap");
  if (archWrap) {
    archWrap.hidden = !ARCHIVED_PROJECTS.size;
    const archLbl = $("#archived-toggle-label");
    if (archLbl) archLbl.textContent = ARCHIVED_PROJECTS.size ? `含归档 (${ARCHIVED_PROJECTS.size})` : "含归档";
  }

  const toolSel = $("#tool"), curTool = toolSel.value;
  const tools = [...new Set([...(st.tools || []), ...DATA.sessions.map(s => s.tool).filter(Boolean)])].sort();
  if (tools.length > 1) {
    toolSel.innerHTML = '<option value="">全部工具</option>' + tools.map(t => `<option>${esc(t)}</option>`).join("");
    if (tools.includes(curTool)) toolSel.value = curTool;
    toolSel.hidden = false;
  } else {
    toolSel.hidden = true;
  }
}

function pipelineSummaryText(pipe) {
  if (!pipe || !pipe.sessions_total) return {text: "", warn: false, tip: "", targetStage: ""};
  const pendingAnalyze = pipe.sessions_pending_analyze || 0;
  const pendingLink = pipe.sessions_pending_link || 0;
  const tip = [
    `已同步 ${pipe.sessions_total}`,
    `已向量化 ${pipe.sessions_embedded}/${pipe.sessions_total}`,
    `已提炼 ${pipe.sessions_analyzed}/${pipe.sessions_total}`,
    `已汇总 ${pipe.sessions_linked}`,
    pendingAnalyze ? `待提炼 ${pendingAnalyze}（可点击「分析」或 Agent Skill 自主提炼）` : "",
    pendingLink ? `待汇总 ${pendingLink}（可点击「汇总」）` : "",
    pipe.latest_sync ? `最近同步 ${fmtDateTime(pipe.latest_sync)}` : "",
  ].filter(Boolean).join(" · ");

  if (pendingAnalyze > 0 && pendingLink > 0) {
    return {text: `待提炼 ${pendingAnalyze} · 待汇总 ${pendingLink}`, warn: true, tip, targetStage: "pending_analyze"};
  }
  if (pendingAnalyze > 0) {
    return {text: `待提炼 ${pendingAnalyze} / ${pipe.sessions_total}`, warn: true, tip, targetStage: "pending_analyze"};
  }
  if (pendingLink > 0) {
    return {text: `待汇总 ${pendingLink} 条`, warn: true, tip, targetStage: "pending_link"};
  }
  return {text: `会话已处理 ${pipe.sessions_total}`, warn: false, tip, targetStage: ""};
}

function renderPipelinePill() {
  const pill = $("#pipeline-pill");
  if (!pill) return;
  const info = pipelineSummaryText(st.pipeline);
  if (!info.text) { pill.hidden = true; return; }
  pill.textContent = info.text;
  pill.className = `status-pill is-clickable desktop-only${info.warn ? " warn" : ""}`;
  pill.title = `${info.tip}（点击跳转到会话记录）`;
  pill.dataset.jumpStage = info.targetStage;
  pill.hidden = false;
}

function renderStats() {
  renderPipelinePill();
  const open = DATA.lines.filter(l => l.score > 0 && !l.mark && !l.archived);
  const marked = DATA.lines.filter(l => l.mark).length;
  const loose = open.reduce((a, l) => a + l.loose.length, 0);
  const parts = [
    `<span class="kpi-pill is-highlight"><b>${open.length}</b>待继续</span>`,
    `<span class="kpi-pill"><b>${loose}</b>未完成</span>`,
    `<span class="kpi-pill"><b>${st.lines || 0}</b>想法</span>`,
    `<span class="kpi-pill"><b>${st.sessions || 0}</b>会话</span>`,
    `<span class="kpi-pill"><b>${st.turns || 0}</b>提问</span>`,
  ];
  if (marked) parts.push(`<span class="kpi-pill"><b>${marked}</b>已标记</span>`);
  $("#stats").innerHTML = parts.join("");
}

function updateFilterBadge() {
  const active = Boolean(
    $("#area").value || $("#tool").value || (view === "sessions" && sessionStage) ||
    $("#minor").checked || $("#marked").checked || $("#show-archived")?.checked || $("#sort").value !== "score"
  );
  const dot = $("#filter-badge");
  if (dot) dot.hidden = !active;
}

const projectOf = l => l.areas.find(a => PROJECTS.has(a) || ARCHIVED_PROJECTS.has(a)) || l.project || "（未归属项目）";

function visible(l) {
  const q = $("#q").value.trim().toLowerCase();
  const area = $("#area").value, tool = $("#tool").value;
  if (!area && !$("#show-archived")?.checked && l.archived) return false;
  if (area && !l.areas.includes(area) && l.project !== area) return false;
  if (tool && !(l.tools || []).includes(tool)) return false;
  if (!$("#minor").checked && l.kinds.length && l.kinds.every(k => MINOR.has(k))) return false;
  if (!q) return true;
  const hay = [l.title, l.summary, l.verdict, l.next, l.project, ...l.loose,
               ...l.threads.flatMap(t => [t.title, t.quote, ...t.loose])].join(" ").toLowerCase();
  return q.split(/\s+/).every(w => hay.includes(w));
}

function sortLines(list) {
  const mode = $("#sort").value;
  const arr = [...list];
  if (mode === "recent") arr.sort((a, b) => (b.last || "").localeCompare(a.last || ""));
  else if (mode === "quiet") arr.sort((a, b) => days(b.last, st.now) - days(a.last, st.now));
  else if (mode === "effort") arr.sort((a, b) => (b.effort?.minutes || 0) - (a.effort?.minutes || 0));
  else arr.sort((a, b) => (b.score - a.score) || (b.last || "").localeCompare(a.last || ""));
  return arr;
}

const resumeCmd = sid => (sessById[sid] || {}).resume || "";
const cmdChip = command => command ? `<code class="cmd" title="点击复制命令">${esc(command)}</code>` : "";
const toolChip = tool => tool ? `<span class="chip chip-tool" data-tool="${esc(tool)}">${esc(tool)}</span>` : "";
const hours = min => min >= 90 ? `${Math.round(min / 6) / 10} 小时` : `${Math.round(min)} 分钟`;
const tokens = n => n >= 1e6 ? `${Math.round(n / 1e5) / 10}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : `${n}`;

function effortChip(e) {
  if (!e || !e.minutes) return "";
  const t = e.tokens_out ? ` · ${tokens(e.tokens_out)} 输出` : "";
  const detail = e.tokens_out ? `${tokens(e.tokens_in)} 输入，${tokens(e.tokens_cache)} 缓存，${tokens(e.tokens_out)} 输出` : "此工具无 token 统计";
  return `<span title="活跃时长；${esc(detail)}">${hours(e.minutes)}${t}</span>`;
}

function activity(c) {
  if (!c || (c.error && !c.commits_since)) return "";
  const parts = [];
  if (c.commits_since) {
    const lc = c.latest_commit;
    const n = `${c.commits_since}${c.commits_capped ? "+" : ""}`;
    const subject = lc && lc.subject.length > 100 ? lc.subject.slice(0, 97) + "…" : lc && lc.subject;
    parts.push(`<b>${n} 次提交</b> 在沉寂后修改过相关文件` + (lc ? ` · 最近 ${fmt(lc.date)}：“${esc(subject)}”` : ""));
  } else {
    parts.push("沉寂后没有提交修改相关文件");
  }
  if (c.missing_files) parts.push(`${c.missing_files} 个相关文件已不存在`);
  const head = c.likely_done ? `<span class="chip done-ish">可能已完成</span> ` : "";
  return `<div class="activity">${head}${parts.join(" · ")}${c.note ? `<br>${esc(c.note)}` : ""}</div>`;
}

function ideaDetailHtml(l, openTrail = true) {
  const quiet = st.now ? days(l.last, st.now) : 0;
  const toolsHtml = (l.tools || []).map(toolChip).join("");
  const trail = l.threads.map(t => {
    const s = sessById[t.session] || {};
    return `<li><span class="when">${fmt(t.first)}</span><div>
      <span class="stone s-${t.status}" title="${label(t.status)}"></span> ${esc(t.title)}
      <span class="chip">${esc(s.project || t.project || "")}</span>
      ${s.tool ? toolChip(s.tool) : ""}
      ${t.quote ? `<div class="quote">“${esc(t.quote)}”</div>` : ""}
      <div style="margin-top:4px;display:flex;flex-wrap:wrap;gap:6px;align-items:center">${esc(s.title || "")} ${cmdChip(t.resume || resumeCmd(t.session))}
      ${l.threads.length > 1 ? `<button class="btn btn-ghost btn-xs" data-detach="${esc(t.key)}" data-anchor="${esc(l.anchor)}">拆为独立想法</button>` : ""}</div></div></li>`;
  }).join("");
  const firstQuote = l.threads[0]?.quote;
  return `
    ${l.analyzed_title ? `<div class="renamed">已重命名 · 原分析名称：“${esc(l.analyzed_title)}”</div>` : ""}
    ${l.analyzed_project ? `<div class="renamed">已调整项目 · 原归属：“${esc(l.analyzed_project)}”</div>` : ""}
    <div class="meta">
      <span class="chip">${label(l.status)}</span>
      ${l.areas.length ? `<span class="chip${l.archived ? " is-archived" : ""}">${l.areas.map(esc).join(", ")}${l.archived ? " · 已归档" : ""}</span>` : ""}
      ${toolsHtml}
      <span>${fmt(l.first)}${fmt(l.first) !== fmt(l.last) ? " → " + fmt(l.last) : ""}</span>
      <span>${l.n_sessions} 次会话</span>
      ${(l.journey || []).length ? `<span class="chip" title="跨工具流转">${esc(l.journey.map(j => j.tool).join(" → "))}</span>` : ""}
      ${effortChip(l.effort)}
      <span>已沉寂 ${quiet} 天</span>
      ${l.score ? `<span class="score-badge"${l.calibration ? ` title="${esc(l.calibration.reason)}"` : ""}>Aji ${l.score}${l.calibration ? ` (×${l.calibration.factor})` : ""}</span>` : ""}
    </div>
    ${l.verdict ? `<div class="verdict">${esc(l.verdict)}</div>` : ""}
    ${l.summary ? `<div class="summary">${esc(l.summary)}</div>` : ""}
    ${firstQuote ? `<div class="quote">“${esc(firstQuote)}”</div>` : ""}
    ${activity(l.check)}
    ${l.loose.length ? `<ul class="loose">${l.loose.map(x => `<li${l.check && l.check.settled.includes(x) ? ' class="settled" title="后续提交可能已解决"' : ""}>${esc(x)}</li>`).join("")}</ul>` : ""}
    ${l.next ? `<div class="next"><b>下一步：</b>${esc(l.next)}</div>` : ""}
    ${(l.promises || []).filter(p => p.open).length ? `<div class="promised"><b>助手曾承诺后续处理：</b><ul>${l.promises.filter(p => p.open).map(p => `<li title="${esc(p.quote)}">${esc(p.text)}</li>`).join("")}</ul></div>` : ""}
    ${(l.decisions || []).length ? `<details class="decisions"><summary>期间的 ${l.decisions.length} 项决策</summary><ul>${l.decisions.map(d => `<li><b>${esc(d.text)}</b>${d.because ? `；原因：${esc(d.because)}` : ""}<div class="quote">“${esc(d.quote)}” · ${fmt(d.ts)}</div></li>`).join("")}</ul></details>` : ""}
    <details ${openTrail ? "open" : ""}><summary>查看 ${l.threads.length} 条会话线索</summary>
      <ul class="trail">${trail}</ul></details>
  `;
}

function markButtonsHtml(l, withKbd = false) {
  const k = key => (withKbd ? `<kbd>${key}</kbd>` : "");
  return l.mark
    ? `<span class="marked">${l.mark.state === "done" ? "✓ 已完成" : "已忽略"}</span><button class="btn btn-ghost btn-xs mk" data-mark="open" data-anchor="${esc(l.anchor)}" title="撤销标记 (${l.mark.state === "done" ? "D" : "X"})">撤销${k(l.mark.state === "done" ? "D" : "X")}</button>`
    : `<button class="btn btn-ghost btn-xs mk" data-mark="done" data-anchor="${esc(l.anchor)}" title="标记为已完成 (D)">完成${k("D")}</button><button class="btn btn-ghost btn-xs mk" data-mark="dismissed" data-anchor="${esc(l.anchor)}" title="忽略此想法 (X)">忽略${k("X")}</button>`;
}

function cardMoreMenuHtml(l) {
  return `<div class="card-menu-wrap">
    <button type="button" class="btn btn-ghost btn-xs card-menu-btn" data-card-menu-toggle aria-expanded="false" aria-label="更多操作" title="调整项目、重命名、合并">⋯</button>
    <div class="card-menu" hidden>
      <button type="button" data-assign-line-project="${esc(l.anchor)}">调整项目</button>
      <button type="button" data-rename="${esc(l.anchor)}">重命名</button>
      <button type="button" data-merge="${esc(l.anchor)}">合并…</button>
    </div>
  </div>`;
}

function closeCardMenus(exceptWrap = null) {
  document.querySelectorAll(".card-menu-wrap").forEach(wrap => {
    if (wrap === exceptWrap) return;
    const menu = wrap.querySelector(".card-menu");
    const btn = wrap.querySelector("[data-card-menu-toggle]");
    if (menu) menu.hidden = true;
    if (btn) btn.setAttribute("aria-expanded", "false");
    wrap.closest(".card")?.classList.remove("is-menu-open");
  });
}

async function setLineMark(anchor, state) {
  try {
    const updated = await send("PUT", `api/lines/${encodeURIComponent(anchor)}/mark`, {state});
    const l = DATA.lines.find(x => x.anchor === updated.anchor);
    if (l) l.mark = updated.mark;
    render();
    if (drawerAnchor === updated.anchor && l) openIdeaDrawer(l.anchor);
    toast(state === "open" ? "已撤销标记" : `已标记为${label(state)}`, "ok");
    return true;
  } catch (ex) {
    toast("保存失败：" + ex.message, "error");
    return false;
  }
}

function card(l, forceFull = false) {
  const isFull = forceFull || density === "full";
  const quiet = st.now ? days(l.last, st.now) : 0;
  const markUI = markButtonsHtml(l, false);
  const moreUI = cardMoreMenuHtml(l);
  const toolsHtml = (l.tools || []).map(toolChip).join("");
  const isSelected = drawerAnchor === l.anchor;

  if (!isFull) {
    const cls = ["card", "is-compact", isSelected ? "is-selected" : "", l.mark ? "is-marked" : ""].filter(Boolean).join(" ");
    const settled = new Set((l.check && l.check.settled) || []);
    const openLoose = l.loose.filter(x => !settled.has(x));
    const shownLoose = (openLoose.length ? openLoose : l.loose).slice(0, 2);
    const moreCount = Math.max(0, l.loose.length - shownLoose.length);
    const bodyText = l.verdict || l.summary || "";
    const extraTags = [
      l.check?.likely_done ? `<span class="chip done-ish">可能已完成</span>` : "",
      (l.promises || []).some(p => p.open) ? `<span class="chip">待履约</span>` : "",
      (l.decisions || []).length ? `<span class="chip">${l.decisions.length} 决策</span>` : "",
    ].filter(Boolean).join("");

    return `<article class="${cls}" data-line="${l.id}" data-anchor="${esc(l.anchor)}" data-open-drawer="${esc(l.anchor)}" data-status="${esc(l.status)}">
      <div class="card-head">
        <h3><span class="stone s-${l.status}" title="${label(l.status)}"></span><span class="clamp-2">${esc(l.title)}</span></h3>
        <div class="card-actions">${markUI}${moreUI}</div>
      </div>
      <div class="card-body">
        <div class="meta">
          <span class="chip">${label(l.status)}</span>
          ${l.areas.length ? `<span class="chip${l.archived ? " is-archived" : ""}">${l.areas.map(esc).join(", ")}${l.archived ? " · 归档" : ""}</span>` : ""}
          ${toolsHtml}
          <span>${fmt(l.last)} · 沉寂 ${quiet} 天</span>
          ${effortChip(l.effort)}
          ${l.score ? `<span class="score-badge">Aji ${l.score}</span>` : ""}
          ${extraTags}
        </div>
        ${bodyText ? `<div class="summary clamp-2">${esc(bodyText)}</div>` : ""}
        ${shownLoose.length ? `<ul class="loose">${shownLoose.map(x => `<li${settled.has(x) ? ' class="settled"' : ""}>${esc(x)}</li>`).join("")}</ul>` : ""}
        ${moreCount ? `<div class="loose-more">+ 还有 ${moreCount} 项未完成</div>` : ""}
        ${l.next ? `<div class="next clamp-1" title="${esc(l.next)}"><b>下一步：</b>${esc(l.next)}</div>` : ""}
        <div class="card-foot">
          <span>${l.n_sessions} 次会话 · ${l.threads.length} 条线索</span>
          <span>${fmt(l.first)}${fmt(l.first) !== fmt(l.last) ? " → " + fmt(l.last) : ""}</span>
        </div>
      </div>
    </article>`;
  }

  // 单栏完整模式
  const cls = ["card", l.mark ? "is-marked" : ""].filter(Boolean).join(" ");
  return `<article class="${cls}" data-line="${l.id}" data-anchor="${esc(l.anchor)}" data-status="${esc(l.status)}">
    <div class="card-head">
      <h3><span class="stone s-${l.status}" title="${label(l.status)}"></span><span>${esc(l.title)}</span></h3>
      <div class="card-actions">${markUI}${moreUI}</div>
    </div>
    <div class="card-body">
      ${ideaDetailHtml(l, forceFull)}
    </div>
  </article>`;
}

// ---- Right Slide-Over Detail Drawer ----
function syncDrawerSelection() {
  document.querySelectorAll(".card[data-anchor]").forEach(el =>
    el.classList.toggle("is-selected", Boolean(drawerAnchor && el.dataset.anchor === drawerAnchor)));
  const activeLine = drawerAnchor ? DATA.lines.find(x => x.anchor === drawerAnchor) : null;
  document.querySelectorAll(".bar[data-line]").forEach(el =>
    el.classList.toggle("sel", Boolean(activeLine && String(el.dataset.line) === String(activeLine.id))));
}

function openIdeaDrawer(anchor, orderedAnchors = null) {
  const l = DATA.lines.find(x => x.anchor === anchor);
  if (!l) { closeIdeaDrawer(); return; }
  if (orderedAnchors) currentIdeaOrder = orderedAnchors;
  drawerAnchor = l.anchor;
  closeCardMenus();

  $("#drawer-stone").className = `stone s-${l.status}`;
  $("#drawer-stone").title = LABELS[l.status] || l.status;
  $("#drawer-title").textContent = l.title;

  const actionsEl = $("#drawer-actions");
  actionsEl.innerHTML = `${markButtonsHtml(l, true)}
    <button type="button" class="btn btn-ghost btn-xs" data-assign-line-project="${esc(l.anchor)}" title="调整项目归属 (P)">调整项目<kbd>P</kbd></button>
    <button type="button" class="btn btn-ghost btn-xs" data-rename="${esc(l.anchor)}" title="重命名想法 (R)">重命名<kbd>R</kbd></button>
    <button type="button" class="btn btn-ghost btn-xs" data-merge="${esc(l.anchor)}" title="与其他想法合并 (M)">合并…<kbd>M</kbd></button>`;
  actionsEl.hidden = false;

  const bodyEl = $("#drawer-body");
  bodyEl.innerHTML = ideaDetailHtml(l, true);
  bodyEl.scrollTop = 0;

  const idx = currentIdeaOrder.indexOf(l.anchor);
  $("#drawer-prev").disabled = idx <= 0;
  $("#drawer-next").disabled = idx < 0 || idx >= currentIdeaOrder.length - 1;

  $("#drawer-backdrop").hidden = false;
  $("#detail-drawer").hidden = false;
  syncDrawerSelection();
}

function closeIdeaDrawer() {
  drawerAnchor = null;
  $("#drawer-backdrop").hidden = true;
  $("#detail-drawer").hidden = true;
  syncDrawerSelection();
}

function stepDrawer(delta) {
  if (!drawerAnchor || !currentIdeaOrder.length) return;
  const idx = currentIdeaOrder.indexOf(drawerAnchor);
  const next = idx + delta;
  if (next >= 0 && next < currentIdeaOrder.length) openIdeaDrawer(currentIdeaOrder[next]);
}

function renderAji() {
  const open = sortLines(DATA.lines.filter(l => l.score > 0 && visible(l) && (!l.mark || $("#marked").checked))).slice(0, 200);
  currentIdeaOrder = open.map(l => l.anchor);
  const gridCls = density === "full" ? "aji-grid is-full" : "aji-grid";
  if (!open.length) {
    $("#view-aji").innerHTML = `<div class="empty">
      <div>暂无匹配的待继续想法。</div>
      <div class="empty-actions">
        <button class="btn btn-ghost" data-trigger-job="pull">同步</button>
        <button class="btn btn-accent-soft" data-open-settings="agent">通过 Agent Skill 接入与提炼</button>
      </div>
    </div>`;
    return;
  }
  $("#view-aji").innerHTML = `<div class="${gridCls}">${open.map(l => card(l, false)).join("")}</div>`;
  syncDrawerSelection();
}

// Accurate visual width for CJK (~12.6px) vs ASCII (~6.8px) so timeline labels never overlap or overflow.
function visualWidth(str) {
  let w = 0;
  for (const ch of str) w += ch.codePointAt(0) > 0x2e7f ? 13.0 : 7.0;
  return w;
}
function clipLabel(str, maxPx = 210) {
  let out = "", w = 0;
  for (const ch of str) {
    const cw = ch.codePointAt(0) > 0x2e7f ? 13.0 : 7.0;
    if (w + cw > maxPx) return out + "…";
    out += ch; w += cw;
  }
  return out;
}

let tlZoom = 1;
let tlLastTrackW = 0;
let tlSuppressClick = false;

function renderTimeline(zoomAnchor = null) {
  const shown = DATA.lines.filter(visible);
  const scrollEl = $("#tl-scroll");
  if (!DATA.sessions.length) { $("#tl").innerHTML = '<div class="empty">还没有会话，请先点击「同步」或通过 Agent Skill 推送。</div>'; $("#tl").style.width = ""; return; }
  if (!shown.length) { $("#tl").innerHTML = '<div class="empty">暂无匹配的记录。</div>'; $("#tl").style.width = ""; return; }

  let anchorOffsetX = null;
  let anchorTrackRatio = null;
  if (zoomAnchor && scrollEl && tlLastTrackW > 0) {
    if (typeof zoomAnchor === "object" && zoomAnchor.clientX != null) {
      const rect = scrollEl.getBoundingClientRect();
      anchorOffsetX = Math.max(138, Math.min(rect.width, zoomAnchor.clientX - rect.left));
    } else {
      anchorOffsetX = 138 + Math.max(0, scrollEl.clientWidth - 138) / 2;
    }
    const prevTrackX = scrollEl.scrollLeft + anchorOffsetX - 138;
    anchorTrackRatio = Math.max(0, Math.min(1, prevTrackX / tlLastTrackW));
  }

  // Fit timeline window dynamically to the CURRENTLY visible/filtered ideas.
  const minTs = Math.min(...shown.map(l => new Date(l.first).getTime()));
  const maxTs = Math.max(...shown.map(l => new Date(l.last).getTime()));
  const spanDays = Math.max(1, (maxTs - minTs) / 864e5);
  const padDays = Math.min(2, Math.max(0.5, spanDays * 0.03));
  const t0 = minTs - padDays * 864e5;
  const t1 = maxTs + padDays * 864e5;
  const totalDays = Math.max(1, (t1 - t0) / 864e5);

  const availW = Math.max(480, (scrollEl?.clientWidth || 1100) - 140);
  // Default (tlZoom === 1) auto-fits the full span into availW (leaving right room for labels) so bars never overflow!
  const fitPxPerDay = Math.max(1.5, Math.min(80, (availW - 245) / totalDays));
  const pxPerDay = Math.min(80, fitPxPerDay * tlZoom);
  const x = ts => Math.max(12, 14 + (new Date(ts).getTime() - t0) / 864e5 * pxPerDay);

  const byArea = {};
  for (const l of shown) (byArea[projectOf(l)] ||= []).push(l);
  const order = Object.keys(byArea).sort((a, b) => byArea[b].length - byArea[a].length);
  const tlOrder = [];
  const laneData = [];
  let maxContentRight = Math.ceil(totalDays * pxPerDay) + 32;

  for (const area of order) {
    const rows = [];
    const items = byArea[area].sort((a, b) => a.first.localeCompare(b.first));
    let bars = "";
    for (const l of items) {
      tlOrder.push(l.anchor);
      const x0 = x(l.first), x1 = Math.max(x0 + 10, x(l.last));
      const lbl = clipLabel(l.title, 210);
      const labelEnd = x1 + 14 + visualWidth(lbl) + 18;
      if (labelEnd > maxContentRight) maxContentRight = labelEnd;
      let r = rows.findIndex(end => end < x0 - 10);
      if (r < 0) { r = rows.length; rows.push(0); }
      rows[r] = labelEnd;
      const color = `var(--${l.status})`;
      const dots = [...new Set(l.threads.map(t => t.first.slice(0, 10)))]
        .map(dd => `<span class="dot stone s-${l.status}" style="left:${Math.max(0, Math.min(x1 - x0, x(dd + "T12:00:00Z") - x0))}px"></span>`).join("");
      bars += `<div class="bar" data-line="${l.id}" data-anchor="${esc(l.anchor)}" style="left:${x0}px;width:${x1 - x0}px;top:${7 + r * 22}px" title="${esc(l.title)} (${fmt(l.first)} → ${fmt(l.last)})">
        <span class="rail" style="background:${color}"></span>${dots}<span class="lbl" data-line="${l.id}" data-anchor="${esc(l.anchor)}">${esc(lbl)}</span></div>`;
    }
    laneData.push({area, count: items.length, laneH: Math.max(32, 14 + rows.length * 22), bars});
  }

  // Exact track width guarantees zero horizontal overflow outside the table border!
  const trackW = Math.max(availW, Math.ceil(maxContentRight) + 24);
  tlLastTrackW = trackW;
  const niceSteps = [1, 2, 3, 7, 14, 30, 60];
  const minDaysPerTick = 68 / Math.max(pxPerDay, 0.5);
  const tickDays = niceSteps.find(s => s >= minDaysPerTick) || 60;
  let ticks = "";
  const d = new Date(t0);
  d.setHours(0, 0, 0, 0);
  for (; d.getTime() <= t1; d.setDate(d.getDate() + tickDays)) {
    const px = x(d);
    if (px >= 8 && px <= trackW - 52) ticks += `<div class="tl-tick" style="left:${px}px">${fmt(d)}</div>`;
  }

  let html = `<div class="tl-axis-row"><div class="tl-axis-corner">项目 / 泳道</div><div class="tl-axis" style="width:${trackW}px">${ticks}</div></div>`;
  for (const lane of laneData) {
    html += `<div class="lane"><div class="lane-name" title="${esc(lane.area)}"><span>${esc(lane.area)}</span><span class="lane-cnt">${lane.count}</span></div><div class="lane-track" style="width:${trackW}px;height:${lane.laneH}px">${lane.bars}</div></div>`;
  }

  currentIdeaOrder = tlOrder;
  $("#tl").innerHTML = html;
  $("#tl").style.width = (trackW + 138) + "px";

  const pannable = trackW > availW + 4;
  if (scrollEl) {
    scrollEl.classList.toggle("is-pannable", pannable);
    if (!pannable) {
      scrollEl.scrollLeft = 0;
    } else if (anchorTrackRatio != null && anchorOffsetX != null) {
      scrollEl.scrollLeft = Math.max(0, Math.round(anchorTrackRatio * trackW + 138 - anchorOffsetX));
    }
  }
  const fitBtn = $("#tl-zoom-fit"), outBtn = $("#tl-zoom-out"), inBtn = $("#tl-zoom-in");
  if (fitBtn) fitBtn.classList.toggle("is-active", tlZoom === 1);
  if (outBtn) outBtn.disabled = tlZoom <= 1;
  if (inBtn) inBtn.disabled = pxPerDay >= 80;
  if ($("#tl-pan-left")) $("#tl-pan-left").disabled = !pannable;
  if ($("#tl-pan-right")) $("#tl-pan-right").disabled = !pannable;
  syncDrawerSelection();
}

function pipeBadge(p) {
  if (!p) return "";
  const stage = p.stage || "pending_analyze";
  const tipParts = [
    `同步：已入库`,
    `向量化：${p.embedded}/${p.moves} 片段 (${p.embed_state === "done" ? "完成" : p.embed_state === "partial" ? "部分" : "待处理"})`,
    `提炼：${p.analyze_state === "done" ? "已完成" : p.analyze_state === "refused" ? "已拒答" : p.analyze_state === "stale" ? "有新增轮次待重提炼" : "待提炼"}${p.analyzer ? ` (${p.analyzer})` : ""}`,
    `汇总：${p.linked_threads}/${p.threads} 条线索已关联`,
  ];
  return `<span class="pipe-chip pipe-${esc(stage)}" title="${esc(tipParts.join(" · "))}">${label(stage)}</span>`;
}

function renderSessions() {
  const q = $("#q").value.trim().toLowerCase(), area = $("#area").value, tool = $("#tool").value;
  const stage = sessionStage;
  const showArchived = Boolean($("#show-archived")?.checked);
  const ideasBySession = {};
  for (const l of DATA.lines) {
    if (!$("#minor").checked && l.kinds.length && l.kinds.every(k => MINOR.has(k))) continue;
    for (const t of l.threads) (ideasBySession[t.session] ||= []).push([l, t]);
  }

  // First pass: filter by area/tool/archived-project/search so every stage filter pill shows exact counts.
  const baseMatched = [];
  const stageCounts = {linked: 0, pending_link: 0, pending_analyze: 0, pending_embed: 0, no_threads: 0, refused: 0, archived: 0};
  for (const s of [...DATA.sessions].reverse()) {
    if (!area && !showArchived && ARCHIVED_PROJECTS.has(s.area)) continue;
    if (area && s.area !== area && s.project !== area) continue;
    if (tool && s.tool !== tool) continue;
    const ideas = ideasBySession[s.id] || [];
    const hay = [s.title, s.project, s.tool, s.host, ...ideas.map(([l, t]) => t.title + " " + t.quote)].join(" ").toLowerCase();
    if (q && !q.split(/\s+/).every(w => hay.includes(w))) continue;
    const stg = s.pipeline?.stage || "pending_analyze";
    if (stg in stageCounts) stageCounts[stg] += 1;
    baseMatched.push([s, ideas, stg]);
  }

  const activeTotal = showArchived ? baseMatched.length : (baseMatched.length - stageCounts.archived);

  // Uniform clickable stage filter bar (every single chip filters consistently!)
  const pipe = st.pipeline || null;
  const stageDefs = [
    ["", "全部", activeTotal, false, true],
    ["linked", "已汇总", stageCounts.linked, false, true],
    ["pending_link", "待汇总", stageCounts.pending_link, true, false],
    ["pending_analyze", "待提炼", stageCounts.pending_analyze, true, false],
    ["pending_embed", "待向量化", stageCounts.pending_embed, true, false],
    ["no_threads", "无线索", stageCounts.no_threads, false, false],
    ["refused", "已拒答", stageCounts.refused, true, false],
    ["archived", "已归档", stageCounts.archived, false, false],
  ];
  const filterBtns = stageDefs
    .filter(([key, , cnt, , always]) => always || cnt > 0 || stage === key)
    .map(([key, name, cnt, warn]) => {
      const cls = `pipe-stat is-btn${stage === key ? " is-active" : (warn && cnt > 0 ? " is-warn" : "")}`;
      return `<button type="button" class="${cls}" data-set-stage="${esc(key)}">${esc(name)} <b>${cnt}</b></button>`;
    }).join("");
  const barHtml = `<div class="pipeline-bar">
    <div class="pipeline-metrics" role="group" aria-label="按会话处理状态筛选">${filterBtns}</div>
    <div class="pipeline-sync-time">${pipe?.latest_sync ? `最近同步：${esc(fmtDateTime(pipe.latest_sync))}` : "等待同步"}${APP_TZ ? ` (${esc(APP_TZ)})` : ""}</div>
  </div>`;

  const visibleNoThreadIds = baseMatched.filter(([, , stg]) => stg === "no_threads").map(([s]) => s.id);
  const actionBannerHtml = (stage === "no_threads" && visibleNoThreadIds.length > 0)
    ? `<div class="session-action-banner">
        <span>当前有 <b>${visibleNoThreadIds.length}</b> 条已分析但未提取出想法线索的会话（常见于一次性问答或杂项操作）。可逐条「归档」移出待办、点击「重新提炼」，或一键批量清理：</span>
        <button type="button" class="btn btn-ghost btn-xs" data-archive-no-threads="${esc(visibleNoThreadIds.join(","))}">一键归档当前 ${visibleNoThreadIds.length} 条无线索会话</button>
      </div>`
    : "";

  const byDay = new Map();
  for (const [s, ideas, stg] of baseMatched) {
    if (stage) {
      if (stg !== stage) continue;
    } else if (!showArchived && stg === "archived") {
      continue;
    }
    const day = fmtDay(s.started);
    if (!byDay.has(day)) byDay.set(day, []);
    byDay.get(day).push([s, ideas, stg]);
  }
  let html = barHtml + actionBannerHtml;
  let count = 0;
  for (const [day, items] of byDay) {
    count += items.length;
    html += `<div class="day-group"><div class="day">${day}${APP_TZ ? ` · ${esc(APP_TZ)}` : ""}</div>`;
    for (const [s, ideas, stg] of items) {
      const projTip = s.auto_project ? `已手动归属，原识别：${s.auto_project} · ${s.cwd || ""}` : (s.cwd || s.project);
      let sessStateBtns = "";
      if (stg === "no_threads" || stg === "refused") {
        sessStateBtns = `<button type="button" class="btn btn-ghost btn-xs" data-mark-session="${esc(s.id)}" data-session-state="archived" title="标记为已归档，不再挂在无线索列表">归档</button>`
          + `<button type="button" class="btn btn-ghost btn-xs" data-reanalyze-session="${esc(s.id)}" title="重置提炼缓存以便重新分析">重新提炼</button>`;
      } else if (stg === "archived") {
        sessStateBtns = `<button type="button" class="btn btn-ghost btn-xs" data-mark-session="${esc(s.id)}" data-session-state="open" title="恢复此会话的正常状态">恢复</button>`
          + `<button type="button" class="btn btn-ghost btn-xs" data-reanalyze-session="${esc(s.id)}" title="恢复并重置为待提炼">重新提炼</button>`;
      }
      html += `<div class="srow${stg === "archived" ? " is-archived" : ""}">
        <span class="t" title="${esc(fmtDateTime(s.started))}">${esc(fmtTime(s.started))}</span>
        <span class="p" title="${esc(projTip)}">${toolChip(s.tool)}${s.local ? "" : `<span class="chip">${esc(s.host)}</span>`}<span>${esc(s.project)}${ARCHIVED_PROJECTS.has(s.area) ? " · 归档" : ""}</span></span>
        <span class="ttl">
          <span>${esc(s.title || "（未命名）")}</span>
          ${pipeBadge(s.pipeline)}
          <span class="chip">${s.turns} 条提问</span>
          ${sessStateBtns}
          <button type="button" class="btn btn-ghost btn-xs" data-assign-session-project="${esc(s.id)}">改项目</button>
          <button type="button" class="btn btn-ghost btn-xs" data-inspect-session="${esc(s.id)}">查看轮次</button>
          ${cmdChip(resumeCmd(s.id))}
        </span>
        ${ideas.length ? `<span class="ideas">${ideas.map(([l, t]) => `<span class="chip" data-line="${l.id}" data-anchor="${esc(l.anchor)}"><span class="stone s-${t.status}"></span>${esc(t.title)}</span>`).join("")}</span>` : ""}
      </div>`;
    }
    html += `</div>`;
  }
  $("#view-sessions").innerHTML = count ? html : `${barHtml}${actionBannerHtml}<div class="empty">暂无匹配的会话。</div>`;
}

// ---- Habits Charts ----
const MODES = [["drive", "简短确认", "--s1"], ["steer", "简短指令", "--s2"], ["ask", "提问", "--s3"], ["deep", "长提示", "--s4"]];
const pct = (a, b) => b ? Math.round(100 * a / b) : 0;
const wk = w => fmt(w + "T12:00:00Z");
const nice = m => { const s = [1, 2, 5, 10, 15, 20, 30, 60, 90, 120, 180, 240]; const step = s.find(x => m / x <= 5) || 60; return [step, Math.ceil(m / step) * step || step]; };
const tipAttr = html => `data-tip="${esc(html)}" tabindex="0"`;
const tile = (lbl, val, sub) => `<div class="tile"><div class="label">${esc(lbl)}</div><div class="value">${esc(val)}</div><div class="sub">${esc(sub)}</div></div>`;
const table = (head, rows) => `<details><summary>查看数据表</summary><div class="tablewrap"><table class="data"><tr>${head.map(h => `<th>${esc(h)}</th>`).join("")}</tr>${rows.map(r => `<tr>${r.map(c => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</table></div></details>`;
const chart = (title, note, body, tbl) => `<div class="chart"><h4>${esc(title)}</h4><div class="note">${esc(note)}</div>${body}${tbl || ""}</div>`;

function heatmap() {
  const g = H.rhythm.grid, cw = 22, ch = 18, gap = 3, left = 36, top = 18;
  const vals = g.flat().filter(v => v > 0).sort((a, b) => a - b);
  const q = k => vals[Math.min(vals.length - 1, Math.floor(vals.length * k / 7))];
  const bin = v => { if (!v) return 0; let b = 1; for (let k = 1; k < 7; k++) if (v >= q(k)) b = k + 1; return b; };
  let svg = `<svg viewBox="0 0 ${left + 24 * (cw + gap)} ${top + 7 * (ch + gap)}" width="${left + 24 * (cw + gap)}" role="img" aria-label="按星期与小时统计的提问数量">`;
  for (let h = 0; h < 24; h += 3) svg += `<text x="${left + h * (cw + gap) + cw / 2}" y="12" text-anchor="middle">${String(h).padStart(2, "0")}</text>`;
  g.forEach((row, d) => {
    svg += `<text x="0" y="${top + d * (ch + gap) + 13}">${["周一", "周二", "周三", "周四", "周五", "周六", "周日"][d]}</text>`;
    row.forEach((v, h) => svg += `<rect class="hit" x="${left + h * (cw + gap)}" y="${top + d * (ch + gap)}" width="${cw}" height="${ch}" rx="4" fill="var(--q${bin(v)})" ${tipAttr(`<b>${v}</b> 条提问<br>${["周一", "周二", "周三", "周四", "周五", "周六", "周日"][d]} ${String(h).padStart(2, "0")}:00–${String(h + 1).padStart(2, "0")}:00`)}></rect>`);
  });
  svg += `</svg>`;
  const legend = `<div class="legend">较少 ${[1, 3, 5, 7].map(b => `<i style="background:var(--q${b})"></i>`).join("")} 较多</div>`;
  const hoursList = H.rhythm.hours.filter(x => x.n);
  return chart("活跃时段", `按星期与小时统计提问，时区：${H.timezone}。`, legend + `<div class="plot">${svg}</div>`,
    table(["小时", "提问", "确认占比 %", "问题占比 %", "字符数中位数"], hoursList.map(x => [String(x.hour).padStart(2, "0") + ":00", x.n,
      pct(x.modes.drive || 0, x.n), pct(x.modes.ask || 0, x.n), x.median_chars])));
}

function modeColumns() {
  const W = H.weeks, bw = 20, band = 34, top = 8, ph = 170, left = 30, right = 120;
  const width = left + W.length * band + right;
  let svg = `<svg viewBox="0 0 ${width} ${top + ph + 24}" width="${width}" role="img" aria-label="每周提问方式">`;
  [0, 25, 50, 75, 100].forEach(t => {
    const y = top + ph - ph * t / 100;
    svg += `<line x1="${left}" x2="${width - right + 6}" y1="${y}" y2="${y}" stroke="var(--grid)"/><text x="${left - 6}" y="${y + 4}" text-anchor="end">${t}%</text>`;
  });
  W.forEach((w, i) => {
    const x = left + i * band + (band - bw) / 2;
    let y = top + ph;
    const present = MODES.filter(([m]) => w.modes[m]);
    present.forEach(([m, lbl, color], j) => {
      const hgt = ph * (w.modes[m] / w.prompts);
      const h2 = Math.max(0, hgt - 2);
      y -= hgt;
      const isTop = j === present.length - 1, r = Math.min(4, h2);
      const d = isTop ? `M${x},${y + h2}V${y + r + 2}Q${x},${y + 2} ${x + r},${y + 2}H${x + bw - r}Q${x + bw},${y + 2} ${x + bw},${y + r + 2}V${y + h2}Z`
                      : `M${x},${y + 2}H${x + bw}V${y + hgt}H${x}Z`;
      svg += `<path class="hit" d="${d}" fill="var(${color})" ${tipAttr(`<b>${pct(w.modes[m], w.prompts)}%</b> ${lbl}<br>${wk(w.week)} 所在周 · ${w.modes[m]} / ${w.prompts} 条提问`)}></path>`;
      if (i === W.length - 1 && hgt >= 13) svg += `<text x="${x + bw + 8}" y="${y + hgt / 2 + 4}">${lbl} ${pct(w.modes[m], w.prompts)}%</text>`;
    });
    if (i % 2 === 0 || i === W.length - 1) svg += `<text x="${x + bw / 2}" y="${top + ph + 16}" text-anchor="middle">${wk(w.week)}</text>`;
  });
  svg += `</svg>`;
  const legend = `<div class="legend">${MODES.map(([m, l, c]) => `<span><i style="background:var(${c})"></i>${l}</span>`).join("")}</div>`;
  return chart("每周提问方式", "各类提问占比：简短确认、简短指令、提问与超过 280 字符的长提示。",
    legend + `<div class="plot">${svg}</div>`,
    table(["所在周", "提问", ...MODES.map(m => m[1] + " %"), "会话", "新想法"],
      W.map(w => [wk(w.week), w.prompts, ...MODES.map(([m]) => pct(w.modes[m] || 0, w.prompts)), w.sessions, w.new_ideas])));
}

function lineChart(title, note, pts, unit, color) {
  if (!pts.length) return chart(title, note, '<div class="empty">暂无足够数据</div>');
  const id = "lc" + (++lineId), width = 460, height = 190, left = 36, right = 70, top = 12, bottom = 24;
  const ys = pts.map(p => p.y).filter(v => v != null);
  const [step, max] = nice(Math.max(...ys, 1));
  const X = i => left + (pts.length === 1 ? 0 : i * (width - left - right) / (pts.length - 1));
  const Y = v => top + (height - top - bottom) * (1 - v / max);
  let svg = `<svg id="${id}" viewBox="0 0 ${width} ${height}" width="100%" role="img" aria-label="${esc(title)}">`;
  for (let t = 0; t <= max; t += step) svg += `<line x1="${left}" x2="${width - right}" y1="${Y(t)}" y2="${Y(t)}" stroke="var(--grid)"/><text x="${left - 6}" y="${Y(t) + 4}" text-anchor="end">${t}</text>`;
  pts.forEach((p, i) => { if ((i % 3 === 0 && pts.length - 1 - i >= 2) || i === pts.length - 1) svg += `<text x="${X(i)}" y="${height - 6}" text-anchor="middle">${esc(p.label)}</text>`; });
  const path = pts.map((p, i) => p.y == null ? "" : `${i && pts[i - 1].y != null ? "L" : "M"}${X(i)},${Y(p.y)}`).join("");
  svg += `<path d="${path}" fill="none" stroke="var(${color})" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>`;
  const li = pts.length - 1, last = pts[li];
  if (last.y != null) {
    svg += `<circle cx="${X(li)}" cy="${Y(last.y)}" r="4" fill="var(${color})" stroke="var(--panel)" stroke-width="2"/>`;
    svg += `<text class="strong" x="${X(li) + 9}" y="${Y(last.y) + 4}">${last.y} ${unit}</text>`;
  }
  svg += `<line class="xh" x1="0" x2="0" y1="${top}" y2="${height - bottom}" stroke="var(--axis)" visibility="hidden"/>`;
  svg += `<rect class="overlay" x="${left - 10}" y="0" width="${width - left - right + 20}" height="${height}" fill="transparent" tabindex="0"/></svg>`;
  lineSpecs[id] = {pts, X, unit, color, width};
  return chart(title, note, `<div class="plot">${svg}</div>`, table(["所在周", unit], pts.map(p => [p.label, p.y ?? "–"])));
}

function wireLines() {
  for (const [id, sp] of Object.entries(lineSpecs)) {
    const svg = document.getElementById(id);
    if (!svg) continue;
    const xh = svg.querySelector(".xh"), ov = svg.querySelector(".overlay");
    const at = (i, cx, cy) => {
      const p = sp.pts[i];
      xh.setAttribute("x1", sp.X(i)); xh.setAttribute("x2", sp.X(i)); xh.setAttribute("visibility", "visible");
      showTip(`<b>${p.y ?? "–"} ${esc(sp.unit)}</b><br><span class="k" style="background:var(${sp.color})"></span>${esc(p.label)} 所在周${p.n ? ` · ${p.n} 个样本` : ""}`, cx, cy);
    };
    ov.addEventListener("pointermove", e => {
      const r = svg.getBoundingClientRect(), vx = (e.clientX - r.left) * sp.width / r.width;
      let best = 0; sp.pts.forEach((p, i) => { if (Math.abs(sp.X(i) - vx) < Math.abs(sp.X(best) - vx)) best = i; });
      at(best, e.clientX, e.clientY);
    });
    ov.addEventListener("pointerleave", () => { xh.setAttribute("visibility", "hidden"); hideTip(); });
  }
}

function hbars(title, note, rows, total) {
  if (!rows.length) return chart(title, note, '<div class="empty">暂无数据</div>');
  const width = 460, left = 120, right = 76, rowH = 26, bh = 14;
  const max = Math.max(...rows.map(r => r[1]), 1);
  let svg = `<svg viewBox="0 0 ${width} ${rows.length * rowH + 4}" width="100%" role="img" aria-label="${esc(title)}">`;
  rows.forEach(([lbl, v], i) => {
    const y = i * rowH + (rowH - bh) / 2, w = Math.max(2, (width - left - right) * v / max), r = Math.min(4, w);
    svg += `<text x="${left - 8}" y="${y + 11}" text-anchor="end">${esc(lbl)}</text>`;
    svg += `<path class="hit" d="M${left},${y}H${left + w - r}Q${left + w},${y} ${left + w},${y + r}V${y + bh - r}Q${left + w},${y + bh} ${left + w - r},${y + bh}H${left}Z" fill="var(--s1)" ${tipAttr(`<b>${v}</b> · ${pct(v, total)}%<br>${esc(lbl)}`)}></path>`;
    svg += `<text class="strong" x="${left + w + 6}" y="${y + 11}">${v} · ${pct(v, total)}%</text>`;
  });
  svg += `</svg>`;
  return chart(title, note, `<div class="plot">${svg}</div>`, table(["", "数量", "%"], rows.map(([l, v]) => [l, v, pct(v, total)])));
}

let habitsTab = "overview";

function renderHabits() {
  if (!H.n_prompts) { $("#view-habits").innerHTML = '<div class="empty">点击「同步」后即可查看使用习惯。</div>'; return; }
  Object.keys(lineSpecs).forEach(k => delete lineSpecs[k]);
  const S = H.summary, fw = H.focus.by_week, lw = H.latency.by_week;
  const qo = H.questions.outcomes, qTotal = S.questions_asked;
  const num = v => v == null ? "–" : Math.round(v * 10) / 10;
  const left = H.questions.left_behind.slice(0, 20);
  const eff = st.effort;
  const moves = st.handoffs || [];

  let html = `<div class="habits-bar">
    <div class="habits-tabs" role="tablist">
      <button type="button" data-htab="overview" aria-selected="${habitsTab === "overview"}">核心概览与图表</button>
      <button type="button" data-htab="details" aria-selected="${habitsTab === "details"}">遗留问题与明细 (${left.length})</button>
    </div>
    <span class="habits-meta">共 ${H.n_prompts} 条提问 · 时区：${esc(H.timezone || APP_TZ || "本地")}</span>
  </div>`;

  // Top 6 compact KPI tiles always visible
  html += `<div class="tiles">
    ${tile("连续专注时长", `${num(S.focus_minutes.recent)} 分钟`, `近 4 周中位数 · 初期 ${num(S.focus_minutes.first)} 分钟`)}
    ${tile("回复间隔", `${num(S.reply_minutes.recent)} 分钟`, `近 4 周中位数 · 初期 ${num(S.reply_minutes.first)} 分钟`)}
    ${tile("简短确认占比", `${S.go_on_pct.recent}%`, `近 4 周 · 初期 ${S.go_on_pct.first}%`)}
    ${tile("被落下的问题", `${S.questions_left_pct}%`, `${S.questions_left} / ${qTotal} 次助手提问`)}
    ${tile("采纳推荐", `${S.recommendation_taken_pct}%`, `${S.recommendation_taken}/${S.recommendation_offered} · ${S.dialogs_dismissed_pct}% 关闭`)}
    ${S.queued_pct ? tile("工作期间补充提问", `${S.queued_pct.recent}%`, `近 4 周 · 初期 ${S.queued_pct.first}%`) : ""}
  </div>`;

  if (habitsTab === "overview") {
    // 2-column compact Bento charts (fits cleanly without sprawling across 5 screens)
    html += `<div class="bento-2">${heatmap()}${modeColumns()}</div>`;
    html += `<div class="bento-2">
      ${lineChart("每周连续专注时长", "同一话题连续专注分钟数中位数（排除 >45 分钟停顿）。",
        fw.map(x => ({label: wk(x.week), y: x.median_minutes, n: x.n})), "分钟", "--s1")}
      ${lineChart("每周回复间隔", "助手回复结束到下次提问的分钟数中位数。",
        lw.map(x => ({label: wk(x.week), y: x.median_minutes, n: x.n})), "分钟", "--s1")}
    </div>`;

    const order = ["answered", "go on", "answered later", "switched topic", "session ended"];
    const dist = H.focus.distribution;
    html += `<div class="bento-2">
      ${hbars("助手提问之后", "你下一条消息的去向。", order.filter(k => qo[k]).map(k => [label(k), qo[k]]), qTotal)}
      ${hbars("专注时长分布", "同一话题连续 2 次以上提问的时长分布（分钟）。", dist.map(d => [d.bucket + " 分钟", d.n]), dist.reduce((a, d) => a + d.n, 0))}
    </div>`;

    const effortCard = (eff && eff.by_outcome.some(b => b.minutes))
      ? (() => {
        const total = eff.by_outcome.reduce((a, b) => a + b.minutes, 0);
        return chart("时间花在了哪里", "按想法最终状态统计活跃时长与输出 token。",
          `<div class="tablewrap"><table class="data"><tr><th>状态</th><th>想法</th><th>时长</th><th>占比</th><th>输出 token</th></tr>${eff.by_outcome.map(b =>
            `<tr><td>${label(b.outcome)}</td><td>${b.ideas}</td><td>${hours(b.minutes)}</td><td>${pct(b.minutes, total)}%</td><td>${tokens(b.tokens_out)}</td></tr>`).join("")}</table></div>`);
      })()
      : "";
    const lifeCard = chart("想法生命周期", `${H.ideas.n} 个想法，其中 ${H.ideas.multi_session} 个跨会话持续演化。`,
      `<div class="tablewrap"><table class="data"><tr><th>状态</th><th>想法</th><th>首末间隔（天）</th><th>当天完成</th></tr>${H.ideas.by_status.map(r =>
        `<tr><td><span class="stone s-${r.status}"></span> ${label(r.status)}</td><td>${r.n}</td><td>${r.median_days}</td><td>${pct(r.same_day, r.n)}%</td></tr>`).join("")}</table></div>`);
    html += `<div class="bento-2">${effortCard || lifeCard}${effortCard ? lifeCard : ""}</div>`;

    if (moves.length) {
      html += chart("跨工具延续的想法", "从一个 Agent 工具流转到另一个工具继续的想法。",
        `<div class="tablewrap"><table class="data"><tr><th>来源 → 去向</th><th>想法</th><th>已交付</th><th>待继续</th><th>最近</th></tr>${moves.map(p =>
          `<tr><td>${esc(p.from)} → ${esc(p.to)}</td><td>${p.ideas}</td><td>${p.shipped}</td><td>${p.open}</td><td>${p.examples.slice(0, 2).map(e => `${fmt(e.at)} “${esc(e.title)}”`).join("<br>")}</td></tr>`).join("")}</table></div>`);
    }
  } else {
    // Tab 2: Detailed lists grouped cleanly in 2-column Bento
    html += `<div class="bento-2">`;
    html += chart("被落下的问题", "以问题结尾、但下一次提问切换了话题或会话已结束的回复。",
      left.length
        ? `<ul class="left">${left.map(x => { const s = sessById[x.session] || {};
          return `<li><span class="q">“${esc(x.question)}”</span><div class="n">${fmt(x.ts)} · ${esc(s.project || "")} · ${x.outcome === "session ended" ? "会话结束" : "下一条：" + esc(x.next)} · ${cmdChip(resumeCmd(x.session))}</div></li>`; }).join("")}</ul>`
        : '<div class="empty">暂无被落下的问题</div>');
    html += chart("最长专注片段", "在同一件事上连续停留最久的片段。",
      `<ul class="left">${H.focus.longest.slice(0, 10).map(x => `<li><b>${Math.round(x.minutes / 6) / 10} 小时</b> · ${x.prompts} 条提问<div class="n">${fmt(x.start)} · ${esc((sessById[x.session] || {}).project || "")} · “${esc(x.prompt)}”</div></li>`).join("")}</ul>`);
    html += `</div><div class="bento-2">`;
    html += chart("切换最频繁的日子", "30 分钟内在不同会话之间切换的次数。",
      `<div class="tablewrap"><table class="data"><tr><th>日期</th><th>切换次数</th><th>会话</th><th>提问</th></tr>${H.juggling.busiest.map(d =>
        `<tr><td>${fmt(d.day + "T12:00:00Z")}</td><td>${d.switches}</td><td>${d.sessions}</td><td>${d.prompts}</td></tr>`).join("")}</table></div>`);
    html += (eff && eff.unfinished.length)
      ? chart("投入较多但尚未完成", "耗时较多，却已放弃、忽略、暂缓或沉寂的想法。",
        `<ul class="left">${eff.unfinished.slice(0, 10).map(x => `<li><b>${hours(x.minutes)}</b>${x.tokens_out ? " · " + tokens(x.tokens_out) + " tokens" : ""} · “${esc(x.title)}”<div class="n">${label(x.outcome)} · 最近 ${fmt(x.last)}</div></li>`).join("")}</ul>`)
      : chart("投入较多但尚未完成", "耗时较多但未完成的想法。", '<div class="empty">暂无记录</div>');
    html += `</div>`;
  }

  $("#view-habits").innerHTML = html;
  $("#view-habits").querySelectorAll("[data-htab]").forEach(btn => btn.onclick = () => {
    habitsTab = btn.dataset.htab;
    renderHabits();
  });
  wireLines();
}

// ---- Tooltip ----
function showTip(html, x, y) {
  const t = $("#tip"); t.innerHTML = html; t.hidden = false;
  t.style.left = Math.min(innerWidth - t.offsetWidth - 10, x + 14) + "px";
  t.style.top = Math.max(8, y - t.offsetHeight - 12) + "px";
}
const hideTip = () => { $("#tip").hidden = true; };

// ---- Unified Settings Center (General / Schedule / Projects / Agent Hub) ----
let settingsTab = "general";

function settingsTabsHtml(active) {
  const tabs = [["general", "常规与状态"], ["schedule", "定时整理"], ["projects", "项目管理"], ["agent", "Agent 接入"]];
  return `<div class="settings-tabs" role="tablist">${tabs.map(([id, name]) =>
    `<button type="button" role="tab" data-stab="${id}" aria-selected="${active === id}">${name}</button>`
  ).join("")}</div>`;
}

function renderSettingsGeneral(container) {
  const theme = currentTheme();
  const embedOk = Boolean(HEALTH_INFO?.embed_configured);
  const analysisReady = HEALTH_INFO?.analysis_configured !== false;
  const pipeInfo = pipelineSummaryText(st.pipeline);

  container.innerHTML = `
    <div class="settings-card">
      <div class="settings-card-head">
        <h3>主题外观</h3>
        <div class="theme-segment" role="group" aria-label="选择主题颜色">
          <button type="button" data-set-theme="auto" aria-pressed="${theme === "auto"}">跟随系统</button>
          <button type="button" data-set-theme="light" aria-pressed="${theme === "light"}">浅色</button>
          <button type="button" data-set-theme="dark" aria-pressed="${theme === "dark"}">深色</button>
        </div>
      </div>
      <div class="settings-desc">偏好保存在当前浏览器本地，立即生效。</div>
    </div>

      <div class="settings-card">
        <div class="settings-card-head">
          <h3>外部向量化服务状态</h3>
          <span class="status-pill${embedOk ? "" : " warn"}">${embedOk ? (LIVE ? "已配置" : "演示模式") : "未配置"}</span>
        </div>
        <div style="font-size:13px;font-weight:600;margin-bottom:3px">${esc(HEALTH_INFO?.embed_model || "未配置向量模型")}</div>
        <div style="font-size:11.5px;color:var(--muted);margin-bottom:8px;word-break:break-all">${esc(HEALTH_INFO?.embed_endpoint || "请在 .env 或 config.toml 的 [embeddings] 段配置外部向量服务")}</div>
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
          <button type="button" class="btn btn-ghost btn-xs" id="btn-test-embed">测试向量连通性</button>
          <span id="embed-test-res" style="font-size:12px;color:var(--muted)"></span>
        </div>
      </div>

      <div class="settings-card">
        <div class="settings-card-head">
          <h3>会话处理进度与快捷任务</h3>
          ${pipeInfo.text ? `<span class="status-pill${pipeInfo.warn ? " warn" : ""}">${esc(pipeInfo.text)}</span>` : ""}
        </div>
        ${pipeInfo.tip ? `<div class="settings-desc">${esc(pipeInfo.tip)}</div>` : ""}
        <div style="display:flex;flex-wrap:wrap;gap:6px">
          <button type="button" class="btn btn-ghost btn-sm" id="st-pull">同步</button>
          <button type="button" class="btn btn-ghost btn-sm" id="st-link">汇总</button>
          <button type="button" class="btn btn-primary btn-sm" id="st-run" ${analysisReady ? "" : "disabled"}>分析</button>
          <button type="button" class="btn btn-ghost btn-sm" id="st-goto-sessions">前往会话记录</button>
        </div>
      </div>

    ${LIVE && AUTH_REQUIRED ? `
      <div class="settings-card">
        <div class="settings-card-head">
          <h3>访问密钥会话</h3>
          <button type="button" class="btn btn-danger btn-sm" id="st-logout">退出登录</button>
        </div>
        <div class="settings-desc">当前浏览器已通过 <code>KIFU_AUTH_KEY</code> 验证，退出后需重新输入密钥。</div>
      </div>
    ` : ""}
  `;

  container.querySelectorAll("[data-set-theme]").forEach(btn => btn.onclick = () => {
    applyTheme(btn.dataset.setTheme);
    renderSettingsGeneral(container);
  });
  $("#btn-test-embed")?.addEventListener("click", async () => {
    const btn = $("#btn-test-embed"), out = $("#embed-test-res");
    btn.disabled = true; out.textContent = "测试中…";
    try {
      const res = await send("POST", "api/embeddings/test", {});
      out.style.color = "var(--ok)";
      out.textContent = `正常 · ${res.dimensions} 维 · ${res.latency_ms}ms`;
    } catch (ex) {
      out.style.color = "var(--danger)";
      out.textContent = ex.message;
    } finally {
      btn.disabled = false;
    }
  });
  $("#st-pull")?.addEventListener("click", () => { closeModal(); startJobKind("pull"); });
  $("#st-link")?.addEventListener("click", () => { closeModal(); startJobKind("link"); });
  $("#st-run")?.addEventListener("click", () => { closeModal(); startJobKind("run"); });
  $("#st-goto-sessions")?.addEventListener("click", () => {
    sessionStage = pipeInfo.targetStage || "";
    closeModal();
    show("sessions");
  });
  $("#st-logout")?.addEventListener("click", async () => {
    closeModal();
    try { await fetch("api/auth/logout", {method: "POST"}); } catch (e) {}
    showAuthGate();
  });
}

async function renderSettingsSchedule(container) {
  container.innerHTML = '<div class="empty">正在读取定时整理配置…</div>';
  try {
    const sc = await apiFetch("api/schedule");
    const presetIntervals = [30, 60, 180, 360, 720, 1440];
    const isCustomInterval = !presetIntervals.includes(Number(sc.interval_minutes));
    container.innerHTML = `
      <form id="sched-form" class="settings-card">
        <div class="settings-card-head">
          <h3>自动定时同步与整理</h3>
          <label class="toggle-chip" style="font-weight:600;color:var(--ink)">
            <input type="checkbox" id="sched-enabled" ${sc.enabled ? "checked" : ""}>
            <span>启用定时任务</span>
          </label>
        </div>
        <div class="settings-desc">服务在后台按计划自动拉取归档、扫描新会话并整理汇总；若此时已有手动任务在运行会自动让行。</div>

        <div class="sched-grid">
          <div class="sched-field">
            <label for="sched-kind">整理模式</label>
            <select id="sched-kind">
              <option value="pull" ${sc.kind === "pull" ? "selected" : ""}>仅同步（拉取并扫描，不调模型）</option>
              <option value="sync_link" ${sc.kind === "sync_link" ? "selected" : ""}>同步并汇总（同步 + 向量化 + 聚类，免分析 API）</option>
              <option value="run" ${sc.kind === "run" ? "selected" : ""} ${sc.analysis_configured ? "" : "disabled"}>全量分析整理（同步 + 大模型分析 + 汇总 + Git 核实）</option>
            </select>
          </div>

          <div class="sched-field">
            <label for="sched-mode">触发方式</label>
            <select id="sched-mode">
              <option value="interval" ${sc.mode === "interval" ? "selected" : ""}>按固定间隔循环</option>
              <option value="daily" ${sc.mode === "daily" ? "selected" : ""}>每天定时执行（${esc(sc.timezone || APP_TZ || "UTC")}）</option>
            </select>
          </div>

          <div class="sched-field" id="sched-interval-wrap" ${sc.mode === "daily" ? "hidden" : ""}>
            <label for="sched-interval">执行间隔</label>
            <select id="sched-interval">
              <option value="30" ${sc.interval_minutes == 30 ? "selected" : ""}>每 30 分钟</option>
              <option value="60" ${sc.interval_minutes == 60 ? "selected" : ""}>每 1 小时</option>
              <option value="180" ${sc.interval_minutes == 180 ? "selected" : ""}>每 3 小时（推荐）</option>
              <option value="360" ${sc.interval_minutes == 360 ? "selected" : ""}>每 6 小时</option>
              <option value="720" ${sc.interval_minutes == 720 ? "selected" : ""}>每 12 小时</option>
              <option value="1440" ${sc.interval_minutes == 1440 ? "selected" : ""}>每 24 小时</option>
              ${isCustomInterval ? `<option value="${sc.interval_minutes}" selected>每 ${sc.interval_minutes} 分钟</option>` : ""}
            </select>
          </div>

          <div class="sched-field" id="sched-daily-wrap" ${sc.mode === "daily" ? "" : "hidden"}>
            <label for="sched-daily-time">每日执行时间（${esc(sc.timezone || APP_TZ || "UTC")}）</label>
            <input id="sched-daily-time" type="time" value="${esc(sc.daily_time || "03:00")}" required>
          </div>
        </div>

        <div class="sched-status-box">
          <div><span>当前状态</span><b>${sc.enabled ? "已启用" : "未启用"}</b></div>
          <div><span>下次预计执行</span><b>${sc.next_run ? esc(fmtDateTime(sc.next_run)) : "—"}</b></div>
          <div><span>上次自动执行</span><b>${sc.last_run ? `${esc(fmtDateTime(sc.last_run))} (${label(sc.last_status || "done")})` : "尚未运行"}</b></div>
        </div>
        ${sc.last_error ? `<div class="auth-error" style="margin-top:8px">上次错误：${esc(sc.last_error)}</div>` : ""}

        <div class="sched-actions">
          <button type="submit" class="btn btn-primary btn-sm" id="sched-save">保存计划</button>
          <button type="button" class="btn btn-ghost btn-sm" id="sched-run-now">立即试运行一次</button>
        </div>
      </form>
    `;

    const modeSel = $("#sched-mode");
    modeSel.onchange = () => {
      const isDaily = modeSel.value === "daily";
      $("#sched-interval-wrap").hidden = isDaily;
      $("#sched-daily-wrap").hidden = !isDaily;
    };

    $("#sched-form").onsubmit = async e => {
      e.preventDefault();
      const btn = $("#sched-save");
      btn.disabled = true;
      try {
        const updated = await send("PUT", "api/schedule", {
          enabled: $("#sched-enabled").checked,
          mode: $("#sched-mode").value,
          interval_minutes: Number($("#sched-interval").value || 180),
          daily_time: $("#sched-daily-time").value || "03:00",
          kind: $("#sched-kind").value,
        });
        if (HEALTH_INFO) {
          HEALTH_INFO.schedule_enabled = updated.enabled;
          HEALTH_INFO.schedule_next_run = updated.next_run;
        }
        toast(updated.enabled ? "定时整理计划已启用" : "定时整理计划已保存（未启用）", "ok");
        renderSettingsSchedule(container);
      } catch (ex) {
        btn.disabled = false;
        toast("保存失败：" + ex.message, "error");
      }
    };

    $("#sched-run-now").onclick = async () => {
      try {
        const j = await send("POST", "api/schedule/run-now", {});
        closeModal();
        followJob(j.id);
        toast(`已启动「${label(j.kind)}」任务`, "ok");
      } catch (ex) { toast("启动失败：" + ex.message, "error"); }
    };
  } catch (ex) {
    container.innerHTML = `<div class="auth-error">${esc(ex.message)}</div>`;
  }
}

function renderSettingsProjects(container) {
  const active = PROJECTS_LIST.filter(p => !p.archived);
  const archived = PROJECTS_LIST.filter(p => p.archived);
  const rowHtml = p => `
    <div class="proj-row${p.archived ? " is-archived" : ""}">
      <div class="proj-info">
        <div class="proj-name">
          <span>${esc(p.name)}</span>
          ${p.archived ? `<span class="chip is-archived">已归档</span>` : ""}
          ${p.custom ? `<span class="chip">自定义</span>` : ""}
        </div>
        <div class="proj-sub">${p.sessions} 次会话 · ${p.open_ideas} 个待继续 / ${p.total_ideas} 个想法${p.note ? ` · ${esc(p.note)}` : ""}</div>
      </div>
      <div class="proj-ops">
        <button type="button" class="btn btn-ghost btn-xs" data-proj-filter="${esc(p.name)}">查看</button>
        <button type="button" class="btn btn-ghost btn-xs" data-proj-archive="${esc(p.name)}" data-next-arch="${p.archived ? "0" : "1"}">${p.archived ? "取消归档" : "归档"}</button>
        ${p.custom && p.sessions === 0 && p.total_ideas === 0 ? `<button type="button" class="btn btn-danger btn-xs" data-proj-delete="${esc(p.name)}">删除</button>` : ""}
      </div>
    </div>
  `;

  container.innerHTML = `
    <form id="proj-create-form" class="proj-form">
      <input id="proj-new-name" type="text" placeholder="输入新项目名称（如 kifu、my-app）" required>
      <input id="proj-new-note" type="text" placeholder="备注（可选）">
      <button type="submit" class="btn btn-primary btn-sm">新建项目</button>
    </form>
    <div class="proj-section-title"><span>活跃项目</span><span>${active.length} 个</span></div>
    <div class="proj-list">${active.length ? active.map(rowHtml).join("") : '<div style="color:var(--muted);font-size:12.5px;padding:6px 0">暂无活跃项目</div>'}</div>
    ${archived.length ? `
      <div class="proj-section-title"><span>已归档项目（默认在列表中隐藏）</span><span>${archived.length} 个</span></div>
      <div class="proj-list">${archived.map(rowHtml).join("")}</div>
    ` : ""}
  `;

  $("#proj-create-form").onsubmit = async e => {
    e.preventDefault();
    const name = $("#proj-new-name").value.trim();
    const note = $("#proj-new-note").value.trim();
    if (!name) return;
    try {
      await send("POST", "api/projects", {name, note});
      await refreshReport();
      toast(`项目「${name}」已创建`, "ok");
      renderSettingsProjects(container);
    } catch (ex) { toast("创建失败：" + ex.message, "error"); }
  };
  container.querySelectorAll("[data-proj-filter]").forEach(btn => btn.onclick = () => {
    $("#area").value = btn.dataset.projFilter;
    closeModal();
    render();
  });
  container.querySelectorAll("[data-proj-archive]").forEach(btn => btn.onclick = async () => {
    const name = btn.dataset.projArchive;
    const arch = btn.dataset.nextArch === "1";
    btn.disabled = true;
    try {
      await send("PUT", `api/projects/${encodeURIComponent(name)}/archive`, {archived: arch});
      await refreshReport();
      toast(arch ? `已归档项目「${name}」` : `已恢复项目「${name}」`, "ok");
      renderSettingsProjects(container);
    } catch (ex) {
      btn.disabled = false;
      toast("操作失败：" + ex.message, "error");
    }
  });
  container.querySelectorAll("[data-proj-delete]").forEach(btn => btn.onclick = async () => {
    const name = btn.dataset.projDelete;
    btn.disabled = true;
    try {
      await apiFetch(`api/projects/${encodeURIComponent(name)}`, {method: "DELETE"});
      await refreshReport();
      toast(`已删除空项目「${name}」`, "ok");
      renderSettingsProjects(container);
    } catch (ex) {
      btn.disabled = false;
      toast("删除失败：" + ex.message, "error");
    }
  });
}

async function renderSettingsAgent(container) {
  container.innerHTML = '<div class="empty">正在加载接入状态…</div>';
  try {
    const info = await apiFetch("api/ingest/status");
    const baseUrl = location.origin;
    const toolsHtml = info.tools.length
      ? info.tools.map(t => `<span class="chip chip-tool" data-tool="${esc(t.tool)}">${esc(t.tool)} · ${t.sessions} 次</span>`).join(" ")
      : '<span style="color:var(--muted);font-size:12px">尚未收到会话</span>';

    const winSetup = `# 推荐：一次持久化配置（写入 %APPDATA%\\kifu-sync\\config.json，IDE 免重启即生效）
python skills\\kifu-sync\\scripts\\kifu_push.py config --set-url "${baseUrl}" --set-key "<你的访问密钥或 KIFU_INGEST_KEY>" --set-no-proxy

# 备选 PowerShell 环境变量（当前窗口）：
$env:KIFU_URL = "${baseUrl}"
$env:KIFU_API_KEY = "<你的访问密钥或 KIFU_INGEST_KEY>"`;

    const winRun = `# 1. 增量采集本机全部 8 款 Agent（Antigravity / Claude / Codex / Gemini / DSH / Cline / Hermes / OpenCode）
python skills\\kifu-sync\\scripts\\kifu_push.py collect --tool all

# 2. 拉取待提炼会话（供 Antigravity / Gemini / DSH 亲自提炼，免服务端大模型 API）
python skills\\kifu-sync\\scripts\\kifu_push.py pull-pending --limit 5

# 3. 回传提炼结果并自动聚类展示到网页端
python skills\\kifu-sync\\scripts\\kifu_push.py push-analysis result.json --analyzer agent:antigravity`;

    const unixSetup = `# 推荐：一次持久化配置（写入 ~/.config/kifu-sync/config.json，权限 600）
python3 skills/kifu-sync/scripts/kifu_push.py config --set-url "${baseUrl}" --set-key "<你的访问密钥或 KIFU_INGEST_KEY>"

# 备选 bash / zsh 环境变量：
export KIFU_URL="${baseUrl}"
export KIFU_API_KEY="<你的访问密钥或 KIFU_INGEST_KEY>"`;

    const unixRun = `# 1. 增量采集本机全部 8 款 Agent（Antigravity / Claude / Codex / Gemini / DSH / Cline / Hermes / OpenCode）
python3 skills/kifu-sync/scripts/kifu_push.py collect --tool all

# 2. 拉取待提炼会话（供 Antigravity / Gemini / DSH 亲自提炼，免服务端大模型 API）
python3 skills/kifu-sync/scripts/kifu_push.py pull-pending --limit 5

# 3. 回传提炼结果并自动聚类展示到网页端
python3 skills/kifu-sync/scripts/kifu_push.py push-analysis result.json --analyzer agent:antigravity`;

    const isWin = /Windows/i.test(navigator.userAgent || "");

    container.innerHTML = `
      <div class="settings-card">
        <div class="settings-card-head">
          <h3>Agent 待提炼队列</h3>
          <span style="font-size:15px;font-weight:700;color:var(--accent)">${info.pending_sessions} 条待提炼</span>
        </div>
        <div style="display:flex;flex-wrap:wrap;gap:4px">${toolsHtml}</div>
      </div>

      <div class="hub-section">
        <h3>方式一：通用 Agent Skill（覆盖全部 8 款 Agent，含反重力 CLI / IDE）</h3>
        <p>将仓库中的 <code>skills/kifu-sync/</code> 目录安装到任意设备（零第三方依赖），点击代码块即可复制：</p>
        <div class="os-tabs" role="tablist">
          <button type="button" data-os="win" aria-selected="${isWin ? "true" : "false"}">Windows (PowerShell / CMD)</button>
          <button type="button" data-os="unix" aria-selected="${isWin ? "false" : "true"}">Linux / macOS</button>
        </div>
        <div id="os-panel-win" ${isWin ? "" : "hidden"}>
          <p>Windows 如无 <code>python</code> 命令可改用 <code>py -3</code>；开启代理访问局域网或 Tailscale 时建议加 <code>--set-no-proxy</code>。</p>
          <pre class="hub-code" data-copy>${esc(winSetup)}</pre>
          <pre class="hub-code" data-copy>${esc(winRun)}</pre>
        </div>
        <div id="os-panel-unix" ${isWin ? "hidden" : ""}>
          <pre class="hub-code" data-copy>${esc(unixSetup)}</pre>
          <pre class="hub-code" data-copy>${esc(unixRun)}</pre>
        </div>
      </div>

      <div class="hub-section">
        <h3>方式二：开放 HTTP 推送与自主提炼接口</h3>
        <p>任意 Agent 可直接通过 <code>Authorization: Bearer &lt;KIFU_INGEST_KEY&gt;</code> 调用：</p>
        <ul style="margin:4px 0;padding-left:18px;font-size:12.5px;color:var(--ink-soft)">
          <li><code>POST /api/ingest/sessions</code> — 推送会话（自动脱敏、Claude UUID 去重与外部向量化）</li>
          <li><code>GET /api/ingest/pending</code> — 拉取待提炼会话摘要与目标 Schema</li>
          <li><code>POST /api/ingest/analysis</code> — 提交 Agent 自主提炼的 threads / decisions / promises</li>
          <li><code>POST /api/ingest/bundle</code> — 一站式提交会话 + 提炼结果 + 自动聚类上墙</li>
        </ul>
      </div>
    `;

    container.querySelectorAll(".os-tabs button").forEach(btn => btn.onclick = () => {
      const os = btn.dataset.os;
      container.querySelectorAll(".os-tabs button").forEach(b => b.setAttribute("aria-selected", b.dataset.os === os));
      $("#os-panel-win").hidden = os !== "win";
      $("#os-panel-unix").hidden = os !== "unix";
    });
  } catch (ex) {
    container.innerHTML = `<div class="auth-error">${esc(ex.message)}</div>`;
  }
}

function openSettingsModal(initialTab = "general") {
  settingsTab = initialTab || "general";
  const renderTab = () => {
    openModal({
      title: "设置",
      bodyHtml: `${settingsTabsHtml(settingsTab)}<div id="settings-panel"></div>`,
      footHtml: `<button type="button" class="btn btn-ghost" id="m-settings-close">关闭</button>`,
      onOpen: () => {
        $("#m-settings-close").onclick = () => closeModal();
        $("#modal-body").querySelectorAll("[data-stab]").forEach(btn => btn.onclick = () => {
          settingsTab = btn.dataset.stab;
          renderTab();
        });
        const panel = $("#settings-panel");
        if (settingsTab === "schedule") renderSettingsSchedule(panel);
        else if (settingsTab === "projects") renderSettingsProjects(panel);
        else if (settingsTab === "agent") renderSettingsAgent(panel);
        else renderSettingsGeneral(panel);
      },
    });
  };
  renderTab();
}

// ---- Session Inspector Modal ----
async function inspectSession(sid) {
  openModal({title: `会话详情 · ${sid.slice(0, 12)}`, bodyHtml: '<div class="empty">正在读取会话轮次…</div>'});
  try {
    const res = await apiFetch(`api/sessions/${encodeURIComponent(sid)}`);
    const s = res.session;
    const cached = sessById[s.id];
    const turnsHtml = (res.turns || []).map(t => `
      <div class="turn-box">
        <div style="font-size:11.5px;color:var(--muted);margin-bottom:4px">#${t.idx + 1} · ${esc(fmtDateTime(t.ts))}${t.n_tools ? ` · ${t.n_tools} 次工具调用` : ""}</div>
        <div class="turn-prompt">${esc(t.prompt)}</div>
        ${t.reply ? `<div class="turn-reply">${esc(t.reply.slice(0, 600))}${t.reply.length > 600 ? "…" : ""}</div>` : ""}
      </div>
    `).join("") || '<div class="empty">暂无轮次记录</div>';
    openModal({
      title: `${s.title || s.ai_title || "未命名会话"} (${s.tool || "claude"})`,
      bodyHtml: `<div class="meta" style="margin-top:0">
        <span class="chip">${esc(cached?.project || s.project || "")}</span>
        <span class="chip">${esc(s.host || "")}</span>
        ${cached?.pipeline ? pipeBadge(cached.pipeline) : ""}
        <span>${esc(fmtDateTime(s.started))}${APP_TZ ? ` (${esc(APP_TZ)})` : ""}</span>
      </div>${turnsHtml}`,
      footHtml: `<button type="button" class="btn btn-primary" data-close-modal="1">关闭</button>`,
    });
  } catch (ex) {
    openModal({title: "读取失败", bodyHtml: `<div class="auth-error">${esc(ex.message)}</div>`});
  }
}

// ---- Project Reassignment Modal ----

function openAssignProjectModal({kind, id, title, currentProject, autoProject}) {
  const activeNames = PROJECTS_LIST.filter(p => !p.archived).map(p => p.name);
  const chipsHtml = activeNames.map(name =>
    `<button type="button" class="proj-quick-chip${name === currentProject ? " is-current" : ""}" data-pick-proj="${esc(name)}">${esc(name)}</button>`
  ).join("");
  openModal({
    title: kind === "line" ? "调整想法所属项目" : "调整会话所属项目",
    bodyHtml: `
      <div style="font-size:12.5px;color:var(--muted);margin-bottom:10px">对象：<b style="color:var(--ink)">${esc(title)}</b></div>
      <div class="field">
        <label for="assign-proj-input">选择现有项目，或直接输入新项目名称（保存时自动创建）</label>
        <input id="assign-proj-input" class="modal-input" type="text" value="${esc(currentProject || "")}" placeholder="输入项目名称…">
      </div>
      ${chipsHtml ? `<div class="proj-quick-chips">${chipsHtml}</div>` : ""}
      ${autoProject ? `<div style="font-size:12px;color:var(--muted)">原自动识别归属：<code>${esc(autoProject)}</code></div>` : ""}
    `,
    footHtml: `
      ${autoProject ? `<button type="button" class="btn btn-ghost" id="m-proj-reset">恢复自动归属</button>` : ""}
      <button type="button" class="btn btn-ghost" id="m-cancel">取消</button>
      <button type="button" class="btn btn-primary" id="m-save">保存归属</button>
    `,
    onOpen: () => {
      const inp = $("#assign-proj-input");
      inp.focus(); inp.select();
      $("#m-cancel").onclick = () => closeModal();
      $("#modal-body").querySelectorAll("[data-pick-proj]").forEach(btn => btn.onclick = () => {
        inp.value = btn.dataset.pickProj;
        $("#modal-body").querySelectorAll("[data-pick-proj]").forEach(b => b.classList.toggle("is-current", b === btn));
      });
      const submit = async val => {
        const url = kind === "line"
          ? `api/lines/${encodeURIComponent(id)}/project`
          : `api/sessions/${encodeURIComponent(id)}/project`;
        try {
          await send("PUT", url, {project: val});
          closeModal();
          await refreshReport();
          toast(val ? `已归属至「${val}」` : "已恢复自动项目归属", "ok");
        } catch (ex) { toast("保存失败：" + ex.message, "error"); }
      };
      $("#m-save").onclick = () => submit(inp.value.trim());
      $("#m-proj-reset")?.addEventListener("click", () => submit(""));
      inp.addEventListener("keydown", e => { if (e.key === "Enter") submit(inp.value.trim()); });
    },
  });
}

// ---- Rename & Merge Modals ----
function openRenameModal(l) {
  openModal({
    title: "重命名想法",
    bodyHtml: `
      <div class="field">
        <label for="rename-input">想法名称（留空则恢复模型分析的原名）</label>
        <input id="rename-input" class="modal-input" type="text" value="${esc(l.title)}">
      </div>
    `,
    footHtml: `<button type="button" class="btn btn-ghost" id="m-cancel">取消</button>
               <button type="button" class="btn btn-primary" id="m-save">保存</button>`,
    onOpen: () => {
      const inp = $("#rename-input");
      inp.focus(); inp.select();
      $("#m-cancel").onclick = () => closeModal();
      const save = async () => {
        try {
          const updated = await send("PUT", `api/lines/${encodeURIComponent(l.anchor)}/title`, {title: inp.value});
          Object.assign(l, {title: updated.title, analyzed_title: updated.analyzed_title});
          closeModal(); render();
          if (drawerAnchor === l.anchor) openIdeaDrawer(l.anchor);
          toast("名称已更新", "ok");
        } catch (ex) { toast("保存失败：" + ex.message, "error"); }
      };
      $("#m-save").onclick = save;
      inp.addEventListener("keydown", e => { if (e.key === "Enter") save(); });
    },
  });
}

function openMergeModal(l) {
  openModal({
    title: `合并想法：“${l.title}”`,
    bodyHtml: `
      <div class="field">
        <label for="merge-q">输入目标想法的关键词进行搜索</label>
        <input id="merge-q" class="modal-input" type="search" placeholder="输入关键词搜索要合并的目标想法…">
      </div>
      <div id="merge-results" class="merge-list"></div>
    `,
    footHtml: `<button type="button" class="btn btn-ghost" id="m-cancel">关闭</button>`,
    onOpen: () => {
      $("#m-cancel").onclick = () => closeModal();
      const inp = $("#merge-q"), box = $("#merge-results");
      inp.focus();
      let timer = null;
      const search = async () => {
        const q = inp.value.trim();
        if (!q) { box.innerHTML = ""; return; }
        try {
          const found = await apiFetch(`api/lines?q=${encodeURIComponent(q)}&limit=8`);
          const items = (found.items || []).filter(x => x.anchor !== l.anchor);
          box.innerHTML = items.length
            ? items.map(t => `<button type="button" class="merge-item" data-into="${esc(t.anchor)}">
                <div style="font-weight:600"><span class="stone s-${t.status}" style="margin-right:6px"></span>${esc(t.title)}</div>
                <div style="font-size:12px;color:var(--muted);margin-top:2px">${esc(t.project)} · ${label(t.status)} · ${t.n_sessions} 次会话</div>
              </button>`).join("")
            : '<div style="color:var(--muted);font-size:13px;padding:8px 0">没有找到其他匹配的想法。</div>';
          box.querySelectorAll(".merge-item").forEach(btn => btn.onclick = async () => {
            try {
              const res = await send("POST", `api/lines/${encodeURIComponent(l.anchor)}/merge`, {into: btn.dataset.into});
              closeModal();
              if (res.job) followJob(res.job.id);
              toast("已提交合并，正在重新汇总…", "ok");
            } catch (ex) { toast("合并失败：" + ex.message, "error"); }
          });
        } catch (ex) { box.innerHTML = `<div class="auth-error">${esc(ex.message)}</div>`; }
      };
      inp.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 220); });
    },
  });
}

// ---- Background Jobs ----
function initJobs() {
  $("#jobs").hidden = false;
  stopJobPolling();
  const banner = $("#job-banner"), status = $("#jobstatus"), logEl = $("#job-log-drawer");
  const dismissBtn = $("#btn-job-dismiss");
  let analysisReady = true;

  const poll = async id => {
    try {
      const j = await apiFetch(`api/jobs/${id}?tail=80`);
      const last = (j.log[j.log.length - 1] || "").trim();
      banner.hidden = false;
      banner.className = `job-banner is-${j.status}`;
      dismissBtn.hidden = j.status === "running";
      logEl.textContent = (j.log || []).join("\n") || "（暂无日志）";
      status.textContent = j.status === "running"
        ? `${label(j.kind)}中：${last || "正在启动…"}`
        : `${label(j.kind)} · ${label(j.status)}${j.status === "failed" && last ? `：${last}` : ""}`;
      document.querySelectorAll("#jobs button[data-job]").forEach(b =>
        b.disabled = j.status === "running" || (b.dataset.job === "run" && !analysisReady));
      if (j.status !== "running") {
        stopJobPolling();
        if (j.status === "done") {
          toast(`${label(j.kind)}已完成，正在更新数据…`, "ok");
          await refreshReport();
        }
      }
    } catch (e) { stopJobPolling(); }
  };

  const follow = id => {
    stopJobPolling();
    jobPollTimer = setInterval(() => poll(id), 2000);
    poll(id);
  };
  followJob = follow;
  startJobKind = async kind => {
    try {
      const j = await send("POST", "api/jobs", {kind});
      follow(j.id);
    } catch (ex) { toast(ex.message, "error"); }
  };

  if (!jobsWired) {
    jobsWired = true;
    $("#btn-job-log").onclick = () => {
      logEl.hidden = !logEl.hidden;
      $("#btn-job-log").textContent = logEl.hidden ? "日志" : "收起";
    };
    dismissBtn.onclick = () => { banner.hidden = true; logEl.hidden = true; };
    document.querySelectorAll("#jobs button[data-job]").forEach(b =>
      b.addEventListener("click", () => startJobKind(b.dataset.job)));
  }

  apiFetch("api/health").then(h => {
    HEALTH_INFO = h;
    analysisReady = h.analysis_configured !== false;
    const badge = $("#settings-badge");
    if (badge) badge.hidden = Boolean(h.embed_configured);
    const runBtn = document.querySelector('[data-job="run"]');
    if (!analysisReady && runBtn) {
      runBtn.disabled = true;
      runBtn.title = "未配置服务端分析 API 密钥；可在「设置 → Agent 接入」由 Antigravity / Gemini / DSH 自主提炼";
    }
    if (h.job) follow(h.job.id);
    else apiFetch("api/jobs").then(jobs => { if (jobs[0]?.status === "failed") follow(jobs[0].id); }).catch(() => {});
  }).catch(() => {});
}

// ---- View Switching & Density ----
const renderers = {aji: renderAji, timeline: renderTimeline, sessions: renderSessions, habits: renderHabits};
function applyDensity(d) {
  density = d === "full" ? "full" : "compact";
  try { localStorage.setItem("kifu-density", density); } catch (e) {}
  document.querySelectorAll("#density-toggle button").forEach(b =>
    b.setAttribute("aria-pressed", String(b.dataset.density === density)));
}
function render() { renderStats(); updateFilterBadge(); renderers[view](); }
function show(v) {
  view = v;
  document.querySelectorAll(".tabs button, .mobile-nav button").forEach(b => b.setAttribute("aria-selected", String(b.dataset.view === v)));
  for (const k of Object.keys(renderers)) $("#view-" + k).hidden = k !== v;
  $("#filters").hidden = v === "habits";
  $("#sort").hidden = v !== "aji";
  const dt = $("#density-toggle");
  if (dt) dt.hidden = v !== "aji";
  try { localStorage.setItem("kifu-view", v); } catch (e) {}
  render();
}

function wireEventsOnce() {
  if (appWired) return;
  appWired = true;
  document.querySelectorAll(".tabs button, .mobile-nav button").forEach(b =>
    b.addEventListener("click", () => { show(b.dataset.view); scrollTo({top: 0, behavior: "smooth"}); }));
  let qTimer = null;
  $("#q")?.addEventListener("input", () => {
    clearTimeout(qTimer);
    qTimer = setTimeout(render, 150);
  });
  ["#area", "#tool", "#sort", "#minor", "#marked", "#show-archived"].forEach(s => $(s)?.addEventListener("input", render));
  document.querySelectorAll("#density-toggle button").forEach(b => b.addEventListener("click", () => {
    applyDensity(b.dataset.density);
    if (density === "full" && drawerAnchor) closeIdeaDrawer();
    renderAji();
  }));
  $("#btn-filter-toggle")?.addEventListener("click", () => {
    $("#filters-controls").classList.toggle("is-open");
  });
  $("#btn-settings")?.addEventListener("click", () => openSettingsModal("general"));
  $("#drawer-close")?.addEventListener("click", closeIdeaDrawer);
  $("#drawer-backdrop")?.addEventListener("click", closeIdeaDrawer);
  $("#drawer-prev")?.addEventListener("click", () => stepDrawer(-1));
  $("#drawer-next")?.addEventListener("click", () => stepDrawer(1));

  // Timeline: mouse wheel zooms anchored at cursor (Shift+wheel or trackpad pans horizontally), drag pans horizontally
  const tlScroll = $("#tl-scroll");
  if (tlScroll) {
    let dragging = false, startX = 0, startLeft = 0, moved = false;
    tlScroll.addEventListener("mousedown", e => {
      if (e.button !== 0 || tlScroll.scrollWidth <= tlScroll.clientWidth + 2) return;
      if (e.target.closest(".lane-name, .tl-axis-corner, button, input")) return;
      dragging = true; moved = false;
      startX = e.clientX;
      startLeft = tlScroll.scrollLeft;
    });
    window.addEventListener("mousemove", e => {
      if (!dragging) return;
      const dx = e.clientX - startX;
      if (!moved && Math.abs(dx) > 5) {
        moved = true;
        tlScroll.classList.add("is-dragging");
      }
      if (moved) tlScroll.scrollLeft = startLeft - dx;
    });
    const endDrag = () => {
      if (!dragging) return;
      dragging = false;
      tlScroll.classList.remove("is-dragging");
      if (moved) {
        tlSuppressClick = true;
        setTimeout(() => { tlSuppressClick = false; }, 60);
      }
    };
    window.addEventListener("mouseup", endDrag);
    tlScroll.addEventListener("wheel", e => {
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) return; // native horizontal trackpad swipe
      if (e.shiftKey) {
        if (tlScroll.scrollWidth > tlScroll.clientWidth + 2) {
          e.preventDefault();
          tlScroll.scrollLeft += e.deltaY * 1.15;
        }
        return;
      }
      const nextZoom = e.deltaY < 0
        ? Math.min(8, +(tlZoom * 1.25).toFixed(2))
        : (tlZoom / 1.25 <= 1.08 ? 1 : +(tlZoom / 1.25).toFixed(2));
      if (nextZoom === tlZoom) return; // at boundary (e.g. already fit & scrolling down) -> let page scroll naturally
      e.preventDefault();
      tlZoom = nextZoom;
      renderTimeline({clientX: e.clientX});
    }, {passive: false});
  }
  $("#tl-pan-left")?.addEventListener("click", () => {
    const s = $("#tl-scroll");
    if (s) s.scrollBy({left: -Math.round(s.clientWidth * 0.6), behavior: "smooth"});
  });
  $("#tl-pan-right")?.addEventListener("click", () => {
    const s = $("#tl-scroll");
    if (s) s.scrollBy({left: Math.round(s.clientWidth * 0.6), behavior: "smooth"});
  });
  $("#tl-zoom-in")?.addEventListener("click", () => {
    tlZoom = Math.min(8, +(tlZoom * 1.6).toFixed(2));
    renderTimeline(true);
  });
  $("#tl-zoom-out")?.addEventListener("click", () => {
    tlZoom = tlZoom / 1.6 <= 1.15 ? 1 : +(tlZoom / 1.6).toFixed(2);
    renderTimeline(true);
  });
  $("#tl-zoom-fit")?.addEventListener("click", () => {
    tlZoom = 1;
    renderTimeline(false);
  });

  document.addEventListener("pointermove", e => {
    const el = e.target.closest("[data-tip]");
    if (el) showTip(el.dataset.tip, e.clientX, e.clientY);
    else if (!e.target.closest(".overlay")) hideTip();
  });
  document.addEventListener("focusin", e => {
    const el = e.target.closest("[data-tip]");
    if (el) { const r = el.getBoundingClientRect(); showTip(el.dataset.tip, r.right, r.top); }
  });
  document.addEventListener("focusout", e => { if (e.target.closest("[data-tip]")) hideTip(); });

  document.addEventListener("click", async e => {
    const menuToggle = e.target.closest("[data-card-menu-toggle]");
    if (menuToggle) {
      const wrap = menuToggle.closest(".card-menu-wrap");
      const menu = wrap?.querySelector(".card-menu");
      if (!menu) return;
      const willOpen = menu.hidden;
      closeCardMenus(wrap);
      menu.hidden = !willOpen;
      menuToggle.setAttribute("aria-expanded", String(willOpen));
      wrap.closest(".card")?.classList.toggle("is-menu-open", willOpen);
      return;
    }
    if (!e.target.closest(".card-menu-wrap")) closeCardMenus();

    const copyEl = e.target.closest("code.cmd, [data-copy]");
    if (copyEl) {
      try {
        await copyText(copyEl.textContent);
        toast("已复制到剪贴板", "ok");
      } catch (ex) {
        toast("复制失败，请手动选中复制", "error");
      }
      return;
    }
    const closeModalBtn = e.target.closest("[data-close-modal]");
    if (closeModalBtn) {
      closeModal();
      return;
    }
    const triggerJobBtn = e.target.closest("[data-trigger-job]");
    if (triggerJobBtn) {
      startJobKind?.(triggerJobBtn.dataset.triggerJob);
      return;
    }
    const jumpStage = e.target.closest("[data-jump-stage]");
    if (jumpStage) {
      sessionStage = jumpStage.dataset.jumpStage || "";
      show("sessions");
      scrollTo({top: 0, behavior: "smooth"});
      return;
    }
    const setStage = e.target.closest("[data-set-stage]");
    if (setStage) {
      const next = setStage.dataset.setStage;
      sessionStage = (next && sessionStage === next) ? "" : next;
      renderSessions();
      updateFilterBadge();
      return;
    }
    const openSettingsBtn = e.target.closest("[data-open-settings]");
    if (openSettingsBtn) { openSettingsModal(openSettingsBtn.dataset.openSettings || "general"); return; }

    const inspectBtn = e.target.closest("[data-inspect-session]");
    if (inspectBtn) { inspectSession(inspectBtn.dataset.inspectSession); return; }

    const markSessBtn = e.target.closest("[data-mark-session]");
    if (markSessBtn) {
      markSessBtn.disabled = true;
      const sid = markSessBtn.dataset.markSession;
      const state = markSessBtn.dataset.sessionState || "archived";
      try {
        await send("PUT", `api/sessions/${encodeURIComponent(sid)}/mark`, {state});
        await refreshReport();
        toast(state === "archived" ? "已归档该会话" : "已恢复该会话", "ok");
      } catch (ex) {
        markSessBtn.disabled = false;
        toast("操作失败：" + ex.message, "error");
      }
      return;
    }

    const reanaBtn = e.target.closest("[data-reanalyze-session]");
    if (reanaBtn) {
      reanaBtn.disabled = true;
      const sid = reanaBtn.dataset.reanalyzeSession;
      try {
        await send("POST", `api/sessions/${encodeURIComponent(sid)}/reanalyze`, {});
        await refreshReport();
        toast("已重置为待提炼，可点击顶部「分析」或由 Agent Skill 重新提炼", "ok");
      } catch (ex) {
        reanaBtn.disabled = false;
        toast("重置失败：" + ex.message, "error");
      }
      return;
    }

    const batchArchBtn = e.target.closest("[data-archive-no-threads]");
    if (batchArchBtn) {
      const ids = batchArchBtn.dataset.archiveNoThreads.split(",").filter(Boolean);
      const ok = await confirmDialog("批量归档无线索会话", `确定将当前筛选出的 ${ids.length} 条无线索会话全部归档吗？（之后仍可在「已归档」中随时恢复）`, "确认归档");
      if (!ok) return;
      batchArchBtn.disabled = true;
      try {
        const res = await send("POST", "api/sessions/archive-no-threads", {session_ids: ids});
        if (sessionStage === "no_threads") sessionStage = "";
        await refreshReport();
        toast(`已归档 ${res.archived} 条无线索会话`, "ok");
      } catch (ex) {
        batchArchBtn.disabled = false;
        toast("批量归档失败：" + ex.message, "error");
      }
      return;
    }

    const assignSessBtn = e.target.closest("[data-assign-session-project]");
    if (assignSessBtn) {
      const s = sessById[assignSessBtn.dataset.assignSessionProject];
      if (!s) return;
      openAssignProjectModal({
        kind: "session",
        id: s.id,
        title: s.title || s.id.slice(0, 12),
        currentProject: s.project,
        autoProject: s.auto_project,
      });
      return;
    }

    const assignLineBtn = e.target.closest("[data-assign-line-project]");
    if (assignLineBtn) {
      closeCardMenus();
      const l = DATA.lines.find(x => x.anchor === assignLineBtn.dataset.assignLineProject);
      if (!l) return;
      openAssignProjectModal({
        kind: "line",
        id: l.anchor,
        title: l.title,
        currentProject: l.project,
        autoProject: l.analyzed_project,
      });
      return;
    }

    const edit = e.target.closest("button[data-rename], button[data-merge], button[data-detach]");
    if (edit) {
      closeCardMenus();
      const l = DATA.lines.find(x => x.anchor === edit.dataset.anchor || x.anchor === edit.dataset.rename || x.anchor === edit.dataset.merge);
      if (!l) return;
      if (edit.dataset.rename) openRenameModal(l);
      else if (edit.dataset.merge) openMergeModal(l);
      else {
        const ok = await confirmDialog("拆分为独立想法", "确定要将这条会话线索从当前想法中拆分出来吗？", "确认拆分");
        if (!ok) return;
        try {
          const res = await send("POST", `api/lines/${encodeURIComponent(edit.dataset.anchor)}/detach`, {thread: edit.dataset.detach});
          if (res.job) followJob(res.job.id);
          toast("已拆分，正在重新汇总…", "ok");
        } catch (ex) { toast("拆分失败：" + ex.message, "error"); }
      }
      return;
    }

    const mk = e.target.closest("button.mk");
    if (mk) {
      closeCardMenus();
      mk.disabled = true;
      const ok = await setLineMark(mk.dataset.anchor, mk.dataset.mark);
      if (!ok) mk.disabled = false;
      return;
    }

    // Open Right Slide-Over Detail Drawer when clicking anywhere on a compact card (excluding buttons/menus)
    const compactCard = e.target.closest(".card.is-compact[data-open-drawer]");
    if (compactCard && !e.target.closest(".card-menu-wrap, button, a, summary, input, select")) {
      openIdeaDrawer(compactCard.dataset.openDrawer);
      return;
    }

    // Timeline bar / label text or session idea chip -> open Right Slide-Over Detail Drawer directly
    if (tlSuppressClick && e.target.closest("#tl-scroll")) return;
    const hit = e.target.closest("[data-line]");
    if (!hit || e.target.closest(".card")) return;
    const l = lineById[hit.dataset.line];
    if (!l) return;
    openIdeaDrawer(l.anchor);
  });
}

async function refreshReport() {
  DATA = await apiFetch("api/report");
  syncIndexes();
  render();
  if (drawerAnchor) {
    if (DATA.lines.some(x => x.anchor === drawerAnchor)) openIdeaDrawer(drawerAnchor);
    else closeIdeaDrawer();
  }
}

async function bootApp() {
  $("#app-shell").hidden = false;
  if (LIVE) {
    $("#stats").innerHTML = '<span class="kpi-pill">正在加载…</span>';
    DATA = await apiFetch("api/report");
  }
  syncIndexes();
  wireEventsOnce();
  applyDensity(density);
  try { const v = localStorage.getItem("kifu-view"); if (v && renderers[v]) view = v; } catch (e) {}
  show(view);
  initJobs();
  if (!LIVE) toast("离线演示模式：所有按钮与快捷键均可在本地内存中实时体验", "info");
}

// ---- Entrypoint ----
if (LIVE) {
  try {
    const stResp = await fetch("api/auth/status").then(r => r.json());
    AUTH_REQUIRED = Boolean(stResp.auth_required);
    if (AUTH_REQUIRED && !stResp.authenticated) {
      showAuthGate();
    } else {
      await bootApp();
    }
  } catch (ex) {
    showAuthGate("无法连接后端服务：" + ex.message);
  }
} else {
  await bootApp();
}
})();
