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
