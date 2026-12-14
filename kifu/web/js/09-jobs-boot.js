// ---- Background Jobs, View Switching, Event Delegation & Boot ----
function closeJobMenu() {
  const menu = $("#job-action-menu");
  const caret = $("#btn-job-menu");
  if (menu) menu.hidden = true;
  if (caret) caret.setAttribute("aria-expanded", "false");
}

const JOB_STAGE_LABELS = {
  pull: "同步", scan: "扫描", embed: "向量化", analyze: "分析",
  notes: "记录", link: "汇总", verify: "核实", run: "分析", sync_link: "汇总",
};

function _currentJobStage(logLines) {
  for (let i = (logLines || []).length - 1; i >= 0; i--) {
    const m = String(logLines[i] || "").trim().match(/^\[([a-z_]+)\]$/);
    if (m && JOB_STAGE_LABELS[m[1]]) return JOB_STAGE_LABELS[m[1]];
  }
  return "";
}

function initJobs() {
  $("#jobs").hidden = false;
  const logBtn = $("#btn-open-job-log");
  if (logBtn) logBtn.hidden = false;
  stopJobPolling();
  const navDot = $("#job-nav-dot");
  const navLabel = $("#job-nav-label");
  const topProgress = $("#topbar-progress");
  let analysisReady = true;

  const renderJobIndicator = j => {
    if (!logBtn) return;
    if (!j || (j.status !== "running" && j.status !== "failed")) {
      logBtn.className = "btn btn-ghost btn-sm job-log-trigger";
      if (navDot) { navDot.hidden = true; navDot.className = "job-nav-dot"; }
      if (navLabel) navLabel.textContent = "日志";
      logBtn.title = "查看后台任务运行日志与历史记录";
      if (topProgress) topProgress.hidden = true;
      return;
    }
    const last = (j.log?.[j.log.length - 1] || "").trim();
    if (j.status === "running") {
      const stage = _currentJobStage(j.log);
      logBtn.className = "btn btn-ghost btn-sm job-log-trigger is-running";
      if (navDot) { navDot.hidden = false; navDot.className = "job-nav-dot is-running"; }
      if (navLabel) navLabel.textContent = stage ? `${stage}中…` : `${label(j.kind)}中…`;
      logBtn.title = `${label(j.kind)}中${last ? `：${last}` : ""}（点击在右侧查看实时日志）`;
      if (topProgress) topProgress.hidden = false;
    } else {
      logBtn.className = "btn btn-ghost btn-sm job-log-trigger is-failed";
      if (navDot) { navDot.hidden = false; navDot.className = "job-nav-dot is-failed"; }
      if (navLabel) navLabel.textContent = `${label(j.kind)}失败`;
      logBtn.title = `${label(j.kind)}失败${last ? `：${last}` : ""}（点击在右侧查看日志详情）`;
      if (topProgress) topProgress.hidden = true;
    }
  };

  const syncPrimaryJobUi = running => {
    const primaryBtn = $("#btn-job-primary");
    const caretBtn = $("#btn-job-menu");
    const runMenuItem = $("#menu-job-run");
    if (primaryBtn) {
      primaryBtn.dataset.job = analysisReady ? "run" : "sync_link";
      primaryBtn.textContent = analysisReady ? "同步并分析" : "同步并汇总";
      primaryBtn.title = analysisReady
        ? "同步归档日志，并由服务端大模型分析、向量化聚类汇总与 Git 核实"
        : "同步归档日志，并将 Agent 已提炼线索向量化聚类汇总上墙（免服务端分析 API）";
      primaryBtn.disabled = running;
    }
    if (caretBtn) caretBtn.disabled = running;
    if (runMenuItem) {
      runMenuItem.disabled = running || !analysisReady;
      runMenuItem.title = analysisReady
        ? "同步 + 服务端大模型分析 + 汇总 + Git 核实"
        : "未配置服务端分析 API；请使用「同步并汇总」配合 MCP Agent 自主提炼";
    }
    document.querySelectorAll("#job-action-menu button[data-job]").forEach(b => {
      if (b.id !== "menu-job-run") b.disabled = running;
    });
  };

  const poll = async (id, silentFail = false) => {
    try {
      const j = await apiFetch(`api/jobs/${id}?tail=200`);
      S.activeJobId = j.id;
      S.activeJobData = j;
      renderJobIndicator(j);
      syncPrimaryJobUi(j.status === "running");
      updateLiveJobDrawer(j);
      if (j.status !== "running") {
        stopJobPolling();
        if (j.status === "done") {
          toast(`${label(j.kind)}已完成，正在更新数据…`, "ok");
          await refreshReport();
        } else if (j.status === "failed" && !silentFail) {
          toast(`${label(j.kind)}失败，点击右上角查看日志`, "error");
        }
      }
    } catch (e) { stopJobPolling(); }
  };

  const follow = (id, silentFail = false) => {
    stopJobPolling();
    S.activeJobId = id;
    if (S.drawerMode === "job") S.drawerJobId = id;
    S.jobPollTimer = setInterval(() => poll(id, false), 2000);
    poll(id, silentFail);
  };
  S.followJob = follow;
  S.startJobKind = async kind => {
    closeJobMenu();
    try {
      const j = await send("POST", "api/jobs", {kind});
      toast(`已启动「${label(kind)}」，点击右上角进度可查看日志`, "ok");
      follow(j.id, false);
    } catch (ex) { toast(ex.message, "error"); }
  };

  if (!S.jobsWired) {
    S.jobsWired = true;
    $("#btn-open-job-log")?.addEventListener("click", () => openJobDrawer(S.activeJobId));
    $("#btn-job-primary")?.addEventListener("click", e => {
      S.startJobKind(e.currentTarget.dataset.job || "sync_link");
    });
    $("#btn-job-menu")?.addEventListener("click", e => {
      e.stopPropagation();
      const menu = $("#job-action-menu");
      const willOpen = menu.hidden;
      closeCardMenus();
      menu.hidden = !willOpen;
      e.currentTarget.setAttribute("aria-expanded", String(willOpen));
    });
    document.querySelectorAll("#job-action-menu button[data-job]").forEach(b =>
      b.addEventListener("click", () => S.startJobKind(b.dataset.job)));
  }

  apiFetch("api/health").then(h => {
    S.healthInfo = h;
    analysisReady = h.analysis_configured !== false;
    syncPrimaryJobUi(Boolean(h.job && h.job.status === "running"));
    const badge = $("#settings-badge");
    if (badge) badge.hidden = Boolean(h.embed_configured);
    if (h.job) follow(h.job.id, false);
    else apiFetch("api/jobs").then(jobs => {
      S.recentJobsCache = jobs || [];
      if (jobs[0]?.status === "failed") follow(jobs[0].id, true);
    }).catch(() => {});
  }).catch(() => {});
}

// ---- View Switching & Density ----
const renderers = {aji: renderAji, timeline: renderTimeline, sessions: renderSessions, rules: renderRulesView, habits: renderHabits};
function applyDensity(d) {
  S.density = d === "full" ? "full" : "compact";
  try { localStorage.setItem("kifu-density", S.density); } catch (e) {}
  document.querySelectorAll("#density-toggle button").forEach(b =>
    b.setAttribute("aria-pressed", String(b.dataset.density === S.density)));
}
function render() { renderStats(); updateFilterBadge(); renderers[S.view](); }
function show(v) {
  S.view = v;
  document.querySelectorAll(".tabs button").forEach(b => b.setAttribute("aria-selected", String(b.dataset.view === v)));
  document.querySelectorAll(".mobile-nav button").forEach(b => {
    const active = b.dataset.view === v;
    b.setAttribute("aria-selected", String(active));
    if (active) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  for (const k of Object.keys(renderers)) $("#view-" + k).hidden = k !== v;
  $("#filters").hidden = v === "habits" || v === "rules";
  $("#sort").hidden = v !== "aji";
  const dt = $("#density-toggle");
  if (dt) dt.hidden = v !== "aji";
  try { localStorage.setItem("kifu-view", v); } catch (e) {}
  render();
}

function wireEventsOnce() {
  if (S.appWired) return;
  S.appWired = true;

  $("#modal-close")?.addEventListener("click", () => closeModal(null));
  $("#modal-backdrop")?.addEventListener("click", e => { if (e.target === $("#modal-backdrop")) closeModal(null); });

  document.addEventListener("keydown", e => {
    if (!$("#modal-backdrop").hidden) {
      if (e.key === "Escape") { closeModal(null); return; }
      trapFocusIn($("#modal-backdrop .modal"), e);
      return;
    }
    if (e.key === "Escape") {
      if (!$("#job-action-menu")?.hidden) { closeJobMenu(); return; }
      if (document.querySelector(".card-menu:not([hidden])")) { closeCardMenus(); return; }
      if (S.drawerMode) { closeDrawer(); return; }
    }
    if (S.drawerMode) {
      if (e.key === "Tab") { trapFocusIn($("#detail-drawer"), e); return; }
      if (S.drawerMode !== "idea" || !S.drawerAnchor) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const tag = (document.activeElement?.tagName || "").toLowerCase();
      if (tag === "input" || tag === "textarea" || tag === "select") return;
      if (e.key === "ArrowLeft") { e.preventDefault(); stepDrawer(-1); return; }
      if (e.key === "ArrowRight") { e.preventDefault(); stepDrawer(1); return; }
      const l = DATA.lines.find(x => x.anchor === S.drawerAnchor);
      if (!l) return;
      const k = e.key.toLowerCase();
      if (k === "d") {
        e.preventDefault();
        setLineMark(l.anchor, l.mark?.state === "done" ? "open" : "done");
      } else if (k === "s") {
        e.preventDefault();
        setLineMark(l.anchor, l.mark?.state === "parked" ? "open" : "parked");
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
      return;
    }
    if ((e.key === "Enter" || e.key === " ") && e.target instanceof Element) {
      const hit = e.target.closest(".bar[data-line], .srow .ideas .chip[data-line]");
      if (hit) {
        e.preventDefault();
        const l = S.lineById[hit.dataset.line];
        if (l) openIdeaDrawer(l.anchor);
      }
    }
  });

  document.querySelectorAll(".tabs button, .mobile-nav button").forEach(b =>
    b.addEventListener("click", () => { show(b.dataset.view); scrollTo({top: 0, behavior: "smooth"}); }));

  let qTimer = null;
  $("#q")?.addEventListener("input", () => {
    clearTimeout(qTimer);
    qTimer = setTimeout(render, 150);
  });
  ["#area", "#tool", "#host", "#sort", "#minor", "#marked", "#show-archived"].forEach(s => $(s)?.addEventListener("input", render));
  document.querySelectorAll("#density-toggle button").forEach(b => b.addEventListener("click", () => {
    applyDensity(b.dataset.density);
    if (S.density === "full" && S.drawerAnchor) closeIdeaDrawer();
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
        S.tlSuppressClick = true;
        setTimeout(() => { S.tlSuppressClick = false; }, 60);
      }
    };
    window.addEventListener("mouseup", endDrag);
    tlScroll.addEventListener("wheel", e => {
      if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
      if (e.shiftKey) {
        if (tlScroll.scrollWidth > tlScroll.clientWidth + 2) {
          e.preventDefault();
          tlScroll.scrollLeft += e.deltaY * 1.15;
        }
        return;
      }
      const nextZoom = e.deltaY < 0
        ? Math.min(8, +(S.tlZoom * 1.25).toFixed(2))
        : (S.tlZoom / 1.25 <= 1.08 ? 1 : +(S.tlZoom / 1.25).toFixed(2));
      if (nextZoom === S.tlZoom) return;
      e.preventDefault();
      S.tlZoom = nextZoom;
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
    S.tlZoom = Math.min(8, +(S.tlZoom * 1.6).toFixed(2));
    renderTimeline(true);
  });
  $("#tl-zoom-out")?.addEventListener("click", () => {
    S.tlZoom = S.tlZoom / 1.6 <= 1.15 ? 1 : +(S.tlZoom / 1.6).toFixed(2);
    renderTimeline(true);
  });
  $("#tl-zoom-fit")?.addEventListener("click", () => {
    S.tlZoom = 1;
    renderTimeline(false);
  });

  // Scope tooltip listeners to #view-habits instead of global document
  const habitsEl = $("#view-habits");
  if (habitsEl) {
    habitsEl.addEventListener("pointermove", e => {
      const el = e.target.closest("[data-tip-head]");
      if (el) showTip(el.dataset.tipHead, el.dataset.tipSub || "", e.clientX, e.clientY, el.dataset.tipSwatch || "");
      else if (!e.target.closest(".overlay")) hideTip();
    });
    habitsEl.addEventListener("pointerleave", hideTip);
    habitsEl.addEventListener("focusin", e => {
      const el = e.target.closest("[data-tip-head]");
      if (el) {
        const r = el.getBoundingClientRect();
        showTip(el.dataset.tipHead, el.dataset.tipSub || "", r.right, r.top, el.dataset.tipSwatch || "");
      }
    });
    habitsEl.addEventListener("focusout", e => { if (e.target.closest("[data-tip-head]")) hideTip(); });
  }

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
      wrap.closest(".card, .rule-item")?.classList.toggle("is-menu-open", willOpen);
      return;
    }
    if (!e.target.closest("#job-split-wrap")) closeJobMenu();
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
    if (closeModalBtn) { closeModal(); return; }
    const triggerJobBtn = e.target.closest("[data-trigger-job]");
    if (triggerJobBtn) { S.startJobKind?.(triggerJobBtn.dataset.triggerJob); return; }
    const jumpStage = e.target.closest("[data-jump-stage]");
    if (jumpStage) {
      S.sessionStage = jumpStage.dataset.jumpStage || "";
      show("sessions");
      scrollTo({top: 0, behavior: "smooth"});
      return;
    }
    const setStage = e.target.closest("[data-set-stage]");
    if (setStage) {
      const next = setStage.dataset.setStage;
      S.sessionStage = (next && S.sessionStage === next) ? "" : next;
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
        if (S.sessionStage === "no_threads") S.sessionStage = "";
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
      const s = S.sessById[assignSessBtn.dataset.assignSessionProject];
      if (!s) return;
      openAssignProjectModal({
        kind: "session", id: s.id, title: s.title || s.id.slice(0, 12),
        currentProject: s.project, autoProject: s.auto_project,
      });
      return;
    }

    const assignLineBtn = e.target.closest("[data-assign-line-project]");
    if (assignLineBtn) {
      closeCardMenus();
      const l = DATA.lines.find(x => x.anchor === assignLineBtn.dataset.assignLineProject);
      if (!l) return;
      openAssignProjectModal({
        kind: "line", id: l.anchor, title: l.title,
        currentProject: l.project, autoProject: l.analyzed_project,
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
          if (res.job) S.followJob(res.job.id);
          else await refreshReport();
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

    const compactCard = e.target.closest(".card.is-compact[data-open-drawer]");
    if (compactCard && !e.target.closest(".card-menu-wrap, button, a, summary, input, select")) {
      openIdeaDrawer(compactCard.dataset.openDrawer);
      return;
    }

    if (S.tlSuppressClick && e.target.closest("#tl-scroll")) return;
    const hit = e.target.closest("[data-line]");
    if (!hit || e.target.closest(".card")) return;
    const l = S.lineById[hit.dataset.line];
    if (!l) return;
    openIdeaDrawer(l.anchor);
  });
}

async function refreshReport() {
  DATA = await apiFetch("api/report");
  syncIndexes();
  render();
  if (S.drawerMode === "idea" && S.drawerAnchor) {
    if (DATA.lines.some(x => x.anchor === S.drawerAnchor)) openIdeaDrawer(S.drawerAnchor);
    else closeDrawer();
  } else if (S.drawerMode === "session" && S.drawerSessionId) {
    openSessionDrawer(S.drawerSessionId);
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
  applyDensity(S.density);
  try { const v = localStorage.getItem("kifu-view"); if (v && renderers[v]) S.view = v; } catch (e) {}
  show(S.view);
  initJobs();
  if (!LIVE) toast("离线演示模式：所有按钮与快捷键均可在本地内存中实时体验", "info");
}

// ---- Entrypoint ----
if (LIVE) {
  try {
    const stResp = await fetch("api/auth/status").then(r => r.json());
    S.authRequired = Boolean(stResp.auth_required);
    if (S.authRequired && !stResp.authenticated) {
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
