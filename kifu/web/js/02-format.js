// ---- Index Synchronization, Filtering, Sorting & Formatting Chips ----
const UNASSIGNED_AREA = "__unassigned__";
const isKnownProject = a => Boolean(a && (S.projects.has(a) || S.archivedProjects.has(a)));
const isUnassignedLine = l => !(l.areas || []).some(isKnownProject);
const isUnassignedSession = s => !isKnownProject(s.area);

function syncIndexes() {
  S.sessById = Object.fromEntries(DATA.sessions.map(s => [s.id, s]));
  S.lineById = Object.fromEntries(DATA.lines.map(l => [l.id, l]));
  S.stats = DATA.stats || {};
  S.habits = DATA.habits || {};
  setTimezone(S.stats.timezone || S.habits.timezone || "");
  S.projectsList = DATA.projects || [];
  S.projects = new Set(S.stats.areas || []);
  S.archivedProjects = new Set(S.stats.archived_areas || []);
  S.otherAreas = new Set(S.stats.other_areas || []);

  const hasUnassigned = Boolean(
    (S.stats.unassigned_ideas || 0) > 0 ||
    (S.stats.unassigned_sessions || 0) > 0 ||
    (DATA.lines || []).some(isUnassignedLine) ||
    (DATA.sessions || []).some(isUnassignedSession)
  );
  const areaSel = $("#area"), curArea = areaSel.value;
  const activeOpts = [...S.projects].map(a => `<option value="${esc(a)}">${esc(a)}</option>`).join("");
  const unassignedOpt = hasUnassigned ? `<option value="${UNASSIGNED_AREA}">未归类项目</option>` : "";
  const archivedOpts = S.archivedProjects.size
    ? `<optgroup label="已归档项目">${[...S.archivedProjects].map(a => `<option value="${esc(a)}">${esc(a)}（已归档）</option>`).join("")}</optgroup>`
    : "";
  areaSel.innerHTML = '<option value="">全部项目</option>' + activeOpts + unassignedOpt + archivedOpts;
  if (S.projects.has(curArea) || S.archivedProjects.has(curArea) || (curArea === UNASSIGNED_AREA && hasUnassigned)) {
    areaSel.value = curArea;
  }

  const archWrap = $("#archived-toggle-wrap");
  if (archWrap) {
    archWrap.hidden = !S.archivedProjects.size;
    const archLbl = $("#archived-toggle-label");
    if (archLbl) archLbl.textContent = S.archivedProjects.size ? `含归档 (${S.archivedProjects.size})` : "含归档";
  }

  const toolSel = $("#tool"), curTool = toolSel.value;
  const tools = [...new Set([...(S.stats.tools || []), ...DATA.sessions.map(s => s.tool).filter(Boolean)])].sort();
  if (tools.length > 1) {
    toolSel.innerHTML = '<option value="">全部工具</option>' + tools.map(t => `<option>${esc(t)}</option>`).join("");
    if (tools.includes(curTool)) toolSel.value = curTool;
    toolSel.hidden = false;
  } else {
    toolSel.hidden = true;
  }

  const hostSel = $("#host");
  if (hostSel) {
    const curHost = hostSel.value;
    const hosts = [...new Set([...(S.stats.hosts || []), ...DATA.sessions.map(s => s.host).filter(Boolean)])].sort();
    if (hosts.length > 1) {
      hostSel.innerHTML = '<option value="">全部设备/来源</option>' + hosts.map(h => `<option value="${esc(h)}">${esc(h)}</option>`).join("");
      if (hosts.includes(curHost)) hostSel.value = curHost;
      hostSel.hidden = false;
    } else {
      hostSel.hidden = true;
    }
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
  const info = pipelineSummaryText(S.stats.pipeline);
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
    `<span class="kpi-pill"><b>${S.stats.lines || 0}</b>想法</span>`,
    `<span class="kpi-pill"><b>${S.stats.sessions || 0}</b>会话</span>`,
    `<span class="kpi-pill"><b>${S.stats.turns || 0}</b>提问</span>`,
  ];
  if (marked) parts.push(`<span class="kpi-pill"><b>${marked}</b>已标记</span>`);
  $("#stats").innerHTML = parts.join("");
}

function updateFilterBadge() {
  const active = Boolean(
    $("#area").value || $("#tool").value || $("#host")?.value || (S.view === "sessions" && S.sessionStage) ||
    $("#minor").checked || $("#marked").checked || $("#show-archived")?.checked || $("#sort").value !== "score"
  );
  const dot = $("#filter-badge");
  if (dot) dot.hidden = !active;
}

const projectOf = l => l.areas.find(isKnownProject) || "未归类";

function lineProjectChip(l, suffix = "") {
  const known = (l.areas || []).filter(isKnownProject);
  if (known.length) {
    return `<span class="chip${l.archived ? " is-archived" : ""}">${known.map(esc).join(", ")}${l.archived ? suffix : ""}</span>`;
  }
  const raw = l.project || (l.areas || []).join(", ") || "未知目录";
  return `<span class="chip" title="${esc("未识别为项目，原目录：" + raw)}">未归类</span>`;
}

function visible(l) {
  const q = $("#q").value.trim().toLowerCase();
  const area = $("#area").value, tool = $("#tool").value, host = $("#host")?.value || "";
  if (!area && !$("#show-archived")?.checked && l.archived) return false;
  if (area === UNASSIGNED_AREA) {
    if (!isUnassignedLine(l)) return false;
  } else if (area && !l.areas.includes(area) && l.project !== area) {
    return false;
  }
  if (tool && !(l.tools || []).includes(tool)) return false;
  if (host) {
    const lineHosts = l.hosts || [...new Set((l.threads || []).map(t => S.sessById[t.session]?.host).filter(Boolean))];
    if (!lineHosts.includes(host)) return false;
  }
  if (!$("#minor").checked && l.kinds.length && l.kinds.every(k => MINOR.has(k))) return false;
  if (!q) return true;
  const hay = [l.title, l.summary, l.verdict, l.next, l.project, ...(l.hosts || []), ...l.loose,
               ...l.threads.flatMap(t => [t.title, t.quote, ...t.loose])].join(" ").toLowerCase();
  return q.split(/\s+/).every(w => hay.includes(w));
}

function sortLines(list) {
  const mode = $("#sort").value;
  const arr = [...list];
  if (mode === "recent") arr.sort((a, b) => (b.last || "").localeCompare(a.last || ""));
  else if (mode === "quiet") arr.sort((a, b) => days(b.last, S.stats.now) - days(a.last, S.stats.now));
  else if (mode === "effort") arr.sort((a, b) => (b.effort?.minutes || 0) - (a.effort?.minutes || 0));
  else arr.sort((a, b) => (b.score - a.score) || (b.last || "").localeCompare(a.last || ""));
  return arr;
}

const resumeCmd = sid => (S.sessById[sid] || {}).resume || "";
const cmdChip = command => command ? `<code class="cmd" title="点击复制命令">${esc(command)}</code>` : "";
const toolChip = tool => tool ? `<span class="chip chip-tool" data-tool="${esc(tool)}">${esc(tool)}</span>` : "";
const hostChip = host => host ? `<span class="chip chip-host" title="${esc("来源设备 / 账号：" + host)}">@${esc(host)}</span>` : "";
const hours = min => min >= 90 ? `${Math.round(min / 6) / 10} 小时` : `${Math.round(min)} 分钟`;
const tokens = n => n >= 1e6 ? `${Math.round(n / 1e5) / 10}M` : n >= 1e3 ? `${Math.round(n / 1e3)}k` : `${n}`;

function effortChip(e) {
  if (!e || !e.minutes) return "";
  const t = e.tokens_out ? ` · ${tokens(e.tokens_out)} 输出` : "";
  const detail = e.tokens_out ? `${tokens(e.tokens_in)} 输入，${tokens(e.tokens_cache)} 缓存，${tokens(e.tokens_out)} 输出` : "此工具无 token 统计";
  return `<span title="${esc("活跃时长；" + detail)}">${hours(e.minutes)}${t}</span>`;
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
