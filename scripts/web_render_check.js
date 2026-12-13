#!/usr/bin/env node
/**
 * End-to-end jsdom render smoke check for the main Kifu Web UI (offline Demo HTML).
 *
 * Usage:
 *   python -m kifu demo /tmp/kifu-demo-ci
 *   KIFU_CONFIG=/tmp/kifu-demo-ci/config.toml python -m kifu report --out /tmp/kifu-demo-ci/index.html
 *   KIFU_DEMO_HTML=/tmp/kifu-demo-ci/index.html node scripts/web_render_check.js
 */
"use strict";

const fs = require("fs");
const path = require("path");

const NM = [
  process.env.KIFU_NODE_MODULES,
  path.join(__dirname, "..", "node_modules"),
  process.env.HERMES_HOME && path.join(process.env.HERMES_HOME, "hermes-agent/node_modules"),
  path.join(process.env.HOME || "", ".hermes/hermes-agent/node_modules"),
].filter(Boolean).find((d) => fs.existsSync(path.join(d, "jsdom")));

if (!NM) {
  console.error("No jsdom found: run `npm install --no-save jsdom` in the repo root");
  process.exit(2);
}

const { JSDOM, VirtualConsole } = require(path.join(NM, "jsdom"));

const demoPath = process.env.KIFU_DEMO_HTML;
if (!demoPath || !fs.existsSync(demoPath)) {
  console.error("Set KIFU_DEMO_HTML to a rendered kifu report HTML file");
  process.exit(2);
}

const html = fs.readFileSync(demoPath, "utf8");

async function tick(ms = 40) {
  await new Promise((r) => setTimeout(r, ms));
}

function assert(cond, msg) {
  if (!cond) throw new Error("ASSERT FAILED: " + msg);
}

async function runCheck(inputHtml, label) {
  const errors = [];
  const vc = new VirtualConsole();
  vc.on("jsdomError", (err) => errors.push("jsdomError: " + (err.stack || err.message || String(err))));
  vc.on("error", (...args) => errors.push("console.error: " + args.join(" ")));

  const dom = new JSDOM(inputHtml, {
    url: "http://127.0.0.1:8765/",
    runScripts: "dangerously",
    pretendToBeVisual: true,
    virtualConsole: vc,
    beforeParse(window) {
      window.scrollTo = () => {};
      window.Element.prototype.scrollBy = () => {};
    },
  });

  const { window } = dom;
  const { document } = window;
  window.addEventListener("error", (e) => errors.push("window.error: " + (e.message || e.error)));
  window.addEventListener("unhandledrejection", (e) => errors.push("unhandledrejection: " + e.reason));

  await tick(80);

  assert(errors.length === 0, `[${label}] runtime errors on boot:\n${errors.join("\n")}`);
  assert(!document.querySelector("#app-shell").hidden, `[${label}] #app-shell should be visible`);
  assert(document.querySelectorAll("#stats .kpi-pill").length >= 4, `[${label}] KPI pills must render`);
  assert(document.querySelectorAll("#view-aji .card").length >= 1, `[${label}] Aji cards must render`);

  // Open detail drawer via compact card click and close via Escape
  const firstCard = document.querySelector("#view-aji .card.is-compact");
  assert(Boolean(firstCard), `[${label}] expected at least one compact card`);
  firstCard.click();
  await tick(20);
  assert(!document.querySelector("#detail-drawer").hidden, `[${label}] detail drawer must open`);
  assert(document.querySelector("#drawer-title").textContent.trim().length > 0, `[${label}] drawer title must be set`);
  document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  await tick(20);
  assert(document.querySelector("#detail-drawer").hidden, `[${label}] Escape must close drawer`);

  // Switch through timeline -> sessions -> rules -> habits
  for (const [view, sel] of [["timeline", "#tl .bar"], ["sessions", "#view-sessions .srow"], ["rules", "#view-rules .rules-studio"], ["habits", "#view-habits .tile"]]) {
    const tab = document.querySelector(`.tabs button[data-view="${view}"]`);
    assert(Boolean(tab), `[${label}] missing tab ${view}`);
    tab.click();
    await tick(30);
    assert(document.querySelectorAll(sel).length >= 1, `[${label}] view ${view} failed to render ${sel}`);
  }

  // Open Job Logs slide-over drawer from topbar button & close via Escape
  document.querySelector("#btn-open-job-log").click();
  await tick(30);
  assert(!document.querySelector("#detail-drawer").hidden, `[${label}] job log drawer must open`);
  document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  await tick(20);
  assert(document.querySelector("#detail-drawer").hidden, `[${label}] Escape must close job log drawer`);

  // Open 4-tab Settings modal and switch through all 4 tabs
  document.querySelector("#btn-settings").click();
  await tick(30);
  assert(!document.querySelector("#modal-backdrop").hidden, `[${label}] settings modal must open`);
  for (const tabId of ["schedule", "projects", "agent", "general"]) {
    const btn = document.querySelector(`#modal-body [data-stab="${tabId}"]`);
    assert(Boolean(btn), `[${label}] missing settings tab ${tabId}`);
    btn.click();
    await tick(30);
    assert(btn.getAttribute("aria-selected") === "true", `[${label}] settings tab ${tabId} not selected`);
  }
  document.querySelector("#modal-close").click();
  await tick(20);
  assert(document.querySelector("#modal-backdrop").hidden, `[${label}] modal must close`);

  assert(window.__xss === undefined, `[${label}] XSS payload executed!`);
  assert(errors.length === 0, `[${label}] runtime errors during interactions:\n${errors.join("\n")}`);
  dom.window.close();
}

(async () => {
  await runCheck(html, "demo-export");
  // Also test safe escaping of </script> inside embedded data
  const injected = html.replace(
    '"title": "',
    '"title": "<\\/script><script>window.__xss=1<\\/script> '
  );
  await runCheck(injected, "script-escape-check");
  console.log("web_render_check: OK (all views, drawer, 4-tab settings, and </script> escape verified)");
})().catch((err) => {
  console.error(err.stack || err.message || String(err));
  process.exit(1);
});
