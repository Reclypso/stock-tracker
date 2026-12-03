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


if __name__ == "__main__":
    unittest.main()
