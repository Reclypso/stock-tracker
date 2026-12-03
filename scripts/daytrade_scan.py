#!/usr/bin/env python3
"""Day-trade scanner (read-only; never places orders).

Two books share this script:

* ``--book calls`` (new, buy-only): discretionary catalyst CALLS held 1-3 trading
  days. Long stocks/ETFs/ADRs only; no shorts, options, or inverse ETFs. Data:
  data/daycalls.json. Modes: add | overlay | open | check | close.
* ``--book buzz`` (the DEFAULT; retired short archive): the BUZZ-S1 paper book in
  data/daytrades.json. It stays the default so the existing 12:56 PM PT routines
  that call ``open|check|close`` without --book keep working unchanged.

BUZZ-S1 / S1v modes:
  open   After 6:31 AM PT, rank liquid stocks (prior close >= $20, 20-day ADV
         >= $20M, non-ETF) with a gap-up >= 2%, take the top 5, write signals.
  check  Update live P/L on open names and close any that trade at or above
         the +15% disaster buy-stop.
  close  At 12:55 PM PT, cover remaining opens and append the closed-trades log.

Live quotes must be supplied as a JSON file (a routine turn fetches them from
the Robinhood MCP and pipes them in). Alpaca SIP daily bars are used for prior
closes, ADV, and the S1v vol regime. This script never reads prices.json,
picks.json, or stopped.json, and it never prints credential values.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
ET = ZoneInfo("America/New_York")
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA = ROOT / "data" / "daytrades.json"

MIN_PRIOR_CLOSE = 20.0
MIN_ADV = 20_000_000.0
MIN_GAP = 0.02
TOP_N = 5
STOP_MULT = 1.15
OPEN_AFTER = time(6, 31)
COVER_AT = time(12, 55)
ADV_LOOKBACK = 20
S1V_SD_WINDOW = 20
S1V_MEDIAN_WINDOW = 250
U5_MIN_PRICE = 5.0

# US cash-session holidays used for the month-end bonus note (not a full SIP calendar).
US_HOLIDAYS = {
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
    date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
    date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26),
    date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6),
    date(2027, 11, 25), date(2027, 12, 24),
}

# Common ETFs/ETNs skipped even if they appear in a gap-up scan.
ETF_TICKERS = {
    "SPY", "QQQ", "IWM", "DIA", "MDY", "RSP", "VTI", "VOO", "IVV", "QQQM",
    "XLK", "XLF", "XLE", "XLV", "XLY", "XLP", "XLI", "XLB", "XLU", "XLC", "XLRE",
    "SMH", "SOXX", "XBI", "IBB", "KRE", "KBE", "XOP", "OIH", "XME", "GDX", "GDXJ",
    "SIL", "ARKK", "ARKG", "ARKW", "TAN", "ICLN", "URA", "LIT", "JETS", "XHB",
    "ITB", "XRT", "KWEB", "FXI", "EWJ", "EWZ", "EWG", "EWU", "EWY", "EWT", "EWW",
    "EWC", "EWA", "INDA", "EEM", "EFA", "VGK", "MCHI", "TLT", "IEF", "SHY", "HYG",
    "LQD", "TIP", "GLD", "SLV", "USO", "UNG", "DBA", "DBC", "UUP", "IBIT", "BITO",
    "GBTC", "ETHE", "TQQQ", "SQQQ", "SPXL", "SPXS", "UPRO", "SPXU", "SOXL", "SOXS",
    "TNA", "TZA", "LABU", "LABD", "FAS", "FAZ", "TECL", "NUGT", "DUST", "UVXY",
    "SVXY", "VXX", "TMF", "TBT", "SH", "PSQ", "DOG", "SPXU", "QLD", "SSO", "SDS",
    "QID", "IYR", "VNQ", "XLF", "VOX", "VGT", "VFH", "VDE", "VCR", "VDC", "VIS",
    "VAW", "VPU", "VHT", "SCHD", "SCHG", "SPLG", "SPYG", "IWF", "IWD", "IJH", "IJR",
    "ACWI", "VXUS", "VEA", "VWO", "BND", "AGG", "BNDX", "JPST", "SGOV", "BOIL",
    "KOLD", "UNG", "SLV", "PDBC", "COPX", "REMX", "HACK", "BOTZ", "ROBO", "ARKF",
}

# Liquid names used to estimate the S1v open-to-close vol regime when a full
# market tape is not available. This is a practical proxy for U5, not the
# research universe itself.
S1V_PROXY = """
AAPL MSFT NVDA AMZN GOOGL GOOG META TSLA AVGO AMD NFLX JPM BAC WFC C GS MS
XOM CVX COP SLB UNH LLY JNJ ABBV MRK PFE AMGN COST WMT HD LOW TGT MCD SBUX
NKE DIS CMCSA T VZ ORCL ADBE CRM CSCO INTC QCOM TXN AMAT LRCX MU AVGO NOW
INTU PYPL SQ SHOP UBER LYFT F GM BA CAT DE HON UNP UPS FDX AXP V MA COF
BLK SCHW USB PNC BK TMO DHR ABT ISRG SYK BSX MDT GILD VRTX REGN AMGN CVS
CI HUM ELV MO PM KO PEP BUD MDLZ CL PG KO KO COST TJX ROST BKNG MAR AAL
DAL UAL CCL RCL ABNB PLTR SNOW DDOG CRWD PANW NET ZS OKTA ADBE INTU
HOOD SOFI COIN MSTR SMCI ARM TSM ASML NIO BABA PDD BIDU JD
""".split()

RULES_TEXT = (
    "BUZZ-S1 shorts the day's 5 biggest gap-ups among liquid non-ETF stocks "
    "(prior close at least $20, 20-day average dollar volume at least $20M) "
    "when the gap is at least 2%. Enter at the official open (6:31 AM PT, after "
    "the print). Cover by 12:55 PM PT (15:55 ET), or earlier if the +15% disaster "
    "buy-stop is hit. Recommended sizing is S1v: full size when the market's "
    "20-day open-to-close vol is above its 1-year median, half size otherwise. "
    "This is a short book. It needs a Robinhood margin account of at least $2,000 "
    "and locates on each name. Borrow fees and locate availability were not in the "
    "backtest. Out-of-sample max drawdown was about 48%. 2023 lost money. Never "
    "mixed with the main Leads feed."
)

BONUS_NOTE = (
    "Bonus overlay only (not the daily book, ~14 trades/year): on last-trading-day "
    "and late-month pension-rebalancing sessions, the month-end SPY open-to-close "
    "rules may apply (buy SH when stocks beat Treasuries month-to-date; buy SPY "
    "when the 60/40 mix is badly underweight equities). Do not mix those shares "
    "with this short basket. Check SPY, TLT, and IEF closes the evening before."
)


def now_pt(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(PT)
    if now.tzinfo is None:
        return now.replace(tzinfo=PT)
    return now.astimezone(PT)


def session_date(now: datetime | None = None) -> str:
    return now_pt(now).date().isoformat()


def is_weekend(d: date) -> bool:
    return d.weekday() >= 5


def is_trading_day(d: date) -> bool:
    return not is_weekend(d) and d not in US_HOLIDAYS


def prev_trading_day(d: date) -> date:
    cur = d - timedelta(days=1)
    while not is_trading_day(cur):
        cur -= timedelta(days=1)
    return cur


def month_trading_days(d: date) -> list[date]:
    days: list[date] = []
    cur = date(d.year, d.month, 1)
    # walk to next month
    if d.month == 12:
        end = date(d.year + 1, 1, 1)
    else:
        end = date(d.year, d.month + 1, 1)
    while cur < end:
        if is_trading_day(cur):
            days.append(cur)
        cur += timedelta(days=1)
    return days


def month_end_bonus(d: date) -> dict:
    days = month_trading_days(d)
    if not days:
        return {"active": False, "title": "Month-end SPY overlay", "note": BONUS_NOTE}
    last5 = set(days[-5:])
    active = d in last5
    kind = None
    if d == days[-1]:
        kind = "last trading day of the month"
    elif active:
        remaining = days[days.index(d) :]
        kind = f"last {len(remaining)} trading days of the month"
    return {
        "active": active,
        "title": "Month-end SPY overlay",
        "window": kind,
        "note": BONUS_NOTE,
    }


def short_pnl(entry: float, exit_px: float) -> float:
    if not entry or entry <= 0 or exit_px is None:
        return float("nan")
    return (entry - exit_px) / entry


def load_env(env: dict | None = None) -> dict:
    """Load KEY=VALUE from nearby .env files without printing values."""
    out = dict(os.environ if env is None else env)
    candidates = []
    here = Path(__file__).resolve()
    for parent in [here.parent, *here.parents]:
        candidates.append(parent / ".env")
        candidates.append(parent / "stock-bot" / ".env")
    candidates.append(Path("/workspace/stock-bot/.env"))
    seen: set[Path] = set()
    for path in candidates:
        try:
            path = path.resolve()
        except OSError:
            continue
        if path in seen or not path.is_file():
            continue
        seen.add(path)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            out.setdefault(key, val)
    return out


def _looks_like_secret_key(name: str) -> bool:
    upper = name.upper()
    return any(tok in upper for tok in ("KEY", "SECRET", "TOKEN", "PASSWORD", "PASSWD"))


def alpaca_creds(env: dict) -> tuple[str, str] | None:
    key = env.get("ALPACA_API_KEY") or env.get("APCA_API_KEY_ID")
    secret = env.get("ALPACA_API_SECRET") or env.get("APCA_API_SECRET_KEY")
    if key and secret:
        return key, secret
    return None


def alpaca_daily_bars(
    symbols: list[str],
    start: str,
    end: str,
    env: dict | None = None,
    opener=None,
) -> dict[str, list[dict]]:
    """Fetch split-adjusted SIP daily bars. Never logs credential values."""
    env = load_env(env)
    creds = alpaca_creds(env)
    if not creds:
        raise SystemExit("Alpaca credentials are not configured (needed for prior closes and ADV).")
    key, secret = creds
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    out: dict[str, list[dict]] = {}
    # Keep requests small; 100 symbols per call.
    chunks = [symbols[i : i + 80] for i in range(0, len(symbols), 80)]
    open_url = opener or urllib.request.urlopen
    for chunk in chunks:
        tok = None
        while True:
            query = {
                "symbols": ",".join(chunk),
                "timeframe": "1Day",
                "start": start,
                "end": end,
                "limit": "10000",
                "feed": "sip",
                "adjustment": "split",
            }
            if tok:
                query["page_token"] = tok
            url = "https://data.alpaca.markets/v2/stocks/bars?" + urllib.parse.urlencode(query)
            req = urllib.request.Request(url, headers=headers)
            data = None
            last_err: Exception | None = None
            for attempt in range(6):
                try:
                    with open_url(req, timeout=40) as resp:
                        data = json.load(resp)
                    break
                except urllib.error.HTTPError as exc:
                    # Do not print the body if it might echo auth errors with identifiers.
                    if exc.code == 429:
                        import time as _t
                        _t.sleep(3 * (attempt + 1))
                        last_err = exc
                        continue
                    raise SystemExit(f"Alpaca bars request failed with HTTP {exc.code}.") from None
                except Exception as exc:  # noqa: BLE001
                    import time as _t
                    last_err = exc
                    _t.sleep(2 * (attempt + 1))
            if data is None:
                raise SystemExit(f"Alpaca bars request failed ({type(last_err).__name__ if last_err else 'unknown'}).")
            for sym, bars in (data.get("bars") or {}).items():
                out.setdefault(sym.upper(), []).extend(bars)
            tok = data.get("next_page_token")
            if not tok:
                break
    return out


def parse_quotes(doc) -> dict[str, dict]:
    """Accept a few JSON shapes a routine can write from the Robinhood MCP."""
    if isinstance(doc, str):
        doc = json.loads(doc)
    quotes: dict[str, dict] = {}

    def take(symbol: str, row: dict) -> None:
        symbol = str(symbol or "").upper().strip()
        if not symbol or not isinstance(row, dict):
            return
        inner_q = row.get("quote")
        if isinstance(inner_q, dict):
            # Robinhood get_equity_quotes rows: {"symbol", "quote": {...}, "close": {...}}
            merged = dict(inner_q)
            merged.update({k: v for k, v in row.items() if k != "quote"})
            row = merged
        quotes[symbol] = row

    if isinstance(doc, list):
        for row in doc:
            if isinstance(row, dict):
                take(row.get("symbol") or row.get("ticker") or row.get("instrument"), row)
        return quotes
    if not isinstance(doc, dict):
        raise ValueError("quotes JSON must be an object or an array")
    # {quotes: {SYM: {...}}} or {quotes: [{symbol, ...}]}
    inner = doc.get("quotes", doc.get("results", doc.get("data", doc)))
    if isinstance(inner, dict) and isinstance(inner.get("results"), list):
        inner = inner["results"]
    if isinstance(inner, dict):
        # Sometimes MCP wraps as {results: {quotes: [...]}}
        if "quotes" in inner and inner is not doc:
            return parse_quotes(inner)
        for sym, row in inner.items():
            if isinstance(row, dict):
                take(sym, row)
            elif isinstance(row, (int, float)):
                take(sym, {"last": row})
        return quotes
    if isinstance(inner, list):
        for row in inner:
            if isinstance(row, dict):
                take(row.get("symbol") or row.get("ticker"), row)
        return quotes
    return quotes


def _first_num(row: dict, keys: tuple[str, ...]) -> float | None:
    for key in keys:
        # allow nested last_trade.price
        if "." in key:
            cur: object = row
            ok = True
            for part in key.split("."):
                if isinstance(cur, dict) and part in cur:
                    cur = cur[part]
                else:
                    ok = False
                    break
            if ok:
                try:
                    val = float(cur)  # type: ignore[arg-type]
                except (TypeError, ValueError):
                    continue
                if val == val:  # not NaN
                    return val
            continue
        if key not in row or row[key] is None:
            continue
        try:
            val = float(row[key])
        except (TypeError, ValueError):
            continue
        if val == val:
            return val
    return None


def quote_open(row: dict) -> float | None:
    return _first_num(row, ("open", "official_open", "officialOpen", "open_price", "openPrice", "session_open"))


def quote_last(row: dict) -> float | None:
    return _first_num(
        row,
        (
            "last",
            "last_price",
            "lastPrice",
            "mark",
            "mark_price",
            "price",
            "last_trade_price",
            "lastTradePrice",
            "last_trade.price",
            "bid",
            "ask",
        ),
    )


def quote_prev_close(row: dict) -> float | None:
    return _first_num(row, ("previousClose", "previous_close", "prevClose", "prev_close", "official_close", "close"))


def quote_is_etf(symbol: str, row: dict | None = None) -> bool:
    if symbol.upper() in ETF_TICKERS:
        return True
    if not row:
        return False
    for key in ("instrumentType", "instrument_type", "type", "asset_class", "assetClass"):
        val = str(row.get(key) or "").lower()
        if val in {"etf", "etn", "fund"}:
            return True
    return False


def quote_skip(row: dict) -> bool:
    if row.get("skip") or row.get("exclude"):
        return True
    if row.get("borrowable") is False or row.get("easy_to_borrow") is False:
        return True
    if row.get("acquisition") or row.get("takeover"):
        return True
    return False


def empty_doc() -> dict:
    return {
        "updated": None,
        "sessionDate": None,
        "mode": None,
        "strategy": "BUZZ-S1",
        "sizing": {
            "id": "BUZZ-S1v",
            "label": "S1v vol-sizing (recommended)",
            "regime": None,
            "multiplier": None,
            "detail": "",
        },
        "bonus": {"active": False, "title": "Month-end SPY overlay", "note": BONUS_NOTE},
        "rules": RULES_TEXT,
        "risks": [
            "Short book: losses are theoretically unlimited if a name keeps rising.",
            "Needs a Robinhood margin account with at least $2,000 portfolio value.",
            "Locates and borrow fees were not in the backtest and can erase the edge.",
            "Out-of-sample max drawdown was about 48%.",
            "2023 lost money.",
        ],
        "open": [],
        "closed": [],
        "runningNetPct": 0.0,
        "runningNetSizeWpct": 0.0,
        "closedCount": 0,
    }


def load_doc(path: Path) -> dict:
    if not path.exists():
        return empty_doc()
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise SystemExit(f"{path} must be a JSON object")
    base = empty_doc()
    base.update(doc)
    base["open"] = list(doc.get("open") or [])
    base["closed"] = list(doc.get("closed") or [])
    base["rules"] = RULES_TEXT
    return base


def atomic_write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(doc, indent=2, sort_keys=False) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".daytrades.", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def running_nets(closed: list[dict]) -> tuple[float, float]:
    if not closed:
        return 0.0, 0.0
    pnls, weights = [], []
    for row in closed:
        pnl = row.get("pnlPct")
        if pnl is None:
            continue
        try:
            p = float(pnl)
        except (TypeError, ValueError):
            continue
        w = float(row.get("sizeMult") or 1.0)
        pnls.append(p)
        weights.append(w)
    if not pnls:
        return 0.0, 0.0
    ew = sum(pnls) / len(pnls)
    sw = sum(p * w for p, w in zip(pnls, weights)) / sum(weights)
    return ew, sw


def annotate_running(closed: list[dict]) -> list[dict]:
    acc = 0.0
    out = []
    for i, row in enumerate(closed, 1):
        item = dict(row)
        pnl = float(item.get("pnlPct") or 0)
        acc += pnl
        item["runningNetPct"] = acc / i
        item["runningSumPct"] = acc
        out.append(item)
    return out


def finalize_doc(doc: dict, mode: str, now: datetime) -> dict:
    doc["updated"] = now_pt(now).isoformat()
    doc["mode"] = mode
    doc["rules"] = RULES_TEXT
    closed = annotate_running(doc.get("closed") or [])
    doc["closed"] = closed
    ew, sw = running_nets(closed)
    doc["runningNetPct"] = ew
    doc["runningNetSizeWpct"] = sw
    doc["closedCount"] = len(closed)
    return doc


def _bar_date(bar: dict) -> str:
    t = str(bar.get("t") or bar.get("timestamp") or "")
    if t.endswith("Z"):
        dt = datetime.fromisoformat(t.replace("Z", "+00:00"))
    else:
        try:
            dt = datetime.fromisoformat(t)
        except ValueError:
            return t[:10]
    return dt.astimezone(ET).date().isoformat()


def metrics_from_bars(bars_by_sym: dict[str, list[dict]], asof: date) -> dict[str, dict]:
    """Prior close and 20-day ADV as of the session starting on `asof` (uses bars < asof)."""
    out: dict[str, dict] = {}
    asof_s = asof.isoformat()
    for sym, bars in bars_by_sym.items():
        rows = []
        for bar in bars:
            d = _bar_date(bar)
            if d >= asof_s:
                continue
            try:
                c = float(bar["c"])
                v = float(bar.get("v") or 0)
                o = float(bar.get("o") or 0)
            except (KeyError, TypeError, ValueError):
                continue
            if c <= 0:
                continue
            rows.append((d, c, v, o))
        if not rows:
            continue
        rows.sort(key=lambda r: r[0])
        prior_close = rows[-1][1]
        window = rows[-ADV_LOOKBACK:]
        adv = sum(c * v for _, c, v, _ in window) / len(window) if window else 0.0
        out[sym.upper()] = {"priorClose": prior_close, "adv": adv, "oc": [(d, (c / o - 1) if o else None) for d, c, v, o in rows]}
    return out


def s1v_regime(metrics: dict[str, dict], asof: date) -> dict:
    """ON if sd20 of equal-weight open→close > trailing 1-year median."""
    # Build a date-aligned panel of OC returns.
    series: dict[str, float] = {}
    all_days: set[str] = set()
    oc_map: dict[str, dict[str, float]] = {}
    for sym, meta in metrics.items():
        oc_map[sym] = {}
        for d, oc in meta.get("oc") or []:
            if oc is None:
                continue
            oc_map[sym][d] = oc
            all_days.add(d)
    days = sorted(d for d in all_days if d < asof.isoformat())
    if len(days) < S1V_SD_WINDOW + 5:
        return {
            "id": "BUZZ-S1v",
            "label": "S1v vol-sizing (recommended)",
            "regime": None,
            "multiplier": 1.0,
            "detail": "Not enough daily history to score the vol regime; defaulting to full size.",
        }
    ubar = []
    for d in days:
        vals = [oc_map[s][d] for s in oc_map if d in oc_map[s]]
        if len(vals) < 5:
            continue
        ubar.append((d, sum(vals) / len(vals)))
    if len(ubar) < S1V_SD_WINDOW + 5:
        return {
            "id": "BUZZ-S1v",
            "label": "S1v vol-sizing (recommended)",
            "regime": None,
            "multiplier": 1.0,
            "detail": "Not enough daily history to score the vol regime; defaulting to full size.",
        }

    def sd(window: list[float]) -> float | None:
        if len(window) < 5:
            return None
        mean = sum(window) / len(window)
        var = sum((x - mean) ** 2 for x in window) / (len(window) - 1)
        return var ** 0.5

    sd_series = []
    for i in range(S1V_SD_WINDOW, len(ubar) + 1):
        val = sd([x[1] for x in ubar[i - S1V_SD_WINDOW : i]])
        if val is not None:
            sd_series.append((ubar[i - 1][0], val))
    if not sd_series:
        return {
            "id": "BUZZ-S1v",
            "label": "S1v vol-sizing (recommended)",
            "regime": None,
            "multiplier": 1.0,
            "detail": "Not enough daily history to score the vol regime; defaulting to full size.",
        }
    current = sd_series[-1][1]
    hist = [v for _, v in sd_series[:-1]][-S1V_MEDIAN_WINDOW:]
    if len(hist) < 20:
        # Still compare to what we have.
        pass
    hist_sorted = sorted(hist)
    mid = len(hist_sorted) // 2
    if not hist_sorted:
        median = current
    elif len(hist_sorted) % 2:
        median = hist_sorted[mid]
    else:
        median = 0.5 * (hist_sorted[mid - 1] + hist_sorted[mid])
    on = current > median
    return {
        "id": "BUZZ-S1v",
        "label": "S1v vol-sizing (recommended)",
        "regime": "ON" if on else "OFF",
        "multiplier": 1.0 if on else 0.5,
        "sd20": current,
        "median250": median,
        "detail": (
            "Full size: 20-day open-to-close vol is above its trailing 1-year median."
            if on
            else "Half size: 20-day open-to-close vol is at or below its trailing 1-year median."
        ),
    }


def _require_time(mode: str, now: datetime, force: bool) -> None:
    stamp = now_pt(now)
    if force:
        return
    if mode == "open":
        if stamp.time() < OPEN_AFTER:
            raise SystemExit(
                f"open mode is for after {OPEN_AFTER.strftime('%-I:%M %p')} PT "
                f"(now {stamp.strftime('%Y-%m-%d %-I:%M %p')} PT). Pass --force to override."
            )
        if stamp.time() >= COVER_AT:
            raise SystemExit(
                "open mode is for before the 12:55 PM PT cover. Pass --force to override."
            )
    if mode == "close" and stamp.time() < COVER_AT:
        raise SystemExit(
            f"close mode is for {COVER_AT.strftime('%-I:%M %p')} PT or later "
            f"(now {stamp.strftime('%Y-%m-%d %-I:%M %p')} PT). Pass --force to override."
        )


def bars_end_iso(asof: date) -> str:
    # SIP historical end must be at least ~15 minutes in the past; use prior session 21:00Z.
    prev = prev_trading_day(asof)
    return f"{prev.isoformat()}T21:00:00Z"


def default_bars_start(asof: date) -> str:
    start = date(asof.year - 2, asof.month, asof.day)
    return f"{start.isoformat()}T00:00:00Z"


class Scanner:
    def __init__(
        self,
        data_path: Path,
        bars_fn=None,
        now: datetime | None = None,
        env: dict | None = None,
    ):
        self.data_path = Path(data_path)
        self.bars_fn = bars_fn
        self.now = now
        self.env = env

    def _now(self) -> datetime:
        return now_pt(self.now)

    def _bars(self, symbols: list[str], asof: date) -> dict[str, list[dict]]:
        if self.bars_fn is not None:
            return self.bars_fn(symbols, asof)
        return alpaca_daily_bars(symbols, default_bars_start(asof), bars_end_iso(asof), env=self.env)

    def open(self, quotes_doc, force: bool = False) -> dict:
        now = self._now()
        _require_time("open", now, force)
        asof = now.date()
        quotes = parse_quotes(quotes_doc)
        doc = load_doc(self.data_path)
        # Idempotent: if today's book is already opened, leave it (still refresh quotes if provided).
        existing = [row for row in doc.get("open") or [] if row.get("date") == asof.isoformat() and row.get("status") == "open"]
        if existing and not force:
            doc = self._refresh_open(doc, quotes, asof, now, close_stops=False)
            doc["bonus"] = month_end_bonus(asof)
            doc["sessionDate"] = asof.isoformat()
            finalize_doc(doc, "open", now)
            atomic_write(self.data_path, doc)
            return doc

        symbols = sorted({s.upper() for s in quotes} | set(S1V_PROXY))
        bars = self._bars(symbols, asof)
        metrics = metrics_from_bars(bars, asof)
        sizing = s1v_regime(metrics, asof)
        candidates = []
        skipped = []
        for sym, row in quotes.items():
            sym = sym.upper()
            if quote_is_etf(sym, row):
                skipped.append({"ticker": sym, "reason": "etf"})
                continue
            if quote_skip(row):
                skipped.append({"ticker": sym, "reason": "skip"})
                continue
            meta = metrics.get(sym) or {}
            prior = meta.get("priorClose")
            if prior is None:
                prior = quote_prev_close(row)
            adv = meta.get("adv")
            open_px = quote_open(row)
            if open_px is None:
                skipped.append({"ticker": sym, "reason": "no-open"})
                continue
            if prior is None or prior <= 0:
                skipped.append({"ticker": sym, "reason": "no-prior-close"})
                continue
            if prior < MIN_PRIOR_CLOSE:
                skipped.append({"ticker": sym, "reason": "prior-close"})
                continue
            if adv is not None and adv < MIN_ADV:
                skipped.append({"ticker": sym, "reason": "adv"})
                continue
            if adv is None:
                # Without ADV we cannot confirm liquidity; skip rather than guess.
                skipped.append({"ticker": sym, "reason": "no-adv"})
                continue
            gap = open_px / prior - 1
            if gap < MIN_GAP:
                skipped.append({"ticker": sym, "reason": "gap", "gapPct": gap})
                continue
            last = quote_last(row) or open_px
            candidates.append(
                {
                    "ticker": sym,
                    "date": asof.isoformat(),
                    "side": "short",
                    "strategy": "BUZZ-S1",
                    "gapPct": gap,
                    "priorClose": prior,
                    "adv": adv,
                    "entry": open_px,
                    "stop": open_px * STOP_MULT,
                    "coverBy": "12:55 PM PT / 15:55 ET",
                    "sizeMult": sizing.get("multiplier") or 1.0,
                    "sizingId": "BUZZ-S1v",
                    "last": last,
                    "lastAt": now.isoformat(),
                    "pnlPct": short_pnl(open_px, last),
                    "status": "open",
                    "stopHit": last >= open_px * STOP_MULT,
                }
            )
        candidates.sort(key=lambda r: (-r["gapPct"], r["ticker"]))
        # Do not replace skipped names: take the first TOP_N that qualified, in gap order.
        picked = candidates[:TOP_N]
        # If a stop is already hit on the open print, still list it as open; check/close will flatten it.
        doc["sessionDate"] = asof.isoformat()
        doc["sizing"] = sizing
        doc["bonus"] = month_end_bonus(asof)
        doc["open"] = picked
        doc["skipped"] = skipped[-80:]
        doc["candidateCount"] = len(candidates)
        finalize_doc(doc, "open", now)
        atomic_write(self.data_path, doc)
        return doc

    def _refresh_open(self, doc: dict, quotes: dict, asof: date, now: datetime, close_stops: bool) -> dict:
        still = []
        closed = list(doc.get("closed") or [])
        for row in doc.get("open") or []:
            if row.get("date") != asof.isoformat() or row.get("status") != "open":
                still.append(row)
                continue
            sym = row["ticker"]
            q = quotes.get(sym) or quotes.get(sym.upper()) or {}
            last = quote_last(q)
            if last is None:
                still.append(row)
                continue
            entry = float(row["entry"])
            stop = float(row.get("stop") or entry * STOP_MULT)
            row = dict(row)
            row["last"] = last
            row["lastAt"] = now.isoformat()
            row["pnlPct"] = short_pnl(entry, last)
            if close_stops and last >= stop:
                row["status"] = "stopped"
                row["stopHit"] = True
                row["exit"] = last
                row["exitAt"] = now.isoformat()
                row["exitReason"] = "stop"
                closed.append(row)
            else:
                row["stopHit"] = last >= stop
                still.append(row)
        doc["open"] = still
        doc["closed"] = closed
        return doc

    def check(self, quotes_doc, force: bool = False) -> dict:  # noqa: ARG002
        now = self._now()
        asof = now.date()
        quotes = parse_quotes(quotes_doc)
        doc = load_doc(self.data_path)
        doc = self._refresh_open(doc, quotes, asof, now, close_stops=True)
        doc["bonus"] = month_end_bonus(asof)
        doc["sessionDate"] = doc.get("sessionDate") or asof.isoformat()
        finalize_doc(doc, "check", now)
        atomic_write(self.data_path, doc)
        return doc

    def close(self, quotes_doc, force: bool = False) -> dict:
        now = self._now()
        _require_time("close", now, force)
        asof = now.date()
        quotes = parse_quotes(quotes_doc)
        doc = load_doc(self.data_path)
        # First apply stop hits, then cover the rest.
        doc = self._refresh_open(doc, quotes, asof, now, close_stops=True)
        still = []
        closed = list(doc.get("closed") or [])
        for row in doc.get("open") or []:
            if row.get("date") != asof.isoformat() or row.get("status") != "open":
                still.append(row)
                continue
            sym = row["ticker"]
            q = quotes.get(sym) or {}
            last = quote_last(q)
            if last is None:
                last = row.get("last")
            if last is None:
                # Cannot cover without a quote; leave open and warn via skip list.
                still.append(row)
                continue
            entry = float(row["entry"])
            row = dict(row)
            row["last"] = last
            row["lastAt"] = now.isoformat()
            row["pnlPct"] = short_pnl(entry, last)
            row["exit"] = last
            row["exitAt"] = now.isoformat()
            row["status"] = "covered"
            row["exitReason"] = "cover"
            row["stopHit"] = last >= float(row.get("stop") or entry * STOP_MULT)
            closed.append(row)
        doc["open"] = still
        doc["closed"] = closed
        doc["bonus"] = month_end_bonus(asof)
        doc["sessionDate"] = asof.isoformat()
        finalize_doc(doc, "close", now)
        atomic_write(self.data_path, doc)
        return doc


# ---------------------------------------------------------------------------
# Long CALLS book (buy-only, 1-3 trading days). Data: data/daycalls.json.
# Never places orders. Fills are PAPER fills at the quote the routine supplies.

DEFAULT_CALLS = ROOT / "data" / "daycalls.json"
CALLS_GRADES = ("A", "B", "Lottery")
CALLS_MAX_HOLD = 3
CALLS_MIN_TARGET = 0.03
CALLS_MAX_STOP = 0.15
CALLS_MAX_ACTIVE = 15
CALLS_CHASE_DEFAULT = 0.015
SIZE_HINT = {"A": 0.20, "B": 0.12, "Lottery": 0.04}
OVERLAY_GAP = -0.003  # frozen SPY open-gap cut for the down-open overlay (do not retune)

# Inverse / short-style funds are never allowed on this book.
INVERSE_ETFS = {
    "SH", "PSQ", "DOG", "SDS", "QID", "DXD", "SPXU", "SPXS", "SQQQ", "SOXS", "TZA", "FAZ",
    "LABD", "DUST", "JDST", "TECS", "SDOW", "SRTY", "YANG", "TBT", "UVXY", "SVXY", "VXX",
    "VIXY", "SPDN", "SARK", "BITI", "ETHD", "KOLD", "ERY", "DRIP", "REW", "SKF", "SMN",
}

CALLS_RULES_TEXT = (
    "Buy-only catalyst calls, researched each morning and refreshed midday. Normal buy-then-sell shares, ETFs, or ADRs: "
    "no shorting, options, or inverse ETFs. Each call lists the catalyst with source links, an entry zone, a 3-10%+ "
    "target, a stop, and a 1-3 trading-day time stop (sold at the 12:55 PM PT / 15:55 ET close of the last day). Grades: "
    "A = strongest confluence of catalyst, volume, and chart; B = good setup with a normal risk; Lottery = high-variance "
    "momentum with small size. Paper fills use the quote at each check, so real fills can differ. Not financial advice."
)
CALLS_RISKS = [
    "These are discretionary research calls, not a tested algorithm. Win rate is unproven until the closed log grows.",
    "Stops are not guaranteed: names can gap through them overnight, and thin or penny names can slip a lot.",
    "Account is under $5,000: size from the suggested % per grade, never all-in. Lottery calls are lottery tickets.",
    "Paper fills are the quote seen at each check; real fills and misses will differ.",
    "No shorts, options, or inverse ETFs, ever.",
]
OVERLAY_NOTE = (
    "Down-open overlay (extra tagged signal, fires on about 1 session in 4): when SPY opens 0.3% or more below its prior "
    "close, buy up to 10 liquid stocks that gap 1.5-10% below their own sector ETF and closed down yesterday, and sell at "
    "the 12:55 PM PT close. The 0.3% cut was set before the 2022-2026 out-of-sample test and is not retuned. On those days only, the "
    "basket averaged +0.35% a trade (confidence range +0.14% to +0.56%). It is not an everyday system, and a random liquid basket on the same days lost."
)


def empty_calls_doc() -> dict:
    return {
        "updated": None,
        "sessionDate": None,
        "mode": None,
        "book": "calls",
        "rules": CALLS_RULES_TEXT,
        "risks": list(CALLS_RISKS),
        "overlay": {
            "id": "DOWN-OPEN",
            "title": "Down-open overlay",
            "active": False,
            "threshold": OVERLAY_GAP,
            "spyGapPct": None,
            "sessionDate": None,
            "note": OVERLAY_NOTE,
        },
        "open": [],
        "closed": [],
        "stats": calls_stats([]),
    }


def load_calls_doc(path: Path) -> dict:
    if not path.exists():
        return empty_calls_doc()
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise SystemExit(f"{path} must be a JSON object")
    base = empty_calls_doc()
    base.update(doc)
    base["open"] = [r for r in (doc.get("open") or []) if isinstance(r, dict)]
    base["closed"] = [r for r in (doc.get("closed") or []) if isinstance(r, dict)]
    base["rules"] = CALLS_RULES_TEXT
    base["risks"] = list(CALLS_RISKS)
    ov = dict(empty_calls_doc()["overlay"])
    ov.update(doc.get("overlay") or {})
    ov["note"] = OVERLAY_NOTE
    base["overlay"] = ov
    return base


def long_pnl(entry: float, exit_px: float) -> float:
    if not entry or entry <= 0 or exit_px is None:
        return float("nan")
    return exit_px / entry - 1.0


def add_trading_days(d: date, n: int) -> date:
    cur = d
    left = n
    while left > 0:
        cur += timedelta(days=1)
        if is_trading_day(cur):
            left -= 1
    return cur


def next_trading_day(d: date) -> date:
    return add_trading_days(d, 1)


def _num(row: dict, key: str) -> float | None:
    val = row.get(key)
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    if out != out or out in (float("inf"), float("-inf")):
        return None
    return out


def _clean_text(val, limit: int = 600) -> str:
    return " ".join(str(val or "").split())[:limit]


def validate_call(raw: dict, now: datetime, existing_ids: set[str]) -> tuple[dict | None, str | None]:
    """Return (normalized call, None) or (None, reason). Long-only, 1-3 day, sourced."""
    if not isinstance(raw, dict):
        return None, "not an object"
    ticker = str(raw.get("ticker") or "").upper().strip()
    if not ticker or not all(ch.isalnum() or ch in ".-" for ch in ticker) or len(ticker) > 6:
        return None, f"bad ticker {ticker!r}"
    if ticker in INVERSE_ETFS:
        return None, f"{ticker}: inverse/short-style funds are not allowed"
    side = str(raw.get("side") or "long").lower()
    if side != "long":
        return None, f"{ticker}: only long calls are allowed (got side={side})"
    grade = str(raw.get("grade") or "")
    grade = {"a": "A", "b": "B", "lottery": "Lottery"}.get(grade.lower(), grade)
    if grade not in CALLS_GRADES:
        return None, f"{ticker}: grade must be A, B, or Lottery"
    catalyst = _clean_text(raw.get("catalyst"), 240)
    thesis = _clean_text(raw.get("thesis"), 900)
    if not catalyst or not thesis:
        return None, f"{ticker}: catalyst and thesis are required"
    sources = []
    for src in raw.get("sources") or []:
        if isinstance(src, str):
            src = {"title": src, "url": src}
        if not isinstance(src, dict):
            continue
        url = str(src.get("url") or "").strip()
        if not url.lower().startswith("https://"):
            continue
        sources.append({"title": _clean_text(src.get("title") or url, 160), "url": url})
    if not sources:
        return None, f"{ticker}: at least one https source link is required"
    lo, hi = _num(raw, "entryLow"), _num(raw, "entryHigh")
    stop, target = _num(raw, "stop"), _num(raw, "target")
    if None in (lo, hi, stop, target) or min(lo, hi, stop, target) <= 0:
        return None, f"{ticker}: entryLow, entryHigh, stop, target must be positive numbers"
    if not (stop < lo <= hi < target):
        return None, f"{ticker}: need stop < entryLow <= entryHigh < target"
    mid = (lo + hi) / 2
    if target / hi - 1 < CALLS_MIN_TARGET - 1e-9:
        return None, f"{ticker}: target must be at least {CALLS_MIN_TARGET:.0%} above entryHigh"
    if 1 - stop / lo > CALLS_MAX_STOP:
        return None, f"{ticker}: stop is more than {CALLS_MAX_STOP:.0%} below entryLow"
    try:
        hold = int(raw.get("maxHoldDays", 3))
    except (TypeError, ValueError):
        return None, f"{ticker}: maxHoldDays must be 1-3"
    if not 1 <= hold <= CALLS_MAX_HOLD:
        return None, f"{ticker}: maxHoldDays must be 1-3"
    entry_type = str(raw.get("entryType") or "zone").lower()
    if entry_type not in ("zone", "breakout"):
        return None, f"{ticker}: entryType must be zone or breakout"
    stamp = now_pt(now)
    called = stamp.date()
    valid = raw.get("validThrough")
    if valid:
        try:
            valid_d = date.fromisoformat(str(valid))
        except ValueError:
            return None, f"{ticker}: bad validThrough"
    else:
        valid_d = called if (is_trading_day(called) and stamp.time() < time(12, 30)) else next_trading_day(called)
    if valid_d < called:
        return None, f"{ticker}: validThrough is in the past"
    instrument = str(raw.get("instrument") or "stock").lower()
    if instrument not in ("stock", "etf", "adr"):
        instrument = "stock"
    tags = [str(t).lower()[:24] for t in (raw.get("tags") or []) if str(t).strip()][:6]
    cid = f"{called.isoformat()}-{ticker}"
    base_id, n = cid, 2
    while cid in existing_ids:
        cid = f"{base_id}-{n}"
        n += 1
    call = {
        "id": cid,
        "ticker": ticker,
        "name": _clean_text(raw.get("name"), 80),
        "instrument": instrument,
        "side": "long",
        "grade": grade,
        "tags": tags,
        "catalyst": catalyst,
        "thesis": thesis,
        "sources": sources[:6],
        "calledAt": stamp.isoformat(),
        "calledSession": called.isoformat(),
        "validThrough": valid_d.isoformat(),
        "entryType": entry_type,
        "entryLow": lo,
        "entryHigh": hi,
        "chasePct": _num(raw, "chasePct") if _num(raw, "chasePct") is not None else CALLS_CHASE_DEFAULT,
        "target": target,
        "stop": stop,
        "targetPct": target / mid - 1,
        "stopPct": stop / mid - 1,
        "rewardRisk": (target - mid) / (mid - stop),
        "maxHoldDays": hold,
        "sizeHintPct": SIZE_HINT[grade],
        "priceAtCall": _num(raw, "priceAtCall"),
        "risk": _clean_text(raw.get("risk"), 300),
        "status": "pending",
    }
    return call, None


def calls_stats(closed: list[dict]) -> dict:
    filled = [r for r in closed if isinstance(r.get("pnlPct"), (int, float)) and r.get("pnlPct") == r.get("pnlPct")]
    wins = [r for r in filled if r["pnlPct"] > 0]
    losses = [r for r in filled if r["pnlPct"] <= 0]
    nofill = [r for r in closed if r not in filled]
    out = {
        "closedCount": len(filled),
        "noFillCount": len(nofill),
        "winCount": len(wins),
        "winRatePct": (len(wins) / len(filled)) if filled else None,
        "avgPnlPct": (sum(r["pnlPct"] for r in filled) / len(filled)) if filled else None,
        "avgWinPct": (sum(r["pnlPct"] for r in wins) / len(wins)) if wins else None,
        "avgLossPct": (sum(r["pnlPct"] for r in losses) / len(losses)) if losses else None,
        "sumPnlPct": sum(r["pnlPct"] for r in filled) if filled else 0.0,
        "avgDaysHeld": (sum(float(r.get("daysHeld") or 1) for r in filled) / len(filled)) if filled else None,
        "byGrade": {},
    }
    for g in CALLS_GRADES:
        rows = [r for r in filled if r.get("grade") == g]
        if rows:
            out["byGrade"][g] = {
                "n": len(rows),
                "winRatePct": sum(1 for r in rows if r["pnlPct"] > 0) / len(rows),
                "avgPnlPct": sum(r["pnlPct"] for r in rows) / len(rows),
            }
    return out


def finalize_calls_doc(doc: dict, mode: str, now: datetime) -> dict:
    doc["updated"] = now_pt(now).isoformat()
    doc["mode"] = mode
    doc["rules"] = CALLS_RULES_TEXT
    doc["risks"] = list(CALLS_RISKS)
    doc["stats"] = calls_stats(doc.get("closed") or [])
    return doc


def _trading_days_between(start: date, end: date) -> int:
    """Number of trading sessions from start through end, inclusive."""
    if end < start:
        return 0
    n, cur = 0, start
    while cur <= end:
        if is_trading_day(cur):
            n += 1
        cur += timedelta(days=1)
    return n


class CallsScanner:
    def __init__(self, data_path: Path, now: datetime | None = None):
        self.data_path = Path(data_path)
        self.now = now

    def _now(self) -> datetime:
        return now_pt(self.now)

    # -- add -------------------------------------------------------------
    def add(self, slate_doc, force: bool = False) -> tuple[dict, list[dict], list[str]]:  # noqa: ARG002
        now = self._now()
        doc = load_calls_doc(self.data_path)
        if isinstance(slate_doc, dict):
            rows = slate_doc.get("calls", slate_doc.get("picks", slate_doc.get("open", [])))
            overlay = slate_doc.get("overlay") if isinstance(slate_doc.get("overlay"), dict) else None
        else:
            rows, overlay = slate_doc, None
        if not isinstance(rows, list):
            raise SystemExit("slate must be a list of calls or an object with a 'calls' list")
        existing = {r.get("id") for r in doc["open"] + doc["closed"]}
        active_tickers = {str(r.get("ticker")).upper() for r in doc["open"]}
        active = len(doc["open"])
        added, rejected = [], []
        for raw in rows:
            call, err = validate_call(raw, now, existing)
            if err:
                rejected.append(err)
                continue
            if call["ticker"] in active_tickers:
                rejected.append(f"{call['ticker']}: already has an active call")
                continue
            if active >= CALLS_MAX_ACTIVE:
                rejected.append(f"{call['ticker']}: more than {CALLS_MAX_ACTIVE} active calls")
                continue
            doc["open"].append(call)
            existing.add(call["id"])
            active_tickers.add(call["ticker"])
            active += 1
            added.append(call)
        if overlay:
            ov = doc["overlay"]
            for key in ("active", "spyGapPct", "sessionDate", "status", "detail"):
                if key in overlay:
                    ov[key] = overlay[key]
        doc["sessionDate"] = now.date().isoformat()
        finalize_calls_doc(doc, "add", now)
        atomic_write(self.data_path, doc)
        return doc, added, rejected

    # -- overlay ---------------------------------------------------------
    def overlay(self, quotes_doc) -> dict:
        now = self._now()
        quotes = parse_quotes(quotes_doc)
        doc = load_calls_doc(self.data_path)
        spy = quotes.get("SPY") or {}
        open_px = quote_open(spy)
        prev = quote_prev_close(spy)
        ov = doc["overlay"]
        if open_px and prev:
            gap = open_px / prev - 1
            ov["spyGapPct"] = gap
            ov["active"] = gap <= OVERLAY_GAP
            ov["sessionDate"] = now.date().isoformat()
            ov["detail"] = (
                f"SPY opened {gap*100:+.2f}% vs the prior close: overlay "
                + ("FIRED. Tag overlay names with tag 'down-open-overlay'." if ov["active"] else "did not fire (needs -0.30% or lower).")
            )
        doc["sessionDate"] = now.date().isoformat()
        finalize_calls_doc(doc, "overlay", now)
        atomic_write(self.data_path, doc)
        return doc

    # -- open / check / close -------------------------------------------
    def _run(self, quotes_doc, mode: str, force: bool) -> dict:
        now = self._now()
        asof = now.date()
        if not force:
            stamp = now_pt(now)
            if mode == "open" and (stamp.time() < OPEN_AFTER or stamp.time() >= COVER_AT):
                raise SystemExit("open mode is for 6:31 AM to 12:55 PM PT. Pass --force to override.")
            if mode == "close" and stamp.time() < COVER_AT:
                raise SystemExit("close mode is for 12:55 PM PT or later. Pass --force to override.")
        quotes = parse_quotes(quotes_doc)
        doc = load_calls_doc(self.data_path)
        still, closed = [], list(doc.get("closed") or [])
        for row in doc["open"]:
            row = dict(row)
            sym = str(row.get("ticker") or "").upper()
            q = quotes.get(sym) or {}
            last = quote_last(q)
            status = row.get("status")
            if status == "pending":
                done = self._pending(row, last, now, asof, mode)
            else:
                done = self._filled(row, last, now, asof, mode)
            (closed if done else still).append(row)
        doc["open"], doc["closed"] = still, closed
        doc["sessionDate"] = asof.isoformat()
        finalize_calls_doc(doc, mode, now)
        atomic_write(self.data_path, doc)
        return doc

    def _close_row(self, row: dict, status: str, reason: str, px: float | None, now: datetime) -> None:
        row["status"] = status
        row["exitReason"] = reason
        row["exitAt"] = now.isoformat()
        if px is not None and row.get("entry"):
            row["exit"] = px
            row["pnlPct"] = long_pnl(float(row["entry"]), px)
            row["last"] = px
            if row.get("entrySession"):
                row["daysHeld"] = _trading_days_between(date.fromisoformat(row["entrySession"]), now.date())
        else:
            row["pnlPct"] = None

    def _pending(self, row: dict, last: float | None, now: datetime, asof: date, mode: str) -> bool:
        called = date.fromisoformat(row.get("calledSession") or asof.isoformat())
        valid = date.fromisoformat(row.get("validThrough") or called.isoformat())
        if last is not None:
            row["last"] = last
            row["lastAt"] = now.isoformat()
        if asof < called:
            return False
        stop = float(row["stop"])
        lo, hi = float(row["entryLow"]), float(row["entryHigh"])
        if last is not None and mode != "close":
            if last <= stop:
                self._close_row(row, "invalidated", "invalidated", None, now)
                return True
            if row.get("entryType") == "breakout":
                cap = hi * (1 + float(row.get("chasePct") or CALLS_CHASE_DEFAULT))
                trig = hi <= last <= cap
            else:
                trig = lo <= last <= hi
            if trig:
                row["status"] = "open"
                row["entry"] = last
                row["entryAt"] = now.isoformat()
                row["entrySession"] = asof.isoformat()
                row["timeStopDate"] = add_trading_days(asof, int(row.get("maxHoldDays") or 1) - 1).isoformat()
                row["pnlPct"] = 0.0
                row["stopHit"] = False
                row["targetHit"] = False
                return False
        if asof > valid or (mode == "close" and asof >= valid):
            self._close_row(row, "expired", "no-fill", None, now)
            return True
        return False

    def _filled(self, row: dict, last: float | None, now: datetime, asof: date, mode: str) -> bool:
        entry = float(row["entry"])
        stop, target = float(row["stop"]), float(row["target"])
        tstop = date.fromisoformat(row.get("timeStopDate") or asof.isoformat())
        if last is None:
            if asof > tstop and mode != "close":
                # Overdue time stop with no quote: keep open; the next quote closes it.
                return False
            return False
        row["last"] = last
        row["lastAt"] = now.isoformat()
        row["pnlPct"] = long_pnl(entry, last)
        row["stopHit"] = last <= stop
        row["targetHit"] = last >= target
        if last >= target:
            self._close_row(row, "target", "target", last, now)
            return True
        if last <= stop:
            self._close_row(row, "stopped", "stop", last, now)
            return True
        if asof > tstop or (mode == "close" and asof >= tstop):
            self._close_row(row, "time", "time", last, now)
            return True
        return False

    def open(self, quotes_doc, force: bool = False) -> dict:
        return self._run(quotes_doc, "open", force)

    def check(self, quotes_doc, force: bool = False) -> dict:
        return self._run(quotes_doc, "check", force)

    def close(self, quotes_doc, force: bool = False) -> dict:
        return self._run(quotes_doc, "close", force)


def _load_quotes_path(path: Path) -> object:
    if not path.exists():
        raise SystemExit(f"Quotes file not found: {path}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Invalid quotes JSON in {path}: {exc}") from exc


def _load_bars_file(path: Path | None):
    if path is None:
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise SystemExit("bars JSON must be {SYM: [bars...]}")

    def fn(symbols, asof):  # noqa: ARG001
        return {s.upper(): payload.get(s.upper()) or payload.get(s) or [] for s in symbols}

    return fn


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Day-trade scanner (read-only, no orders). Default book: buzz (retired).")
    parser.add_argument("mode", choices=("open", "check", "close", "add", "overlay"),
                        help="open | check | close (both books); add | overlay (calls book only)")
    parser.add_argument("--book", choices=("buzz", "calls"), default="buzz",
                        help="buzz = retired BUZZ-S1 paper shorts (default, keeps old routines working); calls = buy-only catalyst calls")
    parser.add_argument("--quotes", default=None, help="Path to quotes JSON from the Robinhood MCP routine")
    parser.add_argument("--slate", default=None, help="calls book, mode add: path to a JSON slate of new calls")
    parser.add_argument("--data", default=None, help="Path to the book's JSON (defaults per book)")
    parser.add_argument("--bars", default=None, help="Optional bars JSON (tests / offline).")
    parser.add_argument("--force", action="store_true", help="Ignore the 6:31 AM / 12:55 PM PT time gates.")
    parser.add_argument("--now", default=None, help="ISO timestamp override (tests).")
    args = parser.parse_args(argv)

    now = datetime.fromisoformat(args.now) if args.now else None
    if now is not None and now.tzinfo is None:
        now = now.replace(tzinfo=PT)

    if args.book == "calls":
        data = Path(args.data) if args.data else DEFAULT_CALLS
        scanner = CallsScanner(data, now=now)
        if args.mode == "add":
            if not args.slate:
                raise SystemExit("--slate is required for add")
            slate = _load_quotes_path(Path(args.slate))
            doc, added, rejected = scanner.add(slate, force=args.force)
            for msg in rejected:
                print(f"rejected: {msg}")
            print(f"add: added={len(added)} rejected={len(rejected)} active={len(doc['open'])}")
            return 0
        if not args.quotes:
            raise SystemExit("--quotes is required for this mode")
        quotes = _load_quotes_path(Path(args.quotes))
        if args.mode == "overlay":
            doc = scanner.overlay(quotes)
        elif args.mode == "open":
            doc = scanner.open(quotes, force=args.force)
        elif args.mode == "check":
            doc = scanner.check(quotes, force=args.force)
        else:
            doc = scanner.close(quotes, force=args.force)
        stats = doc.get("stats") or {}
        wr = stats.get("winRatePct")
        print(
            f"{args.mode}: book=calls session={doc.get('sessionDate')} active={len(doc.get('open') or [])} "
            f"closed={stats.get('closedCount', 0)} noFill={stats.get('noFillCount', 0)} "
            f"win={'n/a' if wr is None else f'{wr*100:.0f}%'} "
            f"avg={'n/a' if stats.get('avgPnlPct') is None else f'{stats['avgPnlPct']*100:.2f}%'}"
        )
        return 0

    if args.mode in ("add", "overlay"):
        raise SystemExit("add and overlay are for --book calls")
    if not args.quotes:
        raise SystemExit("--quotes is required")
    quotes = _load_quotes_path(Path(args.quotes))
    bars_fn = _load_bars_file(Path(args.bars) if args.bars else None)
    scanner = Scanner(Path(args.data) if args.data else DEFAULT_DATA, bars_fn=bars_fn, now=now)
    if args.mode == "open":
        doc = scanner.open(quotes, force=args.force)
    elif args.mode == "check":
        doc = scanner.check(quotes, force=args.force)
    else:
        doc = scanner.close(quotes, force=args.force)
    n_open = len(doc.get("open") or [])
    n_closed = len(doc.get("closed") or [])
    # Print only a short, non-secret summary.
    print(
        f"{args.mode}: session={doc.get('sessionDate')} open={n_open} "
        f"closed={n_closed} runningNet={float(doc.get('runningNetPct') or 0)*100:.3f}% "
        f"sizing={((doc.get('sizing') or {}).get('regime') or 'n/a')} "
        f"x{((doc.get('sizing') or {}).get('multiplier') or 1)}"
    )
    return 0


if __name__ == "__main__":
    # Never dump env or argv that might include a path into a secrets file.
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        # Avoid stringifying objects that might contain headers.
        print(f"daytrade_scan failed: {type(exc).__name__}", file=sys.stderr)
        sys.exit(1)
