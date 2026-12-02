#!/usr/bin/env python3
"""Exit-actions engine: turns open picks + daily bars into the 5 AM actions list.

    python3 scripts/actions.py --picks /tmp/copy/picks.json --prices /tmp/copy/prices.json \
        --out /tmp/actions.json [--md /tmp/actions.md] [--regime ../gates/regime.json] \
        [--bars-json bars.json | --no-fetch] [--dry-run] [--json] [--apply] \
        [--invalidate TICKER=reason] [--stopped /tmp/copy/stopped.json]

Default is report-only: it writes only --out / --md, refuses to write those
over picks.json / stopped.json / prices.json, and writes nothing with
--dry-run (or without --out). The markdown block is printed to stdout for
the briefing.

`--apply` auto-closes clear "call fell through" cases (SELL and TIME EXIT
on an official close or a thesis-failed flag — never a quote-only SELL)
through the same close/stop path as `pick.mjs close`, and applies RAISE STOP
advisories when the new stop is strictly higher than the current one
(stops on longs are never loosened). It also applies TRIM on an official
close (never a quote-only TRIM): the pick gets trimmed=true and a `partials`
entry {date, fraction, price, returnPct (realized % on that slice), rule}, so
the post-trim trail/exit rules take over on the next run. The tracker mirrors
what you would do on Robinhood if you followed the levels. Applied raises and
trims are marked "applied" in the JSON and markdown. Every full exit is a
completed trade: the pick gets resultPct, the blended result of the trimmed
slices plus the final exit (stopped.json returnPct is that blended result).
Stop-rule SELLs are moved to stopped.json (like check_stops.py). Other closes
stay in picks.json with status=closed, exitDate, exitPrice, and exitReason.
The site shows both as "Completed trades".
`--dry-run` (or omitting `--apply`) is preview only: it reports what would
close or be raised and writes nothing to the tracker. Scan routines must
pass `--apply`. Backups go to /tmp/stock-tracker-backups; writes are
atomic (temp + rename) after JSON validation.

Daily bars come from yfinance (no key, ~1 year), only completed sessions up to
the last US close, and only closes after the pick was called count toward
"since entry" figures (same eligibility rule as check_stops.py).

Rules (opus-audit-2026-11-26.md section 2 exit playbook). Entry = entryPrice
or priceAtCall; R = entry - initialStop (initialStop falls back to stop only
while stop < entry). All prices are daily closes unless stated.
  every type : SELL when the close <= stop (what check_stops.py also enforces).
  fast       : TRIM 1/2 at +20% or +2R. After a trim, SELL on a close below the
               prior day's low, else RAISE STOP to today's low. TIME EXIT after
               5 sessions without a +1R close.
  swing/PEAD : TRIM 1/3 at targetBase or +2R. Once a close reaches +1.5R,
               RAISE STOP to breakeven (SELL if already back below it). After a
               trim, trail at highest close since entry - 3 x ATR(14) (2 x in a
               RED regime): RAISE STOP to it, or SELL if the close is below it.
               TIME EXIT after 15 sessions without a new closing high (the
               entry price counts as the first high).
  long       : weekly. SELL only on a completed week's close below the 30-week
               SMA, or <= -30% from entry; mid-week daily dips never trigger.
               TRIM 1/4 at +100%. Quarterly thesis-check note after 63 sessions.
               (check_stops.py still applies the daily close <= stop, so keep a
               long-term pick's `stop` at the -30% disaster level.)
  lottery    : TRIM 1/2 at targetBase. EVENT NEXT SESSION when the next session
               is the last one on or before eventDate. Once eventDate has passed:
               SELL on a close below the prior day's low, else TIME EXIT within
               2 sessions (thesis resolved).
  macro      : SELL on a close below the 50-day SMA, else RAISE STOP to it.
               TRIM 1/3 at targetBase. TIME EXIT after 30 sessions without a trim.
RAISE STOP only ever moves a stop up, by at least 1%, and never to or above the
last close. Missing ATR/history/fields skip that rule with a note in `skipped`.

actions.json schema ("stock-bot/actions@1"):
  {schema, generatedAt, session (calendar date of the last completed session
   window), asOfClose (latest daily bar actually used), regime, counts{SELL,TRIM,...},
   actions: [{action, priority, id, ticker, type, rule, why, close, closeDate,
              entry, stop, newStop?, fraction?, basis ("close"|"quote"), command?}],
   positions: [{id, ticker, type, close, closeDate, entry, stop, returnPct,
                rMultiple, sessions, sessionsSinceHigh, highClose, atr14,
                trimmed, levels{...}, actions[...], notes[...]}],
   skipped: [{id, ticker, why}], markdown}
"""

from __future__ import annotations

import argparse
import subprocess
import json
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_stops import (  # noqa: E402
    PICKS_PATH,
    PRICES_PATH,
    ROOT,
    STOPPED_PATH,
    bar_date,
    blended_return_pct,
    ineligible_session_date,
    is_open_status,
    last_completed_session_date,
    prune_prices,
    return_pct,
    side_of,
    trim_slices,
    usable_number,
    utc_now_iso,
)

SCHEMA = "stock-bot/actions@1"
TYPES = ("swing", "fast", "lottery", "long", "macro")
PRIORITY = {"SELL": 1, "TIME EXIT": 2, "EVENT NEXT SESSION": 2, "TRIM": 3, "RAISE STOP": 4}
MIN_RAISE = 0.01
DEFAULT_REGIME = ROOT.parent / "gates" / "regime.json"
PROTECTED = {PICKS_PATH.resolve(), STOPPED_PATH.resolve(), PRICES_PATH.resolve()}

# NYSE full-day closures, so "next session" is right around holidays.
NYSE_HOLIDAYS = {
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
    date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31),
    date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25), date(2027, 12, 24),
}


@dataclass(frozen=True)
class Bar:
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


# ---------------------------------------------------------------- helpers


def sma(values: list[float], n: int) -> float | None:
    return sum(values[-n:]) / n if n > 0 and len(values) >= n else None


def atr(bars: list[Bar], n: int = 14) -> float | None:
    """Wilder ATR(n); needs n+1 bars."""
    trs = [
        max(b.high - b.low, abs(b.high - p.close), abs(b.low - p.close))
        for p, b in zip(bars, bars[1:])
    ]
    if len(trs) < n:
        return None
    value = sum(trs[:n]) / n
    for tr in trs[n:]:
        value = (value * (n - 1) + tr) / n
    return value


def is_session(d: date) -> bool:
    return d.weekday() < 5 and d not in NYSE_HOLIDAYS


def next_session(d: date) -> date:
    d += timedelta(days=1)
    while not is_session(d):
        d += timedelta(days=1)
    return d


def last_session_on_or_before(d: date) -> date:
    while not is_session(d):
        d -= timedelta(days=1)
    return d


def parse_day(raw) -> date | None:
    try:
        return date.fromisoformat(str(raw).strip()[:10])
    except (TypeError, ValueError):
        return None


def px(value) -> float | None:
    if value is None:
        return None
    return round(float(value), 2 if float(value) >= 1 else 4)


def pick_type(pick: dict) -> str:
    """Explicit `type`, else the app.js inference (thesis prefix, grade, horizon)."""
    raw = str(pick.get("type") or "").strip().lower()
    if raw in TYPES:
        return raw
    thesis = str(pick.get("thesis") or "").lstrip().lower()
    if thesis.startswith("macro"):
        return "macro"
    if thesis.startswith("lottery"):
        return "lottery"
    if thesis.startswith(("long-term", "long term", "longterm")):
        return "long"
    if thesis.startswith(("fast mover", "trending")):
        return "fast"
    if str(pick.get("grade") or "").strip().lower() == "lottery":
        return "lottery"
    if str(pick.get("horizon") or "").strip().lower() == "fast":
        return "fast"
    return "swing"


def weekly_closes(bars: list[Bar], session: date) -> list[tuple[date, float]]:
    """(last trading day, close) per completed calendar week (Mon-Fri)."""
    weeks: dict[tuple[int, int], Bar] = {}
    for b in bars:
        if b.day > session:
            continue
        key = b.day.isocalendar()[:2]
        weeks[key] = b  # bars are sorted, so the last one wins
    out = []
    for b in weeks.values():
        friday = b.day + timedelta(days=4 - b.day.weekday())
        if session >= friday or (b.day < session and b.day.isocalendar()[:2] != session.isocalendar()[:2]):
            out.append((b.day, b.close))
    return sorted(out)


def trimmed(pick: dict) -> bool:
    """True once a trim is recorded: `trimmed: true` and/or a `partials` entry with a fraction."""
    if pick.get("trimmed") is True:
        return True
    parts = pick.get("partials")
    if not isinstance(parts, list):
        return False
    return any(usable_number((p or {}).get("fraction")) for p in parts if isinstance(p, dict))


def thesis_invalidation(pick: dict) -> str | None:
    """Human/routine flag that the thesis or catalyst has failed."""
    for key in ("thesisFailed", "catalystFailed"):
        raw = pick.get(key)
        if raw is True:
            return "thesis marked failed"
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    outcome = str(pick.get("eventOutcome") or "").strip().lower()
    if outcome in {"failed", "negative", "denied", "crl", "rejected"}:
        return f"eventOutcome={outcome}"
    return None


# ---------------------------------------------------------------- engine


def evaluate_pick(
    pick: dict,
    bars: list[Bar] | None,
    session: date,
    *,
    quote: float | None = None,
    regime_color: str | None = None,
) -> dict:
    """Actions for one open pick. Pure; never mutates the pick."""
    pid = str(pick.get("id") or "")
    ticker = str(pick.get("ticker") or "").upper().strip()
    ptype = pick_type(pick)
    entry = usable_number(pick.get("entryPrice")) or usable_number(pick.get("priceAtCall"))
    stop = usable_number(pick.get("stop"))
    initial = usable_number(pick.get("initialStop"))
    if initial is None and stop is not None and entry is not None and stop < entry:
        initial = stop
    risk = entry - initial if (entry is not None and initial is not None and initial < entry) else None
    target = usable_number(pick.get("targetBase")) or usable_number(pick.get("target"))
    did_trim = trimmed(pick)
    actions: list[dict] = []
    notes: list[str] = []
    skipped: list[str] = []

    all_bars = sorted([b for b in (bars or []) if b.day <= session], key=lambda b: b.day)
    cutoff = ineligible_session_date(pick)
    eligible = [b for b in all_bars if cutoff is None or b.day > cutoff]
    pos: dict = {"id": pid, "ticker": ticker, "type": ptype, "entry": px(entry), "stop": px(stop),
                 "initialStop": px(initial), "target": px(target), "trimmed": did_trim, "levels": {}}

    def act(kind, rule, why, *, close, basis="close", **extra):
        a = {"action": kind, "priority": PRIORITY[kind], "id": pid, "ticker": ticker, "type": ptype,
             "rule": rule, "why": why, "close": px(close), "closeDate": pos.get("closeDate"),
             "entry": px(entry), "stop": px(stop), "basis": basis}
        a.update({k: v for k, v in extra.items() if v is not None})
        if kind in ("SELL", "TIME EXIT"):
            price = px(close) or "<fill>"
            date_flag = f" --date {pos['closeDate']}" if pos.get("closeDate") else ""
            stopped_flag = " --to-stopped" if rule == "stop" else ""
            a["command"] = (
                f'node scripts/pick.mjs close --id {pid} --exit-price {price} '
                f'--reason "{rule}"{date_flag}{stopped_flag} --no-push'
            )
        elif kind == "TRIM":
            price = px(close) or "<fill>"
            date_flag = f" --date {pos['closeDate']}" if pos.get("closeDate") else ""
            a["command"] = (f'node scripts/pick.mjs trim --id {pid} --price {price} '
                            f'--fraction {extra["fraction"]}{date_flag} --rule "{rule}" --no-push')
        elif kind == "RAISE STOP":
            a["command"] = f"node scripts/pick.mjs update --id {pid} --stop {extra['newStop']}"
        actions.append(a)
        return a

    def finish():
        pos["actions"] = [a["action"] for a in actions]
        pos["notes"] = notes
        return {"actions": actions, "position": pos, "skipped": skipped}

    failed = thesis_invalidation(pick)
    if failed:
        if eligible:
            last = eligible[-1]
            pos["close"] = px(last.close)
            pos["closeDate"] = last.day.isoformat()
            close_px, basis = last.close, "close"
        elif quote is not None:
            pos["close"] = px(quote)
            close_px, basis = quote, "flag"
        else:
            close_px, basis = entry, "flag"
        if close_px is not None:
            act("SELL", "thesis failed", f"thesis invalidated: {failed}", close=close_px, basis=basis)
            return finish()
        skipped.append(f"thesis failed ({failed}) but no price to close at")
        return finish()

    if entry is None:
        skipped.append("no usable entry price")
        return finish()
    if stop is None:
        skipped.append("no usable stop: stop rule skipped")

    # ---- no daily bars: quote-only fallback (prices.json), clearly labeled
    if not eligible:
        if not all_bars and quote is not None:
            pos.update({"close": px(quote), "returnPct": round((quote / entry - 1) * 100, 2)})
            if stop is not None and quote <= stop:
                act("SELL", "stop (quote)", f"last quote {px(quote)} <= stop {px(stop)}; confirm on the official close",
                    close=quote, basis="quote")
            elif target and not did_trim and quote >= target:
                frac = {"fast": "0.5", "lottery": "0.5", "long": "0.25"}.get(ptype, "0.33")
                act("TRIM", "target (quote)", f"last quote {px(quote)} >= base target {px(target)}",
                    close=quote, basis="quote", fraction=frac)
            skipped.append("no daily bars: only the quote-based stop/target check ran")
        elif all_bars:
            notes.append("no completed session since the call yet")
        else:
            skipped.append("no daily bars and no quote: all rules skipped")
        return finish()

    last = eligible[-1]
    prior = all_bars[-2] if len(all_bars) >= 2 else None
    close = last.close
    a14 = atr(all_bars)
    high_close = max(b.close for b in eligible)
    mark, last_high = entry, -1
    for i, b in enumerate(eligible):
        if b.close > mark:
            mark, last_high = b.close, i
    since_high = len(eligible) - 1 - last_high
    r_mult = (close - entry) / risk if risk else None
    pos.update({
        "close": px(close), "closeDate": last.day.isoformat(),
        "returnPct": round((close / entry - 1) * 100, 2),
        "rMultiple": round(r_mult, 2) if r_mult is not None else None,
        "sessions": len(eligible), "sessionsSinceHigh": since_high,
        "highClose": px(high_close), "atr14": round(a14, 4) if a14 else None,
    })

    # ---- every type: the stop itself
    if stop is not None and close <= stop:
        act("SELL", "stop", f"close {px(close)} <= stop {px(stop)}", close=close)
        return finish()

    def raise_to(level, rule, why):
        if level is None or level >= close:
            return
        if stop is not None and level <= stop * (1 + MIN_RAISE):
            return
        act("RAISE STOP", rule, why, close=close, newStop=px(level))

    if risk is None and ptype in ("fast", "swing"):
        skipped.append("no initial risk (initialStop missing and stop >= entry): R-based rules skipped")

    if ptype == "fast":
        trim_at = min(x for x in (entry * 1.20, entry + 2 * risk if risk else None) if x)
        pos["levels"].update({"trimAt": px(trim_at), "plus1R": px(entry + risk) if risk else None})
        if not did_trim and close >= trim_at:
            act("TRIM", "+20% / +2R", f"close {px(close)} >= {px(trim_at)} (+20% or +2R): sell 1/2",
                close=close, fraction="0.5")
        if did_trim:
            if prior is None:
                skipped.append("no prior bar: prior-day-low trail skipped")
            elif close < prior.low:
                act("SELL", "fast trail", f"close {px(close)} below the prior day's low {px(prior.low)} after the trim",
                    close=close)
                return finish()
            else:
                raise_to(last.low, "fast trail", f"after the trim, trail at today's low {px(last.low)} (close below it = exit)")
        if risk and len(eligible) >= 5 and high_close < entry + risk:
            act("TIME EXIT", "5 sessions without +1R",
                f"{len(eligible)} sessions since the call; best close {px(high_close)} never reached +1R {px(entry + risk)}",
                close=close)

    elif ptype == "swing":
        mult = 2.0 if str(regime_color or "").upper() == "RED" else 3.0
        trims = [x for x in (target, entry + 2 * risk if risk else None) if x]
        trim_at = min(trims) if trims else None
        pos["levels"].update({"trimAt": px(trim_at), "breakevenAt": px(entry + 1.5 * risk) if risk else None})
        if trim_at and not did_trim and close >= trim_at:
            which = "base target" if target and trim_at == target else "+2R"
            act("TRIM", "base target / +2R", f"close {px(close)} >= {which} {px(trim_at)}: sell 1/3",
                close=close, fraction="0.33")
        candidates = []
        if risk and high_close >= entry + 1.5 * risk and (stop is None or stop < entry):
            if close <= entry:
                act("SELL", "breakeven", f"reached +1.5R (best close {px(high_close)}) and fell back to {px(close)}, below breakeven {px(entry)}",
                    close=close)
                return finish()
            candidates.append((entry, "breakeven", f"best close {px(high_close)} reached +1.5R ({px(entry + 1.5 * risk)}): stop to breakeven {px(entry)}"))
        if did_trim:
            if a14:
                trail = high_close - mult * a14
                pos["levels"]["trail"] = px(trail)
                if close <= trail:
                    act("SELL", "ATR trail", f"close {px(close)} <= trail {px(trail)} (highest close {px(high_close)} - {mult:g} x ATR {a14:.2f})",
                        close=close)
                    return finish()
                candidates.append((trail, "ATR trail", f"trail = highest close {px(high_close)} - {mult:g} x ATR(14) {a14:.2f}"))
            else:
                skipped.append("ATR(14) unavailable: post-trim trailing stop skipped")
        if candidates:
            level, rule, why = max(candidates, key=lambda c: c[0])
            raise_to(level, rule, why)
        if since_high >= 15:
            act("TIME EXIT", "15 sessions without a new closing high",
                f"{since_high} sessions since the last new closing high (high-water {px(mark)})", close=close)

    elif ptype == "long":
        weeks = weekly_closes(all_bars, session)
        ma30 = sma([c for _, c in weeks], 30)
        pos["levels"].update({"ma30w": px(ma30), "minus30": px(entry * 0.70), "trimAt": px(entry * 2)})
        if weeks:
            wk_day, wk_close = weeks[-1]
            pos["levels"]["lastWeekClose"] = px(wk_close)
            pos["levels"]["lastWeekEnd"] = wk_day.isoformat()
            if cutoff is not None and wk_day <= cutoff:
                notes.append("no completed week since the call yet")
            elif wk_close <= entry * 0.70:
                act("SELL", "-30% weekly", f"week ending {wk_day} closed {px(wk_close)}, -30% or worse from entry {px(entry)}",
                    close=close)
                return finish()
            elif ma30 is not None and wk_close < ma30:
                act("SELL", "30-week MA", f"week ending {wk_day} closed {px(wk_close)} below the 30-week MA {px(ma30)}",
                    close=close)
                return finish()
        if ma30 is None:
            skipped.append(f"only {len(weeks)} completed weeks: 30-week MA rule skipped (needs 30)")
        if not did_trim and close >= entry * 2:
            act("TRIM", "+100%", f"close {px(close)} is +100% from entry {px(entry)}: sell 1/4", close=close, fraction="0.25")
        notes.append("weekly-close system: daily dips below the 30-week MA don't count until Friday's close")
        if len(eligible) >= 63:
            notes.append("quarterly thesis check due: two quarters of revenue slowdown or margin compression = exit")

    elif ptype == "lottery":
        event = parse_day(pick.get("eventDate"))
        pos["levels"]["eventDate"] = event.isoformat() if event else None
        if target and not did_trim and close >= target:
            act("TRIM", "base target", f"close {px(close)} >= base target {px(target)}: sell at least 1/2",
                close=close, fraction="0.5")
        if event is None:
            skipped.append("no eventDate on the pick: event rules skipped (set it with pick.mjs update --event-date)")
        elif session >= event:
            if prior is not None and close < prior.low:
                act("SELL", "event resolved", f"event {event} has passed and the close {px(close)} is below the prior day's low {px(prior.low)}",
                    close=close)
                return finish()
            act("TIME EXIT", "event resolved", f"event {event} has passed: thesis resolved, exit the rest within 2 sessions",
                close=close)
        elif next_session(session) >= last_session_on_or_before(event):
            act("EVENT NEXT SESSION", "binary event", f"decision due {event}: the next session is the last one before it; decide hold-through or exit",
                close=close, eventDate=event.isoformat())

    elif ptype == "macro":
        s50 = sma([b.close for b in all_bars], 50)
        pos["levels"]["sma50"] = px(s50)
        if s50 is None:
            skipped.append(f"only {len(all_bars)} bars: 50-day rule skipped")
        elif close < s50:
            act("SELL", "50-day", f"close {px(close)} below the 50-day {px(s50)}", close=close)
            return finish()
        else:
            raise_to(s50, "50-day trail", f"trail = 50-day SMA {px(s50)} (close below it = exit)")
        if target and not did_trim and close >= target:
            act("TRIM", "target", f"close {px(close)} >= target {px(target)}: sell 1/3", close=close, fraction="0.33")
        if not did_trim and len(eligible) >= 30:
            act("TIME EXIT", "30 sessions", f"{len(eligible)} sessions without reaching the target", close=close)

    return finish()


def build_actions(
    picks: list[dict],
    bars_by_ticker: dict[str, list[Bar]],
    session: date,
    *,
    quotes: dict[str, float] | None = None,
    regime_color: str | None = None,
    fetch_errors: dict[str, str] | None = None,
    now_iso: str | None = None,
) -> dict:
    actions, positions, skipped = [], [], []
    for pick in picks:
        if not isinstance(pick, dict) or not is_open_status(pick):
            continue
        ticker = str(pick.get("ticker") or "").upper().strip()
        if side_of(pick) != "long":
            skipped.append({"id": pick.get("id"), "ticker": ticker, "why": f"side {side_of(pick)}: long rules only"})
            continue
        res = evaluate_pick(pick, bars_by_ticker.get(ticker), session,
                            quote=(quotes or {}).get(ticker), regime_color=regime_color)
        actions.extend(res["actions"])
        positions.append(res["position"])
        for why in res["skipped"]:
            skipped.append({"id": pick.get("id"), "ticker": ticker, "why": why})
        if fetch_errors and ticker in fetch_errors:
            skipped.append({"id": pick.get("id"), "ticker": ticker, "why": fetch_errors[ticker]})
    actions.sort(key=lambda a: (a["priority"], a["ticker"]))
    counts: dict[str, int] = {}
    for a in actions:
        counts[a["action"]] = counts.get(a["action"], 0) + 1
    closes_seen = [p["closeDate"] for p in positions if p.get("closeDate")]
    doc = {
        "schema": SCHEMA,
        "generatedAt": now_iso or utc_now_iso(),
        "session": session.isoformat(),
        "asOfClose": max(closes_seen) if closes_seen else None,
        "regime": regime_color,
        "counts": counts,
        "actions": actions,
        "positions": positions,
        "skipped": skipped,
    }
    doc["markdown"] = render_markdown(doc)
    return doc


FRACTION_TEXT = {"0.5": "1/2", "0.33": "1/3", "0.25": "1/4"}


def render_markdown(doc: dict) -> str:
    sess = doc.get("asOfClose") or doc["session"]
    head = f"**Exit actions after the {sess} close**" + (f" (regime {doc['regime']})" if doc.get("regime") else "")
    lines = [head]
    if not doc["actions"]:
        lines.append("No exit actions today.")
    for i, a in enumerate(doc["actions"], 1):
        label = a["action"]
        if label == "TRIM":
            label = f"TRIM {FRACTION_TEXT.get(a.get('fraction'), a.get('fraction'))}"
        if label == "RAISE STOP":
            text = f"{i}. **RAISE STOP {a['ticker']}** {a['stop']} -> {a['newStop']}: {a['why']}."
            if a.get("applied"):
                text += " (applied)"
            elif a.get("wouldApply"):
                text += " (would apply)"
        else:
            when = " at the open" if a["action"] in ("SELL", "TIME EXIT", "TRIM") else ""
            text = f"{i}. **{label} {a['ticker']}**{when}: {a['why']}."
            if a.get("applied"):
                text += " (applied: trim recorded on the tracker)"
            elif a.get("wouldApply"):
                text += " (would apply)"
        if a.get("basis") == "quote":
            text += " _(quote-based)_"
        if a.get("command"):
            text += f" `{a['command']}`"
        lines.append(text)
    acted = {a["id"] for a in doc["actions"]}
    holds = [
        f"{p['ticker']} {p['returnPct']:+.1f}%" + (f" ({p['rMultiple']:+.1f}R)" if p.get("rMultiple") is not None else "")
        for p in doc["positions"]
        if p["id"] not in acted and p.get("returnPct") is not None
    ]
    if holds:
        lines.append("Hold: " + ", ".join(holds) + ".")
    if doc["skipped"]:
        lines.append("_Rules skipped: " + "; ".join(f"{s['ticker']}: {s['why']}" for s in doc["skipped"]) + "._")
    return "\n".join(lines)


# ---------------------------------------------------------------- I/O


def bars_from_rows(rows) -> list[Bar]:
    out = []
    for row in rows or []:
        try:
            day = parse_day(row[0])
            o, h, l, c = (float(x) for x in row[1:5])
            v = float(row[5]) if len(row) > 5 else 0.0
        except (TypeError, ValueError, IndexError):
            continue
        if day and all(math.isfinite(x) and x > 0 for x in (o, h, l, c)):
            out.append(Bar(day, o, h, l, c, v))
    return sorted(out, key=lambda b: b.day)


def fetch_bars(ticker: str) -> list[Bar]:
    import yfinance as yf

    hist = yf.Ticker(ticker).history(period="1y", interval="1d", auto_adjust=False, actions=False)
    out = []
    if hist is None or getattr(hist, "empty", True):
        return out
    for idx, row in hist.iterrows():
        day = bar_date(idx)
        vals = [usable_number(row.get(k)) for k in ("Open", "High", "Low", "Close")]
        if day is None or vals[3] is None:
            continue
        c = vals[3]
        o, h, l = (vals[0] or c), (vals[1] or c), (vals[2] or c)
        out.append(Bar(day, o, max(h, o, c), min(l, o, c), c, float(row.get("Volume") or 0)))
    return sorted(out, key=lambda b: b.day)


def load_doc(path: Path, key: str) -> dict:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, json.JSONDecodeError) as exc:
        print(f"warn: could not read {path}: {exc}", file=sys.stderr)
        return {}
    return doc if isinstance(doc, dict) else {}


CLOSE_ACTIONS = frozenset({"SELL", "TIME EXIT"})
BACKUP_DIR = Path("/tmp/stock-tracker-backups")


def parse_invalidate(items: list[str] | None) -> dict[str, str]:
    """Parse --invalidate TICKER=reason (repeatable) into {TICKER: reason}."""
    out: dict[str, str] = {}
    for raw in items or []:
        text = str(raw).strip()
        if not text:
            raise ValueError("empty --invalidate")
        if "=" in text:
            tick, reason = text.split("=", 1)
        elif ":" in text:
            tick, reason = text.split(":", 1)
        else:
            tick, reason = text, "thesis invalidated"
        tick = tick.strip().upper()
        reason = reason.strip() or "thesis invalidated"
        if not tick:
            raise ValueError(f"invalid --invalidate {raw!r}")
        out[tick] = reason
    return out


def apply_invalidations(picks: list[dict], flags: dict[str, str]) -> list[dict]:
    """Return a shallow-copied pick list with thesisFailed set from --invalidate."""
    if not flags:
        return picks
    out = []
    for pick in picks:
        if not isinstance(pick, dict):
            out.append(pick)
            continue
        tick = str(pick.get("ticker") or "").upper().strip()
        if tick in flags and is_open_status(pick):
            copy = dict(pick)
            copy["thesisFailed"] = flags[tick]
            out.append(copy)
        else:
            out.append(pick)
    return out


def is_auto_close(action: dict) -> bool:
    """Official-close (or thesis-flag) SELL / TIME EXIT. Quote-only SELL is not applied."""
    if action.get("action") not in CLOSE_ACTIONS:
        return False
    if action.get("basis") == "quote":
        return False
    return True


def is_auto_trim(action: dict) -> bool:
    """Official-close TRIM with a usable fraction. Quote-based trims are not applied."""
    if action.get("action") != "TRIM":
        return False
    if action.get("basis") == "quote":
        return False
    try:
        frac = float(action.get("fraction"))
    except (TypeError, ValueError):
        return False
    return 0 < frac <= 1 and usable_number(action.get("close")) is not None


def is_auto_raise(action: dict) -> bool:
    """Official-close RAISE STOP with a usable newStop. Quote-based raises are not applied."""
    if action.get("action") != "RAISE STOP":
        return False
    if action.get("basis") == "quote":
        return False
    return usable_number(action.get("newStop")) is not None


def _unique_actions(actions: list[dict], predicate) -> list[dict]:
    """One matching action per pick id, keeping the first (highest priority) hit."""
    seen: set[str] = set()
    out: list[dict] = []
    for action in actions:
        if not predicate(action):
            continue
        pid = str(action.get("id") or "")
        if not pid or pid in seen:
            continue
        seen.add(pid)
        out.append(action)
    return out


def closeable_actions(actions: list[dict]) -> list[dict]:
    """One auto-close per pick id, keeping the first (highest priority) action."""
    return _unique_actions(actions, is_auto_close)


def trimmable_actions(actions: list[dict]) -> list[dict]:
    """One TRIM per pick id."""
    return _unique_actions(actions, is_auto_trim)


def raisable_actions(actions: list[dict]) -> list[dict]:
    """One RAISE STOP per pick id, keeping the first (highest priority) action."""
    return _unique_actions(actions, is_auto_raise)


def _validate_payload(path: Path, payload: dict, key: str) -> None:
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must be a JSON object")
    value = payload.get(key)
    if key == "prices":
        if value is None:
            payload["prices"] = {}
        elif not isinstance(value, dict):
            raise ValueError(f"{path} must look like {{\"prices\": {{}}}}")
        return
    if not isinstance(value, list):
        raise ValueError(f"{path} must be a JSON object with a {key!r} array")


def atomic_write_json(path: Path, payload: dict, *, key: str, backup_dir: Path = BACKUP_DIR) -> Path | None:
    """Backup (if the file exists), write to a temp file, validate, then replace."""
    _validate_payload(path, payload, key)
    text = json.dumps(payload, indent=2) + "\n"
    json.loads(text)  # validate serialization
    backup_path = None
    if path.exists():
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = backup_dir / f"{path.name}.{stamp}"
        backup_path.write_bytes(path.read_bytes())
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        check = json.loads(tmp.read_text(encoding="utf-8"))
        _validate_payload(tmp, check, key)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(path)
    return backup_path


def apply_closes(
    picks_doc: dict,
    stopped_doc: dict,
    prices_doc: dict | None,
    actions: list[dict],
    *,
    now_iso: str | None = None,
) -> tuple[dict, dict, dict, list[dict]]:
    """Apply auto-close and RAISE STOP actions to copies of the tracker docs. Pure; no I/O.

    Stop-rule SELLs are moved to stopped.json (same shape as check_stops.py).
    Other SELL / TIME EXIT actions stay in picks.json with status=closed,
    exitDate, exitPrice, and exitReason, and resultPct (the blended result
    of trimmed slices plus the final exit). TRIM (official close only) records
    trimmed=true and a partials entry. RAISE STOP updates pick.stop only
    when the new level is strictly higher than the current stop (longs are
    never loosened). Already-closed or missing picks are
    skipped. Quote-based actions must not be passed in (use closeable_actions
    / raisable_actions).
    """
    picks = list(picks_doc.get("picks") or [])
    if not isinstance(picks_doc.get("picks"), list):
        raise ValueError('picks.json must look like {"picks": []}')
    stopped_list = list((stopped_doc or {}).get("stopped") or [])
    if stopped_doc and "stopped" in stopped_doc and not isinstance(stopped_doc.get("stopped"), list):
        raise ValueError('stopped.json must look like {"stopped": []}')

    applied: list[dict] = []
    live: dict[str, dict] = {
        str(p.get("id") or ""): dict(p)
        for p in picks
        if isinstance(p, dict) and p.get("id")
    }
    removed: set[str] = set()

    for action in closeable_actions(actions):
        pid = str(action.get("id") or "")
        pick = live.get(pid)
        if not pick or pid in removed or not is_open_status(pick):
            continue
        exit_price = usable_number(action.get("close"))
        if exit_price is None:
            continue
        exit_date = (
            str(action.get("closeDate") or "").strip()
            or str(action.get("date") or "").strip()
            or datetime.now(timezone.utc).date().isoformat()
        )
        reason = str(action.get("rule") or action.get("action") or "close").strip()
        why = str(action.get("why") or "").strip()
        pick["status"] = "closed"
        pick["exitPrice"] = px(exit_price)
        pick["exitDate"] = exit_date
        pick["exitReason"] = reason if not why else f"{reason}: {why}"
        result = blended_return_pct(pick, exit_price)
        if result is not None:
            pick["resultPct"] = result
        to_stopped = reason == "stop"
        record = {
            "id": pid,
            "ticker": str(pick.get("ticker") or action.get("ticker") or ""),
            "action": action.get("action"),
            "rule": reason,
            "why": why,
            "exitPrice": pick["exitPrice"],
            "exitDate": exit_date,
            "toStopped": to_stopped,
            "resultPct": result,
            "trimmed": bool(trim_slices(pick)),
        }
        if to_stopped:
            stopped_list.insert(0, {
                "stoppedDate": exit_date,
                "closePrice": pick["exitPrice"],
                "returnPct": result if result is not None else return_pct(pick.get("priceAtCall"), exit_price),
                "reason": pick["exitReason"],
                "pick": pick,
            })
            removed.add(pid)
        applied.append(record)

    for action in trimmable_actions(actions):
        pid = str(action.get("id") or "")
        pick = live.get(pid)
        if not pick or pid in removed or not is_open_status(pick) or trimmed(pick):
            continue
        if side_of(pick) != "long":
            continue
        fraction = float(action["fraction"])
        if abs(fraction - 0.33) < 0.005:
            fraction = 1 / 3  # the engine says "0.33" for a third
        fraction = round(fraction, 3)
        price = usable_number(action.get("close"))
        entry = usable_number(pick.get("priceAtCall")) or usable_number(pick.get("entryPrice"))
        trim_day = str(action.get("closeDate") or "").strip() or datetime.now(timezone.utc).date().isoformat()
        rule = str(action.get("rule") or "trim").strip()
        why = str(action.get("why") or "").strip()
        realized = round((price / entry - 1.0) * 100.0, 2) if entry else None
        current_stop = usable_number(pick.get("stop"))
        if pick.get("initialStop") is None and current_stop is not None and entry and current_stop < entry:
            pick["initialStop"] = current_stop  # keep the original risk (R) once the stop starts trailing
        parts = [dict(x) for x in pick.get("partials") or [] if isinstance(x, dict)]
        parts.append({"date": trim_day, "fraction": fraction, "price": px(price),
                      "returnPct": realized, "rule": rule, "basis": "close"})
        pick["partials"] = parts
        pick["trimmed"] = True
        applied.append({
            "id": pid,
            "ticker": str(pick.get("ticker") or action.get("ticker") or ""),
            "action": "TRIM",
            "rule": rule,
            "why": why,
            "fraction": fraction,
            "price": px(price),
            "date": trim_day,
            "realizedPct": realized,
            "applied": True,
        })

    for action in raisable_actions(actions):
        pid = str(action.get("id") or "")
        pick = live.get(pid)
        if not pick or pid in removed or not is_open_status(pick):
            continue
        if side_of(pick) != "long":
            continue
        new_stop = usable_number(action.get("newStop"))
        if new_stop is None:
            continue
        current = usable_number(pick.get("stop"))
        if current is not None and new_stop <= current:
            continue  # never loosen, and skip no-ops
        old_stop = current if current is not None else pick.get("stop")
        if pick.get("initialStop") is None and current is not None and current > 0:
            pick["initialStop"] = current
        pick["stop"] = px(new_stop)
        applied.append({
            "id": pid,
            "ticker": str(pick.get("ticker") or action.get("ticker") or ""),
            "action": "RAISE STOP",
            "rule": str(action.get("rule") or "raise stop").strip(),
            "why": str(action.get("why") or "").strip(),
            "oldStop": px(old_stop) if old_stop is not None else old_stop,
            "newStop": pick["stop"],
            "applied": True,
        })

    new_picks = []
    for original in picks:
        if not isinstance(original, dict) or not original.get("id"):
            new_picks.append(original)
            continue
        pid = str(original.get("id"))
        if pid in removed:
            continue
        new_picks.append(live.get(pid, original))

    open_tickers = {
        str(p.get("ticker") or "").upper().strip()
        for p in new_picks
        if isinstance(p, dict) and is_open_status(p) and p.get("ticker")
    }
    new_prices = prune_prices(prices_doc or {}, open_tickers, now_iso or utc_now_iso())
    return {"picks": new_picks}, {"stopped": stopped_list}, new_prices, applied


def render_apply(applied: list[dict], *, dry_run: bool) -> str:
    if not applied:
        return (
            "DRY RUN: no closes, trims or stop raises would be applied."
            if dry_run
            else "APPLY: no closes, trims or stop raises to apply."
        )
    lines = []
    for rec in applied:
        if rec.get("action") == "RAISE STOP":
            verb = "DRY RUN: would raise stop" if dry_run else "Applied raise stop"
            lines.append(
                f"{verb} {rec.get('ticker')} ({rec.get('id')}) "
                f"{rec.get('oldStop')} -> {rec.get('newStop')} [{rec.get('rule')}]"
            )
            continue
        if rec.get("action") == "TRIM":
            verb = "DRY RUN: would trim" if dry_run else "Applied trim"
            realized = rec.get("realizedPct")
            gain = f" ({realized:+.2f}% on that slice)" if realized is not None else ""
            lines.append(
                f"{verb} {rec.get('ticker')} ({rec.get('id')}) {rec.get('fraction')} @ {rec.get('price')} "
                f"on {rec.get('date')} [{rec.get('rule')}]{gain}"
            )
            continue
        verb = "DRY RUN: would close" if dry_run else "Applied close"
        where = "stopped.json" if rec.get("toStopped") else "picks.json (closed)"
        result = rec.get("resultPct")
        blended = f", blended result {result:+.2f}%" if result is not None else ""
        lines.append(
            f"{verb} {rec.get('ticker')} ({rec.get('id')}) @ {rec.get('exitPrice')} "
            f"on {rec.get('exitDate')} [{rec.get('rule')}]{blended} -> {where}"
        )
    return "\n".join(lines)


def apply_commit_message(applied: list[dict]) -> str:
    closes = [r for r in applied if r.get("action") not in ("RAISE STOP", "TRIM")]
    raises = [r for r in applied if r.get("action") == "RAISE STOP"]
    trims = [r for r in applied if r.get("action") == "TRIM"]

    def names(rows: list[dict]) -> str:
        return ", ".join(str(r.get("ticker") or r.get("id") or "?") for r in rows)

    parts = []
    if closes:
        parts.append(f"Close {len(closes)} pick(s): {names(closes)}")
    if trims:
        parts.append(f"Trim {len(trims)} pick(s): {names(trims)}")
    if raises:
        parts.append(f"Raise stop {len(raises)} pick(s): {names(raises)}")
    return "; ".join(parts) or "Apply tracker actions"


def annotate_applied(doc: dict, applied: list[dict], *, dry_run: bool) -> None:
    """Mark applied (or would-apply) close/raise actions and refresh markdown."""
    by_id_action = {(str(r.get("id") or ""), r.get("action")): r for r in applied}
    for action in doc.get("actions") or []:
        rec = by_id_action.get((str(action.get("id") or ""), action.get("action")))
        if not rec:
            continue
        if dry_run:
            action["wouldApply"] = True
        else:
            action["applied"] = True
    doc["markdown"] = render_markdown(doc)



def publish_tracker(message: str, files: list[Path]) -> int:
    """One commit + push of the applied data files. Never force-pushes.

    Only called for official live-tracker paths after a successful --apply.
    `git pull --rebase --autostash` first; skip the commit if there is no diff.
    """
    repo = ROOT

    def git(*argv: str):
        return subprocess.run(["git", *argv], cwd=repo, capture_output=True, text=True)

    pull = git("pull", "--rebase", "--autostash")
    if pull.returncode != 0:
        print(f"git pull --rebase failed (files were written): {pull.stderr.strip()}", file=sys.stderr)
        return 1
    rel = []
    for path in files:
        try:
            rel.append(str(path.resolve().relative_to(repo.resolve())))
        except ValueError:
            print(f"refusing to git-add {path}: not inside the tracker repo", file=sys.stderr)
            return 1
    add = git("add", "--", *rel)
    if add.returncode != 0:
        print(f"git add failed: {add.stderr.strip()}", file=sys.stderr)
        return 1
    staged = git("diff", "--cached", "--quiet")
    if staged.returncode == 0:
        print("git: nothing new to commit", file=sys.stderr)
        return 0
    if staged.returncode != 1:
        print("git diff --cached failed", file=sys.stderr)
        return 1
    commit = git("commit", "-m", message)
    if commit.returncode != 0:
        print(f"git commit failed: {commit.stderr.strip()}", file=sys.stderr)
        return 1
    push = git("push")
    if push.returncode != 0:
        print(f"git push failed (commit is local): {push.stderr.strip()}", file=sys.stderr)
        return 1
    print(f"published: {message}", file=sys.stderr)
    return 0


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description="Build the 5 AM exit-actions list; with --apply, auto-close fallen-through picks, record trims and raise stops."
    )
    ap.add_argument("--picks", type=Path, default=PICKS_PATH, help="picks.json to read (and write with --apply)")
    ap.add_argument("--prices", type=Path, default=PRICES_PATH, help="prices.json to read (quotes fallback; pruned on stop-out)")
    ap.add_argument("--stopped", type=Path, default=STOPPED_PATH, help="stopped.json (written for stop-rule closes with --apply)")
    ap.add_argument("--out", type=Path, help="write actions.json here (omit = print only)")
    ap.add_argument("--md", type=Path, help="also write the markdown block here")
    ap.add_argument("--regime", type=Path, default=DEFAULT_REGIME, help="gates/regime.json (optional)")
    ap.add_argument("--bars-json", type=Path, help='offline bars {"TICKER": [[date,o,h,l,c,v],...]}')
    ap.add_argument("--no-fetch", action="store_true", help="no yfinance: use --bars-json and/or quotes")
    ap.add_argument("--now", help="ISO timestamp to evaluate as of (default: now)")
    ap.add_argument("--dry-run", action="store_true", help="print only; write nothing (preview of closes and stop raises)")
    ap.add_argument("--apply", action="store_true",
                    help="auto-close SELL/TIME EXIT, apply TRIM (record the trim) and RAISE STOP (never loosen). Routines must pass this.")
    ap.add_argument("--invalidate", action="append", default=[], metavar="TICKER=reason",
                    help="treat TICKER as thesis-failed for this run (repeatable)")
    ap.add_argument("--backup-dir", type=Path, default=BACKUP_DIR, help="where to write pre-apply backups")
    ap.add_argument("--no-push", action="store_true",
                    help="with --apply on the live tracker, write files but do not git commit/push")
    ap.add_argument("--json", action="store_true", help="print the JSON document instead of markdown")
    return ap.parse_args(argv)


def main(argv=None, fetch=fetch_bars) -> int:
    args = parse_args(argv)
    # If --picks points at a copy, do not fall back to the live stopped/prices
    # files when those flags were left at their repo defaults.
    if args.picks.resolve() != PICKS_PATH.resolve():
        if args.stopped.resolve() == STOPPED_PATH.resolve():
            args.stopped = args.picks.parent / "stopped.json"
        if args.prices.resolve() == PRICES_PATH.resolve():
            args.prices = args.picks.parent / "prices.json"
    for target in (args.out, args.md):
        if target is not None:
            resolved = target.resolve()
            if resolved in PROTECTED or resolved in {args.picks.resolve(), args.prices.resolve()}:
                print(f"Refusing to write {target}: that is tracker data, not an actions file.", file=sys.stderr)
                return 1
    now = None
    if args.now:
        now = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
    session = last_completed_session_date(now)

    try:
        invalidate = parse_invalidate(args.invalidate)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    picks_doc = load_doc(args.picks, "picks")
    picks = picks_doc.get("picks")
    if not isinstance(picks, list):
        print(f'{args.picks} must look like {{"picks": []}}', file=sys.stderr)
        return 1
    picks = apply_invalidations(picks, invalidate)
    prices_doc = load_doc(args.prices, "prices")
    prices = prices_doc.get("prices") or {}
    quotes = {str(k).upper(): usable_number((v or {}).get("price")) for k, v in prices.items() if isinstance(v, dict)}
    quotes = {k: v for k, v in quotes.items() if v is not None}
    regime_doc = load_doc(args.regime, "regime") if args.regime else {}
    regime_color = str(regime_doc.get("color") or "").upper() or None
    stopped_doc = load_doc(args.stopped, "stopped") if args.stopped else {}
    if stopped_doc and "stopped" in stopped_doc and not isinstance(stopped_doc.get("stopped"), list):
        print(f'{args.stopped} must look like {{"stopped": []}}', file=sys.stderr)
        return 1
    if not stopped_doc:
        stopped_doc = {"stopped": []}

    tickers = sorted({
        str(p.get("ticker") or "").upper().strip()
        for p in picks
        if isinstance(p, dict) and is_open_status(p) and side_of(p) == "long" and p.get("ticker")
    })
    bars_by: dict[str, list[Bar]] = {}
    errors: dict[str, str] = {}
    if args.bars_json:
        raw = load_doc(args.bars_json, "bars")
        bars_by = {str(k).upper(): bars_from_rows(v) for k, v in raw.items()}
    if not args.no_fetch:
        for t in tickers:
            if t in bars_by:
                continue
            try:
                bars_by[t] = fetch(t)
            except Exception as exc:
                errors[t] = f"daily bars failed ({type(exc).__name__}): rules skipped, quote fallback only"
                bars_by[t] = []

    doc = build_actions(picks, bars_by, session, quotes=quotes, regime_color=regime_color, fetch_errors=errors)
    applied: list[dict] = []
    apply_note = ""
    if args.apply or any(is_auto_close(a) or is_auto_raise(a) or is_auto_trim(a) for a in doc["actions"]) or invalidate:
        # Always compute what --apply would do, so a dry run can report it.
        new_picks, new_stopped, new_prices, applied = apply_closes(
            {"picks": picks}, stopped_doc, prices_doc, doc["actions"], now_iso=doc["generatedAt"]
        )
        would = not (args.apply and not args.dry_run)
        apply_note = render_apply(applied, dry_run=would)
        doc["applied"] = applied
        doc["applyDryRun"] = would
        annotate_applied(doc, applied, dry_run=would)
        if args.apply or applied:
            print(apply_note, file=sys.stderr)

    if args.json:
        print(json.dumps(doc, indent=2))
    else:
        print(doc["markdown"])

    write_out = bool(args.out) and not args.dry_run
    write_tracker = bool(args.apply) and not args.dry_run and bool(applied)
    if args.dry_run:
        if args.out is not None or args.md is not None or args.apply:
            print("(dry run: nothing written)", file=sys.stderr)
        return 0

    if write_tracker:
        try:
            atomic_write_json(args.picks, new_picks, key="picks", backup_dir=args.backup_dir)
            # Only rewrite prices when a close may have dropped an open ticker.
            if any(r.get("action") not in ("RAISE STOP", "TRIM") for r in applied):
                atomic_write_json(args.prices, new_prices, key="prices", backup_dir=args.backup_dir)
            if any(r.get("toStopped") for r in applied):
                atomic_write_json(args.stopped, new_stopped, key="stopped", backup_dir=args.backup_dir)
        except Exception as exc:
            print(f"APPLY failed, tracker files left unchanged: {exc}", file=sys.stderr)
            return 1
        wrote_paths = [args.picks]
        if any(r.get("action") not in ("RAISE STOP", "TRIM") for r in applied):
            wrote_paths.append(args.prices)
        if any(r.get("toStopped") for r in applied):
            wrote_paths.append(args.stopped)
        print("wrote " + ", ".join(str(p) for p in wrote_paths), file=sys.stderr)
        live = args.picks.resolve() == PICKS_PATH.resolve()
        if live and not args.no_push:
            msg = apply_commit_message(applied)
            pub = publish_tracker(msg, wrote_paths)
            if pub != 0:
                return pub
        elif live:
            print("( --no-push: written, not committed )", file=sys.stderr)

    if write_out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        if args.md:
            args.md.parent.mkdir(parents=True, exist_ok=True)
            args.md.write_text(doc["markdown"] + "\n", encoding="utf-8")
        print(f"wrote {args.out}" + (f" and {args.md}" if args.md else ""), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
