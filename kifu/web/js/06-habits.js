// ---- Habits Bento View, SVG Charts & Safe DOM Tooltip ----
const MODES = [["drive", "简短确认", "--s1"], ["steer", "简短指令", "--s2"], ["ask", "提问", "--s3"], ["deep", "长提示", "--s4"]];
const pct = (a, b) => b ? Math.round(100 * a / b) : 0;
const wk = w => fmt(w + "T12:00:00Z");
const nice = m => { const s = [1, 2, 5, 10, 15, 20, 30, 60, 90, 120, 180, 240]; const step = s.find(x => m / x <= 5) || 60; return [step, Math.ceil(m / step) * step || step]; };
const tipAttr = (head, sub, swatch = "") =>
  `data-tip-head="${esc(head)}" data-tip-sub="${esc(sub)}"${swatch ? ` data-tip-swatch="${esc(swatch)}"` : ""} tabindex="0"`;
const tile = (lbl, val, sub) => `<div class="tile"><div class="label">${esc(lbl)}</div><div class="value">${esc(val)}</div><div class="sub">${esc(sub)}</div></div>`;
const table = (head, rows) => `<details><summary>查看数据表</summary><div class="tablewrap"><table class="data"><tr>${head.map(h => `<th>${esc(h)}</th>`).join("")}</tr>${rows.map(r => `<tr>${r.map(c => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</table></div></details>`;
const chart = (title, note, body, tbl) => `<div class="chart"><h4>${esc(title)}</h4><div class="note">${esc(note)}</div>${body}${tbl || ""}</div>`;

function showTip(head, sub, x, y, swatch = "") {
  const t = $("#tip");
  t.replaceChildren();
  const b = document.createElement("b");
  b.textContent = head;
  t.appendChild(b);
  if (sub) {
    t.appendChild(document.createElement("br"));
    if (swatch) {
      const k = document.createElement("span");
      k.className = "k";
      k.style.background = `var(${swatch})`;
      t.appendChild(k);
    }
    t.appendChild(document.createTextNode(sub));
  }
  t.hidden = false;
  t.style.left = Math.min(innerWidth - t.offsetWidth - 10, x + 14) + "px";
  t.style.top = Math.max(8, y - t.offsetHeight - 12) + "px";
}
const hideTip = () => { const t = $("#tip"); if (t) t.hidden = true; };

function heatmap() {
  const H = S.habits;
  const g = H.rhythm.grid, cw = 22, ch = 18, gap = 3, left = 36, top = 18;
  const vals = g.flat().filter(v => v > 0).sort((a, b) => a - b);
  const q = k => vals[Math.min(vals.length - 1, Math.floor(vals.length * k / 7))];
  const bin = v => { if (!v) return 0; let b = 1; for (let k = 1; k < 7; k++) if (v >= q(k)) b = k + 1; return b; };
  const daysZh = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"];
  let svg = `<svg viewBox="0 0 ${left + 24 * (cw + gap)} ${top + 7 * (ch + gap)}" width="${left + 24 * (cw + gap)}" role="img" aria-label="按星期与小时统计的提问数量">`;
  for (let h = 0; h < 24; h += 3) svg += `<text x="${left + h * (cw + gap) + cw / 2}" y="12" text-anchor="middle">${String(h).padStart(2, "0")}</text>`;
  g.forEach((row, d) => {
    svg += `<text x="0" y="${top + d * (ch + gap) + 13}">${daysZh[d]}</text>`;
    row.forEach((v, h) => svg += `<rect class="hit" x="${left + h * (cw + gap)}" y="${top + d * (ch + gap)}" width="${cw}" height="${ch}" rx="4" fill="var(--q${bin(v)})" ${tipAttr(`${v} 条提问`, `${daysZh[d]} ${String(h).padStart(2, "0")}:00–${String(h + 1).padStart(2, "0")}:00`)}></rect>`);
  });
  svg += `</svg>`;
  const legend = `<div class="legend">较少 ${[1, 3, 5, 7].map(b => `<i style="background:var(--q${b})"></i>`).join("")} 较多</div>`;
  const hoursList = H.rhythm.hours.filter(x => x.n);
  return chart("活跃时段", `按星期与小时统计提问，时区：${H.timezone}。`, legend + `<div class="plot">${svg}</div>`,
    table(["小时", "提问", "确认占比 %", "问题占比 %", "字符数中位数"], hoursList.map(x => [String(x.hour).padStart(2, "0") + ":00", x.n,
      pct(x.modes.drive || 0, x.n), pct(x.modes.ask || 0, x.n), x.median_chars])));
}

function modeColumns() {
  const W = S.habits.weeks, bw = 20, band = 34, top = 8, ph = 170, left = 30, right = 120;
  const width = left + W.length * band + right;
  let svg = `<svg viewBox="0 0 ${width} ${top + ph + 24}" width="${width}" role="img" aria-label="每周提问方式">`;
  [0, 25, 50, 75, 100].forEach(t => {
    const y = top + ph - ph * t / 100;
    svg += `<line x1="${left}" x2="${width - right + 6}" y1="${y}" y2="${y}" stroke="var(--grid)"/><text x="${left - 6}" y="${y + 4}" text-anchor="end">${t}%</text>`;
  });
  W.forEach((w, i) => {
    const x = left + i * band + (band - bw) / 2;
    let y = top + ph;
    const present = MODES.filter(([m]) => w.modes[m]);
    present.forEach(([m, lbl, color], j) => {
      const hgt = ph * (w.modes[m] / w.prompts);
      const h2 = Math.max(0, hgt - 2);
      y -= hgt;
      const isTop = j === present.length - 1, r = Math.min(4, h2);
      const d = isTop ? `M${x},${y + h2}V${y + r + 2}Q${x},${y + 2} ${x + r},${y + 2}H${x + bw - r}Q${x + bw},${y + 2} ${x + bw},${y + r + 2}V${y + h2}Z`
                      : `M${x},${y + 2}H${x + bw}V${y + hgt}H${x}Z`;
      svg += `<path class="hit" d="${d}" fill="var(${color})" ${tipAttr(`${pct(w.modes[m], w.prompts)}% ${lbl}`, `${wk(w.week)} 所在周 · ${w.modes[m]} / ${w.prompts} 条提问`, color)}></path>`;
      if (i === W.length - 1 && hgt >= 13) svg += `<text x="${x + bw + 8}" y="${y + hgt / 2 + 4}">${lbl} ${pct(w.modes[m], w.prompts)}%</text>`;
    });
    if (i % 2 === 0 || i === W.length - 1) svg += `<text x="${x + bw / 2}" y="${top + ph + 16}" text-anchor="middle">${wk(w.week)}</text>`;
  });
  svg += `</svg>`;
  const legend = `<div class="legend">${MODES.map(([, l, c]) => `<span><i style="background:var(${c})"></i>${l}</span>`).join("")}</div>`;
  return chart("每周提问方式", "各类提问占比：简短确认、简短指令、提问与超过 280 字符的长提示。",
    legend + `<div class="plot">${svg}</div>`,
    table(["所在周", "提问", ...MODES.map(m => m[1] + " %"), "会话", "新想法"],
      W.map(w => [wk(w.week), w.prompts, ...MODES.map(([m]) => pct(w.modes[m] || 0, w.prompts)), w.sessions, w.new_ideas])));
}

function lineChart(title, note, pts, unit, color) {
  if (!pts.length) return chart(title, note, '<div class="empty">暂无足够数据</div>');
  const id = "lc" + (++S.lineId), width = 460, height = 190, left = 36, right = 70, top = 12, bottom = 24;
  const ys = pts.map(p => p.y).filter(v => v != null);
  const [step, max] = nice(Math.max(...ys, 1));
  const X = i => left + (pts.length === 1 ? 0 : i * (width - left - right) / (pts.length - 1));
  const Y = v => top + (height - top - bottom) * (1 - v / max);
  let svg = `<svg id="${id}" viewBox="0 0 ${width} ${height}" width="100%" role="img" aria-label="${esc(title)}">`;
  for (let t = 0; t <= max; t += step) svg += `<line x1="${left}" x2="${width - right}" y1="${Y(t)}" y2="${Y(t)}" stroke="var(--grid)"/><text x="${left - 6}" y="${Y(t) + 4}" text-anchor="end">${t}</text>`;
  pts.forEach((p, i) => { if ((i % 3 === 0 && pts.length - 1 - i >= 2) || i === pts.length - 1) svg += `<text x="${X(i)}" y="${height - 6}" text-anchor="middle">${esc(p.label)}</text>`; });
  const path = pts.map((p, i) => p.y == null ? "" : `${i && pts[i - 1].y != null ? "L" : "M"}${X(i)},${Y(p.y)}`).join("");
  svg += `<path d="${path}" fill="none" stroke="var(${color})" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>`;
  const li = pts.length - 1, last = pts[li];
  if (last.y != null) {
    svg += `<circle cx="${X(li)}" cy="${Y(last.y)}" r="4" fill="var(${color})" stroke="var(--panel)" stroke-width="2"/>`;
    svg += `<text class="strong" x="${X(li) + 9}" y="${Y(last.y) + 4}">${last.y} ${esc(unit)}</text>`;
  }
  svg += `<line class="xh" x1="0" x2="0" y1="${top}" y2="${height - bottom}" stroke="var(--axis)" visibility="hidden"/>`;
  svg += `<rect class="overlay" x="${left - 10}" y="0" width="${width - left - right + 20}" height="${height}" fill="transparent" tabindex="0" aria-label="${esc(title)}：使用左右方向键浏览各周数据"/></svg>`;
  S.lineSpecs[id] = {pts, X, unit, color, width};
  return chart(title, note, `<div class="plot">${svg}</div>`, table(["所在周", unit], pts.map(p => [p.label, p.y ?? "–"])));
}

function wireLines() {
  for (const [id, sp] of Object.entries(S.lineSpecs)) {
    const svg = document.getElementById(id);
    if (!svg) continue;
    const xh = svg.querySelector(".xh"), ov = svg.querySelector(".overlay");
    let focusedIdx = sp.pts.length - 1;
    const at = (i, cx, cy) => {
      const p = sp.pts[i];
      if (!p) return;
      xh.setAttribute("x1", sp.X(i)); xh.setAttribute("x2", sp.X(i)); xh.setAttribute("visibility", "visible");
      showTip(`${p.y ?? "–"} ${sp.unit}`, `${p.label} 所在周${p.n ? ` · ${p.n} 个样本` : ""}`, cx, cy, sp.color);
    };
    const atElement = i => {
      const r = svg.getBoundingClientRect();
      const cx = r.left + (sp.X(i) / sp.width) * r.width;
      at(i, cx, r.top + 36);
    };
    ov.addEventListener("pointermove", e => {
      const r = svg.getBoundingClientRect(), vx = (e.clientX - r.left) * sp.width / r.width;
      let best = 0; sp.pts.forEach((p, i) => { if (Math.abs(sp.X(i) - vx) < Math.abs(sp.X(best) - vx)) best = i; });
      focusedIdx = best;
      at(best, e.clientX, e.clientY);
    });
    ov.addEventListener("pointerleave", () => { xh.setAttribute("visibility", "hidden"); hideTip(); });
    ov.addEventListener("focus", () => atElement(focusedIdx));
    ov.addEventListener("blur", () => { xh.setAttribute("visibility", "hidden"); hideTip(); });
    ov.addEventListener("keydown", e => {
      if (e.key === "ArrowLeft" && focusedIdx > 0) { e.preventDefault(); focusedIdx -= 1; atElement(focusedIdx); }
      else if (e.key === "ArrowRight" && focusedIdx < sp.pts.length - 1) { e.preventDefault(); focusedIdx += 1; atElement(focusedIdx); }
    });
  }
}

function hbars(title, note, rows, total) {
  if (!rows.length) return chart(title, note, '<div class="empty">暂无数据</div>');
  const width = 460, left = 120, right = 76, rowH = 26, bh = 14;
  const max = Math.max(...rows.map(r => r[1]), 1);
  let svg = `<svg viewBox="0 0 ${width} ${rows.length * rowH + 4}" width="100%" role="img" aria-label="${esc(title)}">`;
  rows.forEach(([lbl, v], i) => {
    const y = i * rowH + (rowH - bh) / 2, w = Math.max(2, (width - left - right) * v / max), r = Math.min(4, w);
    svg += `<text x="${left - 8}" y="${y + 11}" text-anchor="end">${esc(lbl)}</text>`;
    svg += `<path class="hit" d="M${left},${y}H${left + w - r}Q${left + w},${y} ${left + w},${y + r}V${y + bh - r}Q${left + w},${y + bh} ${left + w - r},${y + bh}H${left}Z" fill="var(--s1)" ${tipAttr(`${v} · ${pct(v, total)}%`, String(lbl))}></path>`;
    svg += `<text class="strong" x="${left + w + 6}" y="${y + 11}">${v} · ${pct(v, total)}%</text>`;
  });
  svg += `</svg>`;
  return chart(title, note, `<div class="plot">${svg}</div>`, table(["", "数量", "%"], rows.map(([l, v]) => [l, v, pct(v, total)])));
}

function renderHabits() {
  const H = S.habits;
  if (!H.n_prompts) { $("#view-habits").innerHTML = '<div class="empty">点击「同步」后即可查看使用习惯。</div>'; return; }
  Object.keys(S.lineSpecs).forEach(k => delete S.lineSpecs[k]);
  const sum = H.summary, fw = H.focus.by_week, lw = H.latency.by_week;
  const qo = H.questions.outcomes, qTotal = sum.questions_asked;
  const num = v => v == null ? "–" : Math.round(v * 10) / 10;
  const left = H.questions.left_behind.slice(0, 20);
  const eff = S.stats.effort;
  const moves = S.stats.handoffs || [];

  let html = `<div class="habits-bar">
    <div class="habits-tabs" role="tablist">
      <button type="button" role="tab" data-htab="overview" aria-selected="${S.habitsTab === "overview"}">核心概览与图表</button>
      <button type="button" role="tab" data-htab="details" aria-selected="${S.habitsTab === "details"}">遗留问题与明细 (${left.length})</button>
    </div>
    <span class="habits-meta">共 ${H.n_prompts} 条提问 · 时区：${esc(H.timezone || S.tz || "本地")}</span>
  </div>`;

  html += `<div class="tiles">
    ${tile("连续专注时长", `${num(sum.focus_minutes.recent)} 分钟`, `近 4 周中位数 · 初期 ${num(sum.focus_minutes.first)} 分钟`)}
    ${tile("回复间隔", `${num(sum.reply_minutes.recent)} 分钟`, `近 4 周中位数 · 初期 ${num(sum.reply_minutes.first)} 分钟`)}
    ${tile("简短确认占比", `${sum.go_on_pct.recent}%`, `近 4 周 · 初期 ${sum.go_on_pct.first}%`)}
    ${tile("被落下的问题", `${sum.questions_left_pct}%`, `${sum.questions_left} / ${qTotal} 次助手提问`)}
    ${tile("采纳推荐", `${sum.recommendation_taken_pct}%`, `${sum.recommendation_taken}/${sum.recommendation_offered} · ${sum.dialogs_dismissed_pct}% 关闭`)}
    ${sum.queued_pct ? tile("工作期间补充提问", `${sum.queued_pct.recent}%`, `近 4 周 · 初期 ${sum.queued_pct.first}%`) : ""}
  </div>`;

  if (S.habitsTab === "overview") {
    html += `<div class="bento-2">${heatmap()}${modeColumns()}</div>`;
    html += `<div class="bento-2">
      ${lineChart("每周连续专注时长", "同一话题连续专注分钟数中位数（排除 >45 分钟停顿）。",
        fw.map(x => ({label: wk(x.week), y: x.median_minutes, n: x.n})), "分钟", "--s1")}
      ${lineChart("每周回复间隔", "助手回复结束到下次提问的分钟数中位数。",
        lw.map(x => ({label: wk(x.week), y: x.median_minutes, n: x.n})), "分钟", "--s1")}
    </div>`;

    const order = ["answered", "go on", "answered later", "switched topic", "session ended"];
    const dist = H.focus.distribution;
    html += `<div class="bento-2">
      ${hbars("助手提问之后", "你下一条消息的去向。", order.filter(k => qo[k]).map(k => [LABELS[k] || k, qo[k]]), qTotal)}
      ${hbars("专注时长分布", "同一话题连续 2 次以上提问的时长分布（分钟）。", dist.map(d => [d.bucket + " 分钟", d.n]), dist.reduce((a, d) => a + d.n, 0))}
    </div>`;

    const effortCard = (eff && eff.by_outcome.some(b => b.minutes))
      ? (() => {
        const total = eff.by_outcome.reduce((a, b) => a + b.minutes, 0);
        return chart("时间花在了哪里", "按想法最终状态统计活跃时长与输出 token。",
          `<div class="tablewrap"><table class="data"><tr><th>状态</th><th>想法</th><th>时长</th><th>占比</th><th>输出 token</th></tr>${eff.by_outcome.map(b =>
            `<tr><td>${label(b.outcome)}</td><td>${b.ideas}</td><td>${hours(b.minutes)}</td><td>${pct(b.minutes, total)}%</td><td>${tokens(b.tokens_out)}</td></tr>`).join("")}</table></div>`);
      })()
      : "";
    const lifeCard = chart("想法生命周期", `${H.ideas.n} 个想法，其中 ${H.ideas.multi_session} 个跨会话持续演化。`,
      `<div class="tablewrap"><table class="data"><tr><th>状态</th><th>想法</th><th>首末间隔（天）</th><th>当天完成</th></tr>${H.ideas.by_status.map(r =>
        `<tr><td><span class="stone s-${safeStatus(r.status)}"></span> ${label(r.status)}</td><td>${r.n}</td><td>${r.median_days}</td><td>${pct(r.same_day, r.n)}%</td></tr>`).join("")}</table></div>`);
    html += `<div class="bento-2">${effortCard || lifeCard}${effortCard ? lifeCard : ""}</div>`;

    if (moves.length) {
      html += chart("跨工具延续的想法", "从一个 Agent 工具流转到另一个工具继续的想法。",
        `<div class="tablewrap"><table class="data"><tr><th>来源 → 去向</th><th>想法</th><th>已交付</th><th>待继续</th><th>最近</th></tr>${moves.map(p =>
          `<tr><td>${esc(p.from)} → ${esc(p.to)}</td><td>${p.ideas}</td><td>${p.shipped}</td><td>${p.open}</td><td>${p.examples.slice(0, 2).map(e => `${fmt(e.at)} “${esc(e.title)}”`).join("<br>")}</td></tr>`).join("")}</table></div>`);
    }
  } else {
    html += `<div class="bento-2">`;
    html += chart("被落下的问题", "以问题结尾、但下一次提问切换了话题或会话已结束的回复。",
      left.length
        ? `<ul class="left">${left.map(x => { const s = S.sessById[x.session] || {};
          return `<li><span class="q">“${esc(x.question)}”</span><div class="n">${fmt(x.ts)} · ${esc(s.project || "")} · ${x.outcome === "session ended" ? "会话结束" : "下一条：" + esc(x.next)} · ${cmdChip(resumeCmd(x.session))}</div></li>`; }).join("")}</ul>`
        : '<div class="empty">暂无被落下的问题</div>');
    html += chart("最长专注片段", "在同一件事上连续停留最久的片段。",
      `<ul class="left">${H.focus.longest.slice(0, 10).map(x => `<li><b>${Math.round(x.minutes / 6) / 10} 小时</b> · ${x.prompts} 条提问<div class="n">${fmt(x.start)} · ${esc((S.sessById[x.session] || {}).project || "")} · “${esc(x.prompt)}”</div></li>`).join("")}</ul>`);
    html += `</div><div class="bento-2">`;
    html += chart("切换最频繁的日子", "30 分钟内在不同会话之间切换的次数。",
      `<div class="tablewrap"><table class="data"><tr><th>日期</th><th>切换次数</th><th>会话</th><th>提问</th></tr>${H.juggling.busiest.map(d =>
        `<tr><td>${fmt(d.day + "T12:00:00Z")}</td><td>${d.switches}</td><td>${d.sessions}</td><td>${d.prompts}</td></tr>`).join("")}</table></div>`);
    html += (eff && eff.unfinished.length)
      ? chart("投入较多但尚未完成", "耗时较多，却已放弃、忽略、暂缓或沉寂的想法。",
        `<ul class="left">${eff.unfinished.slice(0, 10).map(x => `<li><b>${hours(x.minutes)}</b>${x.tokens_out ? " · " + tokens(x.tokens_out) + " tokens" : ""} · “${esc(x.title)}”<div class="n">${label(x.outcome)} · 最近 ${fmt(x.last)}</div></li>`).join("")}</ul>`)
      : chart("投入较多但尚未完成", "耗时较多但未完成的想法。", '<div class="empty">暂无记录</div>');
    html += `</div>`;
  }

  $("#view-habits").innerHTML = html;
  $("#view-habits").querySelectorAll("[data-htab]").forEach(btn => btn.addEventListener("click", () => {
    S.habitsTab = btn.dataset.htab;
    renderHabits();
  }));
  wireLines();
}
