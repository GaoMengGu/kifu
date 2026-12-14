// ---- Aji Ideas View, Cards & Mark Actions ----
function ideaDetailHtml(l, openTrail = true) {
  const quiet = S.stats.now ? days(l.last, S.stats.now) : 0;
  const toolsHtml = (l.tools || []).map(toolChip).join("");
  const hostsList = l.hosts || [...new Set((l.threads || []).map(t => S.sessById[t.session]?.host).filter(Boolean))];
  const hostsHtml = hostsList.map(hostChip).join("");
  const trail = l.threads.map(t => {
    const s = S.sessById[t.session] || {};
    const st = safeStatus(t.status);
    return `<li><span class="when">${fmt(t.first)}</span><div>
      <span class="stone s-${st}" title="${label(st)}"></span> ${esc(t.title)}
      <span class="chip">${esc(s.project || t.project || "")}</span>
      ${s.tool ? toolChip(s.tool) : ""}${s.host ? hostChip(s.host) : ""}
      ${t.quote ? `<div class="quote">“${esc(t.quote)}”</div>` : ""}
      <div class="trail-meta">${esc(s.title || "")} ${cmdChip(t.resume || resumeCmd(t.session))}
      ${l.threads.length > 1 ? `<button type="button" class="btn btn-ghost btn-xs" data-detach="${esc(t.key)}" data-anchor="${esc(l.anchor)}">拆为独立想法</button>` : ""}</div></div></li>`;
  }).join("");
  const firstQuote = l.threads[0]?.quote;
  return `
    ${l.analyzed_title ? `<div class="renamed">已重命名 · 原分析名称：“${esc(l.analyzed_title)}”</div>` : ""}
    ${l.analyzed_project ? `<div class="renamed">已调整项目 · 原归属：“${esc(l.analyzed_project)}”</div>` : ""}
    <div class="meta">
      <span class="chip">${label(l.status)}</span>
      ${lineProjectChip(l, " · 已归档")}
      ${toolsHtml}${hostsHtml}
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
  if (l.mark) {
    const st = l.mark.state;
    const text = st === "done" ? "✓ 已完成" : st === "parked" ? "⏸ 已暂缓" : "已忽略";
    const key = st === "done" ? "D" : st === "parked" ? "S" : "X";
    return `<span class="marked">${text}</span><button type="button" class="btn btn-ghost btn-xs mk" data-mark="open" data-anchor="${esc(l.anchor)}" title="撤销标记 (${key})">撤销${k(key)}</button>`;
  }
  return `<button type="button" class="btn btn-ghost btn-xs mk" data-mark="done" data-anchor="${esc(l.anchor)}" title="标记为已完成 (D)">完成${k("D")}</button><button type="button" class="btn btn-ghost btn-xs mk" data-mark="parked" data-anchor="${esc(l.anchor)}" title="暂缓此想法（移出默认列表，不影响评分）(S)">暂缓${k("S")}</button><button type="button" class="btn btn-ghost btn-xs mk" data-mark="dismissed" data-anchor="${esc(l.anchor)}" title="忽略此想法 (X)">忽略${k("X")}</button>`;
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
    wrap.closest(".card, .rule-item")?.classList.remove("is-menu-open");
  });
}

async function setLineMark(anchor, state) {
  try {
    const updated = await send("PUT", `api/lines/${encodeURIComponent(anchor)}/mark`, {state});
    const l = DATA.lines.find(x => x.anchor === updated.anchor);
    if (l) l.mark = updated.mark;
    render();
    if (S.drawerAnchor === updated.anchor && l) openIdeaDrawer(l.anchor);
    toast(state === "open" ? "已撤销标记" : `已标记为${label(state)}`, "ok");
    return true;
  } catch (ex) {
    toast("保存失败：" + ex.message, "error");
    return false;
  }
}

function card(l, forceFull = false) {
  const isFull = forceFull || S.density === "full";
  const quiet = S.stats.now ? days(l.last, S.stats.now) : 0;
  const markUI = markButtonsHtml(l, false);
  const moreUI = cardMoreMenuHtml(l);
  const toolsHtml = (l.tools || []).map(toolChip).join("");
  const hostsList = l.hosts || [...new Set((l.threads || []).map(t => S.sessById[t.session]?.host).filter(Boolean))];
  const hostsHtml = hostsList.map(hostChip).join("");
  const isSelected = S.drawerAnchor === l.anchor;
  const st = safeStatus(l.status);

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

    return `<article class="${cls}" data-line="${l.id}" data-anchor="${esc(l.anchor)}" data-open-drawer="${esc(l.anchor)}" data-status="${st}">
      <div class="card-head">
        <h3><span class="stone s-${st}" title="${label(st)}"></span><span class="clamp-2">${esc(l.title)}</span></h3>
        <div class="card-actions">${markUI}${moreUI}</div>
      </div>
      <div class="card-body">
        <div class="meta">
          <span class="chip">${label(st)}</span>
          ${lineProjectChip(l, " · 归档")}
          ${toolsHtml}${hostsHtml}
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

  const cls = ["card", l.mark ? "is-marked" : ""].filter(Boolean).join(" ");
  return `<article class="${cls}" data-line="${l.id}" data-anchor="${esc(l.anchor)}" data-status="${st}">
    <div class="card-head">
      <h3><span class="stone s-${st}" title="${label(st)}"></span><span>${esc(l.title)}</span></h3>
      <div class="card-actions">${markUI}${moreUI}</div>
    </div>
    <div class="card-body">
      ${ideaDetailHtml(l, forceFull)}
    </div>
  </article>`;
}

function renderAji() {
  const open = sortLines(DATA.lines.filter(l => l.score > 0 && visible(l) && (!l.mark || $("#marked").checked))).slice(0, 200);
  S.currentIdeaOrder = open.map(l => l.anchor);
  const gridCls = S.density === "full" ? "aji-grid is-full" : "aji-grid";
  if (!open.length) {
    $("#view-aji").innerHTML = `<div class="empty">
      <div>暂无匹配的待继续想法。</div>
      <div class="empty-actions">
        <button type="button" class="btn btn-ghost" data-trigger-job="pull">同步</button>
        <button type="button" class="btn btn-accent-soft" data-open-settings="agent">通过 Agent Skill 接入与提炼</button>
      </div>
    </div>`;
    return;
  }
  $("#view-aji").innerHTML = `<div class="${gridCls}">${open.map(l => card(l, false)).join("")}</div>`;
  syncDrawerSelection();
}
