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

What the bar check of 12 Dec 2026 showed (SPY and NVDA, 30 Nov to 11 Dec, scripts/us_bar_check.py, 20 symbol-days):
  * The daily open, high, low and close are the regular session's: high and low equal the 09:30-16:00 extremes, and the close is
    within about 20 cents of the last trade before 16:00 (the closing auction price). 23-hour trading, which began with the
    Sunday evening session of 6 Dec, did not change them.
  * The daily volume is every consolidated trade in the Eastern calendar day: 04:00-20:00 up to 4 Dec (NVDA matched the sum of
    the 30-minute bars exactly on all 5 days), and 00:00-24:00 since 7 Dec, which adds the early hours and that day's own evening
    (NVDA matched exactly on all 5 days; the exchanges' trade date, which puts the evening before into the day, matched worse).
    The regular session is only 67% to 88% of it, so the volume is labelled as all trading hours.
  * Alpaca stamps the day's bar at Eastern midnight, so no bar for the next trade date exists on a Monday evening; a bar dated today
    is dropped before FINAL_AFTER_ET as before. The latest day's volume can still grow until midnight Eastern, and the next run,
    which replaces the whole window, corrects it.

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

NEWS_DAYS = 14                  # headlines older than this are not kept
NEWS_MAX = 30                   # per symbol, newest first
HEADLINE_MAX = 300
FILINGS_KEEP = 10               # per company, newest first
FILING_FORMS = ("8-K", "10-Q", "10-K")
# CIK numbers as SEC's company_tickers.json gave them on 5 Dec 2026; the submissions answer must agree (see parse_filings)
EDGAR_CIKS = {"AAPL": 320193, "MSFT": 789019, "NVDA": 1045810, "JPM": 19617, "KO": 21344}
_ACCESSION = re.compile(r"\d{10}-\d{2}-\d{6}")

# Form 8-K item titles (SEC's own list); the 'items' column of a filing holds codes such as "2.02,9.01"
ITEM_TITLES = {
    "1.01": "Entry into a Material Definitive Agreement", "1.02": "Termination of a Material Definitive Agreement",
    "1.03": "Bankruptcy or Receivership", "1.04": "Mine Safety - Reporting of Shutdowns and Patterns of Violations",
    "1.05": "Material Cybersecurity Incidents", "2.01": "Completion of Acquisition or Disposition of Assets",
    "2.02": "Results of Operations and Financial Condition",
    "2.03": "Creation of a Direct Financial Obligation or an Obligation under an Off-Balance Sheet Arrangement",
    "2.04": "Triggering Events That Accelerate or Increase a Direct Financial Obligation",
    "2.05": "Costs Associated with Exit or Disposal Activities", "2.06": "Material Impairments",
    "3.01": "Notice of Delisting or Failure to Satisfy a Continued Listing Rule or Standard; Transfer of Listing",
    "3.02": "Unregistered Sales of Equity Securities", "3.03": "Material Modification to Rights of Security Holders",
    "4.01": "Changes in Registrant's Certifying Accountant",
    "4.02": "Non-Reliance on Previously Issued Financial Statements or a Related Audit Report",
    "5.01": "Changes in Control of Registrant",
    "5.02": "Departure of Directors or Certain Officers; Election of Directors; Appointment of Certain Officers; Compensatory Arrangements",
    "5.03": "Amendments to Articles of Incorporation or Bylaws; Change in Fiscal Year",
    "5.04": "Temporary Suspension of Trading Under Registrant's Employee Benefit Plans",
    "5.05": "Amendments to the Registrant's Code of Ethics, or Waiver of a Provision of the Code of Ethics",
    "5.06": "Change in Shell Company Status", "5.07": "Submission of Matters to a Vote of Security Holders",
    "5.08": "Shareholder Director Nominations", "6.01": "ABS Informational and Computational Material",
    "7.01": "Regulation FD Disclosure", "8.01": "Other Events", "9.01": "Financial Statements and Exhibits",
}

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


def parse_news(items, symbol: str, now: datetime, days: int = NEWS_DAYS, max_items: int = NEWS_MAX) -> list:
    """Alpaca news items -> [[created_utc, headline, url, source, id], ...] newest first. Only what an answer may show: the headline, its
    time, its source and its link (never the body). An item without a time, a headline or an http(s) link, one that does not name the
    symbol, one older than `days`, and a repeated id are dropped."""
    cutoff = (now.astimezone(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows, seen = [], set()
    for n in items or []:
        if not isinstance(n, dict):
            continue
        try:
            created = datetime.fromisoformat(str(n.get("created_at")).replace("Z", "+00:00")).astimezone(timezone.utc)
        except ValueError:
            continue
        stamp = created.strftime("%Y-%m-%dT%H:%M:%SZ")
        headline = " ".join(str(n.get("headline") or "").split())[:HEADLINE_MAX]
        url = str(n.get("url") or "")
        syms = n.get("symbols")
        key = str(n.get("id")) if n.get("id") is not None else headline
        if (not headline or not url.startswith(("https://", "http://")) or stamp < cutoff or key in seen
                or (isinstance(syms, list) and symbol not in syms)):
            continue
        seen.add(key)
        rows.append([stamp, headline, url, " ".join(str(n.get("source") or "").split())[:40], key])
    rows.sort(key=lambda r: r[0], reverse=True)
    return rows[:max_items]


def parse_filings(obj, symbol: str, cik: int) -> list:
    """SEC submissions JSON -> [[filing_date, form, report_date, items, accession, primary_document], ...] for 8-K, 10-Q and 10-K,
    newest first, at most FILINGS_KEEP. Refuses an answer that is for another CIK or does not list the ticker."""
    try:
        same = int(obj.get("cik")) == cik
    except (AttributeError, TypeError, ValueError):
        same = False
    if not same:
        raise UsDataError(f"{symbol}: SEC answered for another company than CIK {cik}")
    if symbol not in (obj.get("tickers") or []):
        raise UsDataError(f"{symbol}: not among the tickers SEC lists for CIK {cik}")
    recent = (obj.get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    cols = {k: recent.get(k) or [] for k in ("filingDate", "accessionNumber", "primaryDocument", "reportDate", "items")}
    if any(len(cols[k]) != len(forms) for k in ("filingDate", "accessionNumber", "primaryDocument")):
        raise UsDataError(f"{symbol}: SEC's filing columns do not line up")
    rows = []
    for i, form in enumerate(forms):
        if form not in FILING_FORMS:
            continue
        day, acc, doc = cols["filingDate"][i], cols["accessionNumber"][i], cols["primaryDocument"][i]
        try:
            Date.fromisoformat(day)
        except (TypeError, ValueError):
            raise UsDataError(f"{symbol}: a filing has the date {day!r}") from None
        if not _ACCESSION.fullmatch(str(acc)) or not doc or "/" in str(doc):
            raise UsDataError(f"{symbol}: a filing has the accession {acc!r} and the document {doc!r}")
        report = cols["reportDate"][i] if i < len(cols["reportDate"]) else ""
        items = cols["items"][i] if i < len(cols["items"]) else ""
        rows.append([day, form, report or "", items or "", acc, doc])
    rows.sort(key=lambda r: (r[0], r[4]), reverse=True)
    if not rows:
        raise UsDataError(f"{symbol}: no 8-K, 10-Q or 10-K among SEC's recent filings")
    return rows[:FILINGS_KEEP]


def filing_url(cik: int, accession: str, document: str) -> str:
    """Where EDGAR serves a filing's main document (checked on 5 Dec 2026): CIK without leading zeros, accession without hyphens."""
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}"


def describe_items(items: str) -> list:
    """'2.02,9.01' -> ['2.02 Results of Operations and Financial Condition', '9.01 Financial Statements and Exhibits']; an unknown code
    is kept as it is."""
    out = []
    for code in str(items or "").split(","):
        code = code.strip()
        if code:
            out.append(f"{code} {ITEM_TITLES[code]}" if code in ITEM_TITLES else code)
    return out
