#!/usr/bin/env python3
"""BUZZ-S1 / S1v day-trade scanner (read-only; never places orders).

Modes:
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
    parser = argparse.ArgumentParser(description="BUZZ-S1 day-trade scanner (read-only, no orders).")
    parser.add_argument("mode", choices=("open", "check", "close"), help="open | check | close")
    parser.add_argument("--quotes", required=True, help="Path to quotes JSON from the Robinhood MCP routine")
    parser.add_argument("--data", default=str(DEFAULT_DATA), help="Path to data/daytrades.json")
    parser.add_argument("--bars", default=None, help="Optional bars JSON (tests / offline).")
    parser.add_argument("--force", action="store_true", help="Ignore the 6:31 AM / 12:55 PM PT time gates.")
    parser.add_argument("--now", default=None, help="ISO timestamp override (tests).")
    args = parser.parse_args(argv)

    now = datetime.fromisoformat(args.now) if args.now else None
    if now is not None and now.tzinfo is None:
        now = now.replace(tzinfo=PT)
    quotes = _load_quotes_path(Path(args.quotes))
    bars_fn = _load_bars_file(Path(args.bars) if args.bars else None)
    scanner = Scanner(Path(args.data), bars_fn=bars_fn, now=now)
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
