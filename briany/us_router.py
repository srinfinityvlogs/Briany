# SPDX-License-Identifier: Apache-2.0
"""Which US tool does a question want? Rules only: a question that names one of the 13 US instruments never reaches the model.

The model is for free-form questions about NSE stocks; here the names are a short fixed list, so a rule is exact, free and fast. A question
that names a US instrument AND an NSE company or index is refused as 'mixed_markets' (a comparison across markets would mix rupees and dollars
and two calendars). Where a US name sits inside a longer NSE name ("India VIX"), the NSE index wins. A follow-up with no name ("and over a
month?") means the last US instrument when the previous answer was about one.

Routes: us_move {symbol, date?}, us_return {symbol, period}, us_compare {symbols, period}, us_index {symbol, date?}, us_filings {symbol}.
"""
from __future__ import annotations

import re
from datetime import date as Date

from briany.router import (ADVICE, COMPARE, DEALS, FLOWS, MAX_QUESTION, PREDICT, PRONOUN, RETURN, SMALL, Context, Route,
                           find_companies, find_indices, parse_date, parse_period)
from briany.us_resolver import find_us_spans, get_us

US_TOOLS = ("us_move", "us_return", "us_compare", "us_index", "us_filings")
FILINGS = re.compile(r"\b(filings?|8-?k|10-?k|10-?q|edgar|annual report|quarterly report|results?|earnings|announcements?)\b", re.I)
DIVIDENDS = re.compile(r"\b(dividends?|ex-?dividend|payout|yield)\b", re.I)


def _blank(q: str, spans) -> str:
    out, last = [], 0
    for s, e, _inst in spans:
        out.append(q[last:s])
        out.append(" ")
        last = e
    out.append(q[last:])
    return "".join(out)


def _explicit_date(q: str, today: Date):
    """A day the user named. 'yesterday' and 'today' mean the latest US close, so they name no day."""
    d = parse_date(re.sub(r"\byesterday\b", " ", q, flags=re.I), today)
    return d if d and Date.fromisoformat(d) <= today else None


def _one(inst, q: str, today: Date) -> Route:
    if DIVIDENDS.search(q):
        return Route("unsupported", {"reason": "us_dividends"}, "us-rules")
    period, found = parse_period(q)
    if found or RETURN.search(q):
        if not period:
            return Route("unsupported", {"reason": "period"}, "us-rules")
        return Route("us_return", {"symbol": inst.symbol, "period": period}, "us-rules")
    if inst.kind == "index":
        args = {"symbol": inst.symbol}
        d = _explicit_date(q, today)
        if d:
            args["date"] = d
        return Route("us_index", args, "us-rules")
    if FILINGS.search(q) and not re.search(r"\bwhy\b", q, re.I):
        return Route("us_filings", {"symbol": inst.symbol}, "us-rules")
    args = {"symbol": inst.symbol}
    d = _explicit_date(q, today)
    if d:
        args["date"] = d
    return Route("us_move", args, "us-rules")


def us_route(question: str, resolver, today: str, context: Context | None = None):
    """A Route for a question about US instruments, or None when it is not one (then the normal router decides)."""
    q = " ".join(str(question or "").split())[:MAX_QUESTION]
    context = context or Context()
    if not q or SMALL.search(q):
        return None
    t = Date.fromisoformat(today)
    # NSE mentions in the whole question; a US name inside a longer NSE name belongs to the NSE one ("India VIX")
    nse_texts = [text for text, _i in find_indices(q)]
    nse_texts += [text for text, _s in find_companies(q, resolver)]
    spans = [(s, e, i) for s, e, i in find_us_spans(q)
             if not any(len(m) > e - s and q[s:e].lower() in m.lower() for m in nse_texts)]
    if spans:
        rest = _blank(q, spans)
        if find_indices(rest) or find_companies(rest, resolver):
            return Route("unsupported", {"reason": "mixed_markets"}, "us-rules")
    elif (context.market == "us" and get_us(context.last_symbol) and not nse_texts and not FLOWS.search(q) and not DEALS.search(q)
          and (PRONOUN.search(q) or parse_period(q)[1] or _explicit_date(q, t))):
        spans = [(0, 0, get_us(context.last_symbol))]                       # "and last month?": the last US instrument
    else:
        return None
    if FLOWS.search(q) or DEALS.search(q):
        return Route("unsupported", {"reason": "other"}, "us-rules")
    if ADVICE.search(q):
        return Route("unsupported", {"reason": "advice"}, "us-rules")
    if PREDICT.search(q) and not re.search(r"\bwhy\b", q, re.I):
        return Route("unsupported", {"reason": "prediction"}, "us-rules")
    distinct = []
    for _s, _e, inst in spans:
        if inst.symbol not in [i.symbol for i in distinct]:
            distinct.append(inst)
    earlier = get_us(context.last_symbol) if context.market == "us" else None
    if (len(distinct) == 1 and earlier and earlier.symbol != distinct[0].symbol and COMPARE.search(q)
            and re.search(r"\b(it|that|this|same)\b", q, re.I)):
        distinct = [earlier, distinct[0]]                                  # "compare it with MSFT over 1 year"
    if len(distinct) > 2:
        return Route("unsupported", {"reason": "comparison"}, "us-rules")
    if len(distinct) == 2:
        period, found = parse_period(q)
        if found and not period:
            return Route("unsupported", {"reason": "period"}, "us-rules")
        if period:
            return Route("us_compare", {"symbols": [distinct[0].symbol, distinct[1].symbol], "period": period}, "us-rules")
        return Route("unsupported", {"reason": "compare_period" if COMPARE.search(q) or RETURN.search(q) else "comparison"}, "us-rules")
    return _one(distinct[0], q, t)
