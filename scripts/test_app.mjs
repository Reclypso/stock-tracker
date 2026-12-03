// node --test scripts/test_app.mjs
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  PERF_SINCE,
  calledSince,
  completedTrades,
  completedSummary,
  performanceSummary,
  renderBoard,
  renderStats,
  renderDayTradesBoard,
  tabFromHash,
  loadDataFiles,
  loadDaytradeFile,
  DAYTRADE_FILE,
  parseDaytrades,
  parseDaycalls,
  loadDaycallsFile,
  renderCallCard,
  DAYCALLS_FILE,
} from "../app.js";

function pick(overrides = {}) {
  return {
    id: "2026-11-27-NEW",
    ticker: "NEW",
    company: "New Co",
    dateCalled: "2026-11-27",
    calledAt: "2026-11-27T13:00:00Z",
    priceAtCall: 10,
    target: 12,
    targetBase: 12,
    targetBull: 15,
    stop: 8,
    grade: "B",
    horizon: "swing",
    thesis: "Medium-term: test thesis.",
    status: "closed",
    exitPrice: 12,
    exitDate: "2026-12-01",
    exitReason: "target",
    resultPct: 20,
    ...overrides,
  };
}

function stoppedRow(overrides = {}, pickOverrides = {}) {
  const base = pick({
    id: "2026-11-10-OLD",
    ticker: "OLD",
    dateCalled: "2026-11-10",
    calledAt: "2026-11-10T13:00:00Z",
    resultPct: -15,
    exitPrice: 8.5,
    exitDate: "2026-11-20",
    exitReason: "stop",
    ...pickOverrides,
  });
  return {
    stoppedDate: base.exitDate,
    closePrice: base.exitPrice,
    returnPct: base.resultPct,
    reason: "stop",
    pick: base,
    ...overrides,
  };
}

test("PERF_SINCE is the Nov 27 overhaul day", () => {
  assert.equal(PERF_SINCE, "2026-11-27");
});

test("calledSince keeps on-or-after cutover and drops earlier or missing dates", () => {
  const kept = calledSince([
    pick({ dateCalled: "2026-11-26", ticker: "EARLY" }),
    pick({ dateCalled: "2026-11-27", ticker: "EDGE" }),
    pick({ dateCalled: "2026-12-01", ticker: "LATE" }),
    pick({ dateCalled: "", ticker: "BLANK" }),
    pick({ dateCalled: undefined, ticker: "NONE" }),
  ]);
  assert.deepEqual(kept.map((t) => t.ticker), ["EDGE", "LATE"]);
});

test("completedTrades still returns the full unfiltered history", () => {
  const trades = completedTrades(
    [pick({ status: "closed", dateCalled: "2026-11-12", ticker: "SLS", id: "2026-11-12-SLS" })],
    [stoppedRow()],
  );
  assert.equal(trades.length, 2);
  assert.ok(trades.some((t) => t.ticker === "SLS"));
  assert.ok(trades.some((t) => t.ticker === "OLD"));
  assert.equal(calledSince(trades).length, 0);
});

test("Completed trades section hides pre-cutover wins and losses and shows the empty state", () => {
  const html = renderBoard({
    loaded: true,
    picks: [
      pick({ status: "open", dateCalled: "2026-11-09", ticker: "AAON", id: "2026-11-09-AAON", exitPrice: null, exitDate: null, resultPct: null }),
      pick({ status: "closed", dateCalled: "2026-11-12", ticker: "SLS", id: "2026-11-12-SLS", resultPct: 5, exitPrice: 10.5, exitDate: "2026-11-20" }),
    ],
    stopped: [stoppedRow()],
    pricesDoc: { updated: null, prices: {} },
  });
  assert.match(html, /No completed trades since Nov 27 yet/);
  assert.match(html, /Completed trades <span class="count">0<\/span>/);
  assert.doesNotMatch(html, /Show \d+ older/);
  assert.doesNotMatch(html, /data-key="completed-more"/);
  assert.doesNotMatch(html, />SLS</);
  assert.doesNotMatch(html, />OLD</);
  assert.doesNotMatch(html, /completed-sum/);
  assert.match(html, /AAON/);
});

test("post-cutover closes appear; pre-cutover closes do not count in the strip or older-count", () => {
  const html = renderBoard({
    loaded: true,
    picks: [
      pick({ status: "open", ticker: "SN", id: "2026-12-01-SN", dateCalled: "2026-12-01", exitPrice: null, exitDate: null, resultPct: null }),
      pick({ ticker: "WIN", id: "2026-11-27-WIN", dateCalled: "2026-11-27", resultPct: 10, exitPrice: 11, exitDate: "2026-12-02" }),
      pick({ ticker: "SLS", id: "2026-11-12-SLS", dateCalled: "2026-11-12", resultPct: 5, exitPrice: 10.5, exitDate: "2026-11-20" }),
    ],
    stopped: [
      stoppedRow(),
      stoppedRow({}, { id: "2026-11-28-LOSS", ticker: "LOSS", dateCalled: "2026-11-28", resultPct: -8, exitPrice: 9.2, exitDate: "2026-12-01", exitReason: "stop" }),
    ],
    pricesDoc: { updated: null, prices: {} },
  });
  assert.match(html, /Completed trades <span class="count">2<\/span>/);
  assert.match(html, />WIN</);
  assert.match(html, />LOSS</);
  assert.doesNotMatch(html, />SLS</);
  assert.doesNotMatch(html, />OLD</);
  assert.doesNotMatch(html, /No completed trades since Nov 27 yet/);
  assert.doesNotMatch(html, /Show \d+ older/);
  assert.match(html, /<span class="cs-k">Winners<\/span><span class="cs-v up">1<\/span>/);
  assert.match(html, /<span class="cs-k">Losers<\/span><span class="cs-v down">1<\/span>/);
  const sum = completedSummary(calledSince(completedTrades(
    [
      pick({ ticker: "WIN", id: "2026-11-27-WIN", dateCalled: "2026-11-27", resultPct: 10 }),
      pick({ ticker: "SLS", id: "2026-11-12-SLS", dateCalled: "2026-11-12", resultPct: 5 }),
    ],
    [
      stoppedRow(),
      stoppedRow({}, { id: "2026-11-28-LOSS", ticker: "LOSS", dateCalled: "2026-11-28", resultPct: -8, exitPrice: 9.2, exitDate: "2026-12-01" }),
    ],
  )));
  assert.equal(sum.count, 2);
  assert.equal(sum.wins, 1);
  assert.equal(sum.losses, 1);
  assert.equal(sum.avg, 1);
});

test("header Completed count and performance counter use the same cutover", () => {
  const model = {
    loaded: true,
    picks: [
      pick({ ticker: "WIN", id: "2026-11-27-WIN", resultPct: 10, exitPrice: 11 }),
      pick({ ticker: "SLS", id: "2026-11-12-SLS", dateCalled: "2026-11-12", resultPct: 5, id: "2026-11-12-SLS" }),
    ],
    stopped: [stoppedRow()],
    pricesDoc: { updated: null, prices: {} },
    now: new Date("2026-12-02T20:00:00Z"),
  };
  const html = renderStats(model);
  // One qualifying close: +10%. Pre-cutover SLS and OLD are ignored.
  assert.match(html, /Performance since Nov 27/);
  assert.doesNotMatch(html, /No closed trades yet since Nov 27/);
  const perf = performanceSummary(completedTrades(model.picks, model.stopped));
  assert.equal(perf.count, 1);
  assert.equal(perf.total, 10);
  assert.equal(perf.wins, 1);
  assert.match(html, /\+10\.0%/);
  assert.match(html, /stat-archive[\s\S]*?data-anim="stat:archive"[\s\S]*?>1</);
});

test("a later close of a pre-cutover open pick stays out of the list and the counter", () => {
  const laterClosed = pick({
    status: "closed",
    ticker: "TLS",
    id: "2026-11-12-TLS",
    dateCalled: "2026-11-12",
    resultPct: 18.45,
    exitPrice: 8.86,
    exitDate: "2026-12-15",
    exitReason: "target",
  });
  const trades = calledSince(completedTrades([laterClosed], []));
  assert.equal(trades.length, 0);
  const perf = performanceSummary(completedTrades([laterClosed], []));
  assert.equal(perf.count, 0);
  assert.equal(perf.total, null);
  const html = renderBoard({
    loaded: true,
    picks: [laterClosed, pick({ status: "open", ticker: "SN", id: "2026-12-01-SN", dateCalled: "2026-12-01", exitPrice: null, exitDate: null, resultPct: null })],
    stopped: [],
    pricesDoc: { updated: null, prices: {} },
  });
  assert.match(html, /No completed trades since Nov 27 yet/);
  assert.doesNotMatch(html, />TLS</);
  assert.match(html, /SN/);
});


test("tabFromHash isolates the Day Trades tab", () => {
  assert.equal(tabFromHash("#day-trades"), "day-trades");
  assert.equal(tabFromHash("#/day-trades"), "day-trades");
  assert.equal(tabFromHash("#leads"), "leads");
  assert.equal(tabFromHash(""), "leads");
  assert.equal(tabFromHash("#top"), "leads");
});

test("loadDataFiles still fetches only the three leads files", async () => {
  const seen = [];
  const fetchImpl = async (url) => {
    seen.push(url);
    return { ok: true, text: async () => "{}" };
  };
  await loadDataFiles(fetchImpl, { hostname: "localhost", search: "" }, 1);
  assert.equal(seen.length, 3);
  assert.ok(seen.every((url) => /\/(picks|prices|stopped)\.json/.test(url)));
  assert.ok(seen.every((url) => !url.includes("daytrades")));
});

test("loadDaytradeFile reads daytrades.json and never the leads files", async () => {
  assert.equal(DAYTRADE_FILE, "daytrades.json");
  const seen = [];
  const fetchImpl = async (url) => {
    seen.push(url);
    return { ok: true, text: async () => "{\"open\":[]}" };
  };
  const text = await loadDaytradeFile(fetchImpl, { hostname: "localhost", search: "" }, 1);
  assert.equal(seen.length, 1);
  assert.match(seen[0], /daytrades\.json/);
  assert.ok(seen.every((url) => !/\/(picks|prices|stopped)\.json/.test(url)));
  assert.equal(text, "{\"open\":[]}");
});

test("renderDayTradesBoard keeps BUZZ-S1 off the leads markup and shows rules, P/L, and the bonus", () => {
  const html = renderDayTradesBoard({
    loaded: true,
    daytradesLoaded: true,
    daytrades: parseDaytrades(JSON.stringify({
      sessionDate: "2026-12-02",
      sizing: { id: "BUZZ-S1v", regime: "ON", multiplier: 1, detail: "Full size: 20-day open-to-close vol is above its trailing 1-year median." },
      bonus: { active: true, title: "Month-end SPY overlay", window: "last trading day of the month", note: "Bonus overlay only (not the daily book)." },
      runningNetPct: 0.02,
      runningNetSizeWpct: 0.015,
      open: [{
        ticker: "NVDA",
        gapPct: 0.042,
        entry: 140,
        stop: 161,
        coverBy: "12:55 PM PT / 15:55 ET",
        last: 138,
        pnlPct: (140 - 138) / 140,
        sizeMult: 1,
        status: "open",
        side: "short",
      }],
      closed: [{
        ticker: "AMD",
        date: "2026-12-01",
        gapPct: 0.03,
        entry: 100,
        exit: 98,
        exitReason: "cover",
        pnlPct: 0.02,
        runningNetPct: 0.02,
      }],
    })),
  });
  assert.match(html, /NVDA/);
  assert.match(html, /AMD/);
  assert.match(html, /12:55 PM PT/);
  assert.match(html, /15% stop/);
  assert.match(html, /S1v/);
  assert.match(html, /Running net/);
  assert.match(html, /BUZZ-S1 is retired/);
  assert.match(html, /paper-only/);
  assert.match(html, /Buy-only/);
  assert.match(html, /margin account/);
  assert.match(html, /48%/);
  assert.match(html, /2023 lost money/);
  assert.match(html, /Month-end SPY/);
  assert.match(html, /This window is active/);
  assert.match(html, /Paper shorts still open/);
  assert.doesNotMatch(html, /data-delete/);
  assert.doesNotMatch(html, /Auto-Sell/);
  assert.doesNotMatch(html, /Completed trades since Nov 27/);
});

const callsDoc = () => parseDaycalls(JSON.stringify({
  sessionDate: "2026-12-03",
  updated: "2026-12-03T10:20:00-08:00",
  overlay: { active: true, spyGapPct: -0.0078, sessionDate: "2026-12-03", detail: "SPY opened -0.78%.", note: "overlay note" },
  open: [
    { id: "2026-12-03-SAIC", ticker: "SAIC", name: "Science Applications", grade: "A", status: "open", catalyst: "Q3 beat", thesis: "Beat and raise.",
      sources: [{ title: "Benzinga", url: "https://www.benzinga.com/x" }, { title: "bad", url: "javascript:alert(1)" }],
      entryType: "zone", entryLow: 167, entryHigh: 171, entry: 170.72, stop: 162.5, target: 181, maxHoldDays: 3, timeStopDate: "2026-12-07",
      last: 172, pnlPct: 172 / 170.72 - 1, sizeHintPct: 0.2, tags: ["earnings-beat", "down-open-overlay"], risk: "Gap can fade." },
    { id: "2026-12-03-TTEK", ticker: "TTEK", name: "Tetra Tech", grade: "B", status: "pending", catalyst: "<b>NASA</b> BPA", thesis: "t",
      sources: [{ title: "Investing", url: "https://www.investing.com/y" }], entryType: "breakout", entryLow: 38.45, entryHigh: 38.45,
      stop: 36.6, target: 40.4, maxHoldDays: 3, validThrough: "2026-12-04", last: 37.9, sizeHintPct: 0.12 },
  ],
  closed: [
    { ticker: "OLD", grade: "B", calledSession: "2026-12-01", entry: 10, exit: 10.6, pnlPct: 0.06, exitReason: "target", daysHeld: 2 },
    { ticker: "LOSE", grade: "Lottery", calledSession: "2026-12-01", entry: 5, exit: 4.7, pnlPct: -0.06, exitReason: "stop", daysHeld: 1 },
    { ticker: "MISS", grade: "A", calledSession: "2026-12-01", pnlPct: null, exitReason: "no-fill" },
  ],
  stats: { closedCount: 2, noFillCount: 1, winRatePct: 0.5, avgPnlPct: 0, avgWinPct: 0.06, avgLossPct: -0.06, byGrade: { B: { n: 1, winRatePct: 1, avgPnlPct: 0.06 } } },
}));

test("loadDaycallsFile reads daycalls.json only", async () => {
  assert.equal(DAYCALLS_FILE, "daycalls.json");
  const seen = [];
  const fetchImpl = async (url) => { seen.push(url); return { ok: true, text: async () => "{\"open\":[]}" }; };
  const text = await loadDaycallsFile(fetchImpl, { hostname: "localhost", search: "" }, 1);
  assert.equal(seen.length, 1);
  assert.match(seen[0], /daycalls\.json/);
  assert.equal(text, "{\"open\":[]}");
  const failed = await loadDaycallsFile(async () => { throw new Error("x"); }, { hostname: "localhost", search: "" }, 1);
  assert.equal(failed, null);
});

test("calls board shows open calls first, catalysts with source links, then the closed log with win rate", () => {
  const html = renderDayTradesBoard({ loaded: true, daytradesLoaded: true, daycallsLoaded: true, daytrades: parseDaytrades("{}"), daycalls: callsDoc() });
  const openAt = html.indexOf("Open calls");
  const closedAt = html.indexOf("Closed calls");
  const archiveAt = html.indexOf("BUZZ-S1 archive");
  assert.ok(openAt >= 0 && openAt < closedAt && closedAt < archiveAt, "open, then closed, then retired archive");
  assert.match(html, /SAIC/);
  assert.match(html, /In trade · sell by Dec 7/);
  assert.match(html, /Waiting for entry · valid through Dec 4/);
  assert.match(html, /Buy on break above \$38\.45/);
  assert.match(html, /href="https:\/\/www\.benzinga\.com\/x"/);
  assert.doesNotMatch(html, /javascript:/);
  assert.match(html, /&lt;b&gt;NASA&lt;\/b&gt;/);
  assert.match(html, /Win rate/);
  assert.match(html, /50%/);
  assert.match(html, /Avg % P\/L/);
  assert.match(html, /Never triggered \(not counted\): MISS/);
  assert.match(html, /Down-open overlay/);
  assert.match(html, /Fired Dec 3/);
  assert.match(html, /down-open-overlay/);
  assert.match(html, /Max hold/);
  assert.doesNotMatch(html, /Short<\/span>/);
});

test("renderCallCard grades and sizing; empty calls book has an explanatory empty state", () => {
  const html = renderCallCard(callsDoc().open[0]);
  assert.match(html, /grade-a/);
  assert.match(html, /Paper P\/L/);
  const empty = renderDayTradesBoard({ loaded: true, daytradesLoaded: true, daycalls: parseDaycalls("{}"), daytrades: parseDaytrades("{}") });
  assert.match(empty, /No live calls right now/);
  assert.match(empty, /No closed calls yet/);
});
