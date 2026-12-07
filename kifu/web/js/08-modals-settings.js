// ---- Modal Engine (with onClose & Focus Restore), Settings Center & Entity Dialogs ----
function openModal({title, bodyHtml, footHtml = "", onOpen = null, onClose = null}) {
  if (S.modalOnClose) {
    const prevClose = S.modalOnClose;
    S.modalOnClose = null;
    try { prevClose(); } catch (e) {}
  }
  const backdrop = $("#modal-backdrop");
  if (backdrop.hidden && document.activeElement instanceof HTMLElement) {
    S.modalReturnFocus = document.activeElement;
  }
  S.modalOnClose = onClose;
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = bodyHtml;
  $("#modal-foot").innerHTML = footHtml;
  $("#modal-foot").hidden = !footHtml;
  backdrop.hidden = false;
  if (onOpen) onOpen();
}

function closeModal(val = null) {
  if (S.modalOnClose) {
    const fn = S.modalOnClose;
    S.modalOnClose = null;
    try { fn(); } catch (e) {}
  }
  $("#modal-backdrop").hidden = true;
  if (S.modalResolver) { const r = S.modalResolver; S.modalResolver = null; r(val); }
  const prevFocus = S.modalReturnFocus;
  S.modalReturnFocus = null;
  if (prevFocus && prevFocus.isConnected && typeof prevFocus.focus === "function") {
    prevFocus.focus();
  }
}

function confirmDialog(title, message, confirmLabel = "确认") {
  return new Promise(resolve => {
    S.modalResolver = resolve;
    openModal({
      title,
      bodyHtml: `<p class="u-dialog-msg">${esc(message)}</p>`,
      footHtml: `<button type="button" class="btn btn-ghost" id="m-cancel">取消</button>
                 <button type="button" class="btn btn-primary" id="m-ok">${esc(confirmLabel)}</button>`,
      onOpen: () => {
        $("#m-cancel").addEventListener("click", () => closeModal(false));
        $("#m-ok").addEventListener("click", () => closeModal(true));
        $("#m-ok").focus();
      },
    });
  });
}

// ---- Unified Settings Center (General / Schedule / Projects / Agent Hub) ----
function settingsTabsHtml(active) {
  const tabs = [
    ["general", "常规与状态"],
    ["schedule", "定时与推送"],
    ["rules", "规则与导出"],
    ["projects", "项目管理"],
    ["agent", "Agent 接入"],
  ];
  return `<div class="settings-tabs" role="tablist">${tabs.map(([id, name]) =>
    `<button type="button" role="tab" data-stab="${id}" aria-selected="${active === id}">${name}</button>`
  ).join("")}</div>`;
}

function renderSettingsGeneral(container) {
  const theme = currentTheme();
  const embedOk = Boolean(S.healthInfo?.embed_configured);
  const analysisReady = S.healthInfo?.analysis_configured !== false;
  const pipeInfo = pipelineSummaryText(S.stats.pipeline);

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
      <div class="u-strong-sm">${esc(S.healthInfo?.embed_model || "未配置向量模型")}</div>
      <div class="u-break-muted">${esc(S.healthInfo?.embed_endpoint || "请在 .env 或 config.toml 的 [embeddings] 段配置外部向量服务")}</div>
      <div class="u-row-wrap">
        <button type="button" class="btn btn-ghost btn-xs" id="btn-test-embed">测试向量连通性</button>
        <span id="embed-test-res" class="u-muted-sm"></span>
      </div>
    </div>

    <div class="settings-card">
      <div class="settings-card-head">
        <h3>会话处理进度与快捷任务</h3>
        ${pipeInfo.text ? `<span class="status-pill${pipeInfo.warn ? " warn" : ""}">${esc(pipeInfo.text)}</span>` : ""}
      </div>
      ${pipeInfo.tip ? `<div class="settings-desc">${esc(pipeInfo.tip)}</div>` : ""}
      <div class="u-row-wrap">
        <button type="button" class="btn btn-ghost btn-sm" id="st-pull">同步</button>
        <button type="button" class="btn btn-ghost btn-sm" id="st-link">汇总</button>
        <button type="button" class="btn btn-primary btn-sm" id="st-run" ${analysisReady ? "" : "disabled"}>分析</button>
        <button type="button" class="btn btn-ghost btn-sm" id="st-goto-sessions">前往会话记录</button>
      </div>
    </div>

    ${LIVE && S.authRequired ? `
      <div class="settings-card">
        <div class="settings-card-head">
          <h3>访问密钥会话</h3>
          <button type="button" class="btn btn-danger btn-sm" id="st-logout">退出登录</button>
        </div>
        <div class="settings-desc">当前浏览器已通过 <code>KIFU_AUTH_KEY</code> 验证，退出后需重新输入密钥。</div>
      </div>
    ` : ""}
  `;

  container.querySelectorAll("[data-set-theme]").forEach(btn => btn.addEventListener("click", () => {
    applyTheme(btn.dataset.setTheme);
    renderSettingsGeneral(container);
  }));
  $("#btn-test-embed")?.addEventListener("click", async () => {
    const btn = $("#btn-test-embed"), out = $("#embed-test-res");
    btn.disabled = true; out.className = "u-muted-sm"; out.textContent = "测试中…";
    try {
      const res = await send("POST", "api/embeddings/test", {});
      out.className = "u-muted-sm is-ok";
      out.textContent = `正常 · ${res.dimensions} 维 · ${res.latency_ms}ms`;
    } catch (ex) {
      out.className = "u-muted-sm is-danger";
      out.textContent = ex.message;
    } finally {
      btn.disabled = false;
    }
  });
  $("#st-pull")?.addEventListener("click", () => { closeModal(); S.startJobKind("pull"); });
  $("#st-link")?.addEventListener("click", () => { closeModal(); S.startJobKind("link"); });
  $("#st-run")?.addEventListener("click", () => { closeModal(); S.startJobKind("run"); });
  $("#st-goto-sessions")?.addEventListener("click", () => {
    S.sessionStage = pipeInfo.targetStage || "";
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
  container.innerHTML = '<div class="empty">正在读取定时整理与推送配置…</div>';
  try {
    const [sc, wh] = await Promise.all([
      apiFetch("api/schedule"),
      apiFetch("api/webhook").catch(() => ({
        enabled: false, provider: "auto", detected_provider: "auto",
        url_configured: false, url_masked: "", secret_configured: false,
        chat_id: "", public_url: "", only_when_actionable: false, top_ideas: 3,
        sections: {ideas: true, promises: true, rules: true, pending: true}, history: [],
      })),
    ]);
    if (!container.isConnected || S.settingsTab !== "schedule") return;
    const presetIntervals = [30, 60, 180, 360, 720, 1440];
    const isCustomInterval = !presetIntervals.includes(Number(sc.interval_minutes));
    const sec = wh.sections || {ideas: true, promises: true, rules: true, pending: true};
    const histHtml = (wh.history || []).length
      ? `<div class="wh-history">
          <div class="u-muted-sm">最近推送记录（最多 5 条）</div>
          ${(wh.history || []).map(h => `
            <div class="wh-hist-row">
              <span><span class="wh-dot${h.status === "ok" ? "" : " is-err"}"></span>${esc(fmtDateTime(h.at))} · ${esc(h.provider)} · ${h.trigger === "test" ? "测试" : "定时"}</span>
              <span>${h.status === "ok" ? `成功 (HTTP ${h.http_status || 200})` : esc(h.error || "失败")}</span>
            </div>`).join("")}
        </div>`
      : "";

    container.innerHTML = `
      <form id="sched-form" class="settings-card">
        <div class="settings-card-head">
          <h3>自动定时同步与整理</h3>
          <label class="toggle-chip u-toggle-strong">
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
              <option value="daily" ${sc.mode === "daily" ? "selected" : ""}>每天定时执行（${esc(sc.timezone || S.tz || "UTC")}）</option>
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
            <label for="sched-daily-time">每日执行时间（${esc(sc.timezone || S.tz || "UTC")}）</label>
            <input id="sched-daily-time" type="time" value="${esc(sc.daily_time || "03:00")}" required>
          </div>
        </div>

        <div class="sched-status-box">
          <div><span>当前状态</span><b>${sc.enabled ? "已启用" : "未启用"}</b></div>
          <div><span>下次预计执行</span><b>${sc.next_run ? esc(fmtDateTime(sc.next_run)) : "—"}</b></div>
          <div><span>上次自动执行</span><b>${sc.last_run ? `${esc(fmtDateTime(sc.last_run))} (${label(sc.last_status || "done")})` : "尚未运行"}</b></div>
        </div>
        ${sc.last_error ? `<div class="auth-error u-mt-8">上次错误：${esc(sc.last_error)}</div>` : ""}

        <div class="sched-actions">
          <button type="submit" class="btn btn-primary btn-sm" id="sched-save">保存计划</button>
          <button type="button" class="btn btn-ghost btn-sm" id="sched-run-now">立即试运行一次</button>
        </div>
      </form>

      <form id="webhook-form" class="settings-card">
        <div class="settings-card-head">
          <h3>定时摘要 Webhook 轻推送</h3>
          <label class="toggle-chip u-toggle-strong">
            <input type="checkbox" id="wh-enabled" ${wh.enabled ? "checked" : ""}>
            <span>启用定时推送</span>
          </label>
        </div>
        <div class="settings-desc">每次定时整理结束后自动推送摘要，已适配飞书 / 企业微信 / 钉钉 / Bark / Telegram 官方协议并校验业务错误码（拦截 HTTP 200 假成功）。</div>

        <div class="sched-grid">
          <div class="sched-field">
            <label for="wh-provider">推送通道</label>
            <select id="wh-provider">
              <option value="auto" ${wh.provider === "auto" ? "selected" : ""}>自动识别${wh.url_configured && wh.provider === "auto" ? `（当前：${esc(wh.detected_provider)}）` : ""}</option>
              <option value="feishu" ${wh.provider === "feishu" ? "selected" : ""}>飞书自定义机器人（支持加签 Secret）</option>
              <option value="wecom" ${wh.provider === "wecom" ? "selected" : ""}>企业微信群机器人（Markdown）</option>
              <option value="dingtalk" ${wh.provider === "dingtalk" ? "selected" : ""}>钉钉自定义机器人（支持加签 Secret）</option>
              <option value="bark" ${wh.provider === "bark" ? "selected" : ""}>Bark（JSON POST · 点击直达看板）</option>
              <option value="telegram" ${wh.provider === "telegram" ? "selected" : ""}>Telegram Bot API（需填 Chat ID）</option>
              <option value="generic" ${wh.provider === "generic" ? "selected" : ""}>通用 JSON Webhook</option>
            </select>
          </div>
          <div class="sched-field">
            <label for="wh-top-ideas">摘要列出 Top 想法条数</label>
            <select id="wh-top-ideas">
              ${[1, 2, 3, 5, 8].map(n => `<option value="${n}" ${Number(wh.top_ideas || 3) === n ? "selected" : ""}>最多 ${n} 条</option>`).join("")}
            </select>
          </div>
          <div class="sched-field is-full">
            <label for="wh-url">Webhook 地址${wh.url_configured ? "（留空保持已保存地址）" : ""}</label>
            <input id="wh-url" type="url" placeholder="${wh.url_configured ? esc(wh.url_masked) : "https://open.feishu.cn/open-apis/bot/v2/hook/..."}" autocomplete="off">
          </div>
          <div class="sched-field" id="wh-secret-wrap">
            <label for="wh-secret">加签密钥 Secret（飞书 / 钉钉可选${wh.secret_configured ? " · 已配置" : ""}）</label>
            <input id="wh-secret" type="password" placeholder="${wh.secret_configured ? "已保存密钥（留空保持不变）" : "未启用加签可留空"}" autocomplete="new-password">
          </div>
          <div class="sched-field" id="wh-chatid-wrap">
            <label for="wh-chatid">Telegram Chat ID（必填）</label>
            <input id="wh-chatid" type="text" value="${esc(wh.chat_id || "")}" placeholder="如 123456789 或 -100xxxx">
          </div>
          <div class="sched-field">
            <label for="wh-public-url">点击跳转看板地址（可选）</label>
            <input id="wh-public-url" type="url" value="${esc(wh.public_url || "")}" placeholder="留空默认使用服务端 KIFU_PUBLIC_URL">
          </div>
        </div>

        <div class="wh-hint" id="wh-channel-hint"></div>

        <div class="wh-checks">
          <label class="toggle-chip"><input type="checkbox" id="wh-sec-ideas" ${sec.ideas ? "checked" : ""}><span>待继续想法</span></label>
          <label class="toggle-chip"><input type="checkbox" id="wh-sec-promises" ${sec.promises ? "checked" : ""}><span>未兑现承诺</span></label>
          <label class="toggle-chip"><input type="checkbox" id="wh-sec-rules" ${sec.rules ? "checked" : ""}><span>待审批规则</span></label>
          <label class="toggle-chip"><input type="checkbox" id="wh-sec-pending" ${sec.pending ? "checked" : ""}><span>待提炼队列</span></label>
          <label class="toggle-chip"><input type="checkbox" id="wh-only-actionable" ${wh.only_when_actionable ? "checked" : ""}><span>无待办时静默不发</span></label>
        </div>

        <div class="sched-status-box">
          <div><span>推送状态</span><b>${wh.enabled ? "已启用" : "未启用"}</b></div>
          <div><span>当前识别通道</span><b>${esc(wh.url_configured ? (wh.detected_provider || wh.provider) : "未配置地址")}</b></div>
          <div><span>上次推送</span><b>${wh.last_sent ? `${esc(fmtDateTime(wh.last_sent))} (${wh.last_status === "ok" ? "成功" : "失败"})` : "尚未推送"}</b></div>
        </div>
        ${wh.last_error ? `<div class="auth-error u-mt-8">上次错误：${esc(wh.last_error)}</div>` : ""}

        <div class="wh-preview-box" id="wh-preview-box">
          <div class="u-muted-sm">正在加载推送内容实时预览…</div>
        </div>

        <div class="sched-actions">
          <button type="submit" class="btn btn-primary btn-sm" id="wh-save">保存推送配置</button>
          <button type="button" class="btn btn-ghost btn-sm" id="wh-test" ${wh.url_configured ? "" : "disabled"}>发送测试消息</button>
          <button type="button" class="btn btn-ghost btn-sm" id="wh-refresh-preview">刷新预览</button>
          ${wh.secret_configured ? '<button type="button" class="btn btn-ghost btn-sm" id="wh-clear-secret">清除密钥</button>' : ""}
          ${wh.url_configured ? '<button type="button" class="btn btn-danger btn-sm" id="wh-clear-url">清除地址</button>' : ""}
        </div>
        ${histHtml}
      </form>
    `;

    const modeSel = $("#sched-mode");
    modeSel.addEventListener("change", () => {
      const isDaily = modeSel.value === "daily";
      $("#sched-interval-wrap").hidden = isDaily;
      $("#sched-daily-wrap").hidden = !isDaily;
    });

    const whGuides = {
      feishu: {
        ph: "https://open.feishu.cn/open-apis/bot/v2/hook/<hook_id>",
        html: "<b>飞书配置</b>：群设置 → 群机器人 → 添加自定义机器人，复制 Webhook 地址。安全设置推荐开启「签名校验」并把密钥填到下方 <code>Secret</code>（或自定义关键词添加 <code>Kifu</code>）；返回体校验 <code>code === 0</code>。",
      },
      wecom: {
        ph: "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=<key>",
        html: "<b>企业微信配置</b>：群设置 → 群机器人 → 添加机器人，复制带 <code>key=</code> 的 Webhook 地址。采用原生 <code>markdown</code> 格式推送，无需加签密钥；返回体校验 <code>errcode === 0</code>。",
      },
      dingtalk: {
        ph: "https://oapi.dingtalk.com/robot/send?access_token=<token>",
        html: "<b>钉钉配置</b>：群设置 → 机器人 → 自定义机器人，复制带 <code>access_token=</code> 的地址。安全设置勾选「加签」并把 <code>SEC...</code> 填入下方 <code>Secret</code>（或关键词填 <code>Kifu</code>）；发送时自动附加毫秒级 <code>timestamp</code> 与 <code>sign</code>，校验 <code>errcode === 0</code>。",
      },
      bark: {
        ph: "https://api.day.app/<device_key>",
        html: "<b>Bark 配置</b>：复制 Bark App 里的设备地址（或自建 Bark 服务端根地址 + <code>/&lt;device_key&gt;</code>，末尾斜杠自动去除）。以 JSON POST 发送，填写看板地址后点击推送可直达，校验 <code>code === 200</code>。",
      },
      telegram: {
        ph: "https://api.telegram.org/bot<BOT_TOKEN>/sendMessage",
        html: "<b>Telegram 配置</b>：向 <code>@BotFather</code> 申请 Token 拼接 <code>/sendMessage</code>，并务必填写下方 <code>Chat ID</code>（可用 <code>@userinfobot</code> 或 <code>getUpdates</code> 查询）；采用 Bot API 7+ <code>link_preview_options</code>，校验 <code>ok === true</code>。",
      },
      generic: {
        ph: "https://hooks.example.com/kifu-digest",
        html: "<b>通用 JSON Webhook</b>：以 <code>POST application/json</code> 发送 <code>{event, title, body, digest}</code>，适合接入 n8n、Make、Home Assistant 或自建通知脚本。",
      },
      auto: {
        ph: "粘贴飞书 / 企业微信 / 钉钉 / Bark / Telegram 或自定义 Webhook 地址",
        html: "<b>自动识别</b>：根据 Webhook 域名自动匹配飞书、企业微信、钉钉、Bark、Telegram 或通用 JSON 协议，也可在「推送通道」手动指定以查看对应配置指引。",
      },
    };

    const syncWhFields = () => {
      const prov = $("#wh-provider").value;
      const typedUrl = $("#wh-url").value.trim().toLowerCase();
      const eff = prov === "auto"
        ? (typedUrl.includes("api.telegram.org") ? "telegram"
          : (typedUrl.includes("feishu") || typedUrl.includes("larksuite")) ? "feishu"
          : typedUrl.includes("qyapi.weixin.qq.com") ? "wecom"
          : typedUrl.includes("dingtalk") ? "dingtalk"
          : typedUrl.includes("api.day.app") ? "bark"
          : (wh.url_configured ? (wh.detected_provider || "auto") : "auto"))
        : prov;
      $("#wh-chatid-wrap").hidden = eff !== "telegram";
      $("#wh-secret-wrap").hidden = !["auto", "feishu", "dingtalk"].includes(eff);
      const guide = whGuides[eff] || whGuides.auto;
      const hintEl = $("#wh-channel-hint");
      if (hintEl) hintEl.innerHTML = guide.html;
      if (!wh.url_configured) $("#wh-url").placeholder = guide.ph;
    };
    syncWhFields();

    const collectWhOverrides = () => ({
      provider: $("#wh-provider").value,
      url: $("#wh-url").value.trim() || undefined,
      chat_id: $("#wh-chatid").value.trim(),
      public_url: $("#wh-public-url").value.trim(),
      top_ideas: Number($("#wh-top-ideas").value || 3),
      sections: {
        ideas: $("#wh-sec-ideas").checked,
        promises: $("#wh-sec-promises").checked,
        rules: $("#wh-sec-rules").checked,
        pending: $("#wh-sec-pending").checked,
      },
    });

    let previewTimer = null;
    const loadPreview = async () => {
      const box = $("#wh-preview-box");
      if (!box || !box.isConnected) return;
      try {
        const res = await send("POST", "api/webhook/preview", collectWhOverrides());
        if (!box.isConnected) return;
        const dg = res.digest || {};
        box.innerHTML = `
          <div class="u-row-between">
            <span class="u-muted-sm">实时推送效果预览</span>
            <span class="chip">通道格式：${esc(res.provider || "generic")}</span>
          </div>
          <div class="wh-preview-title">${esc(dg.title || "")}</div>
          <div class="wh-preview-body">${esc(dg.body || "")}</div>
          <details><summary>查看实际发送的 JSON Payload</summary><pre class="export-preview">${esc(JSON.stringify(res.payload || {}, null, 2))}</pre></details>
        `;
      } catch (ex) {
        if (box.isConnected) box.innerHTML = `<div class="u-muted-sm is-danger">预览失败：${esc(ex.message)}</div>`;
      }
    };
    const schedulePreview = () => {
      clearTimeout(previewTimer);
      previewTimer = setTimeout(loadPreview, 220);
    };
    loadPreview();

    ["#wh-provider", "#wh-url", "#wh-chatid", "#wh-public-url", "#wh-top-ideas",
      "#wh-sec-ideas", "#wh-sec-promises", "#wh-sec-rules", "#wh-sec-pending"].forEach(sel => {
      $(sel)?.addEventListener("change", () => { syncWhFields(); schedulePreview(); });
      $(sel)?.addEventListener("input", () => { syncWhFields(); schedulePreview(); });
    });

    $("#sched-form").addEventListener("submit", async e => {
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
        if (S.healthInfo) {
          S.healthInfo.schedule_enabled = updated.enabled;
          S.healthInfo.schedule_next_run = updated.next_run;
        }
        toast(updated.enabled ? "定时整理计划已启用" : "定时整理计划已保存（未启用）", "ok");
        renderSettingsSchedule(container);
      } catch (ex) {
        btn.disabled = false;
        toast("保存失败：" + ex.message, "error");
      }
    });

    $("#sched-run-now").addEventListener("click", async () => {
      try {
        const j = await send("POST", "api/schedule/run-now", {});
        closeModal();
        S.followJob(j.id);
        toast(`已启动「${label(j.kind)}」任务`, "ok");
      } catch (ex) { toast("启动失败：" + ex.message, "error"); }
    });

    $("#webhook-form").addEventListener("submit", async e => {
      e.preventDefault();
      const btn = $("#wh-save");
      btn.disabled = true;
      try {
        const ov = collectWhOverrides();
        const rawUrl = $("#wh-url").value.trim();
        const rawSecret = $("#wh-secret").value.trim();
        const body = {
          enabled: $("#wh-enabled").checked,
          provider: ov.provider,
          chat_id: ov.chat_id,
          public_url: ov.public_url,
          top_ideas: ov.top_ideas,
          only_when_actionable: $("#wh-only-actionable").checked,
          sections: ov.sections,
        };
        if (rawUrl) body.url = rawUrl;
        if (rawSecret) body.secret = rawSecret;
        await send("PUT", "api/webhook", body);
        toast("Webhook 推送配置已保存", "ok");
        renderSettingsSchedule(container);
      } catch (ex) {
        btn.disabled = false;
        toast("保存失败：" + ex.message, "error");
      }
    });

    $("#wh-test").addEventListener("click", async () => {
      const btn = $("#wh-test");
      btn.disabled = true;
      try {
        await send("POST", "api/webhook/test", {});
        toast("测试摘要已发送", "ok");
        renderSettingsSchedule(container);
      } catch (ex) {
        btn.disabled = false;
        toast(ex.message, "error");
      }
    });
    $("#wh-refresh-preview").addEventListener("click", () => loadPreview());
    $("#wh-clear-secret")?.addEventListener("click", async () => {
      try {
        await send("PUT", "api/webhook", {enabled: $("#wh-enabled").checked, provider: $("#wh-provider").value, clear_secret: true});
        toast("已清除加签密钥", "ok");
        renderSettingsSchedule(container);
      } catch (ex) { toast(ex.message, "error"); }
    });
    $("#wh-clear-url")?.addEventListener("click", async () => {
      try {
        await send("PUT", "api/webhook", {enabled: false, provider: $("#wh-provider").value, clear_url: true});
        toast("已清除 Webhook 地址并停用推送", "ok");
        renderSettingsSchedule(container);
      } catch (ex) { toast(ex.message, "error"); }
    });
  } catch (ex) {
    if (container.isConnected) container.innerHTML = `<div class="auth-error">${esc(ex.message)}</div>`;
  }
}

async function renderSettingsRules(container) {
  if (!S.rulesUI) {
    S.rulesUI = {status: "all", scope: "", exportScope: "all", exportFmt: "agents_md", includeMarked: false, editId: null, showPicker: false};
  }
  const st = S.rulesUI;
  container.innerHTML = '<div class="empty">正在读取规则审批池与导出工作台…</div>';
  try {
    const qs = new URLSearchParams();
    if (st.status && st.status !== "all") qs.set("status", st.status);
    if (st.scope) qs.set("scope", st.scope);
    const res = await apiFetch(`api/approved-rules${qs.toString() ? "?" + qs.toString() : ""}`);
    if (!container.isConnected || S.settingsTab !== "rules") return;

    const items = res.items || [];
    const counts = res.counts || {all: items.length, candidate: 0, approved: 0, stale: 0, dismissed: 0};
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
    const statusLabel = {candidate: "待审批", approved: "已批准", stale: "已过期", dismissed: "已忽略"};
    const sourceLabel = {manual: "手动", decision: "决策转化", recurring: "高频纠正", "agent:mcp": "MCP 提议"};

    const ruleCardsHtml = items.length
      ? items.map(r => {
          if (st.editId === r.id) {
            return `
              <form class="rule-card" data-rule-edit-form="${r.id}">
                <div class="rule-form-grid u-mt-0">
                  <input class="is-full" name="rule" type="text" value="${esc(r.rule)}" required>
                  <input name="scope" type="text" value="${esc(r.scope)}" placeholder="global 或 project:名称">
                  <input name="why" type="text" value="${esc(r.why || "")}" placeholder="原因说明（可选）">
                </div>
                <div class="u-row-wrap">
                  <button type="submit" class="btn btn-primary btn-xs">保存修改</button>
                  <button type="button" class="btn btn-ghost btn-xs" data-rule-edit-cancel="1">取消</button>
                </div>
              </form>`;
          }
          const muted = r.status === "dismissed" || r.status === "stale";
          return `
            <div class="rule-card${muted ? " is-muted" : ""}">
              <div class="rule-card-head">
                <div class="rule-badges">
                  <span class="rule-badge st-${esc(r.status)}">${esc(statusLabel[r.status] || r.status)}</span>
                  <span class="chip">${esc(r.scope)}</span>
                  <span class="u-muted-sm">${esc(sourceLabel[r.source] || r.source)}</span>
                </div>
                <div class="proj-ops">
                  ${r.status !== "approved" ? `<button type="button" class="btn btn-primary btn-xs" data-rule-status="${r.id}:approved">批准</button>` : ""}
                  ${r.status === "approved" ? `<button type="button" class="btn btn-ghost btn-xs" data-rule-status="${r.id}:candidate">退回待审</button>` : ""}
                  <button type="button" class="btn btn-ghost btn-xs" data-rule-edit="${r.id}">编辑</button>
                  ${r.status !== "dismissed" ? `<button type="button" class="btn btn-ghost btn-xs" data-rule-status="${r.id}:dismissed">忽略</button>` : ""}
                  <button type="button" class="btn btn-ghost btn-xs" data-rule-del="${r.id}">删除</button>
                </div>
              </div>
              <div class="rule-text">${esc(r.rule)}</div>
              ${r.why ? `<div class="proj-sub">原因：${esc(r.why)}</div>` : ""}
              ${(r.stale_paths || []).length ? `
                <div class="rule-stale-warn">
                  <span>⚠ 检测到失效路径：<code>${esc(r.stale_paths.join(", "))}</code></span>
                  ${r.status !== "stale" ? `<button type="button" class="btn btn-ghost btn-xs" data-rule-status="${r.id}:stale">标为已过期</button>` : ""}
                </div>` : ""}
            </div>`;
        }).join("")
      : '<div class="u-muted-pad">当前筛选条件下暂无规则。可下方手动新增，或点击「AI 提炼 / 导入候选规则」让已接入的 MCP Agent 从反复纠正中提炼长期规范（单次项目决策 ADR 保留在 Obsidian 导出的 Decisions.md，不混入 AGENTS.md）。</div>';

    container.innerHTML = `
      <div class="settings-card">
        <div class="settings-card-head">
          <h3>规则审批池（仅已批准规则参与导出与开局简报）</h3>
          <div class="u-row-wrap">
            ${counts.candidate ? `<button type="button" class="btn btn-primary btn-xs" id="btn-batch-approve">一键批准待审 (${counts.candidate})</button>` : ""}
            ${counts.dismissed ? `<button type="button" class="btn btn-ghost btn-xs" id="btn-batch-purge">清空已忽略 (${counts.dismissed})</button>` : ""}
          </div>
        </div>

        <div class="rule-toolbar">
          <div class="rule-tabs" role="tablist">
            ${[["all", "全部"], ["candidate", "待审批"], ["approved", "已批准"], ["stale", "已过期"], ["dismissed", "已忽略"]].map(([k, lbl]) =>
              `<button type="button" class="rule-tab" role="tab" data-rule-filter="${k}" aria-selected="${st.status === k}">${lbl} (${counts[k] || 0})</button>`
            ).join("")}
          </div>
          <select id="rule-scope-filter" aria-label="按作用域筛选">
            ${scopeOptions.map(([v, l]) => `<option value="${esc(v)}" ${st.scope === v ? "selected" : ""}>${esc(l)}</option>`).join("")}
          </select>
        </div>

        <form id="rule-add-form">
          <div class="rule-form-grid">
            <input class="is-full" id="rule-text" type="text" placeholder="新增规范条文（如：修改 kifu/parsers 后必须执行 build_skill_push.py）" required>
            <input id="rule-scope" list="kifu-rule-scopes" type="text" value="${esc(st.scope || "global")}" placeholder="作用域：global 或项目名">
            <input id="rule-why" type="text" placeholder="原因或触发背景（可选）">
          </div>
          <datalist id="kifu-rule-scopes">
            <option value="global"></option>
            ${activeProjects.map(p => `<option value="project:${esc(p)}"></option>`).join("")}
          </datalist>
          <div class="u-row-wrap u-mt-8">
            <button type="submit" class="btn btn-primary btn-xs" data-add-mode="approved">新增并直接批准</button>
            <button type="button" class="btn btn-ghost btn-xs" id="btn-add-candidate">存为待审批候选</button>
            <button type="button" class="btn btn-ghost btn-xs" id="btn-toggle-picker">${st.showPicker ? "收起提炼与候选面板" : "AI 提炼 / 导入候选规则…"}</button>
          </div>
        </form>

        <div id="cand-picker-slot" ${st.showPicker ? "" : "hidden"}></div>

        <div class="proj-list u-mt-8">${ruleCardsHtml}</div>
      </div>

      <div class="settings-card">
        <div class="settings-card-head">
          <h3>导出与跨设备同步工作台（实时预览）</h3>
        </div>
        <div class="rule-toolbar">
          <div class="rule-tabs" role="tablist">
            ${[["agents_md", "AGENTS.md 区块"], ["skill_md", "SKILL.md 技能"], ["obsidian", "Obsidian Markdown 包"]].map(([f, lbl]) =>
              `<button type="button" class="rule-tab" role="tab" data-exp-fmt="${f}" aria-selected="${st.exportFmt === f}">${lbl}</button>`
            ).join("")}
          </div>
          <div class="u-row-wrap">
            <select id="exp-scope" aria-label="导出范围">
              ${exportScopeOptions.map(([v, l]) => `<option value="${esc(v)}" ${st.exportScope === v ? "selected" : ""}>${esc(l)}</option>`).join("")}
            </select>
            <label class="toggle-chip" id="exp-marked-wrap" ${st.exportFmt === "obsidian" ? "" : "hidden"}>
              <input type="checkbox" id="exp-include-marked" ${st.includeMarked ? "checked" : ""}>
              <span>含已完成/暂缓/忽略</span>
            </label>
          </div>
        </div>

        <div id="exp-preview-meta" class="u-muted-sm">正在生成预览…</div>
        <pre id="exp-preview-code" class="export-preview"></pre>

        <div class="u-row-wrap">
          <button type="button" class="btn btn-primary btn-sm" id="btn-exp-primary">${st.exportFmt === "obsidian" ? "下载 Obsidian Markdown (.zip)" : "复制当前预览内容"}</button>
        </div>

        <div class="u-muted-sm u-mt-8">跨设备本机同步命令（点击复制）：</div>
        <pre class="hub-code" id="exp-cli-cmd" data-copy></pre>
      </div>
    `;

    // ---- Export Workbench Live Preview ----
    let currentExportText = "";
    const refreshExportPreview = async () => {
      const metaEl = $("#exp-preview-meta");
      const codeEl = $("#exp-preview-code");
      const cmdEl = $("#exp-cli-cmd");
      if (!metaEl || !codeEl || !metaEl.isConnected) return;
      const scopeParam = st.exportScope === "all" ? "" : st.exportScope;
      const projArg = scopeParam && scopeParam !== "global" ? ` --project "${scopeParam}"` : "";
      if (st.exportFmt === "obsidian") {
        cmdEl.textContent = `python3 scripts/kifu_push.py export-md --out ./kifu-vault${projArg}${st.includeMarked ? " --include-marked" : ""}`;
        const p = new URLSearchParams({format: "json"});
        if (scopeParam && scopeParam !== "global") p.set("project", scopeParam);
        if (st.includeMarked) p.set("include_marked", "true");
        try {
          const data = await apiFetch(`api/export/markdown?${p.toString()}`);
          if (!codeEl.isConnected) return;
          const files = data.files || [];
          metaEl.textContent = `预计打包 ${files.length} 个带 YAML Frontmatter 的 Markdown 文件（含 Index.md、活跃想法、ADR 决策与已批准规则）`;
          const tree = files.slice(0, 15).map(f => `• ${f.path}`).join("\n") + (files.length > 15 ? `\n… 另有 ${files.length - 15} 个文件` : "");
          const sample = files[0] ? `\n\n--- ${files[0].path} 预览 ---\n${files[0].content.slice(0, 600)}` : "";
          codeEl.textContent = tree + sample;
        } catch (ex) {
          metaEl.textContent = `预览失败：${ex.message}`;
        }
      } else {
        cmdEl.textContent = `python3 scripts/kifu_push.py sync-rules${projArg} --target AGENTS.md`;
        const p = new URLSearchParams({format: st.exportFmt});
        if (scopeParam) p.set("scope", scopeParam);
        try {
          const data = await apiFetch(`api/approved-rules/export?${p.toString()}`);
          if (!codeEl.isConnected) return;
          currentExportText = data.content || "";
          metaEl.textContent = `文件名：${data.filename} · 包含 ${data.count} 条已批准规则（${currentExportText.length} 字符）`;
          codeEl.textContent = currentExportText;
        } catch (ex) {
          metaEl.textContent = `预览失败：${ex.message}`;
        }
      }
    };
    refreshExportPreview();

    // ---- AI Rule Distillation (via MCP) & Distilled Candidate Picker ----
    const loadPicker = async () => {
      const slot = $("#cand-picker-slot");
      if (!slot || slot.hidden) return;
      slot.innerHTML = '<div class="cand-picker"><div class="u-muted-sm">正在扫描历史反复纠正线索与已提炼候选…</div></div>';
      try {
        const proj = st.scope.startsWith("project:") ? st.scope.slice(8) : "";
        const p = new URLSearchParams({limit: "25"});
        if (proj) p.set("project", proj);
        const data = await apiFetch(`api/approved-rules/candidates-preview?${p.toString()}`);
        if (!slot.isConnected) return;
        const fresh = (data.items || []).filter(x => !x.already_exists);
        const corrCount = Number(data.raw_corrections_count || 0);
        const scopeHint = proj ? `, project="${proj}"` : "";
        const mcpPrompt = `请调用 Kifu MCP 工具 kifu_rules(action="pull_candidates"${scopeHint}) 读取近期清洗后的用户纠正与偏好线索。只提炼可长期复用、真正适合写入 AGENTS.md 或全局规范的工程/协作规则（严格剔除单次任务决策 ADR、临时部署选择、Bug 排查记录与纯提问），审慎区分 global（仅跨项目通用习惯）与 project:<名称>（单项目约束），调用 kifu_rules(action="propose", rules=[...]) 提交到 Kifu 待审批池供我审核，不要直接改写本地规则文件。`;

        const distilledHtml = fresh.length
          ? `
            <div class="u-row-between u-mt-8">
              <b>已提炼的候选规则（共 ${fresh.length} 条未导入）</b>
              <div class="u-row-wrap">
                <button type="button" class="btn btn-ghost btn-xs" id="cand-sel-all">全选</button>
                <button type="button" class="btn btn-ghost btn-xs" id="cand-import-cand">导入为待审批</button>
                <button type="button" class="btn btn-primary btn-xs" id="cand-import-app">导入并直接批准</button>
              </div>
            </div>
            <div>
              ${fresh.map((c, idx) => `
                <label class="cand-item">
                  <input type="checkbox" data-cand-idx="${idx}" checked>
                  <div>
                    <div><span class="chip">${esc(c.scope)}</span> <span class="u-muted-sm">已提炼规范</span></div>
                    <div class="rule-text">${esc(c.rule)}</div>
                    ${c.why ? `<div class="proj-sub">${esc(c.why)}</div>` : ""}
                  </div>
                </label>`).join("")}
            </div>`
          : `<div class="u-muted-sm u-mt-8">当前没有待导入的本地提炼结果。发送上方指令给任意已接入 Kifu MCP 的 Agent 提炼后，候选规范会自动出现在本页「待审批」队列中；单次项目决策（ADR）仍保留在 Obsidian 导出的 <code>Decisions.md</code>，不会污染 <code>AGENTS.md</code>。</div>`;

        slot.innerHTML = `
          <div class="cand-picker">
            <div class="u-row-between">
              <b>通过已接入 MCP Agent 零成本提炼长期规范</b>
              <span class="chip">已清洗纠正线索：${corrCount} 条</span>
            </div>
            <div class="u-muted-sm u-mt-8">复用你自己的订阅制 AI（Gemini / DSH / Claude / Codex 等，不消耗服务端 API），点击下方指令复制后发给 Agent 即可：</div>
            <pre class="hub-code" data-copy>${esc(mcpPrompt)}</pre>
            ${distilledHtml}
          </div>
        `;
        if (fresh.length) {
          $("#cand-sel-all").addEventListener("click", () => {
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
              st.showPicker = false;
              toast(`已导入 ${picked.length} 条规则`, "ok");
              renderSettingsRules(container);
            } catch (ex) { toast("导入失败：" + ex.message, "error"); }
          };
          $("#cand-import-cand").addEventListener("click", () => importSelected("candidate"));
          $("#cand-import-app").addEventListener("click", () => importSelected("approved"));
        }
      } catch (ex) {
        if (slot.isConnected) slot.innerHTML = `<div class="cand-picker"><div class="auth-error">${esc(ex.message)}</div></div>`;
      }
    };
    if (st.showPicker) loadPicker();

    // ---- Event Wiring ----
    container.querySelectorAll("[data-rule-filter]").forEach(btn => btn.addEventListener("click", () => {
      st.status = btn.dataset.ruleFilter;
      st.editId = null;
      renderSettingsRules(container);
    }));
    $("#rule-scope-filter").addEventListener("change", e => {
      st.scope = e.target.value;
      st.editId = null;
      renderSettingsRules(container);
    });
    const submitNewRule = async statusVal => {
      const ruleText = $("#rule-text").value.trim();
      if (!ruleText) { toast("请输入规则内容", "error"); return; }
      try {
        await send("POST", "api/approved-rules", {
          rule: ruleText,
          scope: $("#rule-scope").value.trim() || "global",
          why: $("#rule-why").value.trim(),
          status: statusVal,
        });
        toast(statusVal === "approved" ? "规则已批准入库" : "已加入待审批候选", "ok");
        renderSettingsRules(container);
      } catch (ex) { toast("添加失败：" + ex.message, "error"); }
    };
    $("#rule-add-form").addEventListener("submit", e => { e.preventDefault(); submitNewRule("approved"); });
    $("#btn-add-candidate").addEventListener("click", () => submitNewRule("candidate"));
    $("#btn-toggle-picker").addEventListener("click", () => {
      st.showPicker = !st.showPicker;
      renderSettingsRules(container);
    });
    $("#btn-batch-approve")?.addEventListener("click", async () => {
      try {
        const r = await send("POST", "api/approved-rules/batch", {action: "approve", status_filter: "candidate"});
        toast(`已批量批准 ${r.affected} 条待审规则`, "ok");
        renderSettingsRules(container);
      } catch (ex) { toast(ex.message, "error"); }
    });
    $("#btn-batch-purge")?.addEventListener("click", async () => {
      try {
        const r = await send("POST", "api/approved-rules/batch", {action: "delete", status_filter: "dismissed"});
        toast(`已清空 ${r.affected} 条已忽略规则`, "ok");
        renderSettingsRules(container);
      } catch (ex) { toast(ex.message, "error"); }
    });
    container.querySelectorAll("[data-rule-status]").forEach(btn => btn.addEventListener("click", async () => {
      const [id, newSt] = btn.dataset.ruleStatus.split(":");
      try {
        await send("PUT", `api/approved-rules/${id}`, {status: newSt});
        toast("规则状态已更新", "ok");
        renderSettingsRules(container);
      } catch (ex) { toast("操作失败：" + ex.message, "error"); }
    }));
    container.querySelectorAll("[data-rule-edit]").forEach(btn => btn.addEventListener("click", () => {
      st.editId = Number(btn.dataset.ruleEdit);
      renderSettingsRules(container);
    }));
    container.querySelectorAll("[data-rule-edit-cancel]").forEach(btn => btn.addEventListener("click", () => {
      st.editId = null;
      renderSettingsRules(container);
    }));
    container.querySelectorAll("[data-rule-edit-form]").forEach(form => form.addEventListener("submit", async e => {
      e.preventDefault();
      const id = Number(form.dataset.ruleEditForm);
      try {
        await send("PUT", `api/approved-rules/${id}`, {
          rule: form.elements.rule.value.trim(),
          scope: form.elements.scope.value.trim() || "global",
          why: form.elements.why.value.trim(),
        });
        st.editId = null;
        toast("规则已更新", "ok");
        renderSettingsRules(container);
      } catch (ex) { toast("保存失败：" + ex.message, "error"); }
    }));
    container.querySelectorAll("[data-rule-del]").forEach(btn => btn.addEventListener("click", async () => {
      try {
        await send("DELETE", `api/approved-rules/${btn.dataset.ruleDel}`);
        toast("已删除规则", "ok");
        renderSettingsRules(container);
      } catch (ex) { toast("删除失败：" + ex.message, "error"); }
    }));
    container.querySelectorAll("[data-exp-fmt]").forEach(btn => btn.addEventListener("click", () => {
      st.exportFmt = btn.dataset.expFmt;
      renderSettingsRules(container);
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
    if (container.isConnected) container.innerHTML = `<div class="auth-error">${esc(ex.message)}</div>`;
  }
}

function renderSettingsProjects(container) {
  const active = S.projectsList.filter(p => !p.archived);
  const archived = S.projectsList.filter(p => p.archived);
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
    <div class="proj-list">${active.length ? active.map(rowHtml).join("") : '<div class="u-muted-pad">暂无活跃项目</div>'}</div>
    ${archived.length ? `
      <div class="proj-section-title"><span>已归档项目（默认在列表中隐藏）</span><span>${archived.length} 个</span></div>
      <div class="proj-list">${archived.map(rowHtml).join("")}</div>
    ` : ""}
  `;

  $("#proj-create-form").addEventListener("submit", async e => {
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
  });
  container.querySelectorAll("[data-proj-filter]").forEach(btn => btn.addEventListener("click", () => {
    $("#area").value = btn.dataset.projFilter;
    closeModal();
    render();
  }));
  container.querySelectorAll("[data-proj-archive]").forEach(btn => btn.addEventListener("click", async () => {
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
  }));
  container.querySelectorAll("[data-proj-delete]").forEach(btn => btn.addEventListener("click", async () => {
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
  }));
}

async function renderSettingsAgent(container) {
  container.innerHTML = '<div class="empty">正在加载接入状态…</div>';
  try {
    const info = await apiFetch("api/ingest/status");
    if (!container.isConnected || S.settingsTab !== "agent") return;
    const baseUrl = location.origin;
    const toolsHtml = info.tools.length
      ? info.tools.map(t => `<span class="chip chip-tool" data-tool="${esc(t.tool)}">${esc(t.tool)} · ${t.sessions} 次</span>`).join(" ")
      : '<span class="u-muted-sm">尚未收到会话</span>';

    const mcpUrl = `${baseUrl}/mcp`;
    const mcpBearerSnippet = `{
  "mcpServers": {
    "kifu": {
      "url": "${mcpUrl}",
      "headers": {
        "Authorization": "Bearer <你的访问密钥或 KIFU_INGEST_KEY>"
      }
    }
  }
}`;

    const winSetup = `# 推荐：一次持久化配置（写入 %APPDATA%\\kifu-sync\\config.json，IDE 免重启即生效）
python skills\\kifu-sync\\scripts\\kifu_push.py config --set-url "${baseUrl}" --set-key "<你的访问密钥或 KIFU_INGEST_KEY>" --set-no-proxy

# 备选 PowerShell 环境变量（当前窗口）：
$env:KIFU_URL = "${baseUrl}"
$env:KIFU_API_KEY = "<你的访问密钥或 KIFU_INGEST_KEY>"`;

    const winRun = `# 1. 增量采集本机全部 8 款 Agent 日志并推送至 Kifu（负责多设备采集）
python skills\\kifu-sync\\scripts\\kifu_push.py collect --tool all

# 2.（若已接入远程 MCP 可跳过；内网/离线备选）通过 CLI 拉取并回传提炼结果：
python skills\\kifu-sync\\scripts\\kifu_push.py pull-pending --limit 5
python skills\\kifu-sync\\scripts\\kifu_push.py push-analysis result.json --analyzer agent:antigravity`;

    const unixSetup = `# 推荐：一次持久化配置（写入 ~/.config/kifu-sync/config.json，权限 600）
python3 skills/kifu-sync/scripts/kifu_push.py config --set-url "${baseUrl}" --set-key "<你的访问密钥或 KIFU_INGEST_KEY>"

# 备选 bash / zsh 环境变量：
export KIFU_URL="${baseUrl}"
export KIFU_API_KEY="<你的访问密钥或 KIFU_INGEST_KEY>"`;

    const unixRun = `# 1. 增量采集本机全部 8 款 Agent 日志并推送至 Kifu（负责多设备采集）
python3 skills/kifu-sync/scripts/kifu_push.py collect --tool all

# 2.（若已接入远程 MCP 可跳过；内网/离线备选）通过 CLI 拉取并回传提炼结果：
python3 skills/kifu-sync/scripts/kifu_push.py pull-pending --limit 5
python3 skills/kifu-sync/scripts/kifu_push.py push-analysis result.json --analyzer agent:antigravity`;

    const isWin = /Windows/i.test(navigator.userAgent || "");

    container.innerHTML = `
      <div class="settings-card">
        <div class="settings-card-head">
          <h3>Agent 待提炼队列</h3>
          <span class="u-accent-count">${info.pending_sessions} 条待提炼</span>
        </div>
        <div class="u-row-wrap">${toolsHtml}</div>
      </div>

      <div class="hub-section">
        <h3>方式一：远程 MCP 接入（推荐：Gemini 网页/Windows 桌面端、Claude、Cursor、Antigravity）</h3>
        <p>Kifu 内置 <b>Streamable HTTP MCP</b>（共 11 个工具，覆盖查询、提炼与跨会话汇总）及免依赖 <b>OAuth 2.1 + PKCE + 动态客户端注册</b>。点击复制端点地址：</p>
        <pre class="hub-code" data-copy>${esc(mcpUrl)}</pre>
        <ul class="u-plain-list">
          <li><b>Google Gemini（网页版 / Windows 官方桌面端）</b>：需将 Kifu 通过 HTTPS 反代或 Cloudflare Tunnel 暴露公网域名并加入 <code>allowed_hosts</code>，在 Gemini <b>Connected Apps → Add a custom app</b> 中填入上方 <code>/mcp</code> 地址，弹窗中输入 <code>KIFU_AUTH_KEY</code> 完成一次 OAuth 授权后即可直接让 Gemini 提炼待分析会话与汇总跨端想法。</li>
          <li><b>IDE / 本地 MCP 客户端（Antigravity / Cursor / Claude Code 等）</b>：可直接配置 Bearer 密钥免 OAuth 交互：</li>
        </ul>
        <pre class="hub-code" data-copy>${esc(mcpBearerSnippet)}</pre>
      </div>

      <div class="hub-section">
        <h3>方式二：多设备本地采集与通用 Skill（<code>skills/kifu-sync/</code>）</h3>
        <p>远程云端 AI 无法直接读取你各台电脑硬盘上的日志；在每台设备运行零依赖 <code>kifu_push.py collect</code> 负责多设备增量采集，提炼与汇总交给上方远程 MCP 或本机 Agent：</p>
        <div class="os-tabs" role="tablist">
          <button type="button" role="tab" data-os="win" aria-selected="${isWin ? "true" : "false"}">Windows (PowerShell / CMD)</button>
          <button type="button" role="tab" data-os="unix" aria-selected="${isWin ? "false" : "true"}">Linux / macOS</button>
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
        <h3>方式三：开放 HTTP 推送与自主提炼接口</h3>
        <p>任意脚本或 Agent 均可通过 <code>Authorization: Bearer &lt;KIFU_INGEST_KEY&gt;</code> 调用：</p>
        <ul class="u-plain-list">
          <li><code>POST /api/ingest/sessions</code> — 推送会话（自动脱敏、UUID 去重与外部向量化）</li>
          <li><code>GET /api/ingest/pending</code> — 拉取待提炼会话摘要与目标 Schema</li>
          <li><code>POST /api/ingest/analysis</code> — 提交 Agent 自主提炼的 threads / decisions / promises</li>
          <li><code>POST /api/ingest/bundle</code> — 一站式提交会话 + 提炼结果 + 自动聚类上墙</li>
        </ul>
      </div>
    `;

    container.querySelectorAll(".os-tabs button").forEach(btn => btn.addEventListener("click", () => {
      const os = btn.dataset.os;
      container.querySelectorAll(".os-tabs button").forEach(b => b.setAttribute("aria-selected", String(b.dataset.os === os)));
      $("#os-panel-win").hidden = os !== "win";
      $("#os-panel-unix").hidden = os !== "unix";
    }));
  } catch (ex) {
    if (container.isConnected) container.innerHTML = `<div class="auth-error">${esc(ex.message)}</div>`;
  }
}

function openSettingsModal(initialTab = "general") {
  S.settingsTab = initialTab || "general";
  const renderPanel = () => {
    $("#modal-body").querySelectorAll("[data-stab]").forEach(b =>
      b.setAttribute("aria-selected", String(b.dataset.stab === S.settingsTab)));
    const panel = $("#settings-panel");
    if (!panel) return;
    if (S.settingsTab === "schedule") renderSettingsSchedule(panel);
    else if (S.settingsTab === "rules") renderSettingsRules(panel);
    else if (S.settingsTab === "projects") renderSettingsProjects(panel);
    else if (S.settingsTab === "agent") renderSettingsAgent(panel);
    else renderSettingsGeneral(panel);
  };
  openModal({
    title: "设置",
    bodyHtml: `${settingsTabsHtml(S.settingsTab)}<div id="settings-panel"></div>`,
    footHtml: `<button type="button" class="btn btn-ghost" id="m-settings-close">关闭</button>`,
    onOpen: () => {
      $("#m-settings-close").addEventListener("click", () => closeModal());
      $("#modal-body").querySelectorAll("[data-stab]").forEach(btn => btn.addEventListener("click", () => {
        S.settingsTab = btn.dataset.stab;
        renderPanel();
      }));
      renderPanel();
    },
  });
}

// ---- Session Inspector Modal ----
async function inspectSession(sid) {
  openModal({title: `会话详情 · ${sid.slice(0, 12)}`, bodyHtml: '<div class="empty">正在读取会话轮次…</div>'});
  try {
    const res = await apiFetch(`api/sessions/${encodeURIComponent(sid)}`);
    const s = res.session;
    const cached = S.sessById[s.id];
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
    openModal({
      title: `${s.title || s.ai_title || "未命名会话"} (${s.tool || "claude"})`,
      bodyHtml: `<div class="meta u-mt-0">
        <span class="chip">${esc(cached?.project || s.project || "")}</span>
        <span class="chip">${esc(s.host || "")}</span>
        ${cached?.pipeline ? pipeBadge(cached.pipeline) : ""}
        <span>${esc(fmtDateTime(s.started))}${S.tz ? ` (${esc(S.tz)})` : ""}</span>
      </div>${turnsHtml}`,
      footHtml: `<button type="button" class="btn btn-primary" data-close-modal="1">关闭</button>`,
      onOpen: () => {
        $("#modal-body").querySelectorAll("[data-toggle-reply]").forEach(btn => btn.addEventListener("click", () => {
          const box = btn.closest("[data-reply-idx]");
          const shortEl = box.querySelector(".turn-reply-short");
          const fullEl = box.querySelector(".turn-reply-full");
          const expanded = !fullEl.hidden;
          fullEl.hidden = expanded;
          shortEl.hidden = !expanded;
          const totalLen = fullEl.textContent.length;
          btn.textContent = expanded ? `展开全文（共 ${totalLen} 字）` : "收起全文";
        }));
      },
    });
  } catch (ex) {
    openModal({title: "读取失败", bodyHtml: `<div class="auth-error">${esc(ex.message)}</div>`});
  }
}

// ---- Project Reassignment Modal ----
function openAssignProjectModal({kind, id, title, currentProject, autoProject}) {
  const activeNames = S.projectsList.filter(p => !p.archived).map(p => p.name);
  const chipsHtml = activeNames.map(name =>
    `<button type="button" class="proj-quick-chip${name === currentProject ? " is-current" : ""}" data-pick-proj="${esc(name)}">${esc(name)}</button>`
  ).join("");
  openModal({
    title: kind === "line" ? "调整想法所属项目" : "调整会话所属项目",
    bodyHtml: `
      <div class="u-modal-target">对象：<b>${esc(title)}</b></div>
      <div class="field">
        <label for="assign-proj-input">选择现有项目，或直接输入新项目名称（保存时自动创建）</label>
        <input id="assign-proj-input" class="modal-input" type="text" value="${esc(currentProject || "")}" placeholder="输入项目名称…">
      </div>
      ${chipsHtml ? `<div class="proj-quick-chips">${chipsHtml}</div>` : ""}
      ${autoProject ? `<div class="u-muted-sm">原自动识别归属：<code>${esc(autoProject)}</code></div>` : ""}
    `,
    footHtml: `
      ${autoProject ? `<button type="button" class="btn btn-ghost" id="m-proj-reset">恢复自动归属</button>` : ""}
      <button type="button" class="btn btn-ghost" id="m-cancel">取消</button>
      <button type="button" class="btn btn-primary" id="m-save">保存归属</button>
    `,
    onOpen: () => {
      const inp = $("#assign-proj-input");
      inp.focus(); inp.select();
      $("#m-cancel").addEventListener("click", () => closeModal());
      $("#modal-body").querySelectorAll("[data-pick-proj]").forEach(btn => btn.addEventListener("click", () => {
        inp.value = btn.dataset.pickProj;
        $("#modal-body").querySelectorAll("[data-pick-proj]").forEach(b => b.classList.toggle("is-current", b === btn));
      }));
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
      $("#m-save").addEventListener("click", () => submit(inp.value.trim()));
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
      $("#m-cancel").addEventListener("click", () => closeModal());
      const save = async () => {
        try {
          const updated = await send("PUT", `api/lines/${encodeURIComponent(l.anchor)}/title`, {title: inp.value});
          Object.assign(l, {title: updated.title, analyzed_title: updated.analyzed_title});
          closeModal(); render();
          if (S.drawerAnchor === l.anchor) openIdeaDrawer(l.anchor);
          toast("名称已更新", "ok");
        } catch (ex) { toast("保存失败：" + ex.message, "error"); }
      };
      $("#m-save").addEventListener("click", save);
      inp.addEventListener("keydown", e => { if (e.key === "Enter") save(); });
    },
  });
}

function openMergeModal(l) {
  let timer = null;
  let ctrl = null;
  let seq = 0;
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
    onClose: () => {
      clearTimeout(timer);
      if (ctrl) { ctrl.abort(); ctrl = null; }
    },
    onOpen: () => {
      $("#m-cancel").addEventListener("click", () => closeModal());
      const inp = $("#merge-q"), box = $("#merge-results");
      inp.focus();
      const search = async () => {
        const q = inp.value.trim();
        if (ctrl) { ctrl.abort(); ctrl = null; }
        if (!q) { box.innerHTML = ""; return; }
        const reqId = ++seq;
        ctrl = new AbortController();
        try {
          const found = await apiFetch(`api/lines?q=${encodeURIComponent(q)}&limit=8`, {signal: ctrl.signal});
          if (reqId !== seq || !box.isConnected) return;
          const items = (found.items || []).filter(x => x.anchor !== l.anchor);
          box.innerHTML = items.length
            ? items.map(t => `<button type="button" class="merge-item" data-into="${esc(t.anchor)}">
                <div class="merge-item-title"><span class="stone s-${safeStatus(t.status)}"></span>${esc(t.title)}</div>
                <div class="merge-item-sub">${esc(t.project)} · ${label(t.status)} · ${t.n_sessions} 次会话</div>
              </button>`).join("")
            : '<div class="u-muted-pad">没有找到其他匹配的想法。</div>';
          box.querySelectorAll(".merge-item").forEach(btn => btn.addEventListener("click", async () => {
            try {
              const res = await send("POST", `api/lines/${encodeURIComponent(l.anchor)}/merge`, {into: btn.dataset.into});
              closeModal();
              if (res.job) S.followJob(res.job.id);
              else await refreshReport();
              toast("已提交合并，正在重新汇总…", "ok");
            } catch (ex) { toast("合并失败：" + ex.message, "error"); }
          }));
        } catch (ex) {
          if (ex.name === "AbortError" || reqId !== seq || !box.isConnected) return;
          box.innerHTML = `<div class="auth-error">${esc(ex.message)}</div>`;
        }
      };
      inp.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(search, 220); });
    },
  });
}
