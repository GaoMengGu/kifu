// ---- Timeline Canvas View (Zoom, Drag Pan & Keyboard-Accessible Bars) ----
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

function renderTimeline(zoomAnchor = null) {
  const shown = DATA.lines.filter(visible);
  const scrollEl = $("#tl-scroll");
  if (!DATA.sessions.length) { $("#tl").innerHTML = '<div class="empty">还没有会话，请先点击「同步」或通过 Agent Skill 推送。</div>'; $("#tl").style.width = ""; return; }
  if (!shown.length) { $("#tl").innerHTML = '<div class="empty">暂无匹配的记录。</div>'; $("#tl").style.width = ""; return; }

  let anchorOffsetX = null;
  let anchorTrackRatio = null;
  if (zoomAnchor && scrollEl && S.tlLastTrackW > 0) {
    if (typeof zoomAnchor === "object" && zoomAnchor.clientX != null) {
      const rect = scrollEl.getBoundingClientRect();
      anchorOffsetX = Math.max(138, Math.min(rect.width, zoomAnchor.clientX - rect.left));
    } else {
      anchorOffsetX = 138 + Math.max(0, scrollEl.clientWidth - 138) / 2;
    }
    const prevTrackX = scrollEl.scrollLeft + anchorOffsetX - 138;
    anchorTrackRatio = Math.max(0, Math.min(1, prevTrackX / S.tlLastTrackW));
  }

  const minTs = Math.min(...shown.map(l => new Date(l.first).getTime()));
  const maxTs = Math.max(...shown.map(l => new Date(l.last).getTime()));
  const spanDays = Math.max(1, (maxTs - minTs) / 864e5);
  const padDays = Math.min(2, Math.max(0.5, spanDays * 0.03));
  const t0 = minTs - padDays * 864e5;
  const t1 = maxTs + padDays * 864e5;
  const totalDays = Math.max(1, (t1 - t0) / 864e5);

  const availW = Math.max(480, (scrollEl?.clientWidth || 1100) - 140);
  const fitPxPerDay = Math.max(1.5, Math.min(80, (availW - 245) / totalDays));
  const pxPerDay = Math.min(80, fitPxPerDay * S.tlZoom);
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
      const st = safeStatus(l.status);
      const x0 = x(l.first), x1 = Math.max(x0 + 10, x(l.last));
      const lbl = clipLabel(l.title, 210);
      const labelEnd = x1 + 14 + visualWidth(lbl) + 18;
      if (labelEnd > maxContentRight) maxContentRight = labelEnd;
      let r = rows.findIndex(end => end < x0 - 10);
      if (r < 0) { r = rows.length; rows.push(0); }
      rows[r] = labelEnd;
      const color = `var(--${st})`;
      const dots = [...new Set(l.threads.map(t => t.first.slice(0, 10)))]
        .map(dd => `<span class="dot stone s-${st}" style="left:${Math.max(0, Math.min(x1 - x0, x(dd + "T12:00:00Z") - x0))}px"></span>`).join("");
      const ariaTitle = `${l.title}（${LABELS[st] || st}，${fmt(l.first)} → ${fmt(l.last)}）`;
      bars += `<div class="bar" role="button" tabindex="0" aria-label="${esc(ariaTitle)}" data-line="${l.id}" data-anchor="${esc(l.anchor)}" style="left:${x0}px;width:${x1 - x0}px;top:${7 + r * 22}px" title="${esc(l.title)} (${fmt(l.first)} → ${fmt(l.last)})">
        <span class="rail" style="background:${color}"></span>${dots}<span class="lbl" data-line="${l.id}" data-anchor="${esc(l.anchor)}">${esc(lbl)}</span></div>`;
    }
    laneData.push({area, count: items.length, laneH: Math.max(32, 14 + rows.length * 22), bars});
  }

  const trackW = Math.max(availW, Math.ceil(maxContentRight) + 24);
  S.tlLastTrackW = trackW;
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

  S.currentIdeaOrder = tlOrder;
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
  if (fitBtn) fitBtn.classList.toggle("is-active", S.tlZoom === 1);
  if (outBtn) outBtn.disabled = S.tlZoom <= 1;
  if (inBtn) inBtn.disabled = pxPerDay >= 80;
  if ($("#tl-pan-left")) $("#tl-pan-left").disabled = !pannable;
  if ($("#tl-pan-right")) $("#tl-pan-right").disabled = !pannable;
  syncDrawerSelection();
}
