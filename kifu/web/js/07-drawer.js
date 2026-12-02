// ---- Right Slide-Over Detail Drawer (Focus Management & Keyboard Stepping) ----
function syncDrawerSelection() {
  document.querySelectorAll(".card[data-anchor]").forEach(el =>
    el.classList.toggle("is-selected", Boolean(S.drawerAnchor && el.dataset.anchor === S.drawerAnchor)));
  const activeLine = S.drawerAnchor ? DATA.lines.find(x => x.anchor === S.drawerAnchor) : null;
  document.querySelectorAll(".bar[data-line]").forEach(el =>
    el.classList.toggle("sel", Boolean(activeLine && String(el.dataset.line) === String(activeLine.id))));
}

function openIdeaDrawer(anchor, orderedAnchors = null) {
  const l = DATA.lines.find(x => x.anchor === anchor);
  if (!l) { closeIdeaDrawer(); return; }
  const wasClosed = !S.drawerAnchor;
  if (wasClosed && document.activeElement instanceof HTMLElement) {
    S.drawerReturnFocus = document.activeElement;
  }
  if (orderedAnchors) S.currentIdeaOrder = orderedAnchors;
  S.drawerAnchor = l.anchor;
  closeCardMenus();

  const st = safeStatus(l.status);
  $("#drawer-stone").className = `stone s-${st}`;
  $("#drawer-stone").title = LABELS[st] || st;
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

  $("#drawer-backdrop").hidden = false;
  $("#detail-drawer").hidden = false;
  syncDrawerSelection();
  if (wasClosed) $("#drawer-close")?.focus();
}

function closeIdeaDrawer() {
  const prevFocus = S.drawerReturnFocus;
  S.drawerAnchor = null;
  S.drawerReturnFocus = null;
  $("#drawer-backdrop").hidden = true;
  $("#detail-drawer").hidden = true;
  syncDrawerSelection();
  if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === "function") {
    prevFocus.focus();
  }
}

function stepDrawer(delta) {
  if (!S.drawerAnchor || !S.currentIdeaOrder.length) return;
  const idx = S.currentIdeaOrder.indexOf(S.drawerAnchor);
  const next = idx + delta;
  if (next >= 0 && next < S.currentIdeaOrder.length) openIdeaDrawer(S.currentIdeaOrder[next]);
}
