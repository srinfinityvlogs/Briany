# SPDX-License-Identifier: Apache-2.0
"""US market data, pure logic: no network, no store. Fixed watchlist, end-of-day only.

What the capture runs of 28 and 29 Nov 2026 showed (see scripts/us_samples.py):
  * Alpaca daily bars with feed=sip carry the consolidated close: they matched Yahoo's close for all 9 symbols; the iex feed did
    not (and carries a few percent of the volume). adjustment=split divides pre-split closes (NVDA 10-for-1 on 10 Jun 2024:
    1,139.01 became 113.9); adjustment=all also folds in dividends and would distort price moves, so it is not used.
  * A daily bar is stamped at US Eastern midnight (04:00Z in summer time, 05:00Z in winter time), so the date is its first ten
    characters. 26 Nov 2026 (Thanksgiving) has no bar; 27 Nov (early close) has one.
  * Yahoo answers plain HTTP with 429 from a GitHub runner; curl_cffi impersonating Chrome gets 200. Index levels (^GSPC, ^IXIC,
    ^DJI, ^VIX) exist only there among the free sources, so Yahoo is the optional index source and Alpaca the primary.

A US trading day is a date that has a bar for the anchor symbol (SPY); no holiday list is typed in. A bar dated today is not
final before FINAL_AFTER_ET, so it is dropped until then (a half-day close is at 13:00 ET, a normal one at 16:00 ET).
Row layout everywhere: [date, open, high, low, close, volume].
"""
from __future__ import annotations

import math
import re
from datetime import date as Date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
ALPACA_SYMBOLS = ("SPY", "QQQ", "DIA", "IWM", "AAPL", "MSFT", "NVDA", "JPM", "KO")
YAHOO_INDICES = ("^GSPC", "^IXIC", "^DJI", "^VIX")
ANCHOR = "SPY"                  # its bars define the US trading days
WINDOW_DAYS = 400               # calendar days of history kept (a 1-year return needs about 365 plus holiday slack)
MIN_ROWS = 200                  # fewer bars than this in the window means a partial answer; nothing is stored
FINAL_AFTER_ET = (18, 0)        # a bar dated today is dropped before this Eastern time
HISTORY_TOLERANCE = 0.005       # an earlier close that moves by more than 0.5% between two refreshes is reported
STALE_AFTER_DAYS = 4            # verify: the newest stored day may be this old (a holiday weekend gives 4 days)
MAX_GAP_DAYS = 5                # verify: no two neighbouring stored days of the anchor may be further apart

_BAR_T = re.compile(r"(\d{4}-\d{2}-\d{2})T0[45]:00:00Z")


class UsDataError(RuntimeError):
    """A response is not what was verified; nothing is stored. Messages never carry a secret."""


def bar_date(t) -> str:
    """'2026-11-27T05:00:00Z' -> '2026-11-27'. Any other time of day means the stamp no longer means what was verified."""
    m = _BAR_T.fullmatch(str(t))
    if not m:
        raise UsDataError(f"unexpected bar timestamp {str(t)[:30]!r} (expected Eastern midnight, 04:00Z or 05:00Z)")
    try:
        Date.fromisoformat(m.group(1))
    except ValueError:
        raise UsDataError(f"unexpected bar timestamp {str(t)[:30]!r}") from None
    return m.group(1)


def _price(x, what: str, sym: str, day: str) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x <= 0:
        raise UsDataError(f"{sym} {day}: bad {what} {x!r}")
    return float(x)


def _volume(x, sym: str, day: str) -> int:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < 0 or x != int(x):
        raise UsDataError(f"{sym} {day}: bad volume {x!r}")
    return int(x)


def parse_bars(bars_by_symbol: dict) -> dict:
    """{symbol: [bar dict, ...]} from Alpaca -> {symbol: [[date, o, h, l, c, v], ...]} sorted by date. Strict: one bad value or two
    bars for one day refuses the whole answer."""
    out = {}
    for sym, bars in bars_by_symbol.items():
        rows, seen = [], set()
        for b in bars or []:
            day = bar_date(b.get("t"))
            if day in seen:
                raise UsDataError(f"{sym}: two bars for {day}")
            seen.add(day)
            o, h, l, c = (_price(b.get(k), name, sym, day) for k, name in
                          (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close")))
            if h < l:
                raise UsDataError(f"{sym} {day}: high {h} is below low {l}")
            rows.append([day, o, h, l, c, _volume(b.get("v"), sym, day)])
        rows.sort(key=lambda r: r[0])
        out[sym] = rows
    return out


def drop_in_progress(rows: list, now_et: datetime):
    """(rows without a bar that is not final yet, number dropped). Bars dated after today cannot be final either."""
    today = now_et.date().isoformat()
    final = (now_et.hour, now_et.minute) >= FINAL_AFTER_ET
    keep = [r for r in rows if r[0] < today or (r[0] == today and final)]
    return keep, len(rows) - len(keep)


def _opt(values, i):
    v = values[i] if i < len(values) else None
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


def parse_yahoo_chart(obj, symbol: str):
    """Yahoo chart JSON -> ([[date, o, h, l, c, v], ...] sorted, number of duplicate days merged). The close is required; open,
    high, low and volume may be missing (None, 0). The date is the exchange's local day (timestamp plus gmtoffset)."""
    chart = (obj or {}).get("chart") or {}
    result = chart.get("result")
    if chart.get("error") or not result:
        code = (chart.get("error") or {}).get("code")
        raise UsDataError(f"{symbol}: Yahoo returned no data" + (f" ({code})" if code else ""))
    res = result[0]
    stamps = res.get("timestamp") or []
    quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    closes = quote.get("close") or []
    offset = (res.get("meta") or {}).get("gmtoffset")
    if not stamps or len(closes) != len(stamps) or not isinstance(offset, int):
        raise UsDataError(f"{symbol}: Yahoo's timestamps, closes and time zone do not line up")
    by_day, valid = {}, 0
    for i, t in enumerate(stamps):
        if closes[i] is None:
            continue
        valid += 1
        day = datetime.fromtimestamp(t + offset, tz=timezone.utc).strftime("%Y-%m-%d")
        vol = _opt(quote.get("volume") or [], i)
        by_day[day] = [day, _opt(quote.get("open") or [], i), _opt(quote.get("high") or [], i),
                       _opt(quote.get("low") or [], i), _price(closes[i], "close", symbol, day), int(vol) if vol else 0]
    return [by_day[d] for d in sorted(by_day)], valid - len(by_day)


def parse_splits(actions) -> dict:
    """Alpaca corporate-actions forward_splits -> {symbol: [[ex_date, new_rate, old_rate], ...]} sorted, no duplicates."""
    out: dict = {}
    for a in actions or []:
        try:
            sym, ex = a["symbol"], Date.fromisoformat(a["ex_date"]).isoformat()
            new, old = _price(a["new_rate"], "new_rate", sym, ex), _price(a["old_rate"], "old_rate", sym, ex)
        except (KeyError, TypeError, ValueError):
            raise UsDataError("a split record is missing its symbol, ex_date or rates") from None
        item = [ex, new, old]
        if item not in out.setdefault(sym, []):
            out[sym].append(item)
    return {s: sorted(v) for s, v in out.items()}


def check_alpaca_series(series: dict, prev_meta) -> list:
    """Problems that forbid writing (empty list = fine): a symbol missing or short, symbols that end on different days, or a newest
    day older than the one already stored. Writing nothing keeps the last good data."""
    problems = []
    for sym in ALPACA_SYMBOLS:
        rows = series.get(sym)
        if rows is None:
            problems.append(f"{sym}: no bars returned")
        elif len(rows) < MIN_ROWS:
            problems.append(f"{sym}: only {len(rows)} bars (at least {MIN_ROWS} expected)")
    anchor = series.get(ANCHOR) or []
    if anchor:
        last = anchor[-1][0]
        for sym in ALPACA_SYMBOLS:
            rows = series.get(sym) or []
            if rows and rows[-1][0] != last:
                problems.append(f"{sym}: newest bar {rows[-1][0]} differs from {ANCHOR}'s {last}")
        prev = (prev_meta or {}).get("latest_day")
        if prev and last < prev:
            problems.append(f"newest bar {last} is older than the stored {prev}; the response looks stale")
    return problems


def history_changes(old_rows: list, new_rows: list, tol: float = HISTORY_TOLERANCE) -> int:
    """How many dates present in both have a close that differs by more than tol (relative). A split rewrites all earlier closes."""
    old = {r[0]: r[4] for r in old_rows}
    return sum(1 for r in new_rows if r[0] in old and abs(r[4] - old[r[0]]) > tol * old[r[0]])


def window_start(now_et: datetime) -> str:
    return (now_et.date() - timedelta(days=WINDOW_DAYS)).isoformat()


def build_meta(source: str, series: dict, now: datetime, **extra) -> dict:
    """What a reader needs before trusting a source: when it was refreshed, the newest day, and each series' span."""
    symbols = {s: {"first": r[0][0], "last": r[-1][0], "rows": len(r)} for s, r in series.items() if r}
    return {"v": 1, "source": source, "asof": now.astimezone(timezone.utc).isoformat(timespec="seconds"),
            "latest_day": max(v["last"] for v in symbols.values()), "symbols": symbols, **extra}
