#!/usr/bin/env python3
"""Unit tests for scripts/daytrade_scan.py. Fake bars and quotes only: no network,
no reads or writes of data/picks.json, data/prices.json, or data/stopped.json."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
import math
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import daytrade_scan as dt  # noqa: E402

PT = ZoneInfo("America/Los_Angeles")
ASOF = date(2026, 12, 2)  # Wednesday
OPEN_NOW = datetime(2026, 12, 2, 6, 40, tzinfo=PT)
CHECK_NOW = datetime(2026, 12, 2, 9, 15, tzinfo=PT)
CLOSE_NOW = datetime(2026, 12, 2, 12, 55, tzinfo=PT)
TOO_EARLY = datetime(2026, 12, 2, 6, 15, tzinfo=PT)
BEFORE_COVER = datetime(2026, 12, 2, 12, 40, tzinfo=PT)

ROOT = Path(__file__).resolve().parent.parent
PROTECTED = [ROOT / "data" / "picks.json", ROOT / "data" / "prices.json", ROOT / "data" / "stopped.json"]


def sessions_before(end: date, n: int) -> list[date]:
    days, d = [], end - timedelta(days=1)
    while len(days) < n:
        if dt.is_trading_day(d):
            days.append(d)
        d -= timedelta(days=1)
    return list(reversed(days))


def bar(d: date, o: float, c: float, v: float = 1_000_000) -> dict:
    return {
        "t": f"{d.isoformat()}T05:00:00Z",
        "o": o,
        "h": max(o, c) * 1.01,
        "l": min(o, c) * 0.99,
        "c": c,
        "v": v,
    }


def history(symbol: str, asof: date, prior_close: float, adv_shares: float, n: int = 280, oc: float = 0.012) -> list[dict]:
    days = sessions_before(asof, n)
    # Walk closes backward from prior_close so the last close is exact.
    closes = [prior_close]
    for _ in range(n - 1):
        prev = closes[0] / (1 + oc)
        closes.insert(0, prev)
    bars = []
    for i, d in enumerate(days):
        c = closes[i]
        o = c / (1 + oc)
        shares = max(1.0, adv_shares)
        bars.append(bar(d, o, c, shares))
    return bars


def liquid_panel(asof: date, vol_on: bool = True) -> dict[str, list[dict]]:
    """Enough S1V_PROXY names for a vol regime. vol_on: last 20 days wilder than the year."""
    out = {}
    amp_hist = 0.006
    amp_recent = 0.03 if vol_on else 0.003
    for i, sym in enumerate(dt.S1V_PROXY[:40]):
        days = sessions_before(asof, 280)
        close = 80 + i
        bars = []
        for j, d in enumerate(days):
            amp = amp_recent if j >= len(days) - 20 else amp_hist
            oc = amp * math.sin(j * 0.7 + i)
            o = close
            c = close * (1 + oc)
            close = max(1.0, c)
            bars.append(bar(d, o, c, 800_000))
        out[sym] = bars
    return out


def quotes_doc(rows: dict) -> dict:
    return {"asOf": OPEN_NOW.isoformat(), "quotes": rows}


class IsolateProtected(unittest.TestCase):
    def setUp(self):
        self._mtimes = {p: p.stat().st_mtime_ns for p in PROTECTED if p.exists()}

    def tearDown(self):
        for p, mt in self._mtimes.items():
            self.assertEqual(p.stat().st_mtime_ns, mt, f"scanner must not touch {p.name}")


class ParseQuotesTests(unittest.TestCase):
    def test_object_map(self):
        q = dt.parse_quotes({"quotes": {"nvda": {"open": 100, "last": 99}}})
        self.assertIn("NVDA", q)
        self.assertEqual(dt.quote_open(q["NVDA"]), 100)

    def test_array(self):
        q = dt.parse_quotes([{"symbol": "AAPL", "open_price": 10, "last_price": 11}])
        self.assertEqual(dt.quote_open(q["AAPL"]), 10)
        self.assertEqual(dt.quote_last(q["AAPL"]), 11)

    def test_mcp_nested_last_trade(self):
        q = dt.parse_quotes({"results": {"quotes": [{"ticker": "MSFT", "last_trade": {"price": 420.5}, "official_open": 418}]}})
        self.assertEqual(dt.quote_last(q["MSFT"]), 420.5)
        self.assertEqual(dt.quote_open(q["MSFT"]), 418)


class ScannerTests(IsolateProtected):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "daytrades.json"
        self.protected_copies = {p: p.read_bytes() for p in PROTECTED if p.exists()}

    def tearDown(self):
        for p, raw in self.protected_copies.items():
            self.assertEqual(p.read_bytes(), raw, f"scanner must not alter {p.name}")
        self.tmp.cleanup()
        super().tearDown()

    def _bars(self, extras: dict, vol_on: bool = True):
        panel = liquid_panel(ASOF, vol_on=vol_on)
        panel.update(extras)
        return lambda symbols, asof: {s: panel.get(s, []) for s in symbols}

    def _scan(self, now=OPEN_NOW, vol_on=True, extras=None):
        bars_fn = self._bars(extras or {}, vol_on=vol_on)
        return dt.Scanner(self.path, bars_fn=bars_fn, now=now)

    def _gap_row(self, open_px, prior, last=None, **extra):
        row = {"open": open_px, "last": last if last is not None else open_px, "previousClose": prior}
        row.update(extra)
        return row

    def test_open_ranks_top_5_gap_ups(self):
        # Six liquid gap-ups; only the top 5 should be booked. Also one ETF, one cheap name, one small ADV.
        extras = {
            "AAA": history("AAA", ASOF, 50, 1_000_000),  # 50 * 1e6 = 50M ADV
            "BBB": history("BBB", ASOF, 50, 1_000_000),
            "CCC": history("CCC", ASOF, 50, 1_000_000),
            "DDD": history("DDD", ASOF, 50, 1_000_000),
            "EEE": history("EEE", ASOF, 50, 1_000_000),
            "FFF": history("FFF", ASOF, 50, 1_000_000),
            "CHEAP": history("CHEAP", ASOF, 10, 5_000_000),
            "THIN": history("THIN", ASOF, 50, 50_000),  # 50*50k = 2.5M ADV
            "SPY": history("SPY", ASOF, 600, 20_000_000),
        }
        quotes = quotes_doc({
            "AAA": self._gap_row(56.0, 50),    # 12%
            "BBB": self._gap_row(55.0, 50),    # 10%
            "CCC": self._gap_row(54.0, 50),    # 8%
            "DDD": self._gap_row(53.0, 50),    # 6%
            "EEE": self._gap_row(52.0, 50),    # 4%
            "FFF": self._gap_row(51.5, 50),    # 3% — 6th, dropped
            "CHEAP": self._gap_row(12.0, 10),  # 20% but prior < $20
            "THIN": self._gap_row(55.0, 50),   # liquid price, thin ADV
            "SPY": self._gap_row(660.0, 600),  # ETF
            "FLAT": self._gap_row(50.4, 50),   # 0.8% gap, no bars needed
        })
        doc = self._scan(extras=extras).open(quotes)
        tickers = [r["ticker"] for r in doc["open"]]
        self.assertEqual(tickers, ["AAA", "BBB", "CCC", "DDD", "EEE"])
        self.assertEqual(doc["candidateCount"], 6)
        aaa = doc["open"][0]
        self.assertEqual(aaa["side"], "short")
        self.assertAlmostEqual(aaa["gapPct"], 0.12)
        self.assertAlmostEqual(aaa["entry"], 56.0)
        self.assertAlmostEqual(aaa["stop"], 56.0 * 1.15)
        self.assertEqual(aaa["coverBy"], "12:55 PM PT / 15:55 ET")
        self.assertEqual(aaa["status"], "open")
        self.assertEqual(doc["sessionDate"], "2026-12-02")
        self.assertEqual(doc["sizing"]["id"], "BUZZ-S1v")
        self.assertIn(doc["sizing"]["regime"], {"ON", "OFF"})
        self.assertIn("margin", " ".join(doc["risks"]).lower() + doc["rules"].lower())
        self.assertIn("48", doc["rules"])
        # skipped names are not back-filled into the book
        self.assertNotIn("FFF", tickers)
        self.assertNotIn("SPY", tickers)
        self.assertNotIn("CHEAP", tickers)
        self.assertNotIn("THIN", tickers)

    def test_s1v_half_size_when_vol_is_quiet(self):
        extras = {"AAA": history("AAA", ASOF, 50, 1_000_000)}
        quotes = quotes_doc({"AAA": self._gap_row(52, 50)})
        doc = self._scan(vol_on=False, extras=extras).open(quotes)
        self.assertEqual(doc["sizing"]["regime"], "OFF")
        self.assertEqual(doc["sizing"]["multiplier"], 0.5)
        self.assertEqual(doc["open"][0]["sizeMult"], 0.5)

    def test_s1v_full_size_when_vol_is_hot(self):
        extras = {"AAA": history("AAA", ASOF, 50, 1_000_000)}
        quotes = quotes_doc({"AAA": self._gap_row(52, 50)})
        doc = self._scan(vol_on=True, extras=extras).open(quotes)
        self.assertEqual(doc["sizing"]["regime"], "ON")
        self.assertEqual(doc["open"][0]["sizeMult"], 1.0)

    def test_open_is_idempotent_same_session(self):
        extras = {
            "AAA": history("AAA", ASOF, 50, 1_000_000),
            "BBB": history("BBB", ASOF, 50, 1_000_000),
        }
        first = quotes_doc({"AAA": self._gap_row(56, 50)})
        scan = self._scan(extras=extras)
        scan.open(first)
        # A later quote file with a different leader must not replace the book.
        second = quotes_doc({"BBB": self._gap_row(60, 50), "AAA": self._gap_row(56, 50, last=55)})
        doc = scan.open(second)
        tickers = [r["ticker"] for r in doc["open"]]
        self.assertEqual(tickers, ["AAA"])
        self.assertAlmostEqual(doc["open"][0]["last"], 55)

    def test_time_gate_open_and_close(self):
        extras = {"AAA": history("AAA", ASOF, 50, 1_000_000)}
        quotes = quotes_doc({"AAA": self._gap_row(52, 50)})
        with self.assertRaises(SystemExit) as early:
            self._scan(now=TOO_EARLY, extras=extras).open(quotes)
        self.assertIn("6:31", str(early.exception))
        with self.assertRaises(SystemExit) as early_close:
            # open first so close has something, but time-gate should fire before that anyway
            dt.Scanner(self.path, bars_fn=self._bars(extras), now=BEFORE_COVER).close(quotes)
        self.assertIn("12:55", str(early_close.exception))
        # --force bypasses the gate
        doc = dt.Scanner(self.path, bars_fn=self._bars(extras), now=TOO_EARLY).open(quotes, force=True)
        self.assertEqual(doc["open"][0]["ticker"], "AAA")

    def test_check_hits_stop_and_leaves_others(self):
        extras = {
            "AAA": history("AAA", ASOF, 50, 1_000_000),
            "BBB": history("BBB", ASOF, 50, 1_000_000),
        }
        scan = self._scan(extras=extras)
        scan.open(quotes_doc({
            "AAA": self._gap_row(56, 50),  # Alpaca prior close is 50; stop 64.4
            "BBB": self._gap_row(52, 50),
        }))
        doc = dt.Scanner(self.path, bars_fn=self._bars(extras), now=CHECK_NOW).check(
            quotes_doc({"AAA": {"last": 65.0}, "BBB": {"last": 51.0}})
        )
        self.assertEqual([r["ticker"] for r in doc["open"]], ["BBB"])
        stopped = [r for r in doc["closed"] if r["ticker"] == "AAA"]
        self.assertEqual(len(stopped), 1)
        self.assertEqual(stopped[0]["exitReason"], "stop")
        self.assertAlmostEqual(stopped[0]["exit"], 65.0)
        self.assertAlmostEqual(stopped[0]["pnlPct"], (56 - 65) / 56)

    def test_close_covers_and_running_net(self):
        extras = {
            "AAA": history("AAA", ASOF, 50, 1_000_000),
            "BBB": history("BBB", ASOF, 50, 1_000_000),
        }
        scan = self._scan(vol_on=True, extras=extras)
        scan.open(quotes_doc({
            "AAA": self._gap_row(56, 50),
            "BBB": self._gap_row(52, 50),
        }))
        doc = dt.Scanner(self.path, bars_fn=self._bars(extras), now=CLOSE_NOW).close(
            quotes_doc({"AAA": {"last": 54.0}, "BBB": {"last": 53.0}})
        )
        self.assertEqual(doc["open"], [])
        self.assertEqual(doc["mode"], "close")
        self.assertEqual({r["ticker"]: r["exitReason"] for r in doc["closed"]}, {"AAA": "cover", "BBB": "cover"})
        # AAA +4%, BBB -1/52 ≈ -1.923%, equal-weight mean
        expected = ((56 - 54) / 56 + (52 - 53) / 52) / 2
        self.assertAlmostEqual(doc["runningNetPct"], expected)
        self.assertAlmostEqual(doc["closed"][-1]["runningNetPct"], expected)
        # close is idempotent
        again = dt.Scanner(self.path, bars_fn=self._bars(extras), now=CLOSE_NOW).close(
            quotes_doc({"AAA": {"last": 40.0}, "BBB": {"last": 40.0}})
        )
        self.assertEqual(len(again["closed"]), 2)
        self.assertAlmostEqual(again["closed"][0]["exit"], 54.0)

    def test_skip_unborrowable_and_takeover(self):
        extras = {
            "AAA": history("AAA", ASOF, 50, 1_000_000),
            "BBB": history("BBB", ASOF, 50, 1_000_000),
        }
        doc = self._scan(extras=extras).open(quotes_doc({
            "AAA": self._gap_row(60, 50, borrowable=False),
            "BBB": self._gap_row(60, 50, takeover=True),
        }))
        self.assertEqual(doc["open"], [])

    def test_cli_writes_only_daytrades(self):
        extras = {"AAA": history("AAA", ASOF, 50, 1_000_000)}
        quotes_path = Path(self.tmp.name) / "quotes.json"
        bars_path = Path(self.tmp.name) / "bars.json"
        panel = liquid_panel(ASOF, vol_on=True)
        panel["AAA"] = extras["AAA"]
        quotes_path.write_text(json.dumps(quotes_doc({"AAA": self._gap_row(52, 50)})))
        bars_path.write_text(json.dumps(panel))
        buf = io.StringIO()
        # Capture stdout and make sure no env-looking secrets leak.
        old = sys.stdout
        try:
            sys.stdout = buf
            rc = dt.main([
                "open",
                "--quotes", str(quotes_path),
                "--data", str(self.path),
                "--bars", str(bars_path),
                "--now", OPEN_NOW.isoformat(),
            ])
        finally:
            sys.stdout = old
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("open:", out)
        self.assertNotRegex(out, r"AKIA|sk-|api[_-]?key\s*=", "must not print credential material")
        written = json.loads(self.path.read_text())
        self.assertEqual(written["open"][0]["ticker"], "AAA")

    def test_month_end_bonus_flags_last_days(self):
        last = dt.month_end_bonus(date(2026, 12, 31))
        self.assertTrue(last["active"])
        self.assertIn("last trading day", last["window"])
        mid = dt.month_end_bonus(date(2026, 12, 10))
        self.assertFalse(mid["active"])
        late = dt.month_end_bonus(date(2026, 12, 28))
        self.assertTrue(late["active"])

    def test_load_env_does_not_override_and_does_not_print(self):
        folder = Path(self.tmp.name)
        env_path = folder / ".env"
        env_path.write_text("ALPACA_API_KEY=super-secret-value\nALPACA_API_SECRET=also-secret\nOTHER=1\n")
        # Point a fake module path by reading the file like load_env would, without printing.
        buf = io.StringIO()
        old_out, old_err = sys.stdout, sys.stderr
        try:
            sys.stdout = buf
            sys.stderr = buf
            loaded = dt.load_env({"ALPACA_API_KEY": "already-set", "PATH": "/usr/bin"})
        finally:
            sys.stdout = old_out
            sys.stderr = old_err
        dumped = buf.getvalue()
        self.assertNotIn("super-secret-value", dumped)
        self.assertNotIn("already-set", dumped)
        # Existing env wins (setdefault).
        self.assertEqual(loaded["ALPACA_API_KEY"], "already-set")

    def test_alpaca_error_message_has_no_key(self):
        class FakeResp:
            def __enter__(self):
                raise dt.urllib.error.HTTPError("https://data.alpaca.markets/v2/stocks/bars", 401, "no", hdrs=None, fp=None)

            def __exit__(self, *a):
                return False

        def opener(req, timeout=0):  # noqa: ARG001
            raise dt.urllib.error.HTTPError(
                "https://data.alpaca.markets/v2/stocks/bars",
                401,
                "Unauthorized",
                hdrs=None,
                fp=None,
            )

        buf = io.StringIO()
        old_out, old_err = sys.stdout, sys.stderr
        try:
            sys.stdout = buf
            sys.stderr = buf
            with self.assertRaises(SystemExit) as ctx:
                dt.alpaca_daily_bars(
                    ["AAPL"],
                    "2026-01-01T00:00:00Z",
                    "2026-12-01T21:00:00Z",
                    env={"ALPACA_API_KEY": "secret-key-abc", "ALPACA_API_SECRET": "secret-secret-xyz"},
                    opener=opener,
                )
        finally:
            sys.stdout = old_out
            sys.stderr = old_err
        msg = str(ctx.exception) + buf.getvalue()
        self.assertNotIn("secret-key-abc", msg)
        self.assertNotIn("secret-secret-xyz", msg)
        self.assertIn("HTTP 401", msg)


class ShortPnlTests(unittest.TestCase):
    def test_short_math(self):
        self.assertAlmostEqual(dt.short_pnl(100, 90), 0.10)
        self.assertAlmostEqual(dt.short_pnl(100, 115), -0.15)


class CallsBookTests(unittest.TestCase):
    """Long-only catalyst calls book (data/daycalls.json). Dec 2026: Wed 2 / Thu 3 / Fri 4 / Mon 7."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "daycalls.json"
        self.before = {p: p.read_bytes() if p.exists() else None for p in PROTECTED}

    def tearDown(self):
        for p, data in self.before.items():
            now = p.read_bytes() if p.exists() else None
            self.assertEqual(now, data, f"{p.name} must not change")
        self.tmp.cleanup()

    @staticmethod
    def call(**kw):
        row = {
            "ticker": "AAA", "name": "Aaa Corp", "grade": "A", "catalyst": "Q3 beat", "thesis": "Beat and raise, volume.",
            "sources": [{"title": "PR", "url": "https://example.com/a"}],
            "entryLow": 100, "entryHigh": 102, "stop": 96, "target": 110, "maxHoldDays": 3,
        }
        row.update(kw)
        return row

    def sc(self, now):
        return dt.CallsScanner(self.path, now=now)

    def add(self, rows, now=datetime(2026, 12, 3, 6, 0, tzinfo=PT)):
        doc, added, rejected = self.sc(now).add({"calls": rows})
        return doc, added, rejected

    def test_add_valid_and_derived_fields(self):
        doc, added, rejected = self.add([self.call()])
        self.assertEqual(rejected, [])
        row = doc["open"][0]
        self.assertEqual(row["id"], "2026-12-03-AAA")
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["validThrough"], "2026-12-03")
        self.assertAlmostEqual(row["targetPct"], 110 / 101 - 1)
        self.assertEqual(row["sizeHintPct"], dt.SIZE_HINT["A"])

    def test_add_after_midday_valid_through_next_session(self):
        doc, _, _ = self.add([self.call()], now=datetime(2026, 12, 3, 12, 40, tzinfo=PT))
        self.assertEqual(doc["open"][0]["validThrough"], "2026-12-04")

    def test_add_rejects_bad_calls(self):
        bad = [
            self.call(ticker="SQQQ"),
            self.call(ticker="BBB", side="short"),
            self.call(ticker="CCC", sources=[]),
            self.call(ticker="DDD", sources=[{"title": "x", "url": "http://insecure.example"}]),
            self.call(ticker="EEE", stop=101),
            self.call(ticker="FFF", target=103),
            self.call(ticker="GGG", maxHoldDays=4),
            self.call(ticker="HHH", maxHoldDays=0),
            self.call(ticker="III", grade="C"),
            self.call(ticker="JJJ", stop=50),
            self.call(ticker="KKK", catalyst=""),
        ]
        doc, added, rejected = self.add(bad)
        self.assertEqual(added, [])
        self.assertEqual(len(rejected), len(bad))
        self.assertEqual(doc["open"], [])

    def test_add_dedupes_active_ticker_and_caps(self):
        doc, added, rejected = self.add([self.call(), self.call()])
        self.assertEqual(len(added), 1)
        self.assertIn("already has an active call", rejected[0])
        rows = [self.call(ticker=f"T{c}") for c in "ABCDEFGHIJKLMNOPQRST"]
        doc, added, rejected = self.add(rows)
        self.assertEqual(len(doc["open"]), dt.CALLS_MAX_ACTIVE)

    def test_zone_fill_then_target(self):
        self.add([self.call()])
        doc = self.sc(datetime(2026, 12, 3, 6, 45, tzinfo=PT)).open({"AAA": {"last": 101}})
        row = doc["open"][0]
        self.assertEqual((row["status"], row["entry"], row["timeStopDate"]), ("open", 101, "2026-12-07"))
        doc = self.sc(datetime(2026, 12, 3, 10, 0, tzinfo=PT)).check({"AAA": {"last": 105}})
        self.assertAlmostEqual(doc["open"][0]["pnlPct"], 105 / 101 - 1)
        doc = self.sc(datetime(2026, 12, 4, 7, 0, tzinfo=PT)).check({"AAA": {"last": 111}})
        self.assertEqual(doc["open"], [])
        c = doc["closed"][0]
        self.assertEqual((c["exitReason"], c["exit"], c["daysHeld"]), ("target", 111, 2))
        self.assertAlmostEqual(doc["stats"]["avgPnlPct"], 111 / 101 - 1)
        self.assertEqual(doc["stats"]["winRatePct"], 1.0)

    def test_zone_above_waits_and_below_stop_invalidates(self):
        self.add([self.call()])
        doc = self.sc(datetime(2026, 12, 3, 7, 0, tzinfo=PT)).check({"AAA": {"last": 104}})
        self.assertEqual(doc["open"][0]["status"], "pending")
        doc = self.sc(datetime(2026, 12, 3, 8, 0, tzinfo=PT)).check({"AAA": {"last": 95}})
        self.assertEqual(doc["open"], [])
        self.assertEqual(doc["closed"][0]["exitReason"], "invalidated")
        self.assertEqual(doc["stats"]["closedCount"], 0)
        self.assertEqual(doc["stats"]["noFillCount"], 1)

    def test_breakout_fill_and_chase_cap(self):
        self.add([self.call(ticker="BRK", entryType="breakout", entryLow=100, entryHigh=100, stop=95, target=106)])
        doc = self.sc(datetime(2026, 12, 3, 7, 0, tzinfo=PT)).check({"BRK": {"last": 99.5}})
        self.assertEqual(doc["open"][0]["status"], "pending")
        doc = self.sc(datetime(2026, 12, 3, 8, 0, tzinfo=PT)).check({"BRK": {"last": 102}})  # past the 1.5% chase cap
        self.assertEqual(doc["open"][0]["status"], "pending")
        doc = self.sc(datetime(2026, 12, 3, 9, 0, tzinfo=PT)).check({"BRK": {"last": 100.8}})
        self.assertEqual(doc["open"][0]["status"], "open")

    def test_stop_exit(self):
        self.add([self.call()])
        self.sc(datetime(2026, 12, 3, 7, 0, tzinfo=PT)).open({"AAA": {"last": 100.5}})
        doc = self.sc(datetime(2026, 12, 3, 9, 0, tzinfo=PT)).check({"AAA": {"last": 95.5}})
        c = doc["closed"][0]
        self.assertEqual(c["exitReason"], "stop")
        self.assertLess(c["pnlPct"], 0)
        self.assertEqual(doc["stats"]["winRatePct"], 0.0)

    def test_time_stop_on_third_trading_day_and_not_before(self):
        self.add([self.call()])
        self.sc(datetime(2026, 12, 3, 7, 0, tzinfo=PT)).open({"AAA": {"last": 100}})  # day 1
        doc = self.sc(datetime(2026, 12, 3, 12, 55, tzinfo=PT)).close({"AAA": {"last": 101}})
        self.assertEqual(len(doc["open"]), 1)  # day 1 of 3: hold through the close
        doc = self.sc(datetime(2026, 12, 4, 12, 55, tzinfo=PT)).close({"AAA": {"last": 102}})
        self.assertEqual(len(doc["open"]), 1)  # day 2
        doc = self.sc(datetime(2026, 12, 7, 12, 55, tzinfo=PT)).close({"AAA": {"last": 103}})  # Mon = day 3
        self.assertEqual(doc["open"], [])
        c = doc["closed"][0]
        self.assertEqual((c["exitReason"], c["daysHeld"], c["exit"]), ("time", 3, 103))

    def test_one_day_hold_exits_same_session_close(self):
        self.add([self.call(maxHoldDays=1)])
        self.sc(datetime(2026, 12, 3, 7, 0, tzinfo=PT)).open({"AAA": {"last": 100}})
        doc = self.sc(datetime(2026, 12, 3, 12, 55, tzinfo=PT)).close({"AAA": {"last": 101}})
        self.assertEqual(doc["closed"][0]["exitReason"], "time")
        self.assertEqual(doc["closed"][0]["daysHeld"], 1)

    def test_missed_close_catches_up_next_open(self):
        self.add([self.call(maxHoldDays=1)])
        self.sc(datetime(2026, 12, 3, 7, 0, tzinfo=PT)).open({"AAA": {"last": 100}})
        doc = self.sc(datetime(2026, 12, 4, 6, 45, tzinfo=PT)).open({"AAA": {"last": 99}})
        self.assertEqual(doc["closed"][0]["exitReason"], "time")

    def test_pending_expires_without_fill_and_not_in_stats(self):
        self.add([self.call()])
        doc = self.sc(datetime(2026, 12, 3, 12, 55, tzinfo=PT)).close({"AAA": {"last": 110}})
        self.assertEqual(doc["open"], [])
        c = doc["closed"][0]
        self.assertEqual(c["exitReason"], "no-fill")
        self.assertIsNone(c["pnlPct"])
        self.assertEqual((doc["stats"]["closedCount"], doc["stats"]["noFillCount"]), (0, 1))
        self.assertIsNone(doc["stats"]["winRatePct"])

    def test_close_pass_never_fills(self):
        self.add([self.call(validThrough="2026-12-04")])
        doc = self.sc(datetime(2026, 12, 3, 12, 56, tzinfo=PT)).close({"AAA": {"last": 101}})
        self.assertEqual(doc["open"][0]["status"], "pending")

    def test_stats_mixed(self):
        self.add([self.call(ticker="W", grade="A"), self.call(ticker="L", grade="Lottery", stop=96, entryLow=100, entryHigh=102)])
        self.sc(datetime(2026, 12, 3, 7, 0, tzinfo=PT)).open({"W": {"last": 100}, "L": {"last": 100}})
        doc = self.sc(datetime(2026, 12, 3, 9, 0, tzinfo=PT)).check({"W": {"last": 111}, "L": {"last": 95}})
        st = doc["stats"]
        self.assertEqual((st["closedCount"], st["winCount"]), (2, 1))
        self.assertAlmostEqual(st["winRatePct"], 0.5)
        self.assertAlmostEqual(st["avgPnlPct"], (0.11 - 0.05) / 2)
        self.assertEqual(st["byGrade"]["A"]["n"], 1)

    def test_open_and_close_gates(self):
        self.add([self.call()])
        with self.assertRaises(SystemExit):
            self.sc(datetime(2026, 12, 3, 6, 15, tzinfo=PT)).open({"AAA": {"last": 100}})
        with self.assertRaises(SystemExit):
            self.sc(datetime(2026, 12, 3, 12, 40, tzinfo=PT)).close({"AAA": {"last": 100}})

    def test_add_time_to_trading_days(self):
        self.assertEqual(dt.add_trading_days(date(2026, 12, 4), 1), date(2026, 12, 7))
        self.assertEqual(dt.add_trading_days(date(2026, 12, 3), 2), date(2026, 12, 7))

    def test_overlay_fires_on_spy_gap(self):
        quotes = {"SPY": {"last": 735, "open": 733.1, "previousClose": 738.86}}
        doc = self.sc(datetime(2026, 12, 3, 6, 40, tzinfo=PT)).overlay(quotes)
        self.assertTrue(doc["overlay"]["active"])
        self.assertAlmostEqual(doc["overlay"]["spyGapPct"], 733.1 / 738.86 - 1)
        flat = {"SPY": {"last": 739, "open": 738.5, "previousClose": 738.86}}
        doc = self.sc(datetime(2026, 12, 4, 6, 40, tzinfo=PT)).overlay(flat)
        self.assertFalse(doc["overlay"]["active"])

    def test_parse_robinhood_raw_shape(self):
        raw = {"data": {"results": [{"symbol": "AAA", "quote": {"symbol": "AAA", "last_trade_price": "101.5", "previous_close": "99"}}]}}
        q = dt.parse_quotes(raw)
        self.assertAlmostEqual(dt.quote_last(q["AAA"]), 101.5)
        self.assertAlmostEqual(dt.quote_prev_close(q["AAA"]), 99)

    def test_cli_default_book_is_legacy_buzz(self):
        buzz = Path(self.tmp.name) / "daytrades.json"
        quotes = Path(self.tmp.name) / "q.json"
        quotes.write_text("{}")
        rc = dt.main(["close", "--quotes", str(quotes), "--data", str(buzz), "--force",
                      "--now", "2026-12-03T12:56:00", "--bars", str(quotes)])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buzz.read_text()).get("strategy"), "BUZZ-S1")
        self.assertFalse(self.path.exists())

    def test_cli_calls_add_and_check(self):
        slate = Path(self.tmp.name) / "slate.json"
        slate.write_text(json.dumps({"calls": [self.call()]}))
        quotes = Path(self.tmp.name) / "q.json"
        quotes.write_text(json.dumps({"AAA": {"last": 101}}))
        self.assertEqual(dt.main(["add", "--book", "calls", "--slate", str(slate), "--data", str(self.path), "--now", "2026-12-03T06:00:00"]), 0)
        self.assertEqual(dt.main(["open", "--book", "calls", "--quotes", str(quotes), "--data", str(self.path), "--now", "2026-12-03T06:45:00"]), 0)
        self.assertEqual(json.loads(self.path.read_text())["open"][0]["status"], "open")


if __name__ == "__main__":
    unittest.main()
