# SPDX-License-Identifier: Apache-2.0
"""US answers written entirely by code from a Packet (briany.us_evidence). No model writes any of this text, so nothing can be reworded
into something the data does not say. Every number and date comes from a Fact; every caveat from a Gap."""
from __future__ import annotations

import html
from datetime import datetime

from briany import us_data as D
from briany.answer import ASKS_DOWN, ASKS_UP, EXPLAIN
from briany.evidence import IST, MONTHS, human_date

CHANGE = "Change from the previous close"
DISCLAIMER = "Information only, not investment advice."
MAX_LINKS = 5


def _moved(pct: float) -> str:
    return "unchanged from" if round(pct, 2) == 0 else f"{'up' if pct > 0 else 'down'} {abs(pct):.2f}% from"


def _rose(pct: float) -> str:
    return "was unchanged" if round(pct, 2) == 0 else f"{'rose' if pct > 0 else 'fell'} {abs(pct):.2f}%"


def _et(stamp: str) -> str:
    t = datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone(D.ET)
    return f"{t.day} {MONTHS[t.month - 1]}, {t:%H:%M} ET"


def _factor_line(f) -> str:
    if f.kind == "news":
        return f"- {_et(f.when)} ({f.timing}): {f.title} [{f.detail or 'Alpaca news'}]"
    return f"- {f.title} ({f.timing})"


def _tail(p) -> list:
    return [g.text for g in p.gaps]


def _factors_block(p) -> list:
    if p.factors:
        return ["Possible contributing factors (not confirmed causes):"] + [_factor_line(f) for f in p.factors]
    if p.no_clear_evidence:
        return ["No headline or filing in the stored data falls in that window, so I can't point to a specific cause."]
    return []


def render_move(p) -> str:
    close, prev, chg, rng, vol = p.facts[:5]
    lines = [f"{p.name} ({p.symbol}) closed at {close.value} on {human_date(p.as_of)}, {_moved(chg.raw)} the previous close of "
             f"{prev.value} ({human_date(prev.date)}).",
             f"Day range {rng.value}; volume {vol.value}, counting all trading hours and not only the regular session."]
    if p.context:
        parts = [f"{c.label} closed at {c.value}" if c.source == "Yahoo Finance index data (unofficial)" else f"{c.label} {_rose(c.raw)}"
                 for c in p.context]
        lines.append("Market that day: " + "; ".join(parts) + ".")
    return "\n".join(lines + _factors_block(p) + _tail(p))


def render_return(p) -> str:
    a, b, r = p.facts[:3]
    lines = [f"{p.name} ({p.symbol}): price return of {r.value} from the close on {human_date(a.date)} ({a.value}) to the close on "
             f"{human_date(b.date)} ({b.value})."]
    return "\n".join(lines + _tail(p))


def render_compare(p) -> str:
    ra, rb, diff, start, end = p.facts[:5]
    a, b = ra.label.replace(" price return", ""), rb.label.replace(" price return", "")
    if round(diff.raw, 2) == 0:
        verdict = f"{a} and {b} returned the same to two decimals."
    else:
        verdict = f"{a} returned {diff.value[:-len(' percentage points')]} percentage points {'more' if diff.raw > 0 else 'less'} than {b}."
    return "\n".join([f"From the close on {start.value} to the close on {end.value}: {a} {ra.value}, {b} {rb.value}. {verdict}"] + _tail(p))


def render_index(p) -> str:
    close, prev, chg, pts = p.facts[:4]
    lines = [f"{p.name} closed at {close.value} on {human_date(p.as_of)}, {_moved(chg.raw)[:-len(' from')]} ({pts.value} points) from the "
             f"previous close of {prev.value} ({human_date(prev.date)})."]
    return "\n".join(lines + _tail(p))


def render_filings(p) -> str:
    if not p.factors:
        return "\n".join([f"No 8-K, 10-Q or 10-K filings are stored for {p.name} ({p.symbol})."] + _tail(p))
    lines = [f"{p.name} ({p.symbol}): latest 8-K, 10-Q and 10-K filings on SEC EDGAR."]
    lines += [f"- {human_date(f.when)}: {f.title}" for f in p.factors]
    return "\n".join(lines + _tail(p))


def render_us(p) -> str:
    """The answer text for a US packet; a refusal is its reason, in words."""
    if p.status != "ok":
        return " ".join(g.text for g in p.gaps) or "I can't answer that from the US data I have."
    return {"us_move": render_move, "us_return": render_return, "us_compare": render_compare, "us_index": render_index,
            "us_filings": render_filings}[p.kind](p)


def us_premise_note(question: str, p) -> list:
    """One line when the question assumes a direction the data does not show (a move or an index), as for NSE."""
    chg = next((f for f in p.facts if f.label == CHANGE), None)
    if p.kind not in ("us_move", "us_index") or p.status != "ok" or chg is None:
        return []
    up, down = bool(ASKS_UP.search(question or "")), bool(ASKS_DOWN.search(question or ""))
    notes = []
    if up != down:
        if up and chg.raw <= 0:
            notes.append(f"Note: the change from the previous close was {chg.value}, which is not an increase.")
        if down and chg.raw >= 0:
            notes.append(f"Note: the change from the previous close was {chg.value}, which is not a decrease.")
    if p.kind == "us_index" and EXPLAIN.search(question or ""):
        notes.append("I can show where an index closed, but I don't explain index moves.")
    return notes


def _ist(iso: str) -> str:
    t = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(IST)
    return f"{t.day} {MONTHS[t.month - 1]} {t.year}, {t:%H:%M} IST"


def _link_label(f) -> str:
    """What a link says: a headline, or a filing's form and day (its long title is in the answer itself)."""
    return f"{f.title.split(':')[0]}, {f.timing}" if f.kind == "filing" else f.title[:60]


def us_footer(p, refreshed_iso: str, html_links: bool = False) -> str:
    """Sources, links and the as-of line. `refreshed_iso` is when the prices were last stored (the Alpaca meta's asof)."""
    if p.status != "ok":
        return DISCLAIMER
    seen, sources = set(), []
    for item in list(p.facts) + list(p.context) + list(p.factors):
        if item.source not in seen:
            seen.add(item.source)
            sources.append(item.source)
    lines = ["Sources: " + "; ".join(sources) + "."] if sources else []
    links = [f for f in p.factors if f.url][:MAX_LINKS]
    if links:
        if html_links:
            lines.append("Links: " + " | ".join(f'<a href="{html.escape(f.url, quote=True)}">{html.escape(_link_label(f))}</a>' for f in links))
        else:
            lines += ["Links:"] + [f"- {_link_label(f)}: {f.url}" for f in links]
    if p.kind == "us_filings":
        lines.append(f"SEC filings as stored on {human_date(p.as_of)}; US prices are not part of this answer.")
    else:
        stored = f", refreshed {_ist(refreshed_iso)}" if refreshed_iso else ""
        if p.facts and all(f.source == "Yahoo Finance index data (unofficial)" for f in p.facts):          # an index-only answer
            lines.append(f"US end-of-day index levels for {human_date(p.as_of)} (US Eastern time){stored}. Not live quotes.")
        else:
            lines.append(f"US end-of-day data for {human_date(p.as_of)} (US Eastern time){stored}. Consolidated closes adjusted for splits, "
                         "not live quotes.")
    lines.append(DISCLAIMER)
    return "\n".join(lines)
