# SPDX-License-Identifier: Apache-2.0
"""US evidence: facts, context, factors and gaps for a question, built only from what ingest stored (usz:*). No network.

Rules (decided with the first US capture runs, 28 Nov to 5 Dec 2026):
  * A US trading day is a day with an SPY bar. An index row on any other day (^VIX had 3, on US holidays) is ignored.
  * Prices are Alpaca SIP daily bars adjusted for splits, not for dividends: every return is a price return.
  * Index levels come from Yahoo (unofficial) and say so.
  * News headlines and 8-K/10-Q/10-K filings are 'possible contributing factors, not confirmed causes': headlines from the previous close
    (16:00 ET) to this close, filings dated that day or the day before. Headline text and links only, never a body.
  * Nothing is guessed: a missing day, a history that does not reach back far enough or an ETF asked for filings is refused with the reason.
"""
from __future__ import annotations

import calendar
from datetime import date as Date, datetime, time, timedelta, timezone

from briany import us_data as D
from briany.evidence import Factor, Fact, Gap, Packet, human_date, pct_text
from briany.us_resolver import get_us

SRC_BARS = "Alpaca consolidated daily bars (SIP)"
SRC_INDEX = "Yahoo Finance index data (unofficial)"
SRC_SEC = "SEC EDGAR"
MAX_HEADLINES = 5
MAX_FILINGS = 5
LABEL_DAYS = {"1w": 7}
LABEL_MONTHS = {"1m": 1, "3m": 3, "6m": 6, "1y": 12}
FORM_NAMES = {"8-K": "8-K (current report)", "10-Q": "10-Q (quarterly report)", "10-K": "10-K (annual report)"}
UTC_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _add_months(d: Date, months: int) -> Date:
    m = d.year * 12 + d.month - 1 + months
    y, mo = divmod(m, 12)
    return Date(y, mo + 1, min(d.day, calendar.monthrange(y, mo + 1)[1]))


def _usd(x: float) -> str:
    return f"${x:,.2f}"


def _news_timing(t_et: datetime, day: str) -> str:
    """Where a headline sits against the day it is listed for. The window runs from the previous 16:00 ET, so a headline
    stamped on an earlier calendar day is after the previous close; comparing clock times alone called 16:31 the evening
    before 'during the session'."""
    if t_et.date() < Date.fromisoformat(day):
        return "after the previous close"
    return "before the open" if t_et.time() < time(9, 30) else "during the session"


def _et_utc(day: str, t: time) -> str:
    return datetime.combine(Date.fromisoformat(day), t, tzinfo=D.ET).astimezone(timezone.utc).strftime(UTC_FMT)


class UsAssembler:
    def __init__(self, store, now=None):
        self.store = store
        self._now = now or (lambda: datetime.now(D.ET))

    # ------------------------------------------------------------------ the stored data
    def _meta(self):
        return self.store.get_us_meta("alpaca")

    def latest_day(self):
        meta = self._meta()
        return meta["latest_day"] if meta else None

    def trading_days(self) -> list:
        return [r[0] for r in self.store.get_us_series(D.ANCHOR)]

    def _rows(self, symbol: str) -> dict:
        """date -> row, only on trading days (an index row on a US holiday is dropped here)."""
        days = set(self.trading_days())
        return {r[0]: r for r in self.store.get_us_series(symbol) if r[0] in days}

    def _refused(self, symbol, name, code, text):
        return Packet("us_refused", "refused", symbol, name, gaps=(Gap(code, text, "missing"),))

    def _stale(self, day: str):
        today = self._now().date()
        latest = self.latest_day()
        if latest and day == latest and (today - Date.fromisoformat(latest)).days > D.STALE_AFTER_DAYS:
            return [Gap("us_data_may_be_stale", f"The newest US close stored is {human_date(latest)}; newer sessions may exist.", "limit")]
        return []

    def _splits_between(self, symbol: str, after: str, upto: str) -> list:
        meta = self._meta() or {}
        return [s for s in (meta.get("splits") or {}).get(symbol, []) if after < s[0] <= upto]

    def _split_gaps(self, symbol: str, after: str, upto: str) -> list:
        return [Gap("split_adjusted", f"{symbol} had a {n:g}-for-{o:g} split effective {human_date(ex)}; prices are adjusted for it, so the "
                    "change shown is the market's, not the split's.", "info") for ex, n, o in self._splits_between(symbol, after, upto)]

    def _resolve_day(self, on):
        """(day, None) or (None, refusal text). `on` None means the newest stored day."""
        days = self.trading_days()
        latest = self.latest_day()
        if not days or not latest:
            return None, ("no_us_data", "No US prices are stored yet.")
        if on is None:
            return latest, None
        if on > latest:
            return None, ("no_us_data", f"The newest US close stored is {human_date(latest)}; {human_date(on)} is later than that.")
        if on < days[0]:
            return None, ("no_us_data", f"US prices are stored from {human_date(days[0])}; {human_date(on)} is earlier than that.")
        if on not in set(days):
            return None, ("not_a_trading_day", f"{human_date(on)} was not a US trading day (a weekend or a market holiday).")
        return on, None

    def _prev(self, rows: dict, day: str):
        earlier = [d for d in rows if d < day]
        return rows[max(earlier)] if earlier else None

    # ------------------------------------------------------------------ one day's move of a stock or an ETF
    def move(self, symbol: str, on=None) -> Packet:
        inst = get_us(symbol)
        if inst is None or inst.kind == "index":
            return self._refused(symbol, "", "unknown_symbol", f"{symbol} is not a stock or ETF I cover.")
        day, why = self._resolve_day(on)
        if why:
            return self._refused(inst.symbol, inst.name, *why)
        rows = self._rows(inst.symbol)
        row = rows.get(day)
        prev = self._prev(rows, day)
        if row is None or prev is None:
            return self._refused(inst.symbol, inst.name, "no_us_data", f"There is no stored close for {inst.symbol} on {human_date(day)} "
                                 "with an earlier close to compare it with.")
        pct = (row[4] / prev[4] - 1) * 100
        facts = (Fact("Close", _usd(row[4]), row[4], SRC_BARS, day),
                 Fact("Previous close", _usd(prev[4]), prev[4], SRC_BARS, prev[0]),
                 Fact("Change from the previous close", pct_text(pct), pct, SRC_BARS, day),
                 Fact("Day range", f"{_usd(row[3])} to {_usd(row[2])}", None, SRC_BARS, day),
                 Fact("Volume", f"{row[5]:,} shares", float(row[5]), SRC_BARS, day))
        factors, gaps, complete = self._factors(inst, prev[0], day)
        gaps = self._stale(day) + self._split_gaps(inst.symbol, prev[0], day) + gaps
        return Packet("us_move", "ok", inst.symbol, inst.name, day, facts, self._market_context(inst.symbol, day), tuple(factors),
                      tuple(gaps), evidence_complete=complete, no_clear_evidence=complete and not factors)

    def _market_context(self, symbol: str, day: str) -> tuple:
        out = []
        for sym, label in (("SPY", "SPY (S&P 500 ETF)"), ("QQQ", "QQQ (Nasdaq-100 ETF)"), ("^VIX", "VIX (Cboe Volatility Index)")):
            if sym == symbol:
                continue
            rows = self._rows(sym)
            row, prev = rows.get(day), self._prev(rows, day)
            if row is None or prev is None:
                continue
            pct = (row[4] / prev[4] - 1) * 100
            src = SRC_INDEX if sym.startswith("^") else SRC_BARS
            value = f"{row[4]:,.2f} ({pct_text(pct)}, {row[4] - prev[4]:+,.2f} points)" if sym.startswith("^") else pct_text(pct)
            out.append(Fact(label, value, pct, src, day))
        return tuple(out)

    def _factors(self, inst, prev_day: str, day: str):
        """(factors, gaps, evidence complete). Headlines between the previous close and this close; filings dated either day."""
        factors, gaps = [], []
        news_meta, edgar_meta = self.store.get_us_meta("news"), self.store.get_us_meta("edgar")
        start, end = _et_utc(prev_day, time(16, 0)), _et_utc(day, time(16, 0))
        complete = True
        if not news_meta:
            gaps.append(Gap("news_unavailable", "Headlines could not be checked.", "missing"))
            complete = False
        else:
            oldest_kept = (self._now().astimezone(timezone.utc) - timedelta(days=D.NEWS_DAYS)).strftime(UTC_FMT)
            if start < oldest_kept:
                gaps.append(Gap("news_window", f"Headlines are stored for the last {D.NEWS_DAYS} days only, so older ones cannot be listed.", "limit"))
            items = [r for r in self.store.get_us_series(inst.symbol, "n") if start < r[0] <= end]
            items.sort(key=lambda r: r[0], reverse=True)
            for r in items[:MAX_HEADLINES]:
                t_et = datetime.fromisoformat(r[0].replace("Z", "+00:00")).astimezone(D.ET)
                factors.append(Factor("news", r[0], _news_timing(t_et, day), r[1],
                                      f"Alpaca news ({r[3]})" if r[3] else "Alpaca news", r[3], r[2]))
            if len(items) > MAX_HEADLINES:
                gaps.append(Gap("more_headlines", f"{len(items) - MAX_HEADLINES} more headlines in that window are not listed.", "info"))
            if not items and inst.kind == "etf":
                gaps.append(Gap("etf_headlines_thin", f"Headline coverage for ETFs is thin: none is stored for {inst.symbol} in that window.", "info"))
        if inst.kind == "stock":
            if not edgar_meta:
                gaps.append(Gap("filings_unavailable", "SEC filings could not be checked.", "missing"))
                complete = False
            else:
                for r in self.store.get_us_series(inst.symbol, "f"):
                    if prev_day <= r[0] <= day:
                        factors.append(Factor("filing", r[0], f"filed {human_date(r[0])}", _filing_title(r), SRC_SEC, "",
                                              D.filing_url(D.EDGAR_CIKS[inst.symbol], r[4], r[5])))
        factors.sort(key=lambda f: f.when, reverse=True)
        return factors, gaps, complete

    # ------------------------------------------------------------------ price return over a period
    def _period_days(self, label, start, end):
        """(start_day, end_day, gaps) or a refusal tuple (code, text)."""
        days = self.trading_days()
        end_day, why = self._resolve_day(end)
        if why:
            return why
        if start:
            target = Date.fromisoformat(start)
        elif label == "ytd":
            target = Date(Date.fromisoformat(end_day).year - 1, 12, 31)
        elif label in LABEL_DAYS:
            target = Date.fromisoformat(end_day) - timedelta(days=LABEL_DAYS[label])
        elif label in LABEL_MONTHS:
            target = _add_months(Date.fromisoformat(end_day), -LABEL_MONTHS[label])
        else:
            return ("unsupported_period", "I can give returns over 1w, 1m, 3m, 6m, 1y, year to date, or from a date you name.")
        t = target.isoformat()
        if t < days[0]:
            return ("history_too_short", f"US prices are stored from {human_date(days[0])}, which is later than {human_date(t)}.")
        start_day = max(d for d in days if d <= t)
        gaps = []
        if start_day != t:
            gaps.append(Gap("start_adjusted", f"{human_date(t)} was not a trading day; the close of {human_date(start_day)} was used.", "info"))
        if start_day >= end_day:
            return ("empty_period", "The period contains no trading day after its start.")
        return start_day, end_day, gaps

    def period_return(self, symbol: str, label=None, start=None, end=None) -> Packet:
        inst = get_us(symbol)
        if inst is None:
            return self._refused(symbol, "", "unknown_symbol", f"{symbol} is not an instrument I cover.")
        res = self._period_days(label, start, end)
        if len(res) == 2:
            return self._refused(inst.symbol, inst.name, *res)
        start_day, end_day, gaps = res
        rows = self._rows(inst.symbol)
        a, b = rows.get(start_day), rows.get(end_day)
        if a is None or b is None:
            return self._refused(inst.symbol, inst.name, "no_us_data", f"{inst.symbol} has no stored close on both {human_date(start_day)} "
                                 f"and {human_date(end_day)}.")
        pct = (b[4] / a[4] - 1) * 100
        src = SRC_INDEX if inst.kind == "index" else SRC_BARS
        number = (lambda x: f"{x:,.2f}") if inst.kind == "index" else _usd
        facts = (Fact("Start close", number(a[4]), a[4], src, start_day), Fact("End close", number(b[4]), b[4], src, end_day),
                 Fact("Price return", pct_text(pct), pct, src, end_day))
        gaps = gaps + self._stale(end_day) + (self._split_gaps(inst.symbol, start_day, end_day) if inst.kind != "index" else [])
        if inst.kind != "index":
            gaps.append(Gap("dividends_not_included", "Price return only: dividends are not included.", "info"))
        else:
            gaps.append(Gap("index_source", "Index levels come from Yahoo Finance (unofficial) and may differ slightly from official closes.", "info"))
        return Packet("us_return", "ok", inst.symbol, inst.name, end_day, facts, (), (), tuple(gaps), evidence_complete=True)

    def compare_returns(self, symbols, label=None, start=None, end=None) -> Packet:
        insts = [get_us(s) for s in symbols]
        if len(insts) != 2 or any(i is None for i in insts) or insts[0].symbol == insts[1].symbol:
            return self._refused("", "", "bad_comparison", "A comparison needs two different instruments from the list I cover.")
        sides = [self.period_return(i.symbol, label, start, end) for i in insts]
        for p in sides:
            if p.status != "ok":
                return Packet("us_refused", "refused", gaps=p.gaps)
        a, b = sides
        if a.facts[0].date != b.facts[0].date or a.facts[1].date != b.facts[1].date:
            return self._refused("", "", "no_us_data", "The two series do not share the same start and end days.")
        diff = a.facts[2].raw - b.facts[2].raw
        facts = (Fact(f"{a.symbol} price return", a.facts[2].value, a.facts[2].raw, a.facts[2].source, a.as_of),
                 Fact(f"{b.symbol} price return", b.facts[2].value, b.facts[2].raw, b.facts[2].source, b.as_of),
                 Fact("Difference", f"{abs(diff):.2f} percentage points", diff, SRC_BARS, a.as_of),
                 Fact("Start day", human_date(a.facts[0].date), None, SRC_BARS, a.facts[0].date),
                 Fact("End day", human_date(a.facts[1].date), None, SRC_BARS, a.as_of))
        seen, gaps = set(), []
        for g in a.gaps + b.gaps:
            if g.code not in seen:
                seen.add(g.code)
                gaps.append(g)
        return Packet("us_compare", "ok", f"{a.symbol} vs {b.symbol}", f"{a.name} vs {b.name}", a.as_of, facts, (), (), tuple(gaps),
                      evidence_complete=True)

    # ------------------------------------------------------------------ an index level
    def index_level(self, symbol: str, on=None) -> Packet:
        inst = get_us(symbol)
        if inst is None or inst.kind != "index":
            return self._refused(symbol, "", "unknown_symbol", f"{symbol} is not an index I cover.")
        day, why = self._resolve_day(on)
        if why:
            return self._refused(inst.symbol, inst.name, *why)
        rows = self._rows(inst.symbol)
        row, prev = rows.get(day), self._prev(rows, day)
        if row is None or prev is None:
            return self._refused(inst.symbol, inst.name, "no_us_data", f"There is no stored {inst.name} close for {human_date(day)} with an "
                                 "earlier close to compare it with.")
        pct = (row[4] / prev[4] - 1) * 100
        facts = (Fact("Close", f"{row[4]:,.2f}", row[4], SRC_INDEX, day), Fact("Previous close", f"{prev[4]:,.2f}", prev[4], SRC_INDEX, prev[0]),
                 Fact("Change from the previous close", pct_text(pct), pct, SRC_INDEX, day),
                 Fact("Change in points", f"{row[4] - prev[4]:+,.2f}", row[4] - prev[4], SRC_INDEX, day))
        gaps = self._stale(day) + [Gap("index_source", "Index levels come from Yahoo Finance (unofficial) and may differ slightly from official closes.", "info")]
        return Packet("us_index", "ok", inst.symbol, inst.name, day, facts, (), (), tuple(gaps), evidence_complete=True)

    # ------------------------------------------------------------------ SEC filings
    def filings(self, symbol: str) -> Packet:
        inst = get_us(symbol)
        if inst is None or inst.kind == "index":
            return self._refused(symbol, "", "unknown_symbol", f"{symbol} is not a company or ETF I cover.")
        if inst.kind == "etf":
            return self._refused(inst.symbol, inst.name, "etf_has_no_8k",
                                 f"{inst.symbol} is an ETF. ETFs do not file 8-K, 10-Q or 10-K reports, so there are none to list.")
        meta = self.store.get_us_meta("edgar")
        if not meta:
            return self._refused(inst.symbol, inst.name, "filings_unavailable", "SEC filings could not be checked.")
        rows = self.store.get_us_series(inst.symbol, "f")[:MAX_FILINGS]
        factors = tuple(Factor("filing", r[0], f"filed {human_date(r[0])}", _filing_title(r), SRC_SEC, "",
                               D.filing_url(D.EDGAR_CIKS[inst.symbol], r[4], r[5])) for r in rows)
        gaps = [Gap("filings_scope", "Only 8-K, 10-Q and 10-K filings are listed, not insider forms or other filings. Upcoming earnings dates "
                    "are not available.", "info")]
        age = (self._now().astimezone(timezone.utc) - datetime.fromisoformat(meta["asof"].replace("Z", "+00:00"))).days
        if age > 3:
            gaps.append(Gap("filings_aging", f"Filings were last refreshed on {human_date(meta['asof'][:10])}; newer ones may exist.", "limit"))
        return Packet("us_filings", "ok", inst.symbol, inst.name, meta["asof"][:10], (), (), factors, tuple(gaps), evidence_complete=True,
                      no_clear_evidence=not factors)


def _filing_title(r) -> str:
    """'8-K (current report): 2.02 Results of Operations and Financial Condition; 9.01 Financial Statements and Exhibits'."""
    items = D.describe_items(r[3])
    return FORM_NAMES.get(r[1], r[1]) + (": " + "; ".join(items) if items else "")
