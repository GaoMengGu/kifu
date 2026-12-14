// ---- Unified Right Slide-Over Drawer (Ideas / Session Turns / Job Logs) ----
function syncDrawerSelection() {
  document.querySelectorAll(".card[data-anchor]").forEach(el =>
    el.classList.toggle("is-selected", Boolean(S.drawerMode === "idea" && S.drawerAnchor && el.dataset.anchor === S.drawerAnchor)));
  const activeLine = (S.drawerMode === "idea" && S.drawerAnchor) ? DATA.lines.find(x => x.anchor === S.drawerAnchor) : null;
  document.querySelectorAll(".bar[data-line]").forEach(el =>
    el.classList.toggle("sel", Boolean(activeLine && String(el.dataset.line) === String(activeLine.id))));
}

function _prepareDrawerOpen(mode) {
  const wasClosed = !S.drawerMode;
  if (wasClosed && document.activeElement instanceof HTMLElement) {
    S.drawerReturnFocus = document.activeElement;
  }
  S.drawerMode = mode;
  if (mode !== "idea") S.drawerAnchor = null;
  if (mode !== "session") S.drawerSessionId = null;
  if (mode !== "job") S.drawerJobId = null;
  closeCardMenus();
  $("#drawer-prev").hidden = mode !== "idea";
  $("#drawer-next").hidden = mode !== "idea";
  $("#drawer-backdrop").hidden = false;
  $("#detail-drawer").hidden = false;
  $("#detail-drawer").dataset.mode = mode;
  syncDrawerSelection();
  if (wasClosed) $("#drawer-close")?.focus();
}

function closeDrawer() {
  const prevFocus = S.drawerReturnFocus;
  S.drawerMode = null;
  S.drawerAnchor = null;
  S.drawerSessionId = null;
  S.drawerJobId = null;
  S.drawerReturnFocus = null;
  $("#drawer-backdrop").hidden = true;
  $("#detail-drawer").hidden = true;
  delete $("#detail-drawer").dataset.mode;
  syncDrawerSelection();
  if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === "function") {
    prevFocus.focus();
  }
}
const closeIdeaDrawer = closeDrawer;

function openIdeaDrawer(anchor, orderedAnchors = null) {
  const l = DATA.lines.find(x => x.anchor === anchor);
  if (!l) { closeDrawer(); return; }
  if (orderedAnchors) S.currentIdeaOrder = orderedAnchors;
  S.drawerAnchor = l.anchor;
  _prepareDrawerOpen("idea");

  const st = safeStatus(l.status);
  const stone = $("#drawer-stone");
  stone.hidden = false;
  stone.className = `stone s-${st}`;
  stone.title = LABELS[st] || st;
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

  const idx = S.currentIdeaOrder.indexOf(l.anchor);
  $("#drawer-prev").disabled = idx <= 0;
  $("#drawer-next").disabled = idx < 0 || idx >= S.currentIdeaOrder.length - 1;
}

function stepDrawer(delta) {
  if (S.drawerMode !== "idea" || !S.drawerAnchor || !S.currentIdeaOrder.length) return;
  const idx = S.currentIdeaOrder.indexOf(S.drawerAnchor);
  const next = idx + delta;
  if (next >= 0 && next < S.currentIdeaOrder.length) openIdeaDrawer(S.currentIdeaOrder[next]);
}

// ---- Session Turns Slide-Over Drawer ----
async function openSessionDrawer(sid) {
  S.drawerSessionId = sid;
  _prepareDrawerOpen("session");

  const stone = $("#drawer-stone");
  stone.hidden = true;
  const cached0 = S.sessById[sid];
  $("#drawer-title").textContent = cached0?.title || `会话详情 · ${sid.slice(0, 12)}`;
  const actionsEl = $("#drawer-actions");
  actionsEl.hidden = true;
  actionsEl.innerHTML = "";
  const bodyEl = $("#drawer-body");
  bodyEl.innerHTML = '<div class="empty">正在读取会话轮次…</div>';
  bodyEl.scrollTop = 0;

  try {
    const res = await apiFetch(`api/sessions/${encodeURIComponent(sid)}`);
    if (S.drawerMode !== "session" || S.drawerSessionId !== sid) return;
    const s = res.session;
    const cached = S.sessById[s.id];
    const stg = cached?.pipeline?.stage || "";
    $("#drawer-title").textContent = `${s.title || s.ai_title || "未命名会话"}`;

    let stateBtns = "";
    if (stg === "no_threads" || stg === "refused") {
      stateBtns = `<button type="button" class="btn btn-ghost btn-xs" data-mark-session="${esc(s.id)}" data-session-state="archived">归档</button>`
        + `<button type="button" class="btn btn-ghost btn-xs" data-reanalyze-session="${esc(s.id)}">重新提炼</button>`;
    } else if (stg === "archived") {
      stateBtns = `<button type="button" class="btn btn-ghost btn-xs" data-mark-session="${esc(s.id)}" data-session-state="open">恢复</button>`
        + `<button type="button" class="btn btn-ghost btn-xs" data-reanalyze-session="${esc(s.id)}">重新提炼</button>`;
    } else {
      stateBtns = `<button type="button" class="btn btn-ghost btn-xs" data-reanalyze-session="${esc(s.id)}">重新提炼</button>`;
    }
    actionsEl.innerHTML = `
      ${toolChip(s.tool || "claude")}
      ${hostChip(s.host || cached?.host || "")}
      <span class="chip">${esc(cached?.project || s.project || "未归类")}</span>
      ${cached?.pipeline ? pipeBadge(cached.pipeline) : ""}
      <button type="button" class="btn btn-ghost btn-xs" data-assign-session-project="${esc(s.id)}">改项目</button>
      ${stateBtns}
      ${cmdChip(resumeCmd(s.id))}
    `;
    actionsEl.hidden = false;

    const turnsHtml = (res.turns || []).map((t, i) => {
      const reply = t.reply || "";
      const isLong = reply.length > 600;
      const replyHtml = reply
        ? (isLong
            ? `<div class="turn-reply" data-reply-idx="${i}">
                 <div class="turn-reply-short">${esc(reply.slice(0, 600))}…</div>
                 <div class="turn-reply-full" hidden>${esc(reply)}</div>
                 <button type="button" class="btn btn-ghost btn-xs turn-toggle-btn" data-toggle-reply="${i}">展开全文（共 ${reply.length} 字）</button>
               </div>`
            : `<div class="turn-reply">${esc(reply)}</div>`)
        : "";
      return `
      <div class="turn-box">
        <div class="turn-meta">#${t.idx + 1} · ${esc(fmtDateTime(t.ts))}${t.n_tools ? ` · ${t.n_tools} 次工具调用` : ""}</div>
        <div class="turn-prompt">${esc(t.prompt)}</div>
        ${replyHtml}
      </div>`;
    }).join("") || '<div class="empty">暂无轮次记录</div>';

    bodyEl.innerHTML = `
      <div class="meta u-mt-0">
        ${s.host ? `<span class="chip">${esc(s.host)}</span>` : ""}
        <span>${esc(fmtDateTime(s.started))}${S.tz ? ` (${esc(S.tz)})` : ""}</span>
        <span>共 ${(res.turns || []).length} 轮对话</span>
      </div>
      ${turnsHtml}
    `;
    bodyEl.scrollTop = 0;

    bodyEl.querySelectorAll("[data-toggle-reply]").forEach(btn => btn.addEventListener("click", () => {
      const box = btn.closest("[data-reply-idx]");
      const shortEl = box.querySelector(".turn-reply-short");
      const fullEl = box.querySelector(".turn-reply-full");
      const expanded = !fullEl.hidden;
      fullEl.hidden = expanded;
      shortEl.hidden = !expanded;
      const totalLen = fullEl.textContent.length;
      btn.textContent = expanded ? `展开全文（共 ${totalLen} 字）` : "收起全文";
    }));
  } catch (ex) {
    if (S.drawerMode === "session" && S.drawerSessionId === sid) {
      bodyEl.innerHTML = `<div class="auth-error">${esc(ex.message)}</div>`;
    }
  }
}
const inspectSession = openSessionDrawer;

// ---- Background Job Logs Slide-Over Drawer ----
function _renderJobDrawerPanel(j, recentJobs) {
  const stone = $("#drawer-stone");
  stone.hidden = false;
  stone.className = `stone job-stone-${esc(j.status || "running")}`;
  stone.title = label(j.status || "running");
  $("#drawer-title").textContent = `${label(j.kind)} · ${label(j.status)}`;

  const actionsEl = $("#drawer-actions");
  const switcherHtml = recentJobs.length > 1
    ? `<div class="drawer-job-tabs" role="tablist" aria-label="最近后台任务">${recentJobs.slice(0, 8).map(item => `
        <button type="button" class="drawer-job-pill${item.id === j.id ? " is-active" : ""}" data-switch-job="${esc(item.id)}">
          <span class="job-dot-mini is-${esc(item.status)}"></span>
          <span>${label(item.kind)}</span>
          <span class="u-muted-xs">${esc(fmtTime(item.started))}</span>
        </button>`).join("")}</div>`
    : "";
  actionsEl.innerHTML = `
    <div class="drawer-job-bar">
      <div class="u-row-wrap">
        <button type="button" class="btn btn-ghost btn-xs" id="drawer-job-copy">复制日志</button>
        <button type="button" class="btn btn-ghost btn-xs" id="drawer-job-refresh">刷新</button>
        ${j.status === "running" ? `<button type="button" class="btn btn-danger btn-xs" id="drawer-job-cancel">取消任务</button>` : ""}
      </div>
      <span class="u-muted-sm">ID: <code>${esc(j.id)}</code></span>
    </div>
    ${switcherHtml}
  `;
  actionsEl.hidden = false;

  const bodyEl = $("#drawer-body");
  const logText = (j.log || []).join("\n") || "（暂无日志输出）";
  const prevPre = $("#drawer-log-pre");
  const wasNearBottom = !prevPre || (prevPre.scrollHeight - prevPre.scrollTop - prevPre.clientHeight < 48);

  bodyEl.innerHTML = `
    <div class="meta u-mt-0">
      <span class="chip">${label(j.status)}</span>
      <span>开始：${esc(fmtDateTime(j.started) || "—")}</span>
      ${j.finished ? `<span>结束：${esc(fmtDateTime(j.finished))}</span>` : `<span>正在实时输出…</span>`}
      ${j.exit_code !== null && j.exit_code !== undefined ? `<span>退出码：${esc(j.exit_code)}</span>` : ""}
    </div>
    <pre class="drawer-log-pre" id="drawer-log-pre">${esc(logText)}</pre>
  `;
  const preEl = $("#drawer-log-pre");
  if (preEl && wasNearBottom) preEl.scrollTop = preEl.scrollHeight;

  $("#drawer-job-copy")?.addEventListener("click", async () => {
    try {
      await copyText(logText);
      toast("任务日志已复制到剪贴板", "ok");
    } catch (ex) { toast("复制失败", "error"); }
  });
  $("#drawer-job-refresh")?.addEventListener("click", () => openJobDrawer(j.id));
  $("#drawer-job-cancel")?.addEventListener("click", async () => {
    try {
      await send("POST", `api/jobs/${encodeURIComponent(j.id)}/cancel`, {});
      toast("已发送取消信号", "ok");
      openJobDrawer(j.id);
    } catch (ex) { toast("取消失败：" + ex.message, "error"); }
  });
  actionsEl.querySelectorAll("[data-switch-job]").forEach(btn => btn.addEventListener("click", () => {
    openJobDrawer(btn.dataset.switchJob);
  }));
}

function updateLiveJobDrawer(j) {
  if (S.drawerMode !== "job" || S.drawerJobId !== j.id) return;
  const preEl = $("#drawer-log-pre");
  if (!preEl) {
    _renderJobDrawerPanel(j, S.recentJobsCache || [j]);
    return;
  }
  const nearBottom = preEl.scrollHeight - preEl.scrollTop - preEl.clientHeight < 48;
  preEl.textContent = (j.log || []).join("\n") || "（暂无日志输出）";
  if (nearBottom) preEl.scrollTop = preEl.scrollHeight;
  $("#drawer-title").textContent = `${label(j.kind)} · ${label(j.status)}`;
  const stone = $("#drawer-stone");
  if (stone) stone.className = `stone job-stone-${esc(j.status || "running")}`;
  if (j.status !== "running") {
    apiFetch("api/jobs").then(jobs => {
      S.recentJobsCache = jobs || [];
      if (S.drawerMode === "job" && S.drawerJobId === j.id) _renderJobDrawerPanel(j, S.recentJobsCache);
    }).catch(() => {});
  }
}

async function openJobDrawer(jobId = null) {
  _prepareDrawerOpen("job");
  const stone = $("#drawer-stone");
  stone.hidden = true;
  $("#drawer-title").textContent = "后台任务日志";
  const actionsEl = $("#drawer-actions");
  actionsEl.hidden = true;
  actionsEl.innerHTML = "";
  const bodyEl = $("#drawer-body");
  bodyEl.innerHTML = '<div class="empty">正在读取任务日志…</div>';
  bodyEl.scrollTop = 0;

  try {
    const recentJobs = await apiFetch("api/jobs").catch(() => []);
    if (S.drawerMode !== "job") return;
    S.recentJobsCache = recentJobs || [];
    const targetId = jobId || S.activeJobId || S.recentJobsCache[0]?.id || null;
    if (!targetId) {
      const analysisReady = S.healthInfo?.analysis_configured !== false;
      const defaultKind = analysisReady ? "run" : "sync_link";
      const defaultLabel = analysisReady ? "同步并分析" : "同步并汇总";
      bodyEl.innerHTML = `
        <div class="empty">
          <p>本次服务启动以来暂无后台任务记录。</p>
          <div class="u-row-wrap u-justify-center u-mt-8">
            <button type="button" class="btn btn-primary btn-sm" data-trigger-job="${defaultKind}">${defaultLabel}</button>
            <button type="button" class="btn btn-ghost btn-sm" data-trigger-job="pull">仅同步归档</button>
          </div>
        </div>`;
      return;
    }
    S.drawerJobId = targetId;
    const j = await apiFetch(`api/jobs/${encodeURIComponent(targetId)}?tail=400`);
    if (S.drawerMode !== "job" || S.drawerJobId !== targetId) return;
    _renderJobDrawerPanel(j, S.recentJobsCache);
  } catch (ex) {
    if (S.drawerMode === "job") bodyEl.innerHTML = `<div class="auth-error">${esc(ex.message)}</div>`;
  }
}
