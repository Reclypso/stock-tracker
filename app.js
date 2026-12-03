// Stock Bot leads feed.
// Polls picks, prices and stopped-out leads every 60s. On *.github.io, fetch
// raw.githubusercontent.com first so the GitHub Pages CDN cannot serve a stale
// copy. Sort survives those refreshes (and reloads, via localStorage). Renders
// are keyed DOM patches, so a poll only animates what changed: open "why"
// sections, expanded cards, focus, scroll and running animations are left alone.
// Lead cards start collapsed; the summary is a button (aria-expanded).

import {
  EASE, canAnimate, reducedMotion, finePointer, shown, morphHtml, countUp, roll,
  addTransient, burst, installSpotlight, installMagnetic, installRipple, captureRects, flip,
} from "./fx.js";
import { startBackground } from "./bg.js";

export const OWNER = "Reclypso";
export const REPO = "stock-tracker";
export const BRANCH = "main";
// Optional one-click delete via worker/ (Cloudflare Worker). Empty = GitHub issue flow.
export const DELETE_ENDPOINT = "";
export const POLL_MS = 60 * 1000;
export const FAST_POLL_MS = 5 * 1000;
export const STALE_MS = 24 * 60 * 60 * 1000;
export const PENDING_DELETE_MS = 15 * 60 * 1000;
// Same id shape scripts/pick.mjs makes and the delete-pick workflow accepts.
export const ID_RE = /^\d{4}-\d{2}-\d{2}-[A-Z][A-Z0-9.-]{0,14}(?:-\d{1,3})?$/;

const SORTS = [
  ["newest", "Newest"],
  ["oldest", "Oldest"],
  ["best", "Most up since called"],
  ["worst", "Most down since called"],
  ["ticker", "Ticker A–Z"],
  ["grade", "Grade"],
];
const SORT_VALUES = new Set(SORTS.map(([value]) => value));
const GRADE_CLASS = { A: "g-a", B: "g-b", C: "g-c", Lottery: "g-lot" };
const GRADE_RANK = { A: 0, B: 1, C: 2, Lottery: 3 };

const state = {
  sort: "newest",
  filter: "all",
  tab: "leads",
  openKeys: new Set(),
  expandedKeys: new Set(),
  picks: [],
  stopped: [],
  pricesDoc: { updated: null, prices: {} },
  picksText: null,
  pricesText: null,
  stoppedText: null,
  daytrades: null,
  daytradesText: null,
  daytradesError: null,
  daytradesLoaded: false,
  checkedAt: null,
  error: null,
  loading: true,
  loaded: false,
  pending: new Map(),
  demoDeleted: new Set(),
};

let polling = false;

export function num(value) {
  if (value == null || value === "") return null;
  const n = typeof value === "number" ? value : Number(value);
  return Number.isFinite(n) ? n : null;
}

export function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function safeHttpUrl(value) {
  if (typeof value !== "string") return null;
  try {
    const url = new URL(value.trim());
    if (url.protocol !== "http:" && url.protocol !== "https:") return null;
    if (!url.hostname) return null;
    return url.href;
  } catch {
    return null;
  }
}

export function isGithubPages(hostname) {
  return typeof hostname === "string" && hostname.endsWith("github.io");
}

export function isLocalDemo(loc) {
  if (!loc) return false;
  const host = loc.hostname || "";
  const local = host === "localhost" || host === "127.0.0.1" || host === "[::1]" || host === "::1";
  if (!local) return false;
  const params = new URLSearchParams(loc.search || "");
  return params.get("demo") === "1";
}

async function fetchText(fetchImpl, url) {
  const res = await fetchImpl(url, { cache: "no-store" });
  if (!res || !res.ok) {
    throw new Error(`${url} (${res ? res.status : "no-response"})`);
  }
  const text = await res.text();
  JSON.parse(text);
  return text;
}

export async function loadDataFiles(fetchImpl, loc, now = Date.now()) {
  const demo = isLocalDemo(loc);
  async function loadOne(file) {
    if (demo) return fetchText(fetchImpl, `./demo/${file}?t=${now}`);
    const relative = `./data/${file}?t=${now}`;
    if (isGithubPages(loc.hostname)) {
      const raw = `https://raw.githubusercontent.com/${OWNER}/${REPO}/${BRANCH}/data/${file}?t=${now}`;
      try {
        return await fetchText(fetchImpl, raw);
      } catch {
        return fetchText(fetchImpl, relative);
      }
    }
    return fetchText(fetchImpl, relative);
  }
  const [picksText, pricesText, stoppedText] = await Promise.all([
    loadOne("picks.json"),
    loadOne("prices.json"),
    loadOne("stopped.json").catch(() => '{"stopped":[]}'),
  ]);
  return { picksText, pricesText, stoppedText };
}

export const DAYTRADE_FILE = "daytrades.json";

export const DAYTRADE_RULES = "BUZZ-S1 is retired. This tab is a paper log, not a live shorting book, and it is kept off the main Leads feed. No new short entries. Any names still marked open are paper-only and will be covered by 12:55 PM PT (15:55 ET), or earlier if the 15% disaster buy-stop was hit. The closed-trade log is kept. Buy-only day trades — normal buy-then-sell, no options, held under 12 hours — will replace this book if a setup clears the research bar. The retired short rules (top gap-ups, S1v sizing) are not a recommendation to short; that backtest needed margin of at least $2,000, locates and borrow fees were not included, max drawdown was about 48%, and 2023 lost money.";

export const DAYTRADE_RISKS = [
  "BUZZ-S1 is retired. Shorts shown here are paper-only; do not place new short trades from this tab.",
  "Buy-only day-trade setups are being researched and are not live yet.",
  "The retired short backtest needed a margin account of at least $2,000; locates and borrow fees were not included.",
  "Out-of-sample max drawdown on the retired short book was about 48%.",
  "2023 lost money on that short book.",
];

export const DAYTRADE_BONUS = "Bonus overlay only (not the daily book, ~14 trades/year): on last-trading-day and late-month pension-rebalancing sessions, the month-end SPY open-to-close rules may apply (buy SH when stocks beat Treasuries month-to-date; buy SPY when the 60/40 mix is badly underweight equities). Do not mix those shares with this short basket. Check SPY, TLT, and IEF closes the evening before.";

export function tabFromHash(hash = "") {
  const h = String(hash || "").replace(/^#\/?/, "").split(/[?#]/)[0].trim().toLowerCase();
  if (h === "day-trades" || h === "daytrades" || h === "day_trades") return "day-trades";
  return "leads";
}

export function emptyDaytrades() {
  return {
    updated: null,
    sessionDate: null,
    mode: null,
    strategy: "BUZZ-S1",
    sizing: {
      id: "BUZZ-S1v",
      label: "S1v vol-sizing (recommended)",
      regime: null,
      multiplier: null,
      detail: "",
    },
    bonus: { active: false, title: "Month-end SPY overlay", note: DAYTRADE_BONUS },
    rules: DAYTRADE_RULES,
    risks: DAYTRADE_RISKS,
    open: [],
    closed: [],
    runningNetPct: 0,
    runningNetSizeWpct: 0,
    closedCount: 0,
  };
}

export function parseDaytrades(text) {
  if (!text) return emptyDaytrades();
  let doc;
  try {
    doc = JSON.parse(text);
  } catch {
    return emptyDaytrades();
  }
  if (!doc || typeof doc !== "object") return emptyDaytrades();
  const base = emptyDaytrades();
  return {
    ...base,
    ...doc,
    open: Array.isArray(doc.open) ? doc.open.filter((row) => row && typeof row === "object") : [],
    closed: Array.isArray(doc.closed) ? doc.closed.filter((row) => row && typeof row === "object") : [],
    sizing: { ...base.sizing, ...(doc.sizing && typeof doc.sizing === "object" ? doc.sizing : {}) },
    bonus: { ...base.bonus, ...(doc.bonus && typeof doc.bonus === "object" ? doc.bonus : {}) },
    rules: DAYTRADE_RULES,
    risks: DAYTRADE_RISKS,
  };
}

export async function loadDaytradeFile(fetchImpl, loc, now = Date.now()) {
  const demo = isLocalDemo(loc);
  async function loadOne(file) {
    if (demo) return fetchText(fetchImpl, `./demo/${file}?t=${now}`);
    const relative = `./data/${file}?t=${now}`;
    if (isGithubPages(loc && loc.hostname)) {
      const raw = `https://raw.githubusercontent.com/${OWNER}/${REPO}/${BRANCH}/data/${file}?t=${now}`;
      try {
        return await fetchText(fetchImpl, raw);
      } catch {
        return fetchText(fetchImpl, relative);
      }
    }
    return fetchText(fetchImpl, relative);
  }
  try {
    return await loadOne(DAYTRADE_FILE);
  } catch {
    return null;
  }
}

export function formatFracPct(value, digits = 2) {
  const n = num(value);
  if (n == null) return "—";
  return formatPct(n * 100, digits);
}

function toneClass(value) {
  const n = num(value);
  if (n == null || n === 0) return "flat";
  return n > 0 ? "up" : "down";
}

function renderDaytradeCard(row) {
  const ticker = escapeHtml(String(row.ticker || "").toUpperCase());
  const gap = formatFracPct(row.gapPct, 2);
  const entry = formatPrice(row.entry);
  const stop = formatPrice(row.stop);
  const last = formatPrice(row.last);
  const pnl = formatFracPct(row.pnlPct, 2);
  const size = row.sizeMult == null ? "—" : Number(row.sizeMult).toFixed(2) + "×";
  return `<article class="dt-card" data-key="dt-${ticker}" data-flip="dt-${ticker}">
    <div class="dt-card-head">
      <span class="dt-ticker">${ticker}</span>
      <span class="dt-side">Short</span>
    </div>
    <div class="dt-grid">
      <div><span class="k">Gap</span><span class="v">${escapeHtml(gap)}</span></div>
      <div><span class="k">Entry at open</span><span class="v">${escapeHtml(entry)}</span></div>
      <div><span class="k">15% stop</span><span class="v">${escapeHtml(stop)}</span></div>
      <div><span class="k">Cover by</span><span class="v">${escapeHtml(row.coverBy || "12:55 PM PT / 15:55 ET")}</span></div>
      <div><span class="k">Last</span><span class="v">${escapeHtml(last)}</span></div>
      <div><span class="k">Live P/L</span><span class="v ${toneClass(row.pnlPct)}">${escapeHtml(pnl)}</span></div>
      <div><span class="k">S1v size</span><span class="v">${escapeHtml(size)}</span></div>
    </div>
  </article>`;
}

export const DAYCALLS_FILE = "daycalls.json";

export const DAYCALLS_RULES = "Buy-only catalyst calls, researched each morning and refreshed midday. Normal buy-then-sell shares, ETFs, or ADRs: no shorting, options, or inverse ETFs. Each call lists the catalyst with source links, an entry zone, a 3-10%+ target, a stop, and a 1-3 trading-day time stop (sold at the 12:55 PM PT / 15:55 ET close of the last day). Grades: A = strongest confluence of catalyst, volume, and chart; B = good setup with a normal risk; Lottery = high-variance momentum with small size. Paper fills use the quote at each check, so real fills can differ. Not financial advice.";

export const DAYCALLS_RISKS = [
  "These are discretionary research calls, not a tested algorithm. Win rate is unproven until the closed log grows.",
  "Stops are not guaranteed: names can gap through them overnight, and thin or penny names can slip a lot.",
  "Account is under $5,000: size from the suggested % per grade, never all-in. Lottery calls are lottery tickets.",
  "Paper fills are the quote seen at each check; real fills and misses will differ.",
  "No shorts, options, or inverse ETFs, ever.",
];

export function emptyDaycalls() {
  return {
    updated: null,
    sessionDate: null,
    mode: null,
    rules: DAYCALLS_RULES,
    risks: DAYCALLS_RISKS,
    overlay: { id: "DOWN-OPEN", title: "Down-open overlay", active: false, spyGapPct: null, sessionDate: null, status: null, detail: "", note: "" },
    open: [],
    closed: [],
    stats: { closedCount: 0, noFillCount: 0, winRatePct: null, avgPnlPct: null, byGrade: {} },
  };
}

export function parseDaycalls(text) {
  if (!text) return emptyDaycalls();
  let doc;
  try {
    doc = JSON.parse(text);
  } catch {
    return emptyDaycalls();
  }
  if (!doc || typeof doc !== "object") return emptyDaycalls();
  const base = emptyDaycalls();
  const rows = (value) => (Array.isArray(value) ? value.filter((row) => row && typeof row === "object") : []);
  return {
    ...base,
    ...doc,
    open: rows(doc.open),
    closed: rows(doc.closed),
    overlay: { ...base.overlay, ...(doc.overlay && typeof doc.overlay === "object" ? doc.overlay : {}) },
    stats: { ...base.stats, ...(doc.stats && typeof doc.stats === "object" ? doc.stats : {}) },
    rules: DAYCALLS_RULES,
    risks: DAYCALLS_RISKS,
  };
}

async function loadBookFile(file, fetchImpl, loc, now) {
  const demo = isLocalDemo(loc);
  const relative = `./data/${file}?t=${now}`;
  if (demo) return fetchText(fetchImpl, `./demo/${file}?t=${now}`);
  if (isGithubPages(loc && loc.hostname)) {
    const raw = `https://raw.githubusercontent.com/${OWNER}/${REPO}/${BRANCH}/data/${file}?t=${now}`;
    try {
      return await fetchText(fetchImpl, raw);
    } catch {
      return fetchText(fetchImpl, relative);
    }
  }
  return fetchText(fetchImpl, relative);
}

export async function loadDaycallsFile(fetchImpl, loc, now = Date.now()) {
  try {
    return await loadBookFile(DAYCALLS_FILE, fetchImpl, loc, now);
  } catch {
    return null;
  }
}

const CALL_GRADE = { A: "a", B: "b", Lottery: "lot" };
const EXIT_LABEL = { target: "Target hit", stop: "Stopped", time: "Time stop", "no-fill": "Never filled", invalidated: "Invalidated" };

function safeUrl(url) {
  const s = String(url || "").trim();
  return /^https:\/\//i.test(s) ? s : null;
}

function formatShortDay(isoDate) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate || "");
  if (!match) return "—";
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return `${months[Number(match[2]) - 1]} ${Number(match[3])}`;
}

function entryText(row) {
  const lo = num(row.entryLow);
  const hi = num(row.entryHigh);
  if (row.entryType === "breakout") return `Buy on break above ${formatPrice(hi)}`;
  if (lo != null && hi != null && lo !== hi) return `${formatPrice(lo)} – ${formatPrice(hi)}`;
  return formatPrice(hi ?? lo);
}

function relPct(from, to) {
  const a = num(from);
  const b = num(to);
  if (a == null || b == null || a === 0) return null;
  return b / a - 1;
}

export function renderCallCard(row) {
  const ticker = escapeHtml(String(row.ticker || "").toUpperCase());
  const grade = CALL_GRADE[row.grade] ? row.grade : "B";
  const filled = row.status === "open";
  const mid = ((num(row.entryLow) ?? 0) + (num(row.entryHigh) ?? 0)) / 2 || null;
  const base = filled ? num(row.entry) : mid;
  const tgtPct = relPct(base, row.target);
  const stopPct = relPct(base, row.stop);
  const stateChip = filled
    ? `<span class="dt-chip in">In trade · sell by ${escapeHtml(formatShortDay(row.timeStopDate))}</span>`
    : `<span class="dt-chip wait">Waiting for entry · valid through ${escapeHtml(formatShortDay(row.validThrough))}</span>`;
  const tags = (Array.isArray(row.tags) ? row.tags : []).slice(0, 6)
    .map((t) => `<span class="dt-tag${t === "down-open-overlay" ? " ov" : ""}">${escapeHtml(String(t))}</span>`).join("");
  const sources = (Array.isArray(row.sources) ? row.sources : []).map((s) => {
    const url = safeUrl(s && s.url);
    if (!url) return "";
    return `<a class="dt-src" href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(String((s && s.title) || url))}</a>`;
  }).join("");
  const last = num(row.last);
  const stop = num(row.stop);
  const target = num(row.target);
  let bar = "";
  if (last != null && stop != null && target != null && target > stop) {
    const p = Math.max(0, Math.min(1, (last - stop) / (target - stop)));
    const e = base != null ? Math.max(0, Math.min(1, (base - stop) / (target - stop))) : 0;
    bar = `<div class="dt-bar" role="img" aria-label="Price between stop and target"><span class="dt-bar-fill" style="width:${(p * 100).toFixed(1)}%"></span><span class="dt-bar-entry" style="left:${(e * 100).toFixed(1)}%"></span><span class="dt-bar-last" style="left:${(p * 100).toFixed(1)}%"></span><span class="dt-bar-l">Stop ${escapeHtml(formatPrice(stop))}</span><span class="dt-bar-r">Target ${escapeHtml(formatPrice(target))}</span></div>`;
  }
  const size = row.sizeHintPct == null ? "—" : `~${Math.round(Number(row.sizeHintPct) * 100)}% of account`;
  return `<article class="dt-card call grade-${CALL_GRADE[grade]}" data-key="call-${escapeHtml(String(row.id || ticker))}" data-flip="call-${escapeHtml(String(row.id || ticker))}">
    <div class="dt-card-head">
      <span class="dt-ticker">${ticker}</span>
      <span class="dt-name">${escapeHtml(row.name || "")}</span>
      <span class="dt-grade dg-${CALL_GRADE[grade]}" title="Grade">${escapeHtml(grade)}</span>
    </div>
    <div class="dt-chips">${stateChip}${tags}</div>
    <p class="dt-catalyst"><strong>Catalyst:</strong> ${escapeHtml(row.catalyst || "")}</p>
    <p class="dt-thesis">${escapeHtml(row.thesis || "")}</p>
    ${sources ? `<p class="dt-srcs"><span class="k">Sources</span>${sources}</p>` : ""}
    <div class="dt-grid">
      <div><span class="k">${filled ? "Filled at" : "Entry"}</span><span class="v">${escapeHtml(filled ? formatPrice(row.entry) : entryText(row))}</span></div>
      <div><span class="k">Target</span><span class="v up">${escapeHtml(formatPrice(row.target))}${tgtPct != null ? ` <small>${escapeHtml(formatPct(tgtPct * 100, 1))}</small>` : ""}</span></div>
      <div><span class="k">Stop</span><span class="v down">${escapeHtml(formatPrice(row.stop))}${stopPct != null ? ` <small>${escapeHtml(formatPct(stopPct * 100, 1))}</small>` : ""}</span></div>
      <div><span class="k">Max hold</span><span class="v">${escapeHtml(String(row.maxHoldDays || "—"))} trading day${Number(row.maxHoldDays) === 1 ? "" : "s"}</span></div>
      <div><span class="k">Last</span><span class="v">${escapeHtml(formatPrice(row.last))}</span></div>
      <div><span class="k">${filled ? "Paper P/L" : "Size"}</span><span class="v ${filled ? toneClass(row.pnlPct) : ""}">${escapeHtml(filled ? formatFracPct(row.pnlPct, 2) : size)}</span></div>
    </div>
    ${bar}
    ${row.risk ? `<p class="dt-risk"><span class="k">Risk</span> ${escapeHtml(row.risk)}</p>` : ""}
  </article>`;
}

function winText(stats) {
  return stats && stats.winRatePct != null ? `${Math.round(stats.winRatePct * 1000) / 10}%` : "—";
}

export function renderCallsBoard(model) {
  const calls = model?.daycalls && typeof model.daycalls === "object" ? { ...emptyDaycalls(), ...model.daycalls } : emptyDaycalls();
  const stats = { ...emptyDaycalls().stats, ...(calls.stats || {}) };
  const openRows = Array.isArray(calls.open) ? calls.open : [];
  const inTrade = openRows.filter((r) => r.status === "open").length;
  const waiting = openRows.length - inTrade;
  const closedRows = Array.isArray(calls.closed) ? [...calls.closed].reverse() : [];
  const filledRows = closedRows.filter((r) => num(r.pnlPct) != null);
  const noFillRows = closedRows.filter((r) => num(r.pnlPct) == null);
  const order = { A: 0, B: 1, Lottery: 2 };
  const sorted = [...openRows].sort((a, b) =>
    (a.status === "open" ? 0 : 1) - (b.status === "open" ? 0 : 1) || (order[a.grade] ?? 3) - (order[b.grade] ?? 3));

  const strip = `<section class="dt-strip dt-strip-calls" data-key="calls-strip">
    <div class="dt-stat"><dt>Live calls</dt><dd class="mono">${openRows.length}<small> ${inTrade} in · ${waiting} waiting</small></dd></div>
    <div class="dt-stat"><dt>Win rate</dt><dd class="mono">${escapeHtml(winText(stats))}<small> ${stats.closedCount || 0} closed</small></dd></div>
    <div class="dt-stat"><dt>Avg P/L per call</dt><dd class="mono ${toneClass(stats.avgPnlPct)}">${escapeHtml(formatFracPct(stats.avgPnlPct, 2))}</dd></div>
    <div class="dt-stat"><dt>Holds</dt><dd class="mono">1–3 days</dd></div>
  </section>`;

  const ov = calls.overlay || {};
  const ovBox = `<aside class="dt-bonus dt-overlay${ov.active ? " is-active" : ""}" data-key="calls-overlay">
    <h2>${escapeHtml(ov.title || "Down-open overlay")}</h2>
    <span class="dt-bonus-flag">${ov.active ? `Fired ${escapeHtml(formatShortDay(ov.sessionDate))}${ov.spyGapPct != null ? ` · SPY ${escapeHtml(formatFracPct(ov.spyGapPct, 2))} at the open` : ""}` : "Extra signal · not firing"}</span>
    ${ov.detail ? `<p>${escapeHtml(ov.detail)}</p>` : ""}
    ${ov.note ? `<p class="dt-empty">${escapeHtml(ov.note)}</p>` : ""}
  </aside>`;

  const rulesBox = `<section class="dt-rules" data-key="calls-rules">
    <h2>How the calls work</h2>
    <p>${escapeHtml(DAYCALLS_RULES)}</p>
    <ul class="dt-risks">${DAYCALLS_RISKS.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>
  </section>`;

  const openBody = sorted.length
    ? `<div class="dt-cards">${sorted.map(renderCallCard).join("")}</div>`
    : `<p class="dt-empty">No live calls right now. New catalyst calls are posted before the open (about 6 AM PT) and refreshed around 10 AM PT.</p>`;

  const byGrade = stats.byGrade && typeof stats.byGrade === "object" ? stats.byGrade : {};
  const gradeLine = ["A", "B", "Lottery"].filter((g) => byGrade[g])
    .map((g) => `${g}: ${winText(byGrade[g])} win · ${formatFracPct(byGrade[g].avgPnlPct, 2)} avg (${byGrade[g].n})`).join(" · ");
  const closedBody = filledRows.length || noFillRows.length
    ? `<div class="dt-score">
        <div class="dt-stat"><dt>Win rate</dt><dd class="mono">${escapeHtml(winText(stats))}</dd></div>
        <div class="dt-stat"><dt>Avg % P/L</dt><dd class="mono ${toneClass(stats.avgPnlPct)}">${escapeHtml(formatFracPct(stats.avgPnlPct, 2))}</dd></div>
        <div class="dt-stat"><dt>Avg win / loss</dt><dd class="mono">${escapeHtml(formatFracPct(stats.avgWinPct, 1))} / ${escapeHtml(formatFracPct(stats.avgLossPct, 1))}</dd></div>
        <div class="dt-stat"><dt>Never filled</dt><dd class="mono">${stats.noFillCount || 0}</dd></div>
      </div>
      ${gradeLine ? `<p class="dt-net">${escapeHtml(gradeLine)}</p>` : ""}
      ${filledRows.length ? `<div class="dt-table-wrap"><table class="dt-table">
        <thead><tr><th>Called</th><th>Ticker</th><th>Grade</th><th>Entry</th><th>Exit</th><th>How</th><th>Days</th><th>P/L</th></tr></thead>
        <tbody>${filledRows.map((row) => `<tr>
          <td>${escapeHtml(formatShortDay(row.calledSession))}</td>
          <td class="ticker">${escapeHtml(String(row.ticker || "").toUpperCase())}</td>
          <td>${escapeHtml(row.grade || "")}</td>
          <td>${escapeHtml(formatPrice(row.entry))}</td>
          <td>${escapeHtml(formatPrice(row.exit ?? row.last))}</td>
          <td>${escapeHtml(EXIT_LABEL[row.exitReason] || row.exitReason || "")}</td>
          <td>${escapeHtml(String(row.daysHeld ?? "—"))}</td>
          <td class="${toneClass(row.pnlPct)}">${escapeHtml(formatFracPct(row.pnlPct, 2))}</td>
        </tr>`).join("")}</tbody>
      </table></div>` : `<p class="dt-empty">No filled calls have closed yet.</p>`}
      ${noFillRows.length ? `<p class="dt-empty">Never triggered (not counted): ${noFillRows.map((r) => escapeHtml(String(r.ticker || "").toUpperCase())).join(", ")}.</p>` : ""}`
    : `<p class="dt-empty">No closed calls yet. Calls close on the target, the stop, or the time stop, and log here with win rate and average % P/L.</p>`;

  return `${strip}
    <section class="dt-open dt-calls-open" data-key="calls-open">
      <h2>Open calls <span class="count">${openRows.length}</span></h2>
      ${openBody}
    </section>
    ${ovBox}
    <section class="dt-closed dt-calls-closed" data-key="calls-closed">
      <h2>Closed calls <span class="count">${filledRows.length}</span></h2>
      ${closedBody}
    </section>
    ${rulesBox}`;
}

export function renderBuzzArchive(model) {
  const doc = model?.daytrades && typeof model.daytrades === "object"
    ? { ...emptyDaytrades(), ...model.daytrades, open: model.daytrades.open || [], closed: model.daytrades.closed || [], sizing: { ...emptyDaytrades().sizing, ...(model.daytrades.sizing || {}) }, bonus: { ...emptyDaytrades().bonus, ...(model.daytrades.bonus || {}) } }
    : emptyDaytrades();
  const loaded = model?.daytradesLoaded !== false && (model?.loaded || model?.daytradesLoaded);
  if (!loaded && model?.loading) {
    return `<p class="loading">Loading day trades…</p>`;
  }
  if (!loaded && model?.daytradesError) {
    return `<section class="empty error" data-key="dt-error"><div class="err-mark" aria-hidden="true">!</div><h2 class="empty-title">Day trades could not be loaded.</h2><p class="empty-text">Retrying automatically. The Leads feed is unaffected.</p></section>`;
  }

  const sizing = doc.sizing || {};
  const regime = sizing.regime ? String(sizing.regime) : "—";
  const mult = sizing.multiplier == null ? "—" : Number(sizing.multiplier).toFixed(2) + "×";
  const session = doc.sessionDate ? formatDay(doc.sessionDate) : "—";
  const running = formatFracPct(doc.runningNetPct, 2);
  const sizedNet = formatFracPct(doc.runningNetSizeWpct, 2);
  const openRows = Array.isArray(doc.open) ? doc.open : [];
  const closedRows = Array.isArray(doc.closed) ? [...doc.closed].reverse() : [];
  const rules = DAYTRADE_RULES;
  const risks = DAYTRADE_RISKS;
  const bonus = doc.bonus || { note: DAYTRADE_BONUS };
  const bonusNote = bonus.note || DAYTRADE_BONUS;
  const bonusActive = !!bonus.active;
  const bonusFlag = bonusActive
    ? `<span class="dt-bonus-flag">This window is active${bonus.window ? ` — ${escapeHtml(bonus.window)}` : ""}</span>`
    : `<span class="dt-bonus-flag">Bonus overlay</span>`;

  const strip = `<section class="dt-strip" data-key="dt-strip">
    <div class="dt-stat"><dt>Session</dt><dd class="mono">${escapeHtml(session)}</dd></div>
    <div class="dt-stat"><dt>Open shorts</dt><dd class="mono">${openRows.length}</dd></div>
    <div class="dt-stat"><dt>Running net</dt><dd class="mono ${toneClass(doc.runningNetPct)}">${escapeHtml(running)}</dd></div>
    <div class="dt-stat"><dt>S1v sizing</dt><dd class="mono">${escapeHtml(regime)} · ${escapeHtml(mult)}</dd></div>
  </section>`;

  const rulesBox = `<section class="dt-rules" data-key="dt-rules">
    <h2>Rules</h2>
    <p>${escapeHtml(rules)}</p>
    <ul class="dt-risks">${risks.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>
    ${sizing.detail ? `<p class="dt-empty">${escapeHtml(sizing.detail)}</p>` : ""}
  </section>`;

  const bonusBox = `<aside class="dt-bonus${bonusActive ? " is-active" : ""}" data-key="dt-bonus">
    <h2>${escapeHtml(bonus.title || "Month-end SPY overlay")}</h2>
    ${bonusFlag}
    <p>${escapeHtml(bonusNote)}</p>
  </aside>`;

  const openBody = openRows.length
    ? `<div class="dt-cards">${openRows.map(renderDaytradeCard).join("")}</div>`
    : `<p class="dt-empty">No open paper shorts. The archive closed log is below.</p>`;

  const closedBody = closedRows.length
    ? `<p class="dt-net ${toneClass(doc.runningNetPct)}">Running net ${escapeHtml(running)} equal-weight · ${escapeHtml(sizedNet)} S1v-weighted</p>
      <div class="dt-table-wrap"><table class="dt-table">
        <thead><tr><th>Date</th><th>Ticker</th><th>Gap</th><th>Entry</th><th>Exit</th><th>Reason</th><th>P/L</th><th>Running net</th></tr></thead>
        <tbody>${closedRows.map((row) => `<tr>
          <td>${escapeHtml(row.date || "")}</td>
          <td class="ticker">${escapeHtml(String(row.ticker || "").toUpperCase())}</td>
          <td>${escapeHtml(formatFracPct(row.gapPct, 2))}</td>
          <td>${escapeHtml(formatPrice(row.entry))}</td>
          <td>${escapeHtml(formatPrice(row.exit ?? row.last))}</td>
          <td>${escapeHtml(row.exitReason || "")}</td>
          <td class="${toneClass(row.pnlPct)}">${escapeHtml(formatFracPct(row.pnlPct, 2))}</td>
          <td class="${toneClass(row.runningNetPct)}">${escapeHtml(formatFracPct(row.runningNetPct, 2))}</td>
        </tr>`).join("")}</tbody>
      </table></div>`
    : `<p class="dt-empty">No closed day trades yet. Covers log here after 12:55 PM PT, or sooner on a stop.</p>`;

  const retired = `<aside class="dt-retired" data-key="dt-retired">
    <h2>Retired archive: BUZZ-S1 paper shorts</h2>
    <p>BUZZ-S1 is retired. Shorts here are paper-only: no new short entries, and nothing on this archive is a recommendation. Buy-only calls are the live section above. This closed log is kept as a record.</p>
  </aside>`;

  return `<section class="dt-archive" data-key="dt-archive">
    ${retired}${strip}${rulesBox}${bonusBox}
    <section class="dt-open" data-key="dt-open">
      <h2>Paper shorts still open <span class="count">${openRows.length}</span></h2>
      ${openBody}
    </section>
    <section class="dt-closed" data-key="dt-closed">
      <h2>Closed trades <span class="count">${closedRows.length}</span></h2>
      ${closedBody}
    </section>
  </section>`;
}

export function renderDayTradesBoard(model) {
  const loaded = model?.daytradesLoaded !== false && (model?.loaded || model?.daytradesLoaded);
  const callsLoaded = model?.daycallsLoaded || (model?.daycalls && model.daycalls.updated);
  if (!loaded && !callsLoaded && model?.loading) {
    return `<p class="loading">Loading day trades…</p>`;
  }
  const callsHtml = renderCallsBoard(model);
  const archive = loaded || model?.daytrades ? renderBuzzArchive(model) : "";
  return `<div class="dt-live" data-key="dt-live">${callsHtml}</div>
    <div class="dt-retired-wrap" data-key="dt-retired-wrap"><h2 class="dt-divider">Retired · BUZZ-S1 archive</h2>${archive}</div>`;
}

function applyDaytradeResult(result) {
  if (result && result.error) {
    if (!state.daytrades) state.daytrades = emptyDaytrades();
    state.daytradesError = "Couldn't refresh day trades.";
    return true;
  }
  const text = result && "text" in result ? result.text : result;
  const changed = text !== state.daytradesText;
  state.daytradesText = text;
  state.daytrades = text ? parseDaytrades(text) : emptyDaytrades();
  state.daytradesError = null;
  state.daytradesLoaded = true;
  return changed;
}

function applyDaycallsResult(result) {
  if (result && result.error) {
    if (!state.daycalls) state.daycalls = emptyDaycalls();
    state.daycallsError = "Couldn't refresh day-trade calls.";
    return true;
  }
  const text = result && "text" in result ? result.text : result;
  if (!text && state.daycallsText) return false; // keep the last good snapshot on a failed fetch
  const changed = text !== state.daycallsText;
  state.daycallsText = text;
  state.daycalls = text ? parseDaycalls(text) : emptyDaycalls();
  state.daycallsError = null;
  state.daycallsLoaded = true;
  return changed;
}

function applyTab(tab = state.tab) {
  const next = tab === "day-trades" ? "day-trades" : "leads";
  state.tab = next;
  const leads = document.getElementById("panel-leads");
  const days = document.getElementById("panel-day-trades");
  const tabLeads = document.getElementById("tab-leads");
  const tabDays = document.getElementById("tab-day-trades");
  if (leads) leads.hidden = next !== "leads";
  if (days) days.hidden = next !== "day-trades";
  if (tabLeads) {
    tabLeads.classList.toggle("is-active", next === "leads");
    tabLeads.setAttribute("aria-selected", next === "leads" ? "true" : "false");
  }
  if (tabDays) {
    tabDays.classList.toggle("is-active", next === "day-trades");
    tabDays.setAttribute("aria-selected", next === "day-trades" ? "true" : "false");
  }
  document.body?.classList.toggle("tab-day-trades", next === "day-trades");
  if (typeof document !== "undefined") {
    document.title = next === "day-trades" ? "Stock Bot Day Trades" : "Stock Bot Leads";
  }
}

export function todayPT(now = new Date()) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Los_Angeles",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(now);
  const get = (type) => parts.find((part) => part.type === type)?.value;
  return `${get("year")}-${get("month")}-${get("day")}`;
}

export function formatPT(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  const formatted = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Los_Angeles",
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
  }).format(date);
  return `${formatted} PT`;
}

export function formatDay(isoDate) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(isoDate || "");
  if (!match) return "—";
  const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  return `${months[Number(match[2]) - 1]} ${Number(match[3])}, ${match[1]}`;
}

export function formatPrice(value) {
  const n = num(value);
  if (n == null) return "—";
  const digits = Math.abs(n) >= 1 ? 2 : 4;
  return "$" + n.toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function formatPct(value, digits = 1) {
  const n = num(value);
  if (n == null) return "—";
  const sign = n > 0 ? "+" : "";
  return sign + n.toFixed(digits) + "%";
}

// Headline projections: "+55%" for big moves, "+7.5%" for small ones.
export function formatProjection(value) {
  const n = num(value);
  if (n == null) return "—";
  return formatPct(n, Math.abs(n) >= 10 ? 0 : 1);
}

export function formatDays(value) {
  if (value == null || !Number.isFinite(value)) return "—";
  const unit = Math.abs(value) === 1 ? "day" : "days";
  return `${value} ${unit}`;
}

export function formatAgo(days) {
  if (days == null || !Number.isFinite(days)) return "—";
  if (days <= 0) return "today";
  if (days === 1) return "yesterday";
  return `${days} days ago`;
}

export function daysHeld(pick, today) {
  const start = pick?.dateCalled;
  const end = pick?.status === "closed" && pick.exitDate ? pick.exitDate : today;
  const a = Date.parse(`${start}T00:00:00Z`);
  const b = Date.parse(`${end}T00:00:00Z`);
  if (!Number.isFinite(a) || !Number.isFinite(b)) return null;
  return Math.round((b - a) / 86400000);
}

export function targetBaseOf(pick) {
  const direct = num(pick?.targetBase);
  if (direct != null && direct > 0) return direct;
  const alias = num(pick?.target);
  if (alias != null && alias > 0) return alias;
  return null;
}

export function targetBullOf(pick) {
  const n = num(pick?.targetBull);
  return n != null && n > 0 ? n : null;
}

export function stopOf(pick) {
  const n = num(pick?.stop);
  return n != null && n > 0 ? n : null;
}

// Auto-sell: the limit-sell price to set at the broker. An explicit
// `autoSell` / `sellTarget` / `auto_sell` on the pick wins (a number, a numeric
// string, or an object with price / target / limit); otherwise it is the Base
// target. `fromBase` is true when the price is the Base target itself.
const AUTO_SELL_FIELDS = ["autoSell", "sellTarget", "auto_sell"];

function priceField(value) {
  if (typeof value === "number" || typeof value === "string") return num(value);
  if (value && typeof value === "object") return priceField(value.price ?? value.target ?? value.limit);
  return null;
}

export function autoSellOf(pick) {
  const base = targetBaseOf(pick);
  for (const field of AUTO_SELL_FIELDS) {
    const n = priceField(pick?.[field]);
    if (n != null && n > 0) {
      return { price: n, explicit: true, fromBase: base != null && Math.abs(n - base) < 1e-9 };
    }
  }
  return base != null ? { price: base, explicit: false, fromBase: true } : null;
}

// Plain-English names and one-line cues for every price level. One source for
// the cards, the range bar, the trade plan and the chips.
export const LEVELS = {
  stop: { name: "Stop Loss", short: "Stop loss", cue: "Exit to cut losses", more: "Not a profit target." },
  entry: { name: "Entry", short: "Entry", cue: "Price when Stock Bot called it" },
  now: { name: "Now", short: "Now", cue: "Latest delayed quote" },
  sell: { name: "Auto-Sell (Base)", short: "Auto-sell", cue: "Set limit sell here", more: "Main profit target." },
  base: { name: "Base", short: "Base", cue: "Original base-case target" },
  bull: { name: "Bull Stretch", short: "Bull stretch", cue: "Stretch upside if momentum runs", more: "Optional, beyond the auto-sell." },
};

export function autoSellName(sell) {
  return !sell || sell.fromBase ? LEVELS.sell.name : "Auto-Sell Target";
}

function cleanText(value) {
  return typeof value === "string" ? value.trim() : "";
}

// Optional per-case timeframes fall back to the shared `timeframe`.
export function baseTimeframeOf(pick) {
  return cleanText(pick?.baseTimeframe) || cleanText(pick?.timeframe) || null;
}

export function bullTimeframeOf(pick) {
  return cleanText(pick?.bullTimeframe) || cleanText(pick?.timeframe) || null;
}

// The "if X happens" condition behind the bull target, without a leading "if".
export function bullCaseOf(pick) {
  const text = cleanText(pick?.bullCase).replace(/^if\s+/i, "");
  return text || null;
}

// Horizon: "fast" (about a day to a few weeks) or "swing" (default, 3-12 months).
// Picks without the field are fast when the thesis starts with "Fast mover:".
const FAST_PREFIX = /^fast mover:\s*/i;

export function horizonOf(pick) {
  const raw = cleanText(pick?.horizon).toLowerCase();
  if (raw === "fast" || raw === "swing") return raw;
  if (raw) return "swing";
  return FAST_PREFIX.test(String(pick?.thesis ?? "").trimStart()) ? "fast" : "swing";
}

export function isFast(pick) {
  return horizonOf(pick) === "fast";
}

// Trade-type tags, parsed from a thesis prefix, then grade, then horizon.
const TRADE_TYPES = [
  { key: "trending", label: "Trending", re: /^trending:\s*/i },
  { key: "macro", label: "Macro", re: /^macro(?:\s*\([^)]*\))?:\s*/i },
  { key: "lottery", label: "Lottery", re: /^lottery:\s*/i },
  { key: "long", label: "Long-term", re: /^long[\s-]?term:\s*/i },
  { key: "medium", label: "Medium-term", re: /^medium[\s-]?term:\s*/i },
  { key: "fast", label: "Fast mover", re: /^fast movers?:\s*/i },
];

export function tradeTypeOf(pick) {
  const thesis = String(pick?.thesis ?? "").trimStart();
  for (const type of TRADE_TYPES) {
    if (type.re.test(thesis)) return type;
  }
  if (String(pick?.grade || "").toLowerCase() === "lottery") {
    return { key: "lottery", label: "Lottery" };
  }
  if (horizonOf(pick) === "fast") {
    return { key: "fast", label: "Fast mover" };
  }
  return { key: "swing", label: "Swing" };
}

// Type badges already name the setup, so drop the matching prefix from the thesis.
function displayThesis(pick) {
  let text = String(pick?.thesis ?? "").trimStart();
  for (const type of TRADE_TYPES) text = text.replace(type.re, "");
  return text;
}

export const FILTERS = [["all", "All"], ["swing", "Swing"], ["fast", "Fast movers"]];
const FILTER_VALUES = new Set(FILTERS.map(([value]) => value));

export function filterLeads(picks, filter) {
  if (filter === "fast") return picks.filter(isFast);
  if (filter === "swing") return picks.filter((pick) => !isFast(pick));
  return picks;
}

export function quoteFor(pick, pricesDoc) {
  if (!pick || pick.status === "closed") return null;
  const prices = pricesDoc?.prices;
  if (!prices) return null;
  const ticker = String(pick.ticker || "");
  const quote = prices[ticker] || prices[ticker.toUpperCase()];
  if (!quote || typeof quote !== "object") return null;
  const price = num(quote.price);
  if (price == null || price <= 0) return null;
  return quote;
}

export function markPrice(pick, pricesDoc) {
  if (pick?.status === "closed") {
    const exit = num(pick.exitPrice);
    return exit != null && exit > 0 ? exit : null;
  }
  const quote = quoteFor(pick, pricesDoc);
  return quote ? num(quote.price) : null;
}

// Move since the lead was called (context, not a P&L).
export function returnPct(pick, pricesDoc) {
  const entry = num(pick?.priceAtCall);
  const current = markPrice(pick, pricesDoc);
  if (entry == null || entry <= 0 || current == null) return null;
  return ((current - entry) / entry) * 100;
}

// ---- Trades that followed the levels: trims, blended result, exit label.

// Each recorded trim: fraction of the ORIGINAL position sold at a price.
export function trimSlices(pick) {
  const out = [];
  let used = 0;
  for (const part of Array.isArray(pick?.partials) ? pick.partials : []) {
    const fraction = num(part?.fraction);
    const price = num(part?.price);
    if (fraction == null || price == null || fraction <= 0 || fraction > 1 || price <= 0) continue;
    const f = Math.min(fraction, 1 - used);
    if (f <= 0) continue;
    used += f;
    const entry = num(pick?.priceAtCall);
    out.push({
      fraction: f,
      price,
      date: part?.date || null,
      returnPct: num(part?.returnPct) ?? (entry > 0 ? ((price - entry) / entry) * 100 : null),
    });
  }
  return out;
}

export function fractionText(f) {
  const n = num(f);
  if (n == null) return "—";
  const known = [[0.25, "¼"], [1 / 3, "⅓"], [0.5, "½"], [2 / 3, "⅔"], [0.75, "¾"]];
  for (const [value, text] of known) if (Math.abs(n - value) < 0.006) return text;
  return `${Math.round(n * 100)}%`;
}

// Whole-trade result vs the call price: trimmed slices at their trim prices
// plus the remainder at the final exit. Closed picks only.
export function resultPct(pick) {
  const stored = num(pick?.resultPct);
  if (stored != null) return stored;
  const entry = num(pick?.priceAtCall);
  const exit = num(pick?.exitPrice);
  if (entry == null || entry <= 0 || exit == null || exit <= 0) return null;
  const slices = trimSlices(pick);
  const sold = slices.reduce((a, t) => a + t.fraction, 0);
  const total = slices.reduce((a, t) => a + t.fraction * (t.price / entry - 1), 0) + (1 - sold) * (exit / entry - 1);
  return Math.round(total * 10000) / 100;
}

// Plain-words reason a trade ended, from the exit rule (actions.py / pick.mjs).
export function exitLabel(pick) {
  const rule = String(pick?.exitReason || "").split(":")[0].trim().toLowerCase();
  const trimmed = trimSlices(pick).length > 0;
  if (/thesis/.test(rule)) return "Thesis failed";
  if (/trail|30-week|50-day|breakeven/.test(rule)) return trimmed ? "Trimmed, then trailing stop" : "Trailing stop";
  if (/^stop|^-30%/.test(rule)) return trimmed ? "Trimmed, then stopped" : "Stopped out";
  if (/event resolved/.test(rule)) return "Event resolved";
  if (/session|time/.test(rule)) return "Time exit";
  if (/target/.test(rule)) return trimmed ? "Target hit / trimmed" : "Target hit";
  return trimmed ? "Trimmed, then closed" : "Closed";
}

// Every finished trade, newest exit first: closed picks in picks.json plus
// the stop-outs in stopped.json, shaped like closed picks.
export function completedTrades(picks, stopped) {
  const out = [];
  const seen = new Set();
  for (const pick of picks || []) {
    if (pick?.status !== "closed") continue;
    seen.add(pickKey(pick));
    out.push(pick);
  }
  for (const row of Array.isArray(stopped) ? stopped : []) {
    const base = row?.pick && typeof row.pick === "object" ? row.pick : null;
    if (!base || seen.has(pickKey(base))) continue;
    seen.add(pickKey(base));
    const stoppedResult = num(row.returnPct);
    out.push({
      ...base,
      status: "closed",
      exitPrice: num(base.exitPrice) ?? num(row.closePrice),
      exitDate: base.exitDate || row.stoppedDate || null,
      exitReason: base.exitReason || row.reason || "stop",
      resultPct: num(base.resultPct) ?? stoppedResult,
      fromStopped: true,
    });
  }
  out.sort((a, b) => String(b.exitDate || "").localeCompare(String(a.exitDate || "")) || cmpDate(b, a));
  return out;
}

export function completedSummary(trades) {
  const results = trades.map(resultPct).filter((n) => n != null);
  const wins = results.filter((n) => n > 0).length;
  const losses = results.filter((n) => n < 0).length;
  const avg = results.length ? results.reduce((a, b) => a + b, 0) / results.length : null;
  return { count: trades.length, wins, losses, flat: results.length - wins - losses, avg };
}

// Scorecard cutover: picks called on/after this day count (the Nov 27 sector-agnostic
// scan and data-source overhaul). Earlier calls are left out of the running total
// and the Completed trades list. Records stay in picks.json / stopped.json.
export const PERF_SINCE = "2026-11-27";

export function calledSince(trades, since = PERF_SINCE) {
  return (trades || []).filter((t) => String(t?.dateCalled || "") >= since);
}

// Running total if every finished trade (picks.json closed + stopped.json,
// trimmed slices blended) had been taken at equal size.
export function performanceSummary(trades, since = PERF_SINCE) {
  const results = calledSince(trades, since)
    .map(resultPct)
    .filter((n) => n != null);
  const total = results.reduce((a, b) => a + b, 0);
  return {
    count: results.length,
    wins: results.filter((n) => n > 0).length,
    losses: results.filter((n) => n < 0).length,
    total: results.length ? total : null,
    avg: results.length ? total / results.length : null,
  };
}

export function projectedPct(entry, target) {
  const base = num(entry);
  const goal = num(target);
  if (base == null || base <= 0 || goal == null || goal <= 0) return null;
  return ((goal - base) / base) * 100;
}

export function progressToBase(current, entry, target) {
  const price = num(current);
  const called = num(entry);
  const goal = num(target);
  if (price == null || called == null || goal == null || goal === called) return null;
  return ((price - called) / (goal - called)) * 100;
}

function cmpDate(a, b) {
  const byDay = String(a.dateCalled || "").localeCompare(String(b.dateCalled || ""));
  if (byDay) return byDay;
  return String(a.calledAt || "").localeCompare(String(b.calledAt || ""));
}

// Neutral feed facts only: counts, newest lead, quote coverage.
export function computeFeedStats(picks, pricesDoc) {
  const list = picks || [];
  const open = list.filter((pick) => pick.status === "open");
  const closed = list.filter((pick) => pick.status === "closed");
  const awaiting = open.filter((pick) => !quoteFor(pick, pricesDoc)).length;
  let newest = null;
  for (const pick of open) if (!newest || cmpDate(pick, newest) > 0) newest = pick;
  return {
    openCount: open.length,
    closedCount: closed.length,
    awaiting,
    newest,
    tickers: open.map((pick) => String(pick.ticker || "")),
  };
}

export function sortPicks(picks, pricesDoc, mode) {
  const list = (picks || []).slice();
  const cmpTicker = (a, b) => String(a.ticker || "").localeCompare(String(b.ticker || ""));
  list.sort((a, b) => {
    if (mode === "oldest") return cmpDate(a, b) || cmpTicker(a, b);
    if (mode === "ticker") return cmpTicker(a, b);
    if (mode === "grade") {
      const rank = (GRADE_RANK[a.grade] ?? 9) - (GRADE_RANK[b.grade] ?? 9);
      return rank || cmpTicker(a, b);
    }
    if (mode === "best" || mode === "worst") {
      const ra = returnPct(a, pricesDoc);
      const rb = returnPct(b, pricesDoc);
      if (ra == null && rb == null) return cmpTicker(a, b);
      if (ra == null) return 1;
      if (rb == null) return -1;
      const diff = mode === "best" ? rb - ra : ra - rb;
      return diff || cmpTicker(a, b);
    }
    return cmpDate(b, a) || cmpTicker(a, b);
  });
  return list;
}

export function nextSort(current, key) {
  if (key === "ticker") return "ticker";
  if (key === "grade") return "grade";
  if (key === "called") return current === "newest" ? "oldest" : "newest";
  if (key === "return") return current === "best" ? "worst" : "best";
  return SORT_VALUES.has(current) ? current : "newest";
}

function pctClass(value) {
  const n = num(value);
  if (n == null || n === 0) return "flat";
  return n > 0 ? "up" : "down";
}

// Card mood: bull / hit (gold), stop (red), near (amber, within 6% of the
// stop), up / down by the move since called, wait (no quote yet).
export function leadTone(pick, current) {
  if (current == null) return "wait";
  const bull = targetBullOf(pick);
  const base = autoSellOf(pick)?.price ?? null;
  const stop = stopOf(pick);
  if (bull != null && current >= bull) return "bull";
  if (base != null && current >= base) return "hit";
  if (stop != null && current <= stop) return "stop";
  if (stop != null && current <= stop * 1.06) return "near";
  const entry = num(pick.priceAtCall);
  if (entry == null || current === entry) return "flat";
  return current > entry ? "up" : "down";
}

export function statusMessage(model) {
  const now = model.now instanceof Date ? model.now.getTime() : Date.now();
  if (model.error) return model.error;
  if (!model.loaded) return "";
  const updated = model.pricesDoc?.updated;
  const open = (model.picks || []).some((pick) => pick.status === "open");
  if (!updated) return open ? "No prices yet." : "";
  const t = Date.parse(updated);
  if (Number.isFinite(t) && now - t > STALE_MS) return "Stale: prices are more than 1 day old.";
  return "";
}

export function dotMode(model) {
  const now = model.now instanceof Date ? model.now.getTime() : Date.now();
  if (model.error) return "bad";
  const updated = model.pricesDoc?.updated;
  const t = updated ? Date.parse(updated) : NaN;
  if (Number.isFinite(t) && now - t > STALE_MS) return "stale";
  return "ok";
}

const LIVE_LABEL = { ok: "Live", stale: "Stale", bad: "Retrying" };

export function pickKey(pick) {
  const id = pick?.id;
  if (id != null && id !== "") return String(id);
  return `${pick?.ticker || "?"}-${pick?.dateCalled || ""}`;
}

export function canDelete(pick) {
  return typeof pick?.id === "string" && ID_RE.test(pick.id);
}

export function deleteIssueUrl(pick) {
  const id = String(pick?.id || "");
  const ticker = String(pick?.ticker || "");
  const company = pick?.company ? ` (${pick.company})` : "";
  const title = `delete-pick: ${id}`;
  const body = [
    `Remove lead ${ticker}${company} from the Stock Bot feed.`,
    "",
    `id: ${id}`,
    "",
    "Submitting this issue asks the delete-pick workflow to remove it from data/picks.json for everyone.",
    "Only accounts listed in .github/delete-allowlist.txt can delete. The bot comments and closes this issue when done.",
  ].join("\n");
  return `https://github.com/${OWNER}/${REPO}/issues/new?title=${encodeURIComponent(title)}&body=${encodeURIComponent(body)}`;
}

// Hidden debug: ?demo=1&fast=1 on localhost polls every 5s.
export function pollInterval(loc) {
  if (!isLocalDemo(loc)) return POLL_MS;
  return new URLSearchParams(loc.search || "").get("fast") === "1" ? FAST_POLL_MS : POLL_MS;
}

function distancePhrase(level, current) {
  const target = num(level);
  const price = num(current);
  if (target == null || price == null || price === 0) return "";
  const delta = ((target - price) / price) * 100;
  const abs = Math.abs(delta).toFixed(1) + "%";
  if (delta > 0.05) return `${abs} above`;
  if (delta < -0.05) return `${abs} below`;
  return "at price";
}

export function quoteAge(updated, now = Date.now()) {
  const t = updated ? Date.parse(updated) : NaN;
  if (!Number.isFinite(t)) return "No quotes yet";
  const mins = Math.max(0, Math.round((now - t) / 60000));
  if (mins < 1) return "Quotes just in";
  if (mins < 60) return `Quotes ${mins} min old`;
  const hours = Math.round(mins / 60);
  if (hours < 48) return `Quotes ${hours} h old`;
  return `Quotes ${Math.round(hours / 24)} days old`;
}

function domId(key) {
  return "k-" + String(key).replace(/[^A-Za-z0-9_-]/g, "_");
}

function hashUnit(text, salt = 0) {
  let h = 2166136261 ^ salt;
  for (const ch of String(text)) {
    h ^= ch.charCodeAt(0);
    h = Math.imul(h, 16777619);
  }
  return ((h >>> 0) % 10000) / 10000;
}

// ---------------------------------------------------------------------------
// Templates. Every dynamic string goes through escapeHtml.

// A number the motion layer can count, flash, roll and diff between polls.
function animNum(key, value, fmt, text, cls = "", opts = {}) {
  const n = num(value);
  if (n == null) return `<span class="${cls}">${escapeHtml(text)}</span>`;
  return `<span class="${cls}" data-anim="${escapeHtml(key)}" data-num="${n}" data-fmt="${fmt}"${opts.count ? " data-count" : ""}${opts.roll ? " data-roll" : ""}>${escapeHtml(text)}</span>`;
}

function gradeBadge(grade) {
  const cls = GRADE_CLASS[grade] || "g-u";
  const label = grade || "—";
  return `<span class="badge ${cls}" title="Grade ${escapeHtml(grade || "none")}"><span class="sr-only">Grade </span>${escapeHtml(label)}</span>`;
}

const FAST_BADGE = '<span class="fast-badge" title="Fast mover: about a day to a few weeks"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M9.2 1.5 3.5 9h4l-1 5.5L12.5 7h-4z"/></svg><span>Fast mover</span><i class="fb-streak" aria-hidden="true"></i></span>';

function typeBadge(pick) {
  const type = tradeTypeOf(pick);
  const icon = type.key === "fast"
    ? '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M9.2 1.5 3.5 9h4l-1 5.5L12.5 7h-4z"/></svg>'
    : "";
  return `<span class="type-tag type-${type.key}">${icon}<span>${escapeHtml(type.label)}</span></span>`;
}

const ICONS = {
  trash: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9.5 7V4.8c0-.4.4-.8.8-.8h3.4c.4 0 .8.4.8.8V7M6.5 7l.9 12.2c.1.9.8 1.6 1.7 1.6h5.8c.9 0 1.6-.7 1.7-1.6L17.5 7M10 11v6M14 11v6"/></svg>',
  ext: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M6 3H3.8C3.4 3 3 3.4 3 3.8v8.4c0 .4.4.8.8.8h8.4c.4 0 .8-.4.8-.8V10M9 3h4v4M13 3 7.5 8.5"/></svg>',
  chev: '<svg class="chev" viewBox="0 0 16 16" aria-hidden="true"><path d="m4 6 4 4 4-4"/></svg>',
  scan: '<svg viewBox="0 0 20 20" aria-hidden="true"><circle cx="10" cy="10" r="7.2"/><circle cx="10" cy="10" r="3.4"/><path d="M10 10 15.2 4.8"/></svg>',
  target: '<svg class="ico-target" viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6.2"/><circle cx="8" cy="8" r="2.6"/><path d="M8 .8v2.4M8 12.8v2.4M.8 8h2.4M12.8 8h2.4"/></svg>',
};

function whenPhrase(timeframe) {
  if (!timeframe) return "";
  return /^(in|by|within|over|before|after|on|at|around|upon|once|when|until|through|during|ahead|near|this|next|early|mid|late|end)\b/i.test(timeframe) ? timeframe : `in ${timeframe}`;
}

// "26.1% above now" / "14.0% below now" (distance from the latest quote).
function fromNowPhrase(level, current) {
  const phrase = distancePhrase(level, current);
  if (!phrase) return "";
  return phrase === "at price" ? "at the current price" : `${phrase} now`;
}

function levelInfo(kind, sell) {
  return kind === "sell" ? { ...LEVELS.sell, name: autoSellName(sell) } : LEVELS[kind];
}

// The limit-sell callout on every open card: exact price, upside from entry
// and from the latest quote, and the expected window.
function autoSellStrip(pick, current) {
  const sell = autoSellOf(pick);
  if (!sell) {
    return `<div class="autosell is-empty"><div class="as-id"><span class="as-k">${ICONS.target}Auto-Sell Target</span><span class="as-cue">No sell target set for this lead</span></div></div>`;
  }
  const name = autoSellName(sell);
  const fromEntry = projectedPct(pick.priceAtCall, sell.price);
  const fromNow = current != null ? projectedPct(current, sell.price) : null;
  const hit = current != null && current >= sell.price;
  const when = whenPhrase(baseTimeframeOf(pick));
  const cue = hit ? "Target reached at the latest quote" : "Main profit target · set your limit sell here";
  const ups = [];
  if (fromEntry != null) ups.push(`<span class="as-up"><b class="${pctClass(fromEntry)}">${escapeHtml(formatPct(fromEntry))}</b> from entry</span>`);
  if (hit) {
    const past = projectedPct(sell.price, current);
    ups.push(`<span class="as-up as-reached"><b>${past != null && past >= 0.05 ? escapeHtml(formatPct(past)) : "At"}</b> ${past != null && past >= 0.05 ? "past target" : "target now"}</span>`);
  }
  else if (fromNow != null) ups.push(`<span class="as-up"><b class="${pctClass(fromNow)}">${escapeHtml(formatPct(fromNow))}</b> from now</span>`);
  const tip = `${name}: ${LEVELS.sell.more} Set a limit sell at ${formatPrice(sell.price)}.`;
  return `<div class="autosell${hit ? " is-hit" : ""}" title="${escapeHtml(tip)}">
      <div class="as-id">
        <span class="as-k">${ICONS.target}${escapeHtml(name)}</span>
        <span class="as-cue">${escapeHtml(cue)}</span>
        ${when ? `<span class="as-when">Expected ${escapeHtml(when)}</span>` : ""}
      </div>
      <div class="as-val">
        <span class="as-px">${escapeHtml(formatPrice(sell.price))}</span>
        <span class="as-ups">${ups.join("")}</span>
      </div>
    </div>`;
}

// Collapsed-card levels: the auto-sell callout (open leads only) above the
// price-range bar (stop loss → entry → now → auto-sell → bull stretch).
function compactLevels(pick, current, opts = {}) {
  const closed = !!opts.closed;
  const bar = range(pick, current, { closed });
  return `<div class="sum-levels${closed ? " is-closed" : ""}">${closed ? "" : autoSellStrip(pick, current)}${bar}</div>`;
}

function chip(cls, text) {
  return `<span class="chip ${cls}"><i aria-hidden="true"></i>${text}</span>`;
}

function chips(pick, current, pending) {
  const out = [];
  if (pending) out.push(chip("chip-pending", "Deletion requested…"));
  if (pick.status !== "closed") {
    if (current == null) out.push(chip("chip-wait", "Awaiting price"));
    const bull = targetBullOf(pick);
    const sell = autoSellOf(pick);
    const base = targetBaseOf(pick);
    const stop = stopOf(pick);
    if (current != null) {
      if (bull != null && current >= bull) out.push(chip("chip-bull", "Bull stretch hit"));
      if (sell && current >= sell.price) out.push(chip("chip-hit", "Auto-sell target hit"));
      if (sell && !sell.fromBase && base != null && current >= base) out.push(chip("chip-hit", "Base hit"));
      if (stop != null && current <= stop) out.push(chip("chip-stop", "Stop loss hit"));
      else if (stop != null && current <= stop * 1.06) out.push(chip("chip-near", "Near stop loss"));
    }
  }
  return out.length ? `<div class="chips">${out.join("")}</div>` : "";
}

// One price level in plain English: name, what it means, exact price, move
// from entry, distance from the latest quote and (for targets) the window.
function levelCell(kind, level, current, opts = {}) {
  const info = levelInfo(kind, opts.sell);
  // Closed leads: the sell level is history, not an order to place.
  const cue = opts.closed && kind === "sell" ? "Main profit target" : info.cue;
  const head = `<dt><span class="lv-k">${escapeHtml(info.name)}</span><span class="lv-cue">${escapeHtml(cue)}</span></dt>`;
  if (num(level) == null) {
    return `<div class="level lv-${kind} is-empty">${head}<dd class="lv-price"><span class="lv-v">—</span></dd><dd class="lv-detail"><span class="lv-more">Not set for this lead.</span></dd></div>`;
  }
  const mark = num(opts.mark);
  const reached = mark != null && (kind === "stop" ? mark <= level : mark >= level);
  const fromEntry = projectedPct(opts.entry, level);
  const fromNow = fromNowPhrase(level, current);
  const facts = [];
  if (fromEntry != null) facts.push(`<span class="lv-pct ${pctClass(fromEntry)}">${escapeHtml(formatPct(fromEntry))}</span> from entry`);
  if (fromNow) facts.push(`<span class="dist">${escapeHtml(fromNow)}</span>`);
  const when = whenPhrase(opts.when);
  const check = reached ? `<span class="lv-check">${kind === "stop" ? "Hit" : "✓ Hit"}</span>` : "";
  const more = opts.closed && kind === "sell" ? "" : info.more;
  return `<div class="level lv-${kind}${reached ? " is-reached" : ""}">${head}
      <dd class="lv-price"><span class="lv-v">${escapeHtml(formatPrice(level))}</span>${check}</dd>
      <dd class="lv-detail">
        ${facts.map((fact) => `<span class="lv-fact">${fact}</span>`).join("")}
        ${when ? `<span class="lv-when">Expected ${escapeHtml(when)}</span>` : ""}
        ${more ? `<span class="lv-more">${escapeHtml(more)}</span>` : ""}
      </dd>
    </div>`;
}

// Trade plan: stop loss, auto-sell (base) and bull stretch side by side, then
// the condition behind the bull stretch. Closed leads show the same levels
// without the "from now" distances.
function projection(pick, current, compact = false) {
  const closed = pick.status === "closed";
  const entry = num(pick.priceAtCall);
  const sell = autoSellOf(pick);
  const base = targetBaseOf(pick);
  const bull = targetBullOf(pick);
  const stop = stopOf(pick);
  if (!sell && bull == null && stop == null) {
    return `<div class="plan plan-none"><span class="plan-t">Trade plan</span><span class="plan-none-t">No stop loss or targets set for this lead</span></div>`;
  }
  const ref = closed ? null : current;
  const common = { entry, mark: current, sell, closed };
  const cells = [
    levelCell("stop", stop, ref, common),
    levelCell("sell", sell ? sell.price : null, ref, { ...common, when: baseTimeframeOf(pick) }),
    sell && !sell.fromBase && base != null ? levelCell("base", base, ref, { ...common, when: baseTimeframeOf(pick) }) : "",
    levelCell("bull", bull, ref, { ...common, when: bullTimeframeOf(pick) }),
  ].join("");
  const cond = bull != null ? bullCaseOf(pick) : null;
  const sub = closed ? "Levels while this lead was open" : "What each price means";
  return `<section class="plan${compact ? " plan-compact" : ""}${closed ? " plan-closed" : ""}${sell && !sell.fromBase && base != null ? " plan-4" : ""}" aria-label="Trade plan">
      <div class="plan-head"><span class="plan-t">Trade plan</span><span class="plan-sub">${sub}</span></div>
      <dl class="levels">${cells}</dl>
      ${cond ? `<p class="plan-if"><span class="plan-if-k">Bull stretch if</span> ${escapeHtml(cond)}</p>` : ""}
    </section>`;
}

// Price-range bar. Levels sit in price order; spacing starts proportional to
// price and is then nudged apart so every label stays readable on a phone.
// The current price is interpolated between its two neighbouring levels.
const LADDER_RANK = { stop: 0, entry: 1, sell: 2, base: 3, bull: 4 };
const LADDER_PAD = 4;
const LADDER_GAP = 24;

export function rangeModel(pick, current) {
  const entry = num(pick?.priceAtCall);
  const sell = autoSellOf(pick);
  const bull = targetBullOf(pick);
  if (entry == null || entry <= 0 || (sell == null && bull == null)) return null;
  const base = targetBaseOf(pick);
  const levels = [
    ["stop", stopOf(pick)],
    ["entry", entry],
    ["sell", sell ? sell.price : null],
    ["base", sell && !sell.fromBase ? base : null],
    ["bull", bull],
  ]
    .filter(([, v]) => v != null && v > 0)
    .map(([k, v]) => ({ k, v, p: 0 }))
    .sort((a, b) => a.v - b.v || LADDER_RANK[a.k] - LADDER_RANK[b.k]);
  const n = levels.length;
  const lo = levels[0].v;
  const hi = levels[n - 1].v;
  const inner = 100 - LADDER_PAD * 2;
  levels.forEach((l, i) => {
    l.p = LADDER_PAD + (hi > lo ? (l.v - lo) / (hi - lo) : i / (n - 1)) * inner;
  });
  const gap = Math.min(LADDER_GAP, inner / (n - 1));
  for (let i = 1; i < n; i++) levels[i].p = Math.max(levels[i].p, levels[i - 1].p + gap);
  levels[n - 1].p = Math.min(levels[n - 1].p, 100 - LADDER_PAD);
  for (let i = n - 2; i >= 0; i--) levels[i].p = Math.min(levels[i].p, levels[i + 1].p - gap);
  const span = hi - lo || hi * 0.1 || 1;
  const pos = (v) => {
    if (v == null || !(v > 0)) return null;
    const first = levels[0];
    const last = levels[n - 1];
    if (v <= first.v) return first.p - Math.min(1, (first.v - v) / (span * 0.25)) * (first.p - 1);
    if (v >= last.v) return last.p + Math.min(1, (v - last.v) / (span * 0.25)) * (99 - last.p);
    for (let i = 0; i < n - 1; i++) {
      const a = levels[i];
      const b = levels[i + 1];
      if (v <= b.v) return b.v > a.v ? a.p + ((v - a.v) / (b.v - a.v)) * (b.p - a.p) : b.p;
    }
    return last.p;
  };
  const round = (v) => (v == null ? null : +v.toFixed(2));
  for (const l of levels) l.p = round(l.p);
  const at = (k) => levels.find((l) => l.k === k)?.p ?? null;
  const now = num(current);
  return {
    levels,
    autoSell: sell,
    call: at("entry"),
    stop: at("stop"),
    sell: at("sell"),
    base: at("base") ?? at("sell"),
    bull: at("bull"),
    now: round(pos(now)),
    beyond: now == null ? null : (now < lo ? "below" : (now > hi ? "above" : null)),
  };
}

function range(pick, current, opts = {}) {
  const m = rangeModel(pick, current);
  if (!m) return "";
  const closed = !!opts.closed;
  const entry = num(pick.priceAtCall);
  const sell = m.autoSell;
  const stop = stopOf(pick);
  let mode = "wait";
  if (current != null) {
    if (!closed && stop != null && current <= stop) mode = "stop";
    else if (sell && current >= sell.price) mode = "hit";
    else mode = current >= entry ? "up" : "down";
  }
  const nowName = closed ? "Closed" : "Now";
  const labels = m.levels.map(({ k, v, p }) => {
    const info = levelInfo(k, sell);
    const extra = k === "sell" && sell.fromBase ? '<span class="rb-x"> (base)</span>' : "";
    const tip = `${info.name}: ${info.cue}${info.more ? `. ${info.more}` : ""}`;
    return `<span class="rb-l rb-l-${k}" style="--p:${p}" title="${escapeHtml(tip)}"><span class="rb-n">${escapeHtml(info.short)}${extra}</span><span class="rb-v">${escapeHtml(formatPrice(v))}</span></span>`;
  }).join("");
  const marks = m.levels.map(({ k, p }) => `<i class="rb-m rb-m-${k}" style="--p:${p}"></i>`).join("");
  const risk = m.stop != null ? `<span class="rb-zone rb-zone-risk" style="--a:0;--b:${m.stop}"></span>` : "";
  const goalStart = m.sell ?? m.bull;
  const goal = `<span class="rb-zone rb-zone-goal" style="--a:${goalStart};--b:100"></span>`;
  let fill = "";
  let head = "";
  let tag;
  if (m.now != null) {
    const l = Math.min(m.call, m.now);
    const w = Math.abs(m.now - m.call);
    const dir = m.now >= m.call ? "up" : "down";
    fill = `<span class="rb-fill fill-${dir}" style="--l:${l};--w:${w.toFixed(2)};--c:${m.call}"></span>`;
    head = `<span class="rb-rail" style="--p:${m.now};--c:${m.call}"><i class="rb-dot"></i></span>`;
    const edge = m.beyond === "below" ? "◂ " : "";
    const edgeR = m.beyond === "above" ? " ▸" : "";
    tag = `<span class="rb-now" style="--p:${m.now}">${edge}<span class="rb-now-k">${nowName}</span> ${escapeHtml(formatPrice(current))}${edgeR}</span>`;
  } else {
    tag = `<span class="rb-now rb-now-wait" style="--p:${m.call}"><span class="rb-now-k">Now</span> awaiting quote</span>`;
  }
  const spoken = m.levels.map(({ k, v }) => ({ v, t: `${levelInfo(k, sell).name} ${formatPrice(v)}` }));
  if (current != null) spoken.push({ v: current + 1e-9, t: `${nowName.toLowerCase()} ${formatPrice(current)}` });
  const aria = `Price range, low to high: ${spoken.sort((a, b) => a.v - b.v).map((s) => s.t).join(", ")}${current == null ? ". Awaiting a quote" : ""}`;
  return `<div class="rb rb-${mode}${closed ? " rb-closed" : ""}">
      <div class="rb-top" aria-hidden="true">${tag}</div>
      <div class="rb-track" role="img" aria-label="${escapeHtml(aria)}">${risk}${goal}${fill}${marks}${head}</div>
      <div class="rb-labels" aria-hidden="true">${labels}</div>
    </div>`;
}

function blurb(label, text) {
  return `<p class="blurb"><span class="k">${label}</span><span class="v">${escapeHtml(text)}</span></p>`;
}

function reasonsBlock(pick, openKeys) {
  const reasons = Array.isArray(pick.reasons) ? pick.reasons : [];
  if (!reasons.length) return "";
  const key = pickKey(pick);
  const open = openKeys.has(key) ? " open" : "";
  const items = reasons.map((reason, i) => {
    const sources = Array.isArray(reason?.sources) ? reason.sources : [];
    const links = sources.map((source) => {
      const href = safeHttpUrl(source?.url);
      if (!href) return "";
      const title = escapeHtml(source?.title || href);
      const host = escapeHtml(new URL(href).hostname.replace(/^www\./, ""));
      return `<li><a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer" data-ripple><span class="src-title">${title}</span><span class="src-host">${host}</span>${ICONS.ext}<span class="sr-only"> (opens in a new tab)</span></a></li>`;
    }).filter(Boolean).join("");
    const list = links ? `<ul class="sources">${links}</ul>` : "";
    return `<li><span class="r-n" aria-hidden="true">${String(i + 1).padStart(2, "0")}</span><div class="r-body"><p>${escapeHtml(reason?.text ?? "")}</p>${list}</div></li>`;
  }).join("");
  return `<details class="why" data-why="${escapeHtml(key)}"${open}>
    <summary data-ripple><span class="why-icon" aria-hidden="true">${ICONS.scan}</span><span class="why-t">Why Stock Bot flagged it</span><span class="why-n">${reasons.length}</span>${ICONS.chev}</summary>
    <div class="why-body"><ol class="reasons">${items}</ol></div>
  </details>`;
}

function deleteButton(pick, pending) {
  if (!canDelete(pick)) return "";
  const id = escapeHtml(pick.id);
  const ticker = escapeHtml(pick.ticker);
  if (pending) {
    return `<button type="button" class="del-btn is-pending" disabled aria-label="Deletion of ${ticker} requested">${ICONS.trash}</button>`;
  }
  return `<button type="button" class="del-btn" data-delete="${id}" aria-label="Delete ${ticker} lead for everyone…" title="Delete lead" data-ripple>${ICONS.trash}</button>`;
}

function cardShell(inner) {
  return `<div class="card" data-ripple>
      <span class="card-border" aria-hidden="true"></span>
      <span class="card-spot" aria-hidden="true"></span>
      <span class="card-corners" aria-hidden="true"><i></i><i></i><i></i><i></i></span>
      <div class="card-content">${inner}</div>
    </div>`;
}

function renderLead(pick, ctx) {
  const key = pickKey(pick);
  const id = domId(key);
  const current = markPrice(pick, ctx.pricesDoc);
  const quote = quoteFor(pick, ctx.pricesDoc);
  const tone = leadTone(pick, current);
  const move = returnPct(pick, ctx.pricesDoc);
  const day = quote ? num(quote.changePct) : null;
  const pending = ctx.pending.has(key);
  const expanded = ctx.expandedKeys.has(key);
  const type = tradeTypeOf(pick);
  const company = pick.company ? `<p class="company">${escapeHtml(pick.company)}</p>` : "";
  const now = current == null
    ? '<span class="awaiting">awaiting price</span>'
    : animNum(`${key}:price`, current, "price", formatPrice(current), "", { roll: true });
  const dayHtml = day == null ? '<span class="flat">—</span>' : animNum(`${key}:day`, day, "pct", formatPct(day), `pill ${pctClass(day)}`);
  const moveHtml = move == null
    ? '<span class="awaiting">awaiting price</span>'
    : animNum(`${key}:move`, move, "pct", formatPct(move), pctClass(move), { count: true });
  const moveSummary = current == null ? "" : `<p class="now-move">${moveHtml}<span class="now-move-k"> since entry</span></p>`;
  const held = daysHeld(pick, ctx.today);
  const summary = `
    <button type="button" class="lead-toggle" data-expand="${escapeHtml(key)}" aria-expanded="${expanded ? "true" : "false"}" aria-controls="${id}-detail" id="${id}-toggle">
      <div class="sum-top">
        <div class="lead-id">
          <div class="ticker-line"><h3 class="ticker" id="${id}-t">${escapeHtml(pick.ticker)}</h3></div>
          ${company}
          <div class="sum-tags">${typeBadge(pick)}${tradeTypeOf(pick).label === "Lottery" && pick.grade === "Lottery" ? "" : gradeBadge(pick.grade)}${trimTag(pick)}</div>
        </div>
        <div class="lead-now">
          <p class="now-v">${now}</p>
          ${moveSummary}
        </div>
      </div>
      ${compactLevels(pick, current)}
      <span class="lead-more" aria-hidden="true"><span class="lm-closed">Trade plan, thesis &amp; sources</span><span class="lm-open">Hide details</span>${ICONS.chev}</span>
    </button>`;
  const detail = `
    <div class="lead-detail-wrap" id="${id}-detail"${expanded ? "" : " inert"}>
      <div class="lead-detail">
        ${chips(pick, current, pending)}
        ${projection(pick, current)}
        <dl class="quote">
          <div><dt>Entry</dt><dd><span class="q-v">${escapeHtml(formatPrice(pick.priceAtCall))}</span><span class="q-sub">called ${escapeHtml(formatDay(pick.dateCalled))}</span></dd></div>
          <div><dt>Since entry</dt><dd><span class="q-v">${move == null ? '<span class="awaiting">awaiting price</span>' : animNum(`${key}:move-d`, move, "pct", formatPct(move), pctClass(move))}</span><span class="q-sub">move, for context</span></dd></div>
          <div><dt>Today</dt><dd><span class="q-v">${day == null ? '<span class="flat">—</span>' : animNum(`${key}:day-d`, day, "pct", formatPct(day), `pill ${pctClass(day)}`)}</span><span class="q-sub">day change</span></dd></div>
        </dl>
        <div class="notes">
          ${blurb("Thesis", displayThesis(pick) || "—")}
          ${pick.catalyst ? blurb("Catalyst", pick.catalyst) : ""}
          ${pick.notes ? blurb("Notes", pick.notes) : ""}
        </div>
        ${reasonsBlock(pick, ctx.openKeys)}
        <footer class="lead-foot">
          <span class="held"><span class="k">Flagged</span> ${escapeHtml(formatAgo(held))}<span class="held-n"> · ${escapeHtml(formatDays(held))} since called</span></span>
          ${deleteButton(pick, pending)}
        </footer>
      </div>
    </div>`;
  const cls = [
    "lead",
    `tone-${tone}`,
    isFast(pick) ? "is-fast" : "",
    `is-type-${type.key}`,
    pending ? "is-pending" : "",
    expanded ? "is-open" : "",
  ].filter(Boolean).join(" ");
  return `<article class="${cls}" data-key="${escapeHtml(key)}" data-flip data-pick="${escapeHtml(key)}|open" data-tone="${tone}" aria-labelledby="${id}-t">${cardShell(summary + detail)}</article>`;
}

function trimTag(pick) {
  const slices = trimSlices(pick);
  if (!slices.length) return "";
  const sold = slices.reduce((a, t) => a + t.fraction, 0);
  const last = slices[slices.length - 1];
  const title = slices.map((t) => `Sold ${fractionText(t.fraction)} at ${formatPrice(t.price)}${t.date ? ` on ${formatDay(t.date)}` : ""}${t.returnPct == null ? "" : ` (${formatPct(t.returnPct)})`}`).join("; ");
  return `<span class="tag-trim" title="${escapeHtml(title)}">Trimmed ${escapeHtml(fractionText(sold))} @ ${escapeHtml(formatPrice(last.price))}</span>`;
}

function renderArchived(pick, ctx) {
  const key = pickKey(pick);
  const id = domId(key);
  const move = resultPct(pick);
  const slices = trimSlices(pick);
  const pending = ctx.pending.has(key);
  const expanded = ctx.expandedKeys.has(key);
  const type = tradeTypeOf(pick);
  const company = pick.company ? `<p class="company">${escapeHtml(pick.company)}</p>` : "";
  const exit = num(pick.exitPrice);
  const moveHtml = move == null ? '<span class="flat">—</span>' : `<span class="${pctClass(move)}">${escapeHtml(formatPct(move))}</span>`;
  const outcome = move == null || move === 0 ? "flat" : (move > 0 ? "win" : "loss");
  const label = exitLabel(pick);
  const trimLines = slices.map((t) => `<li><strong>Sold ${escapeHtml(fractionText(t.fraction))}</strong> at ${escapeHtml(formatPrice(t.price))}${t.date ? ` on ${escapeHtml(formatDay(t.date))}` : ""}${t.returnPct == null ? "" : ` <span class="${pctClass(t.returnPct)}">${escapeHtml(formatPct(t.returnPct))}</span>`}</li>`);
  if (slices.length) {
    const left = 1 - slices.reduce((a, t) => a + t.fraction, 0);
    if (left > 0.005) {
      const rest = num(pick.priceAtCall) > 0 && exit != null ? ((exit - num(pick.priceAtCall)) / num(pick.priceAtCall)) * 100 : null;
      trimLines.push(`<li><strong>Sold the rest (${escapeHtml(fractionText(left))})</strong> at ${escapeHtml(formatPrice(exit))} on ${escapeHtml(formatDay(pick.exitDate))}${rest == null ? "" : ` <span class="${pctClass(rest)}">${escapeHtml(formatPct(rest))}</span>`}</li>`);
    }
  }
  const trimBlock = trimLines.length ? `<ul class="trim-lines" aria-label="How the trade was sold">${trimLines.join("")}</ul>` : "";
  const resultSub = slices.length ? "trims + exit, blended" : "entry → exit";
  const summary = `
    <button type="button" class="lead-toggle" data-expand="${escapeHtml(key)}" aria-expanded="${expanded ? "true" : "false"}" aria-controls="${id}-detail" id="${id}-toggle">
      <div class="sum-top">
        <div class="lead-id">
          <div class="ticker-line"><h3 class="ticker" id="${id}-t">${escapeHtml(pick.ticker)}</h3></div>
          ${company}
          <div class="sum-tags">${typeBadge(pick)}${tradeTypeOf(pick).label === "Lottery" && pick.grade === "Lottery" ? "" : gradeBadge(pick.grade)}<span class="tag-exit is-${outcome}">${escapeHtml(label)}</span></div>
        </div>
        <div class="lead-now">
          <p class="now-k">Result</p>
          <p class="now-v">${moveHtml}</p>
          <p class="now-move"><span class="now-move-k">${slices.length ? "final exit " : "exit "}${escapeHtml(formatPrice(exit))}</span></p>
        </div>
      </div>
      ${compactLevels(pick, exit, { closed: true })}
      <span class="lead-more" aria-hidden="true"><span class="lm-closed">Trade plan, notes &amp; sources</span><span class="lm-open">Hide details</span>${ICONS.chev}</span>
    </button>`;
  const detail = `
    <div class="lead-detail-wrap" id="${id}-detail"${expanded ? "" : " inert"}>
      <div class="lead-detail">
        ${chips(pick, exit, pending)}
        ${projection(pick, exit, true)}
        <dl class="quote quote-4">
          <div><dt>Entry</dt><dd><span class="q-v">${escapeHtml(formatPrice(pick.priceAtCall))}</span><span class="q-sub">called ${escapeHtml(formatDay(pick.dateCalled))}</span></dd></div>
          <div><dt>Closed</dt><dd><span class="q-v">${escapeHtml(formatPrice(pick.exitPrice))}</span><span class="q-sub">${escapeHtml(formatDay(pick.exitDate))}</span></dd></div>
          <div><dt>Result</dt><dd><span class="q-v">${moveHtml}</span><span class="q-sub">${resultSub}</span></dd></div>
          <div><dt>Held</dt><dd><span class="q-v">${escapeHtml(formatDays(daysHeld(pick, ctx.today)))}</span><span class="q-sub">${escapeHtml(label)}</span></dd></div>
        </dl>
        ${trimBlock}
        <div class="notes">
          ${blurb("Notes", pick.notes || "—")}
          ${pick.thesis ? blurb("Thesis", displayThesis(pick)) : ""}
        </div>
        ${reasonsBlock(pick, ctx.openKeys)}
        <footer class="lead-foot">
          <span class="held"><span class="k">Flagged</span> ${escapeHtml(formatDay(pick.dateCalled))}</span>
          ${pick.fromStopped ? "" : deleteButton(pick, pending)}
        </footer>
      </div>
    </div>`;
  const cls = [
    "lead",
    "lead-archived",
    `is-${outcome}`,
    isFast(pick) ? "is-fast" : "",
    `is-type-${type.key}`,
    pending ? "is-pending" : "",
    expanded ? "is-open" : "",
  ].filter(Boolean).join(" ");
  return `<article class="${cls}" data-key="${escapeHtml(key)}" data-flip data-pick="${escapeHtml(key)}|closed" data-tone="archived" aria-labelledby="${id}-t">${cardShell(summary + detail)}</article>`;
}

function pctText(value) {
  return value == null ? "—" : formatPct(value);
}

const COMPLETED_VISIBLE = 6;

// Finished trades (closed picks + stop-outs), as if every level were followed.
// Caller already applied calledSince(), so this list is post-cutover only.
function renderCompleted(trades, ctx) {
  if (!trades.length) {
    const day = formatDay(PERF_SINCE).replace(/,\s*\d{4}$/, "");
    return `<section class="block block-archive block-completed" data-key="sec-archive" aria-labelledby="h-archive">
      <div class="section-head"><h2 id="h-archive"><span class="h-idx" aria-hidden="true">02</span>Completed trades <span class="count">0</span><span class="h-sub">followed to the exit</span></h2></div>
      <div class="none-active none-completed" data-key="none-completed"><span class="none-dot" aria-hidden="true"></span><p>No completed trades since ${escapeHtml(day)} yet.</p></div>
    </section>`;
  }
  const sum = completedSummary(trades);
  const shown = trades.slice(0, COMPLETED_VISIBLE);
  const rest = trades.slice(COMPLETED_VISIBLE);
  const cards = (list) => list.map((pick) => renderArchived(pick, ctx)).join("");
  const more = rest.length
    ? `<details class="completed-more" data-key="completed-more"><summary data-ripple><span>Show ${rest.length} older trade${rest.length === 1 ? "" : "s"}</span>${ICONS.chev}</summary><div class="leads leads-archive">${cards(rest)}</div></details>`
    : "";
  return `<section class="block block-archive block-completed" data-key="sec-archive" aria-labelledby="h-archive">
      <div class="section-head"><h2 id="h-archive"><span class="h-idx" aria-hidden="true">02</span>Completed trades <span class="count">${trades.length}</span><span class="h-sub">followed to the exit</span></h2></div>
      <div class="completed-sum" role="group" aria-label="Completed trades summary">
        <span class="cs-item"><span class="cs-k">Winners</span><span class="cs-v up">${sum.wins}</span></span>
        <span class="cs-item"><span class="cs-k">Losers</span><span class="cs-v down">${sum.losses}</span></span>
        <span class="cs-item"><span class="cs-k">Average result</span><span class="cs-v ${pctClass(sum.avg)}">${escapeHtml(pctText(sum.avg))}</span></span>
      </div>
      <p class="completed-note">Each trade is closed out the way you would on Robinhood if you followed the levels: part sold at the target, the rest at the stop, trailing stop, time exit or when the thesis failed. Results are percent per trade vs the call price, trimmed slices and final exit blended.</p>
      <div class="leads leads-archive">${cards(shown)}</div>
      ${more}
    </section>`;
}

function sortRail(sort) {
  const button = (key, label) => {
    const active = (key === "called" && (sort === "newest" || sort === "oldest"))
      || (key === "return" && (sort === "best" || sort === "worst"))
      || (key === "ticker" && sort === "ticker")
      || (key === "grade" && sort === "grade");
    let arrow = "";
    if (active) arrow = sort === "newest" || sort === "best" ? "↓" : "↑";
    if (key === "ticker" || key === "grade") arrow = active ? "↑" : "";
    return `<button type="button" data-sort="${key}" class="rail-btn${active ? " active" : ""}" aria-pressed="${active}" data-magnetic data-ripple>${label}<span class="arrow" aria-hidden="true">${arrow}</span></button>`;
  };
  return `<div class="rail" role="group" aria-label="Sort leads">${button("called", "Flagged")}${button("return", "Since called")}${button("ticker", "Ticker")}${button("grade", "Grade")}</div>`;
}

function sortSelect(current) {
  const options = SORTS.map(([value, label]) => {
    const selected = value === current ? " selected" : "";
    return `<option value="${value}"${selected}>${label}</option>`;
  }).join("");
  return `<label class="sort" for="sort"><span class="sort-k">Sort</span><span class="select"><select id="sort">${options}</select>${ICONS.chev}</span></label>`;
}

function emptyState() {
  const blips = [[38, 0.62, 0], [128, 0.36, 1], [212, 0.78, 2], [296, 0.5, 3], [170, 0.86, 4]]
    .map(([a, r, i]) => `<span class="blip" style="--a:${a}deg;--r:${r};--i:${i}"></span>`).join("");
  const ghost = `<div class="ghost"><span class="gh gh-a"></span><span class="gh gh-b"></span><span class="gh gh-c"></span><span class="gh gh-d"></span></div>`;
  return `<section class="empty" data-key="empty" aria-labelledby="empty-title">
    <div class="scope" aria-hidden="true">
      <span class="scope-ring r1"></span><span class="scope-ring r2"></span><span class="scope-ring r3"></span><span class="scope-ring r4"></span>
      <span class="scope-ticks"></span>
      <span class="scope-cross"></span>
      <span class="scope-sweep"></span>
      ${blips}
      <span class="orbit o1"><i></i></span><span class="orbit o2"><i></i></span><span class="orbit o3"><i></i></span>
      <span class="scope-core"><svg viewBox="0 0 32 32"><path d="M7 21.5 13 15l4 3.5 8-10" fill="none" stroke="url(#logo-g)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg></span>
    </div>
    <div class="empty-copy">
      <p class="empty-kicker"><span class="caret" aria-hidden="true"></span>Scanning markets</p>
      <h2 id="empty-title" class="empty-title">No leads on the board <span class="grad">yet.</span></h2>
      <p class="empty-text">Stock Bot is watching the tape. The moment it flags something, the lead lands here for both of you — thesis, targets, stop and the reasons behind it.</p>
      <div class="empty-status">
        <span class="es-item"><span class="es-k">Next check</span><b class="mono" data-countdown>—</b></span>
        <span class="es-item"><span class="es-k">Refresh</span><b>Automatic</b></span>
      </div>
    </div>
    <div class="ghosts" aria-hidden="true">${ghost}${ghost}${ghost}</div>
  </section>`;
}

function skeleton() {
  const card = `<div class="card skeleton"><div class="sk sk-a"></div><div class="sk sk-b"></div><div class="sk sk-c"></div><div class="sk sk-d"></div></div>`;
  return `<section class="block" data-key="skeleton" aria-busy="true"><p class="sr-only">Loading leads…</p><div class="leads">${card}${card}${card}</div></section>`;
}

export function renderBoard(model) {
  const picks = model.picks || [];
  const pricesDoc = model.pricesDoc || { updated: null, prices: {} };
  const sort = SORT_VALUES.has(model.sort) ? model.sort : "newest";
  const openKeys = model.openKeys instanceof Set ? model.openKeys : new Set(model.openKeys || []);
  const expandedKeys = model.expandedKeys instanceof Set ? model.expandedKeys : new Set(model.expandedKeys || []);
  const pending = model.pending instanceof Map ? model.pending : new Map();
  const now = model.now instanceof Date ? model.now : new Date();
  const ctx = { pricesDoc, today: todayPT(now), openKeys, expandedKeys, pending };
  const stopped = Array.isArray(model.stopped) ? model.stopped : [];

  if (!model.loaded && model.loading) return skeleton();
  if (!model.loaded && model.error) {
    return `<section class="empty error" data-key="error"><div class="err-mark" aria-hidden="true">!</div><h2 class="empty-title">Leads could not be loaded.</h2><p class="empty-text">Retrying automatically.</p></section>`;
  }
  if (!picks.length) return emptyState();

  const ordered = sortPicks(picks, pricesDoc, sort);
  const open = ordered.filter((pick) => pick.status !== "closed");
  const completed = calledSince(completedTrades(picks, stopped));
  const filter = FILTER_VALUES.has(model.filter) ? model.filter : "all";
  const shownOpen = filterLeads(open, filter);
  const sorters = `<div class="sorters">${sortRail(sort)}${sortSelect(sort)}</div>`;
  let activeBody;
  if (!open.length) {
    activeBody = `<div class="none-active" data-key="none-active"><span class="none-dot" aria-hidden="true"></span><p><strong>No active leads right now.</strong> Stock Bot is scanning; past leads are in the archive below.</p></div>`;
  } else if (!shownOpen.length) {
    activeBody = emptyFilter(filter, open);
  } else {
    activeBody = `<div class="leads" data-key="leads-active">${shownOpen.map((pick) => renderLead(pick, ctx)).join("")}</div>`;
  }
  let html = `<section class="block block-active" data-key="sec-active" aria-labelledby="h-active">
    <div class="section-head"><h2 id="h-active"><span class="h-idx" aria-hidden="true">01</span>Active leads <span class="count">${shownOpen.length}</span></h2>${sorters}</div>
    ${open.length ? filterBar(filter, open) : ""}
    ${activeBody}
  </section>`;
  html += renderCompleted(completed, ctx);
  return html;
}

function filterBar(filter, open) {
  const counts = { all: open.length, fast: open.filter(isFast).length };
  counts.swing = counts.all - counts.fast;
  const index = FILTERS.findIndex(([value]) => value === filter);
  const buttons = FILTERS.map(([value, label]) => {
    const active = value === filter;
    const icon = value === "fast" ? '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M9.2 1.5 3.5 9h4l-1 5.5L12.5 7h-4z"/></svg>' : "";
    return `<button type="button" class="seg-btn seg-${value}${active ? " active" : ""}" data-filter="${value}" aria-pressed="${active}" data-ripple>${icon}<span class="seg-l">${label}</span><span class="seg-n">${counts[value]}</span></button>`;
  }).join("");
  return `<div class="seg" role="group" aria-label="Filter by horizon" data-key="filter-bar" style="--i:${Math.max(0, index)}"><span class="seg-ind seg-ind-${filter}" aria-hidden="true"></span>${buttons}</div>`;
}

function emptyFilter(filter, open) {
  const fast = filter === "fast";
  const other = fast ? open.length - open.filter(isFast).length : open.filter(isFast).length;
  const title = fast ? "No fast movers right now." : "No swing leads right now.";
  const text = fast
    ? "Fast movers are short trades, about a day to a few weeks. Stock Bot flags them when a setup is live."
    : "Swing leads run 3–12 months. Everything active right now is a fast mover.";
  const hint = other ? `${other} other active lead${other === 1 ? "" : "s"} in the feed.` : "";
  return `<div class="empty-filter${fast ? " ef-fast" : ""}" data-key="empty-filter-${filter}">
    <div class="ef-mark" aria-hidden="true"><span class="ef-ring"></span><span class="ef-ring ef-ring-2"></span><svg viewBox="0 0 16 16"><path d="${fast ? "M9.2 1.5 3.5 9h4l-1 5.5L12.5 7h-4z" : "M1.5 10.5c2-4 4-4 6 0s4 4 7-3"}"/></svg></div>
    <div class="ef-copy"><p class="ef-title">${title}</p><p class="ef-text">${text} ${hint}</p></div>
    <button type="button" class="btn btn-ghost ef-btn" data-filter="all" data-ripple data-magnetic>Show all leads</button>
  </div>`;
}

function renderPerformance(model) {
  const loaded = model.loaded;
  const perf = performanceSummary(completedTrades(model.picks, model.stopped));
  const day = formatDay(PERF_SINCE).replace(/,\s*\d{4}$/, "");
  const total = loaded && perf.total != null ? perf.total : null;
  const cls = total == null ? "flat" : pctClass(total);
  const value = !loaded ? "—" : (total == null ? "—" : formatPct(total));
  const sub = !loaded
    ? "connecting…"
    : (perf.count === 0
      ? `No closed trades yet since ${day}`
      : `${formatPct(perf.avg)} average per trade · ${perf.wins} win${perf.wins === 1 ? "" : "s"} · ${perf.losses} loss${perf.losses === 1 ? "" : "es"} · ${perf.count} closed trade${perf.count === 1 ? "" : "s"}`);
  return `<article class="stat stat-perf" data-key="st-perf">
      <div class="stat-body"><p class="label">Performance since ${escapeHtml(day)} · every closed trade</p><p class="value ${cls}">${escapeHtml(value)}</p><p class="sub">${escapeHtml(sub)}</p><p class="sub perf-note">Sum of each trade's % result, equal size per trade, wins and losses both counted. Stop-outs included; trimmed slices and the final exit blended. Trades called on or after ${escapeHtml(day)} only; open trades not counted.</p></div>
    </article>
    `;
}

export function renderStats(model) {
  const s = computeFeedStats(model.picks, model.pricesDoc);
  const loaded = model.loaded;
  const now = model.now instanceof Date ? model.now : new Date();
  const blips = s.tickers.slice(0, 24).map((t, i) => {
    const a = Math.round(hashUnit(t, i) * 360);
    const r = (0.3 + hashUnit(t, 7 + i) * 0.6).toFixed(2);
    return `<span class="mb" style="--a:${a}deg;--r:${r};--i:${i % 6}"></span>`;
  }).join("");
  const openValue = loaded ? animNum("stat:open", s.openCount, "int", String(s.openCount), "", { count: true }) : "—";
  const fastCount = (model.picks || []).filter((pick) => pick.status !== "closed" && isFast(pick)).length;
  const quoted = s.awaiting ? `${s.awaiting} awaiting a quote` : "all quoted";
  const awaitingSub = !loaded ? "connecting…" : (s.openCount === 0 ? "scanning" : (fastCount ? `${fastCount} fast mover${fastCount === 1 ? "" : "s"} · ${quoted}` : quoted));
  const newest = s.newest;
  const newestValue = newest ? `<span class="tk-grad" data-anim="stat:newest" data-fmt="text">${escapeHtml(newest.ticker)}</span>` : "—";
  const newestSub = newest
    ? `${escapeHtml(formatDay(newest.dateCalled))} · ${escapeHtml(formatAgo(daysHeld(newest, todayPT(now))))}`
    : (loaded ? "nothing flagged yet" : "connecting…");
  const completedCount = calledSince(completedTrades(model.picks, model.stopped)).length;
  const archiveValue = loaded ? animNum("stat:archive", completedCount, "int", String(completedCount), "", { count: true }) : "—";
  return renderPerformance(model) + `<article class="stat stat-active" data-key="st-active">
      <div class="mini-scope" aria-hidden="true"><span class="ms-ring"></span><span class="ms-ring ms-ring-2"></span><span class="ms-sweep"></span>${blips}</div>
      <div class="stat-body"><p class="label">Active leads</p><p class="value">${openValue}</p><p class="sub">${escapeHtml(awaitingSub)}</p></div>
    </article>
    <article class="stat stat-newest" data-key="st-newest">
      <div class="stat-body"><p class="label">Newest lead</p><p class="value">${newestValue}</p><p class="sub">${newestSub}</p></div>
    </article>
    <article class="stat stat-archive" data-key="st-archive">
      <div class="stat-body"><p class="label">Completed</p><p class="value">${archiveValue}</p><p class="sub">trades followed to the exit</p></div>
    </article>
    <article class="stat stat-feed" data-key="st-feed">
      <svg class="cd-ring" viewBox="0 0 44 44" aria-hidden="true"><circle class="cd-bg" cx="22" cy="22" r="18"/><circle class="cd-fg" cx="22" cy="22" r="18" pathLength="100"/></svg>
      <div class="stat-body"><p class="label">Next check</p><p class="value mono" data-countdown>—</p><p class="sub" data-quote-age>${escapeHtml(quoteAge(model.pricesDoc?.updated, now.getTime()))}</p></div>
    </article>`;
}

// Scrolling ticker tape built from the real feed (decorative duplicate of the
// cards, hidden from screen readers).
export function renderTape(model) {
  const open = sortPicks((model.picks || []).filter((pick) => pick.status !== "closed"), model.pricesDoc, "ticker");
  let items;
  if (!model.loaded) {
    items = ['<span class="tp tp-msg">Connecting to the feed</span>'];
  } else if (!open.length) {
    items = ['<span class="tp tp-msg">Scanning markets</span>', '<span class="tp tp-msg">No active leads yet</span>', '<span class="tp tp-msg">Stock Bot is watching the tape</span>'];
  } else {
    items = open.map((pick) => {
      const quote = quoteFor(pick, model.pricesDoc);
      const tone = leadTone(pick, quote ? num(quote.price) : null);
      const bolt = isFast(pick) ? '<span class="tp-fast">⚡</span>' : "";
      if (!quote) return `<span class="tp tp-${tone}">${bolt}<b>${escapeHtml(pick.ticker)}</b><span class="tp-p">awaiting price</span></span>`;
      const day = num(quote.changePct);
      const arrow = day == null || day === 0 ? "•" : (day > 0 ? "▲" : "▼");
      return `<span class="tp tp-${tone}">${bolt}<b>${escapeHtml(pick.ticker)}</b><span class="tp-p">${escapeHtml(formatPrice(quote.price))}</span><span class="tp-d ${pctClass(day)}">${arrow} ${escapeHtml(formatPct(day))}</span></span>`;
    });
  }
  let run = items.slice();
  while (run.length < 10) run = run.concat(items);
  const half = run.join('<span class="tp-sep">◆</span>') + '<span class="tp-sep">◆</span>';
  return `<div class="tape-track" style="--dur:${Math.max(28, run.length * 4)}s">${half}${half}</div>`;
}

// ---------------------------------------------------------------------------
// Motion orchestration.

const FORMATTERS = {
  pct: (v) => formatPct(v),
  price: (v) => formatPrice(v),
  int: (v) => String(Math.round(v)),
};

let seen = { ready: false, values: new Map(), tones: new Map(), picks: new Set(), updated: undefined };
let intro = null;
const pendingReveals = [];
let bg = null;

function gsapReady() {
  return canAnimate() && typeof window.gsap === "object" && window.gsap && typeof window.gsap.timeline === "function";
}

function scrollTriggerReady() {
  return gsapReady() && typeof window.ScrollTrigger === "function";
}

function readValue(el) {
  return el.dataset.fmt === "text" ? el.textContent : num(el.dataset.num);
}

function snapshot() {
  const values = new Map();
  for (const el of document.querySelectorAll(".page [data-anim]")) {
    values.set(el.dataset.anim, { v: readValue(el), text: el.textContent });
  }
  const tones = new Map();
  const picks = new Set();
  for (const el of document.querySelectorAll("#board [data-pick]")) {
    picks.add(el.dataset.pick);
    tones.set(el.dataset.key, el.dataset.tone);
  }
  return { values, tones, picks };
}

function burstAt(lead) {
  const card = lead.querySelector(".card");
  const dot = lead.querySelector(".rb-dot");
  if (!card || !dot) return;
  const c = card.getBoundingClientRect();
  const d = dot.getBoundingClientRect();
  const colors = lead.dataset.tone === "bull"
    ? ["#ffd36b", "#c9a7ff", "#fff3cf", "#7c5cff"]
    : ["#ffd36b", "#fff1c2", "#ffb547", "#2bffa8"];
  burst(card, d.left - c.left + d.width / 2, d.top - c.top + d.height / 2, colors);
}

// Remove is-pre (meters at zero, path undrawn) so CSS transitions play.
function reveal(lead, countFrom = true) {
  if (!lead.isConnected) return;
  lead.classList.remove("is-pre");
  if (countFrom && canAnimate()) {
    for (const el of lead.querySelectorAll("[data-anim][data-count]")) {
      countUp(el, 0, readValue(el), FORMATTERS[el.dataset.fmt], 1300, 150);
    }
  }
  if (lead.dataset.tone === "hit" || lead.dataset.tone === "bull") {
    setTimeout(() => burstAt(lead), 950);
  }
}

function queueReveal(fn, seconds) {
  if (seconds <= 0) {
    fn();
    return;
  }
  const g = window.gsap;
  if (g && typeof g.delayedCall === "function") {
    const call = g.delayedCall(seconds, () => {
      const i = pendingReveals.indexOf(entry);
      if (i >= 0) pendingReveals.splice(i, 1);
      fn();
    });
    const entry = { call, fn };
    pendingReveals.push(entry);
  } else {
    setTimeout(fn, seconds * 1000);
  }
}

function introDelay() {
  if (!intro || !intro.isActive()) return 0;
  return Math.max(0, 0.85 - intro.time());
}

// Flat, calm entrance: a short rise and fade. No rotation or perspective.
const FROM_CARD = { autoAlpha: 0, y: 22 };
const TO_CARD = { autoAlpha: 1, y: 0, duration: 0.8, ease: "power3.out", clearProps: "transform,opacity,visibility" };

// First paint with data: cards rise in with a gentle stagger, then range bars
// fill, paths draw and numbers count. Archive cards reveal on scroll.
function entrance(board) {
  const motion = canAnimate();
  const active = [...board.querySelectorAll(".block-active .lead")];
  const archive = [...board.querySelectorAll(".block-archive .lead")];
  const heads = [...board.querySelectorAll(".section-head, .none-active")];
  const empty = board.querySelector(".empty");
  for (const el of document.querySelectorAll("#summary [data-anim][data-count]")) {
    if (motion) countUp(el, 0, readValue(el), FORMATTERS[el.dataset.fmt], 1400, introDelay() * 1000);
  }
  if (!motion) return;
  const delay = introDelay();
  const g = gsapReady() ? window.gsap : null;
  for (const el of [...active, ...archive]) el.classList.add("is-pre");

  if (empty) {
    if (g) {
      const tl = g.timeline({ delay });
      tl.fromTo(empty.querySelector(".scope"), { autoAlpha: 0, scale: 0.6, rotate: -40 }, { autoAlpha: 1, scale: 1, rotate: 0, duration: 1.4, ease: "expo.out", clearProps: "transform" })
        .fromTo(empty.querySelectorAll(".empty-copy > *"), { autoAlpha: 0, y: 24, filter: "blur(8px)" }, { autoAlpha: 1, y: 0, filter: "blur(0px)", duration: 0.9, ease: "expo.out", stagger: 0.08, clearProps: "transform,filter" }, 0.2)
        .fromTo(empty.querySelectorAll(".ghost"), { autoAlpha: 0, y: 30 }, { autoAlpha: 1, y: 0, duration: 0.9, ease: "expo.out", stagger: 0.1, clearProps: "transform" }, 0.5);
    } else {
      empty.animate([{ opacity: 0, transform: "translateY(20px)" }, { opacity: 1, transform: "none" }], { duration: 900, easing: EASE, fill: "backwards" });
    }
  }

  if (g) {
    if (heads.length) g.fromTo(heads, { autoAlpha: 0, y: 24 }, { autoAlpha: 1, y: 0, duration: 0.9, ease: "expo.out", stagger: 0.08, delay, clearProps: "transform,opacity,visibility" });
    if (active.length) {
      g.fromTo(active, FROM_CARD, { ...TO_CARD, stagger: 0.06, delay: delay + 0.08 });
    }
  } else {
    heads.forEach((el) => el.animate([{ opacity: 0, transform: "translateY(16px)" }, { opacity: 1, transform: "none" }], { duration: 800, easing: EASE, fill: "backwards", delay: delay * 1000 }));
    active.forEach((el, i) => el.animate(
      [{ opacity: 0, transform: "translateY(22px)" }, { opacity: 1, transform: "none" }],
      { duration: 800, easing: EASE, fill: "backwards", delay: (delay + 0.08 + i * 0.06) * 1000 },
    ));
  }
  active.forEach((el, i) => queueReveal(() => reveal(el), delay + 0.35 + i * 0.06));

  if (scrollTriggerReady()) {
    archive.forEach((el) => {
      window.gsap.set(el, { autoAlpha: 0, y: 24 });
      window.ScrollTrigger.create({
        trigger: el,
        start: "top 92%",
        once: true,
        onEnter: () => {
          window.gsap.fromTo(el, { autoAlpha: 0, y: 24 }, { autoAlpha: 1, y: 0, duration: 0.8, ease: "power3.out", clearProps: "transform,opacity,visibility" });
          setTimeout(() => reveal(el, false), 250);
        },
      });
    });
  } else {
    archive.forEach((el) => reveal(el, false));
  }
}

function skipIntro() {
  if (intro && intro.isActive()) intro.progress(1);
  const g = window.gsap;
  if (g) {
    for (const el of document.querySelectorAll("#board .block-active .lead, #board .section-head")) {
      g.getTweensOf(el).forEach((tween) => tween.progress(1));
    }
  }
  while (pendingReveals.length) {
    const { call, fn } = pendingReveals.shift();
    call.kill();
    fn();
  }
}

function slideIn(el, i) {
  if (!canAnimate()) return;
  if (!el.matches(".lead") && el.querySelector(".lead")) {
    el.querySelectorAll(".lead").forEach((child, j) => slideIn(child, i + j));
    return;
  }
  const lead = el.matches(".lead") ? el : null;
  if (lead) lead.classList.add("is-pre");
  const g = gsapReady() ? window.gsap : null;
  if (g) {
    g.fromTo(el, { autoAlpha: 0, y: 18 }, { autoAlpha: 1, y: 0, duration: 0.7, ease: "power3.out", delay: i * 0.08, clearProps: "transform,opacity,visibility" });
  } else {
    el.animate([{ opacity: 0, transform: "translateY(18px)" }, { opacity: 1, transform: "none" }], { duration: 700, easing: EASE, delay: i * 80, fill: "backwards" });
  }
  if (lead) {
    addTransient(lead, "is-new", 3200);
    setTimeout(() => reveal(lead), 300 + i * 80);
  }
}

function removeAnimated(el, board) {
  el.setAttribute("data-leaving", "");
  el.style.pointerEvents = "none";
  const done = () => {
    const rects = captureRects(board, "[data-flip]");
    el.remove();
    flip(board, "[data-flip]", rects);
  };
  if (!canAnimate() || !shown(el)) {
    done();
    return;
  }
  const g = gsapReady() ? window.gsap : null;
  if (g) {
    g.to(el, { autoAlpha: 0, y: -10, filter: "saturate(0)", duration: 0.45, ease: "power2.in", onComplete: done });
  } else {
    el.animate([{ opacity: 1, transform: "none" }, { opacity: 0, transform: "translateY(-10px)" }], { duration: 450, easing: "ease-in", fill: "forwards" }).onfinish = done;
  }
}

// Later renders: only what changed moves.
function animateChanges(prev) {
  const motion = canAnimate();
  const ticks = new Map();
  for (const el of document.querySelectorAll(".page [data-anim]")) {
    if (!shown(el)) continue;
    const key = el.dataset.anim;
    const holder = el.closest("[data-pick]");
    if (holder && !prev.picks.has(holder.dataset.pick)) continue;
    const next = readValue(el);
    const before = prev.values.get(key);
    if (!before) {
      addTransient(el, "flash-new");
      continue;
    }
    if (before.v === next) continue;
    if (el.dataset.fmt === "text" || before.v == null || next == null) {
      addTransient(el, "flash-new");
      continue;
    }
    const dir = next > before.v ? "up" : "down";
    addTransient(el, `flash-${dir}`);
    if (motion) {
      if (el.hasAttribute("data-roll")) roll(el, before.text, el.textContent, dir);
      else countUp(el, before.v, next, FORMATTERS[el.dataset.fmt], 900);
    }
    if (holder && (key.endsWith(":price") || !ticks.has(holder))) ticks.set(holder, dir);
  }
  for (const [holder, dir] of ticks) {
    const card = holder.querySelector(".card");
    if (card) addTransient(card, `tick-${dir}`);
  }
  if (!motion) return;
  for (const lead of document.querySelectorAll("#board .lead[data-tone]")) {
    const before = prev.tones.get(lead.dataset.key);
    const tone = lead.dataset.tone;
    if (before && before !== tone && (tone === "hit" || tone === "bull") && before !== "bull") {
      setTimeout(() => burstAt(lead), 500);
    }
  }
}

// ---------------------------------------------------------------------------
// Rendering.

function model() {
  const demo = isLocalDemo(location);
  const picks = demo && state.demoDeleted.size
    ? state.picks.filter((pick) => !state.demoDeleted.has(pickKey(pick)))
    : state.picks;
  return {
    picks,
    pricesDoc: state.pricesDoc,
    sort: state.sort,
    filter: state.filter,
    tab: state.tab,
    checkedAt: state.checkedAt,
    error: state.error,
    loading: state.loading,
    loaded: state.loaded,
    openKeys: state.openKeys,
    expandedKeys: state.expandedKeys,
    pending: state.pending,
    stopped: state.stopped,
    daytrades: state.daytrades || emptyDaytrades(),
    daytradesError: state.daytradesError,
    daytradesLoaded: state.daytradesLoaded,
    daycalls: state.daycalls || emptyDaycalls(),
    daycallsError: state.daycallsError,
    daycallsLoaded: state.daycallsLoaded,
    now: new Date(),
  };
}

function render(kind = "data") {
  const board = document.getElementById("board");
  const summary = document.getElementById("summary");
  if (!board || !summary) return;
  applyTab(state.tab);
  const m = model();
  const first = !seen.ready && state.loaded;
  const motion = canAnimate();
  const rects = seen.ready && motion ? captureRects(board, "[data-flip]") : null;
  const added = [];
  const hooks = seen.ready
    ? { onAdd: (el) => added.push(el), onRemove: (el) => removeAnimated(el, board) }
    : {};
  morphHtml(summary, renderStats(m));
  const tape = document.getElementById("tape");
  if (tape) morphHtml(tape, renderTape(m));
  morphHtml(board, renderBoard(m), hooks);
  const dayBoard = document.getElementById("day-board");
  if (dayBoard) morphHtml(dayBoard, renderDayTradesBoard(m));
  patchDaytradeStatus(m);
  const select = document.getElementById("sort");
  if (select && select.value !== state.sort) select.value = state.sort;
  patchStatus();
  tickCountdown();
  layoutRangeLabels(board);
  if (!state.loaded) return;

  if (first) {
    entrance(board);
  } else if (seen.ready) {
    if (kind !== "sort" && kind !== "filter") animateChanges(seen);
    if (rects) flip(board, "[data-flip]", rects);
    added.forEach((el, i) => slideIn(el, i));
  }
  const updated = m.pricesDoc?.updated ?? null;
  if (seen.ready && updated !== seen.updated && bg) bg.pulse();
  const next = snapshot();
  seen = { ready: true, ...next, updated };
  setMood(m);
  syncExpandedSnap();
}

// Range-bar labels: spacing keeps them apart in normal cases; if long prices on
// a narrow card would still touch, drop the crowded label to a second row.
// Runs after every render (the morph resets classes), on resize and once
// webfonts settle.
function layoutRangeLabels(root = document) {
  for (const row of root.querySelectorAll(".rb-labels")) {
    const labels = [...row.children];
    for (const el of labels) el.classList.remove("rb-l-low");
    let stacked = false;
    let right = -Infinity;
    let lowRight = -Infinity;
    for (const el of labels) {
      const r = el.getBoundingClientRect();
      if (!r.width) continue;
      if (r.left < right + 6 && r.left >= lowRight + 6) {
        el.classList.add("rb-l-low");
        lowRight = r.right;
        stacked = true;
      } else {
        right = r.right;
      }
    }
    row.classList.toggle("is-stacked", stacked);
  }
}

let rangeFrame = 0;
function queueRangeLayout() {
  if (rangeFrame) return;
  rangeFrame = requestAnimationFrame(() => {
    rangeFrame = 0;
    layoutRangeLabels();
  });
}

// Aurora tint follows the average day change of active leads (market mood).
function setMood(m) {
  if (!bg) return;
  const days = (m.picks || [])
    .map((pick) => quoteFor(pick, m.pricesDoc))
    .filter(Boolean)
    .map((quote) => num(quote.changePct))
    .filter((v) => v != null);
  const avg = days.length ? days.reduce((a, b) => a + b, 0) / days.length : 0;
  bg.setMood(Math.max(-1, Math.min(1, avg / 3)));
}

let lastPricesShown = null;

function patchStatus() {
  const now = new Date();
  const pricesAt = document.getElementById("prices-at");
  if (pricesAt) {
    const text = state.loaded ? formatPT(state.pricesDoc.updated) : "—";
    if (pricesAt.textContent !== text) {
      pricesAt.textContent = text;
      if (lastPricesShown != null && !reducedMotion()) addTransient(pricesAt, "flash-new");
      lastPricesShown = text;
    }
  }
  const checked = document.getElementById("checked-at");
  if (checked) {
    const text = formatPT(state.checkedAt);
    if (checked.textContent !== text) {
      checked.textContent = text;
      if (!reducedMotion()) addTransient(checked, "flash-tick");
    }
  }
  const note = document.getElementById("status-note");
  if (note) {
    note.textContent = statusMessage({ ...state, now });
    note.className = state.error ? "status-note bad" : "status-note";
  }
  const mode = dotMode({ ...state, now });
  const live = document.getElementById("live");
  if (live) live.className = `live ${mode}`;
  const label = document.getElementById("live-label");
  if (label) label.textContent = LIVE_LABEL[mode];
  patchDaytradeStatus({ ...state, daytrades: state.daytrades || emptyDaytrades(), daycalls: state.daycalls || emptyDaycalls(), now });
}

function patchDaytradeStatus(m) {
  const doc = m?.daytrades || emptyDaytrades();
  const calls = m?.daycalls || emptyDaycalls();
  const session = document.getElementById("dt-session");
  if (session) {
    const day = calls.sessionDate || doc.sessionDate;
    const text = day ? formatDay(day) : "—";
    if (session.textContent !== text) session.textContent = text;
  }
  const note = document.getElementById("dt-status-note");
  if (note) {
    const error = m?.daycallsError || m?.daytradesError;
    const updated = calls.updated || doc.updated;
    note.textContent = error ? error : (updated ? `Updated ${formatPT(updated)}` : "");
    note.className = error ? "status-note bad" : "status-note";
  }
}

// ---------------------------------------------------------------------------
// Polling.

const SORT_STORE = "stock-tracker:sort";
const FILTER_STORE = "stock-tracker:horizon-filter";
const PENDING_STORE = "stock-tracker:pending-deletes";
let pollTimer = null;
let lastPollAt = Date.now();

function loadSort() {
  try {
    const saved = window.localStorage.getItem(SORT_STORE);
    return SORT_VALUES.has(saved) ? saved : "newest";
  } catch {
    return "newest";
  }
}

function saveSort(value) {
  try {
    window.localStorage.setItem(SORT_STORE, value);
  } catch {
    // Private mode or storage disabled: the in-memory sort still holds.
  }
}

function loadFilter() {
  try {
    const saved = window.localStorage.getItem(FILTER_STORE);
    return FILTER_VALUES.has(saved) ? saved : "all";
  } catch {
    return "all";
  }
}

function saveFilter(value) {
  try {
    window.localStorage.setItem(FILTER_STORE, value);
  } catch {
    // Storage disabled: the in-memory filter still holds.
  }
}

function loadPending() {
  const out = new Map();
  try {
    const raw = JSON.parse(window.localStorage.getItem(PENDING_STORE) || "{}");
    const now = Date.now();
    for (const [id, ts] of Object.entries(raw || {})) {
      if (typeof id === "string" && Number.isFinite(ts) && now - ts < PENDING_DELETE_MS) out.set(id, ts);
    }
  } catch {
    // Unreadable storage: start clean.
  }
  return out;
}

function savePending() {
  try {
    window.localStorage.setItem(PENDING_STORE, JSON.stringify(Object.fromEntries(state.pending)));
  } catch {
    // Storage disabled: pending marks last for this page view only.
  }
}

// Drop marks that expired or whose lead is already gone from picks.json.
function prunePending() {
  const now = Date.now();
  const ids = new Set(state.picks.map(pickKey));
  let changed = false;
  for (const [id, ts] of state.pending) {
    if (now - ts >= PENDING_DELETE_MS || (state.loaded && !ids.has(id))) {
      state.pending.delete(id);
      changed = true;
    }
  }
  if (changed) savePending();
  return changed;
}

function pollLine() {
  const line = document.getElementById("poll-line");
  if (!line) return;
  const interval = pollInterval(location);
  line.style.animation = "none";
  void line.offsetWidth;
  line.style.animation = "";
  line.style.animationDuration = `${interval}ms`;
  line.style.animationDelay = `${-Math.min(interval, Date.now() - lastPollAt)}ms`;
}

function tickCountdown() {
  const interval = pollInterval(location);
  const left = Math.max(0, interval - (Date.now() - lastPollAt));
  const secs = Math.ceil(left / 1000);
  const text = `0:${String(Math.min(59, secs)).padStart(2, "0")}`;
  const shownText = secs >= 60 ? "1:00" : text;
  for (const el of document.querySelectorAll("[data-countdown]")) {
    if (el.textContent !== shownText) el.textContent = shownText;
  }
  const ring = document.querySelector(".cd-fg");
  if (ring) ring.style.strokeDashoffset = String(((left / interval) * 100).toFixed(2));
  const age = document.querySelector("[data-quote-age]");
  if (age && state.loaded) {
    const t = quoteAge(state.pricesDoc.updated);
    if (age.textContent !== t) age.textContent = t;
  }
}

function scheduleNext() {
  clearTimeout(pollTimer);
  lastPollAt = Date.now();
  pollTimer = setTimeout(poll, pollInterval(location));
}

function timedFetch(url, options) {
  const signal = typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function"
    ? AbortSignal.timeout(20000)
    : undefined;
  return fetch(url, signal ? { ...options, signal } : options);
}

async function poll() {
  if (polling) return;
  polling = true;
  clearTimeout(pollTimer);
  const dayP = loadDaytradeFile(timedFetch, location, Date.now()).then(
    (text) => ({ text }),
    (error) => ({ error }),
  );
  const callsP = loadDaycallsFile(timedFetch, location, Date.now()).then(
    (text) => ({ text }),
    (error) => ({ error }),
  );
  try {
    const { picksText, pricesText, stoppedText } = await loadDataFiles(timedFetch, location, Date.now());
    const dayChanged = applyDaytradeResult(await dayP);
    const callsChanged = applyDaycallsResult(await callsP);
    const picksDoc = JSON.parse(picksText);
    const pricesDoc = JSON.parse(pricesText);
    let stoppedDoc = { stopped: [] };
    try { stoppedDoc = JSON.parse(stoppedText || '{"stopped":[]}'); } catch { stoppedDoc = { stopped: [] }; }
    state.checkedAt = new Date().toISOString();
    state.error = null;
    state.loading = false;
    const changed = picksText !== state.picksText || pricesText !== state.pricesText || stoppedText !== state.stoppedText || !state.loaded || dayChanged || callsChanged;
    state.picksText = picksText;
    state.pricesText = pricesText;
    state.stoppedText = stoppedText;
    state.loaded = true;
    scheduleNext();
    // Same bytes as last time: refresh the clock only, keep everything else.
    if (!changed) {
      const expired = prunePending();
      if (expired) render();
      else patchStatus();
      pollLine();
      return;
    }
    state.picks = Array.isArray(picksDoc?.picks) ? picksDoc.picks.filter((pick) => pick && typeof pick === "object") : [];
    state.stopped = Array.isArray(stoppedDoc?.stopped) ? stoppedDoc.stopped.filter((row) => row && typeof row === "object") : [];
    state.pricesDoc = {
      updated: pricesDoc?.updated ?? null,
      prices: pricesDoc?.prices && typeof pricesDoc.prices === "object" ? pricesDoc.prices : {},
    };
    prunePending();
    render("data");
    pollLine();
  } catch {
    try { applyDaytradeResult(await dayP); } catch { /* daytrades stay as last good snapshot */ }
    try { applyDaycallsResult(await callsP); } catch { /* calls stay as last good snapshot */ }
    state.checkedAt = new Date().toISOString();
    state.loading = false;
    state.error = "Couldn't refresh data. Will try again shortly.";
    scheduleNext();
    if (!state.loaded) render();
    else patchStatus();
    pollLine();
  } finally {
    polling = false;
  }
}

// ---------------------------------------------------------------------------
// Delete flow: confirm dialog → GitHub issue (default), Worker (optional), or
// an in-memory simulation in local demo mode.

const MODAL_HTML = `<dialog id="confirm" class="modal" aria-labelledby="confirm-title" aria-describedby="confirm-desc">
  <form method="dialog" class="modal-card" novalidate>
    <span class="modal-border" aria-hidden="true"></span>
    <div class="modal-icon" aria-hidden="true"><span class="mi-ring"></span><span class="mi-ring mi-ring-2"></span>${ICONS.trash}</div>
    <p class="modal-kicker">Shared delete</p>
    <h2 id="confirm-title" class="modal-title">Delete <span data-f="ticker"></span> for everyone?</h2>
    <div id="confirm-desc" class="modal-desc">
      <p>This removes <b data-f="ticker"></b><span data-f="company"></span> for everyone.</p>
      <p data-mode="issue">You'll be taken to GitHub to confirm — press <b>Create</b> / <b>Submit new issue</b>. Requires a GitHub account on the allowlist.</p>
      <p data-mode="endpoint">Enter the shared passcode. The Stock Bot workflow removes it from the repo for both of you.</p>
      <p data-mode="demo" class="modal-demo">Demo mode: nothing leaves this page. The lead is removed locally to preview the effect.</p>
    </div>
    <label class="field" data-mode="endpoint"><span class="field-k">Passcode</span><input type="password" id="confirm-pass" name="passcode" autocomplete="off" spellcheck="false"></label>
    <p class="modal-error" role="alert"></p>
    <div class="modal-actions">
      <button type="button" class="btn btn-ghost" data-act="cancel" data-ripple data-magnetic>Cancel</button>
      <button type="submit" class="btn btn-danger" data-act="confirm" data-ripple data-magnetic><span data-f="cta">Continue on GitHub</span></button>
    </div>
    <p class="modal-id"><span>id</span> <code data-f="id"></code></p>
  </form>
</dialog>`;

const modal = { el: null, pick: null, opener: null, busy: false };

function deleteMode() {
  if (isLocalDemo(location)) return "demo";
  return DELETE_ENDPOINT ? "endpoint" : "issue";
}

function setupModal() {
  const holder = document.createElement("div");
  holder.innerHTML = MODAL_HTML;
  const dialog = holder.firstElementChild;
  if (typeof dialog.showModal !== "function") return;
  document.body.appendChild(dialog);
  modal.el = dialog;
  dialog.addEventListener("cancel", (event) => {
    event.preventDefault();
    closeModal();
  });
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) closeModal();
    if (event.target.closest?.("[data-act=cancel]")) closeModal();
  });
  dialog.querySelector("form").addEventListener("submit", (event) => {
    event.preventDefault();
    confirmDelete();
  });
}

function openModal(pick, opener) {
  if (!modal.el) {
    // No <dialog> support: plain confirm, same outcomes.
    const ok = window.confirm(`This removes ${pick.ticker} for everyone. You'll be taken to GitHub to confirm. Requires a GitHub account on the allowlist.`);
    if (ok) {
      modal.pick = pick;
      confirmDelete();
    }
    return;
  }
  const dialog = modal.el;
  const mode = deleteMode();
  modal.pick = pick;
  modal.opener = opener;
  modal.busy = false;
  for (const el of dialog.querySelectorAll("[data-f=ticker]")) el.textContent = String(pick.ticker || "");
  dialog.querySelector("[data-f=company]").textContent = pick.company ? ` (${pick.company})` : "";
  dialog.querySelector("[data-f=id]").textContent = String(pick.id || "");
  dialog.querySelector("[data-f=cta]").textContent = mode === "issue" ? "Continue on GitHub ↗" : (mode === "demo" ? "Delete (demo)" : "Delete for everyone");
  for (const el of dialog.querySelectorAll("[data-mode]")) el.hidden = el.dataset.mode !== mode;
  const error = dialog.querySelector(".modal-error");
  error.textContent = "";
  const pass = dialog.querySelector("#confirm-pass");
  pass.value = "";
  dialog.querySelector("[data-act=confirm]").disabled = false;
  dialog.classList.remove("is-closing");
  dialog.showModal();
  document.documentElement.classList.add("modal-open");
  if (bg) bg.hold(true);
  const focusTarget = mode === "endpoint" ? pass : dialog.querySelector("[data-act=cancel]");
  focusTarget.focus();
  if (canAnimate()) {
    dialog.querySelector(".modal-card").animate(
      [{ opacity: 0, transform: "translateY(24px) scale(0.94)", filter: "blur(10px)" }, { opacity: 1, transform: "none", filter: "blur(0)" }],
      { duration: 520, easing: EASE },
    );
  }
}

function closeModal() {
  const dialog = modal.el;
  if (!dialog || !dialog.open || dialog.classList.contains("is-closing")) return;
  let finished = false;
  const card = dialog.querySelector(".modal-card");
  const finish = () => {
    if (finished) return;
    finished = true;
    card.getAnimations().forEach((animation) => animation.cancel());
    dialog.classList.remove("is-closing");
    dialog.close();
    document.documentElement.classList.remove("modal-open");
    if (bg) bg.hold(false);
    const opener = modal.opener;
    if (opener && opener.isConnected && !opener.disabled) opener.focus();
    else document.querySelector(`[data-key="${CSS.escape(pickKey(modal.pick || {}))}"] .card`)?.focus?.();
  };
  if (!canAnimate()) {
    finish();
    return;
  }
  dialog.classList.add("is-closing");
  card.animate(
    [{ opacity: 1, transform: "none" }, { opacity: 0, transform: "translateY(12px) scale(0.96)" }],
    { duration: 220, easing: "ease-in", fill: "forwards" },
  ).onfinish = finish;
  setTimeout(finish, 400);
}

function markPending(pick) {
  state.pending.set(pickKey(pick), Date.now());
  savePending();
  render("pending");
}

async function confirmDelete() {
  const pick = modal.pick;
  if (!pick || modal.busy) return;
  const mode = deleteMode();
  if (mode === "demo") {
    closeModal();
    markPending(pick);
    setTimeout(() => {
      state.demoDeleted.add(pickKey(pick));
      state.pending.delete(pickKey(pick));
      savePending();
      render("data");
    }, 1400);
    return;
  }
  if (mode === "issue") {
    window.open(deleteIssueUrl(pick), "_blank", "noopener,noreferrer");
    markPending(pick);
    closeModal();
    return;
  }
  const dialog = modal.el;
  const error = dialog?.querySelector(".modal-error");
  const passcode = dialog?.querySelector("#confirm-pass")?.value || "";
  if (!passcode) {
    if (error) error.textContent = "Enter the passcode first.";
    return;
  }
  modal.busy = true;
  const button = dialog.querySelector("[data-act=confirm]");
  button.disabled = true;
  try {
    const res = await timedFetch(DELETE_ENDPOINT, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: pick.id, passcode }),
    });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(typeof body?.error === "string" ? body.error : `Request failed (${res.status})`);
    }
    markPending(pick);
    modal.busy = false;
    closeModal();
  } catch (err) {
    modal.busy = false;
    button.disabled = false;
    if (error) error.textContent = `Could not delete: ${err?.message || "network error"}.`;
  }
}

// ---------------------------------------------------------------------------
// Intro: HUD frame draws, wordmark decodes, stats and cards rise. Once per load.

function scramble(el, duration = 1000) {
  const final = el.dataset.text || el.textContent;
  if (!canAnimate()) return;
  const chars = [...final];
  el.textContent = "";
  const spans = chars.map((c) => {
    const span = document.createElement("span");
    span.className = "ch";
    span.textContent = c === " " ? " " : c;
    el.appendChild(span);
    return span;
  });
  const widths = spans.map((span) => span.getBoundingClientRect().width);
  spans.forEach((span, i) => { span.style.width = `${widths[i]}px`; });
  el.classList.add("is-scrambling");
  const glyphs = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789#$%&▲▼";
  const start = performance.now();
  let lastSwap = 0;
  const step = (t) => {
    const p = (t - start) / duration;
    const swap = t - lastSwap > 55;
    if (swap) lastSwap = t;
    spans.forEach((span, i) => {
      if (chars[i] === " ") return;
      const at = 0.2 + (i / chars.length) * 0.7;
      if (p >= at) {
        if (!span.classList.contains("on")) {
          span.textContent = chars[i];
          span.classList.add("on");
        }
      } else if (swap) {
        span.textContent = glyphs[(Math.random() * glyphs.length) | 0];
      }
    });
    if (p < 1) {
      requestAnimationFrame(step);
    } else {
      el.textContent = final;
      el.classList.remove("is-scrambling");
      el.classList.add("is-lit");
    }
  };
  requestAnimationFrame(step);
}

function playIntro() {
  const root = document.documentElement;
  const wm = document.querySelector(".wordmark .wm");
  if (!canAnimate()) {
    root.classList.remove("intro-pending");
    return;
  }
  if (!gsapReady()) {
    root.classList.remove("intro-pending");
    const items = document.querySelectorAll(".topbar, .hero-main > *, .hero-side .meta, #summary .stat, .tape, .legend");
    items.forEach((el, i) => el.animate(
      [{ opacity: 0, transform: "translateY(18px)" }, { opacity: 1, transform: "none" }],
      { duration: 900, easing: EASE, delay: i * 60, fill: "backwards" },
    ));
    if (wm) scramble(wm, 1000);
    return;
  }
  const g = window.gsap;
  const tl = g.timeline({ defaults: { ease: "expo.out" } });
  tl.fromTo(".topbar", { autoAlpha: 0, y: -26 }, { autoAlpha: 1, y: 0, duration: 0.9, clearProps: "transform" }, 0)
    .fromTo(".hero-frame .fl-t, .hero-frame .fl-b", { scaleX: 0 }, { scaleX: 1, duration: 1.2, ease: "power3.inOut", stagger: 0.1 }, 0.05)
    .fromTo(".hero-frame .fl-l, .hero-frame .fl-r", { scaleY: 0 }, { scaleY: 1, duration: 1, ease: "power3.inOut" }, 0.2)
    .fromTo(".hero-frame .fc", { autoAlpha: 0, scale: 0.3 }, { autoAlpha: 1, scale: 1, duration: 0.7, stagger: 0.05 }, 0.4)
    .fromTo(".hero-frame .fx", { autoAlpha: 0, x: -10 }, { autoAlpha: 1, x: 0, duration: 0.7, stagger: 0.12 }, 0.7)
    .fromTo(".kicker", { autoAlpha: 0, x: -16 }, { autoAlpha: 1, x: 0, duration: 0.8 }, 0.1)
    .fromTo(".wordmark .wm", { autoAlpha: 0, y: 26, filter: "blur(16px)" }, { autoAlpha: 1, y: 0, filter: "blur(0px)", duration: 1.1, clearProps: "filter" }, 0.08)
    .add(() => { if (wm) scramble(wm, 1050); }, 0.1)
    .fromTo(".wordmark .wm-sub", { autoAlpha: 0, x: -24 }, { autoAlpha: 1, x: 0, duration: 1.1 }, 0.45)
    .fromTo(".tagline", { autoAlpha: 0, y: 18, filter: "blur(8px)" }, { autoAlpha: 1, y: 0, filter: "blur(0px)", duration: 1, clearProps: "filter" }, 0.55)
    .fromTo(".hero-side .meta, .hero-side .status-note", { autoAlpha: 0, y: 18 }, { autoAlpha: 1, y: 0, duration: 1 }, 0.5)
    .fromTo("#summary .stat", { autoAlpha: 0, y: 16 },
      { autoAlpha: 1, y: 0, duration: 0.9, stagger: 0.06, clearProps: "transform" }, 0.55)
    .fromTo(".legend", { autoAlpha: 0, y: 16 }, { autoAlpha: 1, y: 0, duration: 0.9, clearProps: "transform" }, 0.7)
    .fromTo(".tape", { autoAlpha: 0, y: 20 }, { autoAlpha: 1, y: 0, duration: 1, clearProps: "transform" }, 0.8)
    .fromTo("#board", { autoAlpha: 0 }, { autoAlpha: 1, duration: 0.6 }, 0.75);
  intro = tl;
  root.classList.remove("intro-pending");

  const skip = (event) => {
    if (event.type === "keydown" && !["Escape", "Enter", " "].includes(event.key)) return;
    skipIntro();
    window.removeEventListener("pointerdown", skip, true);
    window.removeEventListener("keydown", skip, true);
  };
  window.addEventListener("pointerdown", skip, true);
  window.addEventListener("keydown", skip, true);
  setTimeout(() => {
    window.removeEventListener("pointerdown", skip, true);
    window.removeEventListener("keydown", skip, true);
  }, 3500);

  if (scrollTriggerReady()) {
    g.registerPlugin(window.ScrollTrigger);
    g.fromTo(".footer", { autoAlpha: 0, y: 50 }, {
      autoAlpha: 1, y: 0, duration: 1.2, ease: "expo.out", clearProps: "transform",
      scrollTrigger: { trigger: ".footer", start: "top 95%", once: true },
    });
  }
}

// ---------------------------------------------------------------------------
// Events.

function onChange(event) {
  const target = event.target;
  if (!target || target.id !== "sort") return;
  if (!SORT_VALUES.has(target.value)) return;
  state.sort = target.value;
  saveSort(state.sort);
  render("sort");
}

function onClick(event) {
  const tabButton = event.target.closest?.("[data-tab]");
  if (tabButton) {
    const tab = tabFromHash("#" + (tabButton.dataset.tab || ""));
    if (tab !== state.tab) {
      state.tab = tab;
      const hash = tab === "day-trades" ? "#day-trades" : "#leads";
      if (location.hash !== hash) history.replaceState(null, "", hash);
      applyTab(tab);
      render("tab");
    }
    event.preventDefault();
    return;
  }
  const filterButton = event.target.closest?.("[data-filter]");
  if (filterButton) {
    const value = filterButton.dataset.filter;
    if (FILTER_VALUES.has(value) && value !== state.filter) {
      state.filter = value;
      saveFilter(value);
      render("filter");
      document.querySelector(`.seg-btn[data-filter="${value}"]`)?.focus({ preventScroll: true });
    }
    return;
  }
  const sortButton = event.target.closest?.("[data-sort]");
  if (sortButton) {
    state.sort = nextSort(state.sort, sortButton.dataset.sort);
    saveSort(state.sort);
    render("sort");
    return;
  }
  const del = event.target.closest?.("[data-delete]");
  if (del) {
    const pick = state.picks.find((item) => pickKey(item) === del.dataset.delete);
    if (pick && canDelete(pick)) openModal(pick, del);
    return;
  }
  const toggle = event.target.closest?.("[data-expand]");
  if (toggle) {
    toggleLead(toggle);
    return;
  }
  const summary = event.target.closest?.("details.why > summary");
  if (summary) animateWhy(event, summary);
}

function setLeadOpen(article, open) {
  if (!article) return;
  article.classList.toggle("is-open", open);
  const button = article.querySelector("[data-expand]");
  const panel = article.querySelector(".lead-detail-wrap");
  if (button) button.setAttribute("aria-expanded", open ? "true" : "false");
  if (panel) {
    if (open) panel.removeAttribute("inert");
    else panel.setAttribute("inert", "");
  }
}

function toggleLead(button) {
  const article = button.closest(".lead");
  if (!article) return;
  const key = button.getAttribute("data-expand") || article.getAttribute("data-key");
  const open = !article.classList.contains("is-open");
  setLeadOpen(article, open);
  if (key) {
    if (open) state.expandedKeys.add(key);
    else state.expandedKeys.delete(key);
  }
  syncExpandedSnap();
}

// Smooth height open/close; the native <details> still owns state, keyboard
// and screen reader semantics.
function animateWhy(event, summary) {
  if (!canAnimate()) return;
  const details = summary.parentElement;
  const body = details.querySelector(".why-body");
  if (!body) return;
  event.preventDefault();
  if (details.dataset.animating) return;
  details.dataset.animating = "1";
  const done = () => {
    body.style.height = "";
    body.style.overflow = "";
    delete details.dataset.animating;
  };
  if (!details.open) {
    details.open = true;
    const h = body.scrollHeight;
    body.style.overflow = "hidden";
    body.animate([{ height: "0px", opacity: 0 }, { height: `${h}px`, opacity: 1 }], { duration: 520, easing: EASE }).onfinish = done;
    details.querySelectorAll(".reasons > li").forEach((li, i) => li.animate(
      [{ opacity: 0, transform: "translateY(-10px)", filter: "blur(6px)" }, { opacity: 1, transform: "none", filter: "blur(0)" }],
      { duration: 520, delay: 80 + i * 70, easing: EASE, fill: "backwards" },
    ));
  } else {
    const h = body.offsetHeight;
    body.style.overflow = "hidden";
    body.animate([{ height: `${h}px`, opacity: 1 }, { height: "0px", opacity: 0 }], { duration: 380, easing: "cubic-bezier(.4,0,.2,1)" }).onfinish = () => {
      details.open = false;
      done();
    };
  }
}

// Remember which "why" sections are open so re-renders restore them.
function onToggle(event) {
  const el = event.target;
  if (!el || el.tagName !== "DETAILS" || !el.classList.contains("why")) return;
  const key = el.getAttribute("data-why");
  if (!key) return;
  if (el.open) state.openKeys.add(key);
  else state.openKeys.delete(key);
}

const LOOP_VIDEO_ID = "_PhjyyK1dIk";
const YT_IFRAME_API = "https://www.youtube.com/iframe_api";

const sound = {
  player: null,
  ready: false,
  wantOn: true,
  unlocked: false,
};

function soundButton() {
  return document.getElementById("sound-toggle");
}

function paintSoundButton() {
  const btn = soundButton();
  if (!btn) return;
  const label = btn.querySelector(".sound-label");
  btn.classList.remove("is-pending", "is-on", "is-muted");
  if (!sound.wantOn) {
    btn.classList.add("is-muted");
    btn.setAttribute("aria-pressed", "false");
    btn.setAttribute("aria-label", "Unmute sound");
    if (label) label.innerHTML = "Muted";
    return;
  }
  if (!sound.unlocked) {
    btn.classList.add("is-pending");
    btn.setAttribute("aria-pressed", "false");
    btn.setAttribute("aria-label", "Enable sound");
    if (label) label.innerHTML = '<span class="sound-lead">Enable&nbsp;</span>Sound';
    return;
  }
  btn.classList.add("is-on");
  btn.setAttribute("aria-pressed", "true");
  btn.setAttribute("aria-label", "Mute sound");
  if (label) label.innerHTML = "Sound";
}

function applyWantedPlayback() {
  const player = sound.player;
  if (!player || !sound.ready) return;
  try {
    if (!sound.wantOn) {
      if (typeof player.mute === "function") player.mute();
      return;
    }
    if (typeof player.unMute === "function") player.unMute();
    if (typeof player.setVolume === "function") player.setVolume(30);
    if (typeof player.playVideo === "function") player.playVideo();
  } catch {
    // Autoplay may reject until a user gesture; the unlock path retries.
  }
}

function markUnlockedIfPlaying() {
  if (!sound.wantOn || !sound.player || !sound.ready) return false;
  try {
    const YT = window.YT;
    const playing = YT && YT.PlayerState
      ? sound.player.getPlayerState() === YT.PlayerState.PLAYING
      : false;
    const muted = typeof sound.player.isMuted === "function" ? sound.player.isMuted() : false;
    if (playing && !muted) {
      sound.unlocked = true;
      paintSoundButton();
      return true;
    }
  } catch {
    // Player not queryable yet.
  }
  return false;
}

function onLoopStateChange(event) {
  const YT = window.YT;
  if (!YT || !YT.PlayerState) return;
  if (event.data === YT.PlayerState.ENDED) {
    try {
      event.target.seekTo(0);
      event.target.playVideo();
    } catch {
      // loop=1 + playlist should still restart if seek fails.
    }
    return;
  }
  if (event.data !== YT.PlayerState.PLAYING) return;
  if (!sound.wantOn) {
    try { event.target.mute(); } catch { /* ignore */ }
    return;
  }
  try {
    if (event.target.isMuted()) {
      if (sound.unlocked) event.target.unMute();
    } else {
      sound.unlocked = true;
      paintSoundButton();
    }
  } catch {
    // Ignore API timing errors.
  }
}

function createLoopPlayer() {
  const host = document.getElementById("yt-player");
  const YT = window.YT;
  if (!host || !YT || !YT.Player || sound.player) return;
  try {
    sound.player = new YT.Player(host, {
      width: 1,
      height: 1,
      videoId: LOOP_VIDEO_ID,
      playerVars: {
        autoplay: 1,
        controls: 0,
        disablekb: 1,
        fs: 0,
        iv_load_policy: 3,
        loop: 1,
        modestbranding: 1,
        playsinline: 1,
        playlist: LOOP_VIDEO_ID,
        rel: 0,
        enablejsapi: 1,
        origin: location.origin,
      },
      events: {
        onReady(event) {
          sound.ready = true;
          sound.player = event.target;
          applyWantedPlayback();
          window.setTimeout(() => {
            if (!markUnlockedIfPlaying() && sound.wantOn && !sound.unlocked) {
              paintSoundButton();
            }
          }, 700);
        },
        onStateChange: onLoopStateChange,
        onError() {},
      },
    });
  } catch {
    sound.player = null;
  }
}

function onSoundToggle(event) {
  event.preventDefault();
  event.stopPropagation();
  if (sound.wantOn && sound.unlocked) {
    sound.wantOn = false;
    try { sound.player?.mute?.(); } catch { /* ignore */ }
  } else {
    sound.wantOn = true;
    sound.unlocked = true;
    applyWantedPlayback();
  }
  paintSoundButton();
  unlockClickAudio();
}

function unlockSoundFromGesture(event) {
  if (!sound.wantOn || sound.unlocked) return;
  const target = event && event.target;
  if (target && typeof target.closest === "function" && target.closest("#sound-toggle")) return;
  sound.unlocked = true;
  applyWantedPlayback();
  paintSoundButton();
  unlockClickAudio();
}


// ---------------------------------------------------------------------------
// iPod-style snap-and-click scrolling.
// CSS lock cards (or desktop rows) just under the sticky topbar. A short
// Web Audio tick plays once per snap change, but never when the header mute
// is on, and never on the initial page load.

const SNAP_CLICK_COOLDOWN_MS = 90;
const SNAP_SELECTORS = ".hero, .legend, .block, .lead";

const snap = {
  armed: false,
  lastKey: null,
  plays: 0,
  lastAt: 0,
  raf: 0,
  ctx: null,
};

function syncSnapPadding() {
  const bar = document.querySelector(".topbar");
  if (!bar) return;
  const pad = Math.round(bar.getBoundingClientRect().height) + 14;
  document.documentElement.style.setProperty("--snap-pad", `${Math.max(72, pad)}px`);
}

function syncExpandedSnap() {
  const open = !!document.querySelector(".lead.is-open");
  document.documentElement.classList.toggle("has-expanded-card", open);
}

function snapPadPx() {
  const n = parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop);
  return Number.isFinite(n) ? n : 76;
}

function activeSnapKey() {
  const pad = snapPadPx();
  const items = [...document.querySelectorAll(SNAP_SELECTORS)].filter(shown);
  if (!items.length) return null;
  let best = null;
  let bestScore = Infinity;
  for (const el of items) {
    const dist = el.getBoundingClientRect().top - pad;
    // Prefer the target already at or just past the snap line.
    const score = Math.abs(dist) + (dist > 10 ? 24 : 0);
    if (score < bestScore) {
      bestScore = score;
      best = el;
    }
  }
  if (!best) return null;
  const y = Math.round((best.getBoundingClientRect().top + window.scrollY) / 8) * 8;
  if (best.classList.contains("lead")) return `lead-row:${y}`;
  if (best.classList.contains("hero")) return "hero";
  if (best.classList.contains("legend")) return "legend";
  return `block:${best.getAttribute("data-key") || y}`;
}

function ensureClickContext() {
  if (snap.ctx) return snap.ctx;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) return null;
  try {
    snap.ctx = new AC();
  } catch {
    snap.ctx = null;
  }
  return snap.ctx;
}

function unlockClickAudio() {
  const ctx = ensureClickContext();
  if (ctx && ctx.state === "suspended") ctx.resume().catch(() => {});
}

// Crisp iPod click-wheel tick balanced to cut cleanly over the 30% background loop.
function playSnapClick() {
  if (!sound.wantOn) return false;
  const now = typeof performance !== "undefined" ? performance.now() : Date.now();
  if (now - snap.lastAt < SNAP_CLICK_COOLDOWN_MS) return false;
  const ctx = ensureClickContext();
  if (!ctx) return false;
  if (ctx.state === "suspended") {
    ctx.resume().catch(() => {});
    return false;
  }

  const t0 = ctx.currentTime;
  const master = ctx.createGain();
  master.gain.value = 0.9;
  master.connect(ctx.destination);

  // Tactile woody click body
  const osc = ctx.createOscillator();
  osc.type = "triangle";
  osc.frequency.setValueAtTime(1450, t0);
  osc.frequency.exponentialRampToValueAtTime(520, t0 + 0.02);
  const body = ctx.createGain();
  body.gain.setValueAtTime(0.0001, t0);
  body.gain.exponentialRampToValueAtTime(0.42, t0 + 0.0015);
  body.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.024);
  osc.connect(body);
  body.connect(master);
  osc.start(t0);
  osc.stop(t0 + 0.026);

  // Crisp mechanical click-wheel transient
  const nLen = Math.max(1, Math.floor(ctx.sampleRate * 0.016));
  const buf = ctx.createBuffer(1, nLen, ctx.sampleRate);
  const data = buf.getChannelData(0);
  for (let i = 0; i < nLen; i++) data[i] = (Math.random() * 2 - 1) * Math.exp((-i / nLen) * 5);
  const noise = ctx.createBufferSource();
  noise.buffer = buf;
  const bp = ctx.createBiquadFilter();
  bp.type = "bandpass";
  bp.frequency.value = 2600;
  bp.Q.value = 1.6;
  const tick = ctx.createGain();
  tick.gain.setValueAtTime(0.55, t0);
  tick.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.016);
  noise.connect(bp);
  bp.connect(tick);
  tick.connect(master);
  noise.start(t0);
  noise.stop(t0 + 0.018);

  snap.plays += 1;
  snap.lastAt = now;
  return true;
}

function noteSnapPosition(fromScroll) {
  const key = activeSnapKey();
  if (key == null) return;
  if (!snap.armed) {
    snap.lastKey = key;
    return;
  }
  if (key === snap.lastKey) return;
  snap.lastKey = key;
  if (fromScroll) playSnapClick();
}

function onSnapScroll() {
  if (snap.raf) return;
  snap.raf = requestAnimationFrame(() => {
    snap.raf = 0;
    noteSnapPosition(true);
  });
}

function armSnapClicks() {
  if (snap.armed) return;
  snap.lastKey = activeSnapKey();
  snap.armed = true;
}

function startSnapScroll() {
  syncSnapPadding();
  syncExpandedSnap();
  snap.lastKey = activeSnapKey();
  window.addEventListener("scroll", onSnapScroll, { passive: true });
  window.addEventListener("resize", () => {
    syncSnapPadding();
    snap.lastKey = activeSnapKey();
  }, { passive: true });
  const arm = () => armSnapClicks();
  window.addEventListener("wheel", arm, { passive: true });
  window.addEventListener("touchstart", arm, { passive: true });
  window.addEventListener("keydown", (event) => {
    if (/^(Arrow(Up|Down)|Page(Up|Down)|Home|End| )$/.test(event.key)) arm();
  });
  if (["localhost", "127.0.0.1"].includes(location.hostname)) {
    window.__snapDebug = {
      plays: () => snap.plays,
      key: activeSnapKey,
      armed: () => snap.armed,
      arm: armSnapClicks,
      reset() {
        snap.plays = 0;
        snap.lastAt = 0;
        snap.lastKey = activeSnapKey();
      },
      sound: () => ({ wantOn: sound.wantOn, unlocked: sound.unlocked }),
      setSound(wantOn, unlocked = wantOn) {
        sound.wantOn = !!wantOn;
        sound.unlocked = !!unlocked;
        paintSoundButton();
        if (sound.wantOn && sound.unlocked) unlockClickAudio();
      },
      play: playSnapClick,
      sync() {
        syncSnapPadding();
        syncExpandedSnap();
      },
    };
  }
}

function startLoopAudio() {
  paintSoundButton();
  const btn = soundButton();
  if (btn) btn.addEventListener("click", onSoundToggle);
  document.addEventListener("pointerdown", unlockSoundFromGesture, true);
  document.addEventListener("keydown", unlockSoundFromGesture, true);

  if (window.YT && window.YT.Player) {
    createLoopPlayer();
    return;
  }
  const previous = window.onYouTubeIframeAPIReady;
  window.onYouTubeIframeAPIReady = () => {
    if (typeof previous === "function") previous();
    createLoopPlayer();
  };
  if (!document.querySelector(`script[src="${YT_IFRAME_API}"]`)) {
    const script = document.createElement("script");
    script.src = YT_IFRAME_API;
    script.async = true;
    script.onerror = () => {};
    document.head.appendChild(script);
  }
}

function boot() {
  const board = document.getElementById("board");
  if (!board) return;
  startLoopAudio();
  startSnapScroll();
  state.sort = loadSort();
  state.filter = loadFilter();
  state.pending = loadPending();
  state.tab = tabFromHash(location.hash);
  state.daytrades = emptyDaytrades();
  state.daycalls = emptyDaycalls();
  applyTab(state.tab);
  window.addEventListener("hashchange", () => {
    const tab = tabFromHash(location.hash);
    if (tab === state.tab) return;
    state.tab = tab;
    applyTab(tab);
    render("tab");
  });
  document.addEventListener("change", onChange);
  document.addEventListener("click", onClick);
  document.addEventListener("toggle", onToggle, true);
  // Flat cursor spotlight only: cards never tilt or rotate on hover.
  installSpotlight(".lead .card");
  installMagnetic();
  installRipple();
  setupModal();

  const canvas = document.getElementById("bg");
  try {
    bg = startBackground(canvas, {
      reduced: reducedMotion(),
      coarse: !finePointer(),
      // Only for local headless screenshots; production keeps the cheaper default.
      preserve: ["localhost", "127.0.0.1"].includes(location.hostname),
    });
  } catch {
    bg = null;
  }
  if (!bg) document.documentElement.classList.add("no-webgl");

  window.addEventListener("resize", queueRangeLayout, { passive: true });
  document.fonts?.ready?.then(queueRangeLayout);

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") poll();
  });
  setInterval(() => {
    if (!document.hidden) tickCountdown();
  }, 1000);

  render();
  playIntro();
  poll();
}

if (typeof document !== "undefined") boot();
