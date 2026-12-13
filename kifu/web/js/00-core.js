// ---- Core State, Utilities, Timezone, Theme, Toast & Clipboard ----
let DATA = /*__KIFU_DATA__*/null;
const LIVE = !DATA;

const $ = s => document.querySelector(s);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const days = (a, b) => Math.max(0, Math.round((new Date(b) - new Date(a)) / 864e5));
const MINOR = new Set(["question", "chore", "personal"]);
const SAFE_STATUS = new Set(["shipped", "started", "proposed", "parked", "dropped", "answered"]);
const safeStatus = s => (SAFE_STATUS.has(s) ? s : "proposed");

const LABELS = {
  shipped: "已交付", started: "已开始", proposed: "已提出", parked: "暂缓", dropped: "已放弃", answered: "已回答",
  done: "已完成", dismissed: "已忽略", quiet: "已沉寂", open: "待继续",
  "go on": "继续确认", "answered later": "稍后回答", "switched topic": "切换话题", "session ended": "会话结束",
  pull: "仅同步", scan: "扫描", embed: "向量化", analyze: "分析", link: "重新汇总", run: "同步并分析", sync_link: "同步并汇总",
  running: "运行中", failed: "失败", queued: "等待中", skipped: "已跳过", cancelled: "已取消", cancelling: "正在取消",
  linked: "已汇总", pending_link: "待汇总", pending_analyze: "待提炼", pending_embed: "待向量化",
  no_threads: "已提炼·无线索", refused: "已拒答", archived: "已归档",
  "shipped or done": "已交付 / 完成", "dropped or dismissed": "已放弃 / 忽略",
  "parked or gone quiet": "暂缓 / 沉寂", "still open": "仍待继续",
};
const label = v => esc(LABELS[v] || v);

// Unified client-side application state container
const S = {
  authRequired: false,
  healthInfo: null,
  jobPollTimer: null,
  tz: "",
  sessById: {},
  lineById: {},
  stats: {},
  projects: new Set(),
  archivedProjects: new Set(),
  otherAreas: new Set(),
  projectsList: [],
  habits: {},
  view: "aji",
  sessionStage: "",
  density: (() => { try { return localStorage.getItem("kifu-density") || "compact"; } catch (e) { return "compact"; } })(),
  drawerMode: null,
  drawerAnchor: null,
  drawerSessionId: null,
  drawerJobId: null,
  drawerReturnFocus: null,
  activeJobId: null,
  activeJobData: null,
  currentIdeaOrder: [],
  appWired: false,
  jobsWired: false,
  followJob: () => {},
  startJobKind: async () => {},
  tlZoom: 1,
  tlLastTrackW: 0,
  tlSuppressClick: false,
  habitsTab: "overview",
  settingsTab: "general",
  lineSpecs: {},
  lineId: 0,
  modalResolver: null,
  modalOnClose: null,
  modalReturnFocus: null,
};

// ---- Configured Timezone Formatters (e.g. Asia/Shanghai) ----
function setTimezone(tz) {
  S.tz = "";
  if (!tz) return;
  try {
    new Intl.DateTimeFormat("zh-CN", {timeZone: tz}).format(new Date());
    S.tz = tz;
  } catch (e) {}
}
const tzOpts = opts => (S.tz ? {...opts, timeZone: S.tz} : opts);
const fmt = ts => ts ? new Date(ts).toLocaleDateString("zh-CN", tzOpts({month: "short", day: "numeric"})) : "";
const fmtTime = ts => ts ? new Date(ts).toLocaleTimeString("zh-CN", tzOpts({hour: "2-digit", minute: "2-digit", hour12: false})) : "";
const fmtDay = ts => ts ? new Date(ts).toLocaleDateString("zh-CN", tzOpts({weekday: "short", month: "long", day: "numeric"})) : "";
const fmtDateTime = ts => {
  if (!ts) return "";
  const d = new Date(ts);
  const parts = Object.fromEntries(new Intl.DateTimeFormat("zh-CN", tzOpts({
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
  })).formatToParts(d).map(p => [p.type, p.value]));
  return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}`;
};

// ---- Theme ----
function currentTheme() {
  return document.documentElement.getAttribute("data-theme") || "auto";
}
function applyTheme(t) {
  const val = (t === "light" || t === "dark") ? t : "auto";
  if (val === "auto") document.documentElement.removeAttribute("data-theme");
  else document.documentElement.setAttribute("data-theme", val);
  try { localStorage.setItem("kifu-theme", val); } catch (e) {}
}
applyTheme((() => { try { return localStorage.getItem("kifu-theme") || "auto"; } catch (e) { return "auto"; } })());

// ---- Toast ----
function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = "toast" + (kind ? ` is-${kind}` : "");
  el.textContent = msg;
  $("#toast-stack").appendChild(el);
  setTimeout(() => { el.classList.add("is-leaving"); setTimeout(() => el.remove(), 220); }, 2600);
}

// ---- Clipboard (HTTPS + LAN HTTP fallback) ----
async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.className = "sr-copy-buffer";
  document.body.appendChild(ta);
  ta.select();
  try {
    if (!document.execCommand("copy")) throw new Error("copy blocked");
  } finally {
    ta.remove();
  }
}

// ---- Focus Trap Helper for Dialogs & Drawers ----
const FOCUSABLE_SEL = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
function trapFocusIn(container, e) {
  if (e.key !== "Tab" || !container) return;
  const list = [...container.querySelectorAll(FOCUSABLE_SEL)].filter(el => !el.hidden && el.offsetParent !== null);
  if (!list.length) return;
  const first = list[0], last = list[list.length - 1];
  if (e.shiftKey && document.activeElement === first) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && document.activeElement === last) {
    e.preventDefault();
    first.focus();
  }
}
