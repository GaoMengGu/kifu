// ---- Dedicated Homepage Rules Approval & Live Export Studio ----
function openRuleEditorModal(existing = null, onSaved = null) {
  const isEdit = Boolean(existing);
  const activeProjects = S.projectsList.filter(p => !p.archived).map(p => p.name);
  const curScope = existing ? existing.scope : (S.rulesUI?.scope || "global");
  const quickScopes = [
    ["global", "全局 (global)"],
    ...activeProjects.map(p => [`project:${p}`, p]),
  ];
  const chipsHtml = quickScopes.map(([val, lbl]) =>
    `<button type="button" class="proj-quick-chip${val === curScope ? " is-current" : ""}" data-pick-scope="${esc(val)}">${esc(lbl)}</button>`
  ).join("");

  openModal({
    title: isEdit ? "编辑规范" : "新增长期规范",
    bodyHtml: `
      <div class="field">
        <label for="rule-modal-text">规范条文（简洁祈使句，将写入 AGENTS.md / SKILL.md）</label>
        <textarea id="rule-modal-text" class="modal-input rule-textarea" rows="3" placeholder="例如：修改 kifu/parsers 后必须执行 build_skill_push.py --check" required>${esc(existing?.rule || "")}</textarea>
      </div>
      <div class="field u-mt-8">
        <label for="rule-modal-scope">作用域（<code>global</code> 或 <code>project:项目名</code>）</label>
        <input id="rule-modal-scope" class="modal-input" type="text" value="${esc(curScope)}" placeholder="global 或 project:kifu">
      </div>
      <div class="proj-quick-chips">${chipsHtml}</div>
      <div class="field">
        <label for="rule-modal-why">原因或触发背景（可选，仅供审核参考，不写入 AGENTS.md / SKILL.md）</label>
        <input id="rule-modal-why" class="modal-input" type="text" value="${esc(existing?.why || "")}" placeholder="说明为什么需要这条约束…">
      </div>
    `,
    footHtml: isEdit
      ? `<button type="button" class="btn btn-ghost" id="rm-cancel">取消</button>
         <button type="button" class="btn btn-primary" id="rm-save">保存修改</button>`
      : `<button type="button" class="btn btn-ghost" id="rm-cancel">取消</button>
         <button type="button" class="btn btn-ghost" id="rm-save-cand">存为待审批</button>
         <button type="button" class="btn btn-primary" id="rm-save-app">新增并直接批准</button>`,
    onOpen: () => {
      const textEl = $("#rule-modal-text");
      const scopeEl = $("#rule-modal-scope");
      const whyEl = $("#rule-modal-why");
      textEl.focus();
      $("#rm-cancel").addEventListener("click", () => closeModal());
      $("#modal-body").querySelectorAll("[data-pick-scope]").forEach(btn => btn.addEventListener("click", () => {
        scopeEl.value = btn.dataset.pickScope;
        $("#modal-body").querySelectorAll("[data-pick-scope]").forEach(b => b.classList.toggle("is-current", b === btn));
      }));

      const doSave = async targetStatus => {
        const ruleText = textEl.value.trim();
        if (!ruleText) { toast("请输入规范条文", "error"); textEl.focus(); return; }
        const scopeVal = scopeEl.value.trim() || "global";
        const whyVal = whyEl.value.trim();
        try {
          if (isEdit) {
            await send("PUT", `api/approved-rules/${existing.id}`, {rule: ruleText, scope: scopeVal, why: whyVal});
            toast("规范已更新", "ok");
          } else {
            await send("POST", "api/approved-rules", {rule: ruleText, scope: scopeVal, why: whyVal, status: targetStatus});
            toast(targetStatus === "approved" ? "规范已批准入库" : "已加入待审批池", "ok");
          }
          closeModal();
          if (onSaved) onSaved();
        } catch (ex) { toast("保存失败：" + ex.message, "error"); }
      };

      $("#rm-save")?.addEventListener("click", () => doSave(null));
      $("#rm-save-cand")?.addEventListener("click", () => doSave("candidate"));
      $("#rm-save-app")?.addEventListener("click", () => doSave("approved"));
    },
  });
}

async function renderRulesView() {
  const host = $("#view-rules");
  if (!host) return;
  if (!S.rulesUI) {
    S.rulesUI = {
      status: "all", scope: "", query: "",
      exportScope: "all", exportFmt: "agents_md", includeMarked: false,
      showDistill: false,
    };
  }
  const st = S.rulesUI;
  const reqToken = (S.rulesReqToken = (S.rulesReqToken || 0) + 1);
  if (!host.dataset.mounted) {
    host.innerHTML = '<div class="empty">正在加载规范审批池与导出工作台…</div>';
  }

  try {
    const qs = new URLSearchParams();
    if (st.status && st.status !== "all") qs.set("status", st.status);
    if (st.scope) qs.set("scope", st.scope);
    const res = await apiFetch(`api/approved-rules${qs.toString() ? "?" + qs.toString() : ""}`);
    if (reqToken !== S.rulesReqToken || S.view !== "rules") return;

    host.dataset.mounted = "1";
    const allItems = res.items || [];
    const qLow = (st.query || "").trim().toLowerCase();
    const items = qLow
      ? allItems.filter(r => `${r.rule} ${r.why || ""} ${r.scope}`.toLowerCase().includes(qLow))
      : allItems;
    const counts = res.counts || {all: allItems.length, candidate: 0, approved: 0, stale: 0, dismissed: 0};

    const activeProjects = S.projectsList.filter(p => !p.archived).map(p => p.name);
    const scopeOptions = [
      ["", "全部作用域"],
      ["global", "全局 (global)"],
      ...activeProjects.map(p => [`project:${p}`, `项目：${p}`]),
    ];
    const exportScopeOptions = [
      ["all", "全部项目（含全局）"],
      ["global", "仅全局 (global)"],
      ...activeProjects.map(p => [p, `项目：${p}`]),
    ];

    const statusDefs = [
      ["all", "全部", counts.all || 0, true],
      ["candidate", "待审批", counts.candidate || 0, true],
      ["approved", "已批准", counts.approved || 0, true],
      ["stale", "已过期", counts.stale || 0, false],
      ["dismissed", "已忽略", counts.dismissed || 0, false],
    ].filter(([k, , cnt, always]) => always || cnt > 0 || st.status === k);

    const statusLabel = {candidate: "待审批", approved: "已批准", stale: "已过期", dismissed: "已忽略"};
    const sourceLabel = {manual: "手动", decision: "决策", recurring: "高频纠正", "agent:mcp": "MCP 提炼"};
    const formatScope = sc => sc === "global" ? "全局" : (sc.startsWith("project:") ? sc.slice(8) : sc);

    let batchBarHtml = "";
    if ((st.status === "all" || st.status === "candidate") && counts.candidate > 0) {
      batchBarHtml = `
        <div class="rules-batch-bar">
          <span>当前有 <b>${counts.candidate}</b> 条待审批规范，审核确认后才会参与导出与开局简报。</span>
          <div class="u-row-wrap">
            <button type="button" class="btn btn-ghost btn-xs" id="btn-batch-dismiss">全部忽略</button>
            <button type="button" class="btn btn-primary btn-xs" id="btn-batch-approve">一键批准待审 (${counts.candidate})</button>
          </div>
        </div>`;
    } else if (st.status === "dismissed" && counts.dismissed > 0) {
      batchBarHtml = `
        <div class="rules-batch-bar">
          <span>已忽略 <b>${counts.dismissed}</b> 条规范。</span>
          <button type="button" class="btn btn-ghost btn-xs" id="btn-batch-purge">清空已忽略</button>
        </div>`;
    }

    const ruleCardsHtml = items.length
      ? items.map(r => {
          const muted = r.status === "dismissed" || r.status === "stale";
          let primaryBtns = "";
          let menuItems = "";
          if (r.status === "candidate") {
            primaryBtns = `<button type="button" class="btn btn-primary btn-xs" data-rule-status="${r.id}:approved">批准</button>
                           <button type="button" class="btn btn-ghost btn-xs" data-rule-status="${r.id}:dismissed">忽略</button>`;
            menuItems = `<button type="button" data-rule-edit="${r.id}">编辑</button>
                         <button type="button" data-rule-del="${r.id}">删除</button>`;
          } else if (r.status === "approved") {
            primaryBtns = `<button type="button" class="btn btn-ghost btn-xs" data-rule-edit="${r.id}">编辑</button>`;
            menuItems = `<button type="button" data-rule-status="${r.id}:candidate">退回待审</button>
                         <button type="button" data-rule-status="${r.id}:dismissed">忽略</button>
                         <button type="button" data-rule-del="${r.id}">删除</button>`;
          } else {
            primaryBtns = `<button type="button" class="btn btn-ghost btn-xs" data-rule-status="${r.id}:approved">批准</button>`;
            menuItems = `<button type="button" data-rule-edit="${r.id}">编辑</button>
                         <button type="button" data-rule-del="${r.id}">删除</button>`;
          }
          return `
            <article class="rule-item st-${esc(r.status)}${muted ? " is-muted" : ""}">
              <div class="rule-item-head">
                <div class="rule-badges">
                  <span class="rule-badge st-${esc(r.status)}">${esc(statusLabel[r.status] || r.status)}</span>
                  <span class="chip">${esc(formatScope(r.scope))}</span>
                  <span class="u-muted-sm">${esc(sourceLabel[r.source] || r.source)}</span>
                </div>
                <div class="card-actions">
                  ${primaryBtns}
                  <div class="card-menu-wrap">
                    <button type="button" class="btn btn-ghost btn-xs card-menu-btn" data-card-menu-toggle aria-expanded="false" aria-label="更多规则操作">⋯</button>
                    <div class="card-menu" hidden>${menuItems}</div>
                  </div>
                </div>
              </div>
              <div class="rule-text">${esc(r.rule)}</div>
              ${r.why ? `<div class="rule-why">${esc(r.why)}</div>` : ""}
              ${(r.stale_paths || []).length ? `
                <div class="rule-stale-warn">
                  <span>⚠ 检测到失效路径：<code>${esc(r.stale_paths.join(", "))}</code></span>
                  ${r.status !== "stale" ? `<button type="button" class="btn btn-ghost btn-xs" data-rule-status="${r.id}:stale">标为已过期</button>` : ""}
                </div>` : ""}
            </article>`;
        }).join("")
      : `<div class="empty rules-empty">
           <p>当前筛选下暂无规范。</p>
           <p class="u-muted-sm">可点击右上角「+ 新增规范」手动录入，或点「AI 提炼」通过已接入的 MCP Agent 从反复纠正中提炼长期约束。</p>
         </div>`;

    host.innerHTML = `
      <div class="rules-studio">
        <section class="rules-main">
          <div class="rules-head">
            <div>
              <h2>规范审批池</h2>
              <p class="rules-sub">仅已批准规范会写入 <code>AGENTS.md</code>、<code>SKILL.md</code> 与开局简报；单次项目决策（ADR）保留在 Obsidian 导出。</p>
            </div>
            <div class="u-row-wrap">
              <button type="button" class="btn btn-ghost btn-sm${st.showDistill ? " is-active" : ""}" id="btn-rules-distill">AI 提炼</button>
              <button type="button" class="btn btn-primary btn-sm" id="btn-rules-add">+ 新增规范</button>
            </div>
          </div>

          <div class="rules-filterbar">
            <div class="rule-tabs" role="tablist" aria-label="按规范状态筛选">
              ${statusDefs.map(([k, lbl, cnt]) =>
                `<button type="button" class="rule-tab" role="tab" data-rule-filter="${k}" aria-selected="${st.status === k}">${lbl} <span>${cnt}</span></button>`
              ).join("")}
            </div>
            <div class="rules-filter-right">
              <input id="rules-search" class="rules-search-input" type="search" value="${esc(st.query)}" placeholder="搜索规范…" aria-label="搜索规范">
              <select id="rule-scope-filter" aria-label="按作用域筛选">
                ${scopeOptions.map(([v, l]) => `<option value="${esc(v)}" ${st.scope === v ? "selected" : ""}>${esc(l)}</option>`).join("")}
              </select>
            </div>
          </div>

          <div id="rules-distill-slot" ${st.showDistill ? "" : "hidden"}></div>
          ${batchBarHtml}
          <div class="rules-list">${ruleCardsHtml}</div>
        </section>

        <aside class="rules-aside" aria-label="导出与同步实时预览">
          <div class="rules-aside-card">
            <div class="rules-aside-head">
              <h3>导出与同步预览</h3>
              <span class="chip" id="exp-count-chip">加载中…</span>
            </div>

            <div class="exp-format-seg" role="tablist" aria-label="导出格式">
              ${[["agents_md", "AGENTS.md"], ["skill_md", "SKILL.md"], ["obsidian", "Obsidian 包"]].map(([f, lbl]) =>
                `<button type="button" role="tab" data-exp-fmt="${f}" aria-selected="${st.exportFmt === f}">${lbl}</button>`
              ).join("")}
            </div>

            <div class="rules-exp-controls">
              <select id="exp-scope" aria-label="导出范围">
                ${exportScopeOptions.map(([v, l]) => `<option value="${esc(v)}" ${st.exportScope === v ? "selected" : ""}>${esc(l)}</option>`).join("")}
              </select>
              <label class="toggle-chip" id="exp-marked-wrap" ${st.exportFmt === "obsidian" ? "" : "hidden"}>
                <input type="checkbox" id="exp-include-marked" ${st.includeMarked ? "checked" : ""}>
                <span>含已归档/标记</span>
              </label>
            </div>

            <div id="exp-preview-meta" class="u-muted-sm">正在生成预览…</div>
            <pre id="exp-preview-code" class="export-preview is-studio"></pre>

            <button type="button" class="btn btn-primary btn-block" id="btn-exp-primary">${st.exportFmt === "obsidian" ? "下载 Obsidian Markdown (.zip)" : (st.exportFmt === "skill_md" ? "复制 SKILL.md 内容" : "复制 AGENTS.md 区块")}</button>

            <details class="rules-cli-details">
              <summary>跨设备命令行同步（<code>kifu_push.py</code>）</summary>
              <div class="u-muted-sm u-mt-8">点击下方命令复制，可幂等写入本地仓库而不覆盖手动内容：</div>
              <pre class="hub-code" id="exp-cli-cmd" data-copy></pre>
            </details>
          </div>
        </aside>
      </div>
    `;

    const byId = Object.fromEntries(allItems.map(r => [r.id, r]));

    // ---- Live Export Preview ----
    let currentExportText = "";
    const refreshExportPreview = async () => {
      const metaEl = $("#exp-preview-meta");
      const codeEl = $("#exp-preview-code");
      const chipEl = $("#exp-count-chip");
      const cmdEl = $("#exp-cli-cmd");
      if (!metaEl || !codeEl || !metaEl.isConnected) return;
      const scopeParam = st.exportScope === "all" ? "" : st.exportScope;
      const projArg = scopeParam && scopeParam !== "global" ? ` --project "${scopeParam}"` : "";
      if (st.exportFmt === "obsidian") {
        cmdEl.textContent = `python3 skills/kifu-sync/scripts/kifu_push.py export-md --out ./kifu-vault${projArg}${st.includeMarked ? " --include-marked" : ""}`;
        const p = new URLSearchParams({format: "json"});
        if (scopeParam && scopeParam !== "global") p.set("project", scopeParam);
        if (st.includeMarked) p.set("include_marked", "true");
        try {
          const data = await apiFetch(`api/export/markdown?${p.toString()}`);
          if (!codeEl.isConnected) return;
          const files = data.files || [];
          if (chipEl) chipEl.textContent = `${files.length} 个文件`;
          metaEl.textContent = "含 Index.md、活跃想法、ADR 决策与已批准规范（YAML Frontmatter）";
          const tree = files.slice(0, 14).map(f => `• ${f.path}`).join("\n") + (files.length > 14 ? `\n… 另有 ${files.length - 14} 个文件` : "");
          const sample = files[0] ? `\n\n--- ${files[0].path} ---\n${files[0].content.slice(0, 520)}` : "";
          codeEl.textContent = tree + sample;
        } catch (ex) {
          metaEl.textContent = `预览失败：${ex.message}`;
        }
      } else {
        cmdEl.textContent = `python3 skills/kifu-sync/scripts/kifu_push.py sync-rules${projArg} --target AGENTS.md`;
        const p = new URLSearchParams({format: st.exportFmt});
        if (scopeParam) p.set("scope", scopeParam);
        try {
          const data = await apiFetch(`api/approved-rules/export?${p.toString()}`);
          if (!codeEl.isConnected) return;
          currentExportText = data.content || "";
          if (chipEl) chipEl.textContent = `${data.count} 条已批准`;
          metaEl.textContent = `目标文件：${data.filename} · ${currentExportText.length} 字符`;
          codeEl.textContent = currentExportText;
        } catch (ex) {
          metaEl.textContent = `预览失败：${ex.message}`;
        }
      }
    };
    refreshExportPreview();

    // ---- Collapsible AI Distillation Panel (Zero Server API Cost via MCP) ----
    const loadDistillPanel = async () => {
      const slot = $("#rules-distill-slot");
      if (!slot || slot.hidden) return;
      slot.innerHTML = '<div class="rules-distill-box"><div class="u-muted-sm">正在扫描清洗后的历史纠正线索…</div></div>';
      try {
        const proj = st.scope.startsWith("project:") ? st.scope.slice(8) : "";
        const p = new URLSearchParams({limit: "25"});
        if (proj) p.set("project", proj);
        const data = await apiFetch(`api/approved-rules/candidates-preview?${p.toString()}`);
        if (!slot.isConnected) return;
        const fresh = (data.items || []).filter(x => !x.already_exists);
        const corrCount = Number(data.raw_corrections_count || 0);
        const decCount = Number(data.standing_decisions_count || 0);
        const scopeHint = proj ? `, scope="${proj}"` : "";
        const mcpPrompt = `请调用 Kifu MCP 工具 kifu_rules(action="pull_candidates"${scopeHint}) 综合读取两路高召回线索：corrections（含强纠错与正向偏好发言；若 has_more=true 请按 offset=next_offset 继续翻页读完）和 standing_decisions（约束型历史决策）。只提炼可长期复用、真正适合写入 AGENTS.md 或全局规范的工程/协作规则（严格剔除单次任务 ADR、临时部署选择、Bug 排查与纯提问，并避开 existing_rules 已有条目），审慎区分 global（仅跨项目通用习惯）与 project:<名称>（单项目约束），调用 kifu_rules(action="propose", rules=[...]) 批量提交到 Kifu 待审批池供我审核，不要直接改写本地规则文件。`;

        const distilledHtml = fresh.length
          ? `<div class="u-row-between u-mt-8">
               <b>本地已提炼候选（${fresh.length} 条未导入）</b>
               <div class="u-row-wrap">
                 <button type="button" class="btn btn-ghost btn-xs" id="cand-sel-all">全选</button>
                 <button type="button" class="btn btn-ghost btn-xs" id="cand-import-cand">导入待审</button>
                 <button type="button" class="btn btn-primary btn-xs" id="cand-import-app">直接批准</button>
               </div>
             </div>
             <div>${fresh.map((c, idx) => `
               <label class="cand-item">
                 <input type="checkbox" data-cand-idx="${idx}" checked>
                 <div>
                   <div><span class="chip">${esc(formatScope(c.scope))}</span></div>
                   <div class="rule-text">${esc(c.rule)}</div>
                   ${c.why ? `<div class="rule-why">${esc(c.why)}</div>` : ""}
                 </div>
               </label>`).join("")}</div>`
          : "";

        slot.innerHTML = `
          <div class="rules-distill-box">
            <div class="u-row-between">
              <b>通过已接入 MCP Agent 零成本提炼长期规范</b>
              <span class="chip">发言线索 ${corrCount} 条 · 约束决策 ${decCount} 条</span>
            </div>
            <div class="u-muted-sm u-mt-8">高召回覆盖强纠错、正向偏好（含长消息窗口）及约束型历史决策；点击下方指令复制到任意 MCP Agent 即可：</div>
            <pre class="hub-code" data-copy>${esc(mcpPrompt)}</pre>
            ${distilledHtml}
          </div>
        `;
        if (fresh.length) {
          $("#cand-sel-all")?.addEventListener("click", () => {
            const boxes = [...slot.querySelectorAll("[data-cand-idx]")];
            const allChecked = boxes.every(b => b.checked);
            boxes.forEach(b => { b.checked = !allChecked; });
          });
          const importSelected = async targetStatus => {
            const picked = [...slot.querySelectorAll("[data-cand-idx]:checked")].map(b => fresh[Number(b.dataset.candIdx)]);
            if (!picked.length) { toast("请至少勾选一条", "error"); return; }
            try {
              for (const c of picked) {
                await send("POST", "api/approved-rules", {
                  rule: c.rule, scope: c.scope, why: c.why, source: c.source, status: targetStatus,
                });
              }
              st.showDistill = false;
              toast(`已导入 ${picked.length} 条规范`, "ok");
              renderRulesView();
            } catch (ex) { toast("导入失败：" + ex.message, "error"); }
          };
          $("#cand-import-cand")?.addEventListener("click", () => importSelected("candidate"));
          $("#cand-import-app")?.addEventListener("click", () => importSelected("approved"));
        }
      } catch (ex) {
        if (slot.isConnected) slot.innerHTML = `<div class="rules-distill-box"><div class="auth-error">${esc(ex.message)}</div></div>`;
      }
    };
    if (st.showDistill) loadDistillPanel();

    // ---- Wire Studio Events ----
    $("#btn-rules-add").addEventListener("click", () => openRuleEditorModal(null, renderRulesView));
    $("#btn-rules-distill").addEventListener("click", () => {
      st.showDistill = !st.showDistill;
      renderRulesView();
    });
    host.querySelectorAll("[data-rule-filter]").forEach(btn => btn.addEventListener("click", () => {
      st.status = btn.dataset.ruleFilter;
      renderRulesView();
    }));
    $("#rule-scope-filter").addEventListener("change", e => {
      st.scope = e.target.value;
      renderRulesView();
    });
    let searchTimer = null;
    $("#rules-search").addEventListener("input", e => {
      st.query = e.target.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        renderRulesView().then(() => {
          const inp = $("#rules-search");
          if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
        });
      }, 160);
    });
    $("#btn-batch-approve")?.addEventListener("click", async () => {
      try {
        const r = await send("POST", "api/approved-rules/batch", {action: "approve", status_filter: "candidate"});
        toast(`已批准 ${r.affected} 条待审规范`, "ok");
        renderRulesView();
      } catch (ex) { toast(ex.message, "error"); }
    });
    $("#btn-batch-dismiss")?.addEventListener("click", async () => {
      const ok = await confirmDialog("批量忽略待审规范", `确定将当前 ${counts.candidate} 条待审批规范全部移入「已忽略」吗？（之后仍可在已忽略中恢复或彻底清空）`, "确认忽略");
      if (!ok) return;
      try {
        const r = await send("POST", "api/approved-rules/batch", {action: "dismiss", status_filter: "candidate"});
        toast(`已忽略 ${r.affected} 条待审规范`, "ok");
        renderRulesView();
      } catch (ex) { toast(ex.message, "error"); }
    });
    $("#btn-batch-purge")?.addEventListener("click", async () => {
      try {
        const r = await send("POST", "api/approved-rules/batch", {action: "delete", status_filter: "dismissed"});
        toast(`已清空 ${r.affected} 条已忽略规范`, "ok");
        renderRulesView();
      } catch (ex) { toast(ex.message, "error"); }
    });
    host.querySelectorAll("[data-rule-status]").forEach(btn => btn.addEventListener("click", async () => {
      closeCardMenus();
      const [id, newSt] = btn.dataset.ruleStatus.split(":");
      try {
        await send("PUT", `api/approved-rules/${id}`, {status: newSt});
        toast("规范状态已更新", "ok");
        renderRulesView();
      } catch (ex) { toast("操作失败：" + ex.message, "error"); }
    }));
    host.querySelectorAll("[data-rule-edit]").forEach(btn => btn.addEventListener("click", () => {
      closeCardMenus();
      const item = byId[Number(btn.dataset.ruleEdit)];
      if (item) openRuleEditorModal(item, renderRulesView);
    }));
    host.querySelectorAll("[data-rule-del]").forEach(btn => btn.addEventListener("click", async () => {
      closeCardMenus();
      try {
        await send("DELETE", `api/approved-rules/${btn.dataset.ruleDel}`);
        toast("已删除规范", "ok");
        renderRulesView();
      } catch (ex) { toast("删除失败：" + ex.message, "error"); }
    }));

    host.querySelectorAll("[data-exp-fmt]").forEach(btn => btn.addEventListener("click", () => {
      st.exportFmt = btn.dataset.expFmt;
      renderRulesView();
    }));
    $("#exp-scope").addEventListener("change", e => {
      st.exportScope = e.target.value;
      refreshExportPreview();
    });
    $("#exp-include-marked").addEventListener("change", e => {
      st.includeMarked = e.target.checked;
      refreshExportPreview();
    });
    $("#btn-exp-primary").addEventListener("click", async () => {
      if (st.exportFmt === "obsidian") {
        const p = new URLSearchParams({format: "zip"});
        const scopeParam = st.exportScope === "all" ? "" : st.exportScope;
        if (scopeParam && scopeParam !== "global") p.set("project", scopeParam);
        if (st.includeMarked) p.set("include_marked", "true");
        try {
          const r = await fetch(`api/export/markdown?${p.toString()}`, {credentials: "same-origin"});
          if (!r.ok) throw new Error(`HTTP ${r.status}`);
          const blob = await r.blob();
          const url = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = url;
          a.download = `kifu-obsidian-${scopeParam || "all"}.zip`;
          document.body.appendChild(a); a.click(); a.remove();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
          toast("Obsidian Markdown 知识包已开始下载", "ok");
        } catch (ex) { toast("下载失败：" + ex.message, "error"); }
      } else {
        await copyText(currentExportText);
        toast(`已复制 ${st.exportFmt === "skill_md" ? "SKILL.md" : "AGENTS.md"} 导出内容`, "ok");
      }
    });
  } catch (ex) {
    if (reqToken === S.rulesReqToken && host.isConnected) {
      host.innerHTML = `<div class="auth-error">${esc(ex.message)}</div>`;
    }
  }
}
