// ---- Sessions Pipeline View & Stage Filters ----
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
  const q = $("#q").value.trim().toLowerCase(), area = $("#area").value, tool = $("#tool").value, host = $("#host")?.value || "";
  const stage = S.sessionStage;
  const showArchived = Boolean($("#show-archived")?.checked);
  const ideasBySession = {};
  for (const l of DATA.lines) {
    if (!$("#minor").checked && l.kinds.length && l.kinds.every(k => MINOR.has(k))) continue;
    for (const t of l.threads) (ideasBySession[t.session] ||= []).push([l, t]);
  }

  const baseMatched = [];
  const stageCounts = {linked: 0, pending_link: 0, pending_analyze: 0, pending_embed: 0, no_threads: 0, refused: 0, archived: 0};
  for (const s of [...DATA.sessions].reverse()) {
    if (!area && !showArchived && S.archivedProjects.has(s.area)) continue;
    if (area === UNASSIGNED_AREA) {
      if (!isUnassignedSession(s)) continue;
    } else if (area && s.area !== area && s.project !== area) {
      continue;
    }
    if (tool && s.tool !== tool) continue;
    if (host && s.host !== host) continue;
    const ideas = ideasBySession[s.id] || [];
    const hay = [s.title, s.project, s.tool, s.host, ...ideas.map(([l, t]) => t.title + " " + t.quote)].join(" ").toLowerCase();
    if (q && !q.split(/\s+/).every(w => hay.includes(w))) continue;
    const stg = s.pipeline?.stage || "pending_analyze";
    if (stg in stageCounts) stageCounts[stg] += 1;
    baseMatched.push([s, ideas, stg]);
  }

  const activeTotal = showArchived ? baseMatched.length : (baseMatched.length - stageCounts.archived);

  const pipe = S.stats.pipeline || null;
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
    <div class="pipeline-sync-time">${pipe?.latest_sync ? `最近同步：${esc(fmtDateTime(pipe.latest_sync))}` : "等待同步"}${S.tz ? ` (${esc(S.tz)})` : ""}</div>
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
    html += `<div class="day-group"><div class="day">${day}${S.tz ? ` · ${esc(S.tz)}` : ""}</div>`;
    for (const [s, ideas, stg] of items) {
      const projDisplay = isKnownProject(s.area) ? `${s.project}${S.archivedProjects.has(s.area) ? " · 归档" : ""}` : "未归类";
      const projTip = s.auto_project
        ? `已手动归属，原识别：${s.auto_project} · ${s.cwd || ""}`
        : (isKnownProject(s.area) ? (s.cwd || s.project) : `未识别为项目（原目录：${s.cwd || s.project || "?"}）`);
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
        <span class="p" title="${esc(projTip)}">${toolChip(s.tool)}${hostChip(s.host)}<span>${esc(projDisplay)}</span></span>
        <span class="ttl">
          <span>${esc(s.title || "（未命名）")}</span>
          ${pipeBadge(s.pipeline)}
          <span class="chip">${s.turns} 条提问</span>
          ${sessStateBtns}
          <button type="button" class="btn btn-ghost btn-xs" data-assign-session-project="${esc(s.id)}">改项目</button>
          <button type="button" class="btn btn-ghost btn-xs" data-inspect-session="${esc(s.id)}">查看轮次</button>
          ${cmdChip(resumeCmd(s.id))}
        </span>
        ${ideas.length ? `<span class="ideas">${ideas.map(([l, t]) => `<span class="chip" role="button" tabindex="0" data-line="${l.id}" data-anchor="${esc(l.anchor)}"><span class="stone s-${safeStatus(t.status)}"></span>${esc(t.title)}</span>`).join("")}</span>` : ""}
      </div>`;
    }
    html += `</div>`;
  }
  $("#view-sessions").innerHTML = count ? html : `${barHtml}${actionBannerHtml}<div class="empty">暂无匹配的会话。</div>`;
}
