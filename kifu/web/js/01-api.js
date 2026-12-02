// ---- API Helper, Offline Demo Sandbox & Access-Key Login Gate ----
function stopJobPolling() {
  if (S.jobPollTimer) {
    clearInterval(S.jobPollTimer);
    S.jobPollTimer = null;
  }
}

function showAuthGate(msg = "") {
  stopJobPolling();
  closeModal(null);
  closeIdeaDrawer();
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

if (LIVE) {
  $("#auth-toggle-vis")?.addEventListener("click", () => {
    const inp = $("#auth-key");
    inp.type = inp.type === "password" ? "text" : "password";
  });

  $("#auth-form")?.addEventListener("submit", async e => {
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
