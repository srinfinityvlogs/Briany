#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""us-bar-check: what is inside Alpaca's US daily bar now that Nasdaq and NYSE Arca trade 23 hours (from Sunday 6 Dec 2026)?

Capture only, no bot code. For SPY and NVDA it fetches the daily bars and the 30-minute bars (SIP feed, raw prices) for the same
dates, splits each 30-minute bar into a session by its start time in US Eastern time, and compares each day's daily volume, high
and low with several ways of adding the sessions up. The best match says which trades the daily bar holds. If Alpaca's 30-minute
bars never start before 04:00 or after 20:00, the feed has no overnight trades at all, and that is the finding.

Secrets come from the environment only (ALPACA_KEY_ID, ALPACA_SECRET_KEY); request headers are never recorded and the finished
report is scanned for the secret values before it is written (the helpers are the ones in us_samples.py).

Usage: python scripts/us_bar_check.py --out us-bar-check.json --start 2026-11-30 --end 2026-12-11
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, time as dtime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import us_samples as base  # noqa: E402  (fetch, parse_json, write_report and the Alpaca address)

ET = ZoneInfo("America/New_York")
SYMBOLS = ("SPY", "NVDA")
FIRST_23_5_DAY = "2026-12-07"          # the Sunday evening session of 6 Dec belongs to Monday 7 Dec
SESSIONS = ("overnight_late", "pre", "regular", "after", "evening")
MAX_PAGES = 20

# Each way of adding sessions up: (which calendar day, session). "D" is the day of the daily bar, "P" the calendar day before it.
COMBOS = {
    "regular": [("D", "regular")],
    "pre+regular+after": [("D", "pre"), ("D", "regular"), ("D", "after")],
    "pre+regular+after+that evening": [("D", "pre"), ("D", "regular"), ("D", "after"), ("D", "evening")],
    "whole calendar day": [("D", s) for s in SESSIONS],
    "evening before + day until 20:00": [("P", "evening"), ("D", "overnight_late"), ("D", "pre"), ("D", "regular"), ("D", "after")],
}


def session_of(t: dtime) -> str:
    """The session a 30-minute bar belongs to, from its start time in Eastern time. The 20:00-21:00 pause has no bars."""
    if t < dtime(4, 0):
        return "overnight_late"
    if t < dtime(9, 30):
        return "pre"
    if t < dtime(16, 0):
        return "regular"
    if t < dtime(20, 0):
        return "after"
    return "evening"


def parse_t(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(ET)


def window(start: str, end: str, now: datetime) -> tuple:
    """(start, end) as exact UTC instants for both requests. Start is midnight Eastern of the first date. End is 06:00 UTC the day
    after the last date, which is past the 20:00 Eastern end of that evening's extended session, and never later than 20 minutes ago:
    the free plan refuses SIP data newer than 15 minutes, and a date-only end is read as the end of that day, which broke the first run."""
    first = datetime.fromisoformat(start).replace(tzinfo=ET).astimezone(timezone.utc)
    last = datetime.fromisoformat(end).replace(tzinfo=timezone.utc) + timedelta(days=1, hours=6)
    last = min(last, now - timedelta(minutes=20))
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return first.strftime(fmt), last.strftime(fmt)


def bars_url(symbols, timeframe: str, start: str, end: str, token: str | None = None) -> str:
    query = {"symbols": ",".join(symbols), "timeframe": timeframe, "start": start, "end": end,
             "adjustment": "raw", "feed": "sip", "sort": "asc", "limit": "10000"}
    if token:
        query["page_token"] = token
    return base.ALPACA_DATA + "/v2/stocks/bars?" + urllib.parse.urlencode(query)


def fetch_bars(headers, symbols, timeframe, start, end, opener=urllib.request.urlopen, sleep=time.sleep, pause=0.4):
    """-> (bars by symbol, probe records, error text or None). Follows next_page_token."""
    bars = {s: [] for s in symbols}
    probes, token = [], None
    for _ in range(MAX_PAGES):
        rec, body = base.fetch(bars_url(symbols, timeframe, start, end, token), headers, opener=opener)
        obj = base.parse_json(body)
        probes.append({"timeframe": timeframe, "status": rec["status"], "latency_ms": rec["latency_ms"], "bytes": rec["bytes"],
                       "error": rec["error"], "headers": rec["headers"]})
        if rec["status"] != 200 or not isinstance(obj, dict):
            return bars, probes, "%s %s: %s" % (timeframe, rec["status"], body[:200].decode("utf-8", "replace"))
        for sym, rows in (obj.get("bars") or {}).items():
            bars.setdefault(sym, []).extend(rows or [])
        token = obj.get("next_page_token")
        if not token:
            return bars, probes, None
        sleep(pause)
    return bars, probes, "more than %d pages for %s" % (MAX_PAGES, timeframe)


def bucket(bars: list) -> dict:
    """30-minute bars of one symbol -> {(eastern date, session): count, volume, high, low, first and last start time}."""
    out: dict = {}
    for b in bars:
        start = parse_t(b["t"])
        cell = out.setdefault((start.date(), session_of(start.time())),
                              {"count": 0, "v": 0, "h": None, "l": None, "first": None, "last": None})
        stamp = start.strftime("%H:%M")
        cell["count"] += 1
        cell["v"] += b["v"]
        cell["h"] = b["h"] if cell["h"] is None else max(cell["h"], b["h"])
        cell["l"] = b["l"] if cell["l"] is None else min(cell["l"], b["l"])
        cell["first"] = stamp if cell["first"] is None else min(cell["first"], stamp)
        cell["last"] = stamp if cell["last"] is None else max(cell["last"], stamp)
    return out


def _combine(cells: list) -> dict:
    cells = [c for c in cells if c]
    highs = [c["h"] for c in cells]
    lows = [c["l"] for c in cells]
    return {"v": sum(c["v"] for c in cells), "h": max(highs) if highs else None, "l": min(lows) if lows else None}


def analyse_day(sym: str, daily: dict, cells: dict) -> dict:
    day = parse_t(daily["t"]).date()
    prev = day - timedelta(days=1)
    pick = lambda which, session: cells.get(((day if which == "D" else prev), session))  # noqa: E731
    combos = {}
    for name, parts in COMBOS.items():
        total = _combine([pick(w, s) for w, s in parts])
        total["v_diff_pct"] = round((total["v"] - daily["v"]) / daily["v"] * 100, 3) if daily["v"] else None
        total["h_match"] = total["h"] is not None and abs(total["h"] - daily["h"]) < 1e-9
        total["l_match"] = total["l"] is not None and abs(total["l"] - daily["l"]) < 1e-9
        combos[name] = total
    smallest = min(abs(c["v_diff_pct"]) for c in combos.values() if c["v_diff_pct"] is not None) if daily["v"] else None
    best = [n for n, c in combos.items() if c["v_diff_pct"] is not None and abs(abs(c["v_diff_pct"]) - smallest) < 1e-9]
    sessions = {}
    for s in SESSIONS:
        cell = cells.get((day, s))
        sessions[s] = {"count": cell["count"], "v": cell["v"], "first": cell["first"], "last": cell["last"]} if cell else {"count": 0, "v": 0}
    return {"sym": sym, "date": day.isoformat(), "daily": {k: daily[k] for k in ("o", "h", "l", "c", "v")},
            "combos": combos, "best_volume": best, "sessions": sessions,
            "evening_before": ({"count": cells[(prev, "evening")]["count"], "v": cells[(prev, "evening")]["v"]}
                               if (prev, "evening") in cells else {"count": 0, "v": 0})}


def analyse(daily: dict, intraday: dict) -> list:
    rows = []
    for sym, bars in daily.items():
        cells = bucket(intraday.get(sym, []))
        rows.extend(analyse_day(sym, d, cells) for d in bars)
    return rows


def verdict(rows: list) -> list:
    out = []
    for label, keep in (("before 23/5 trading", lambda r: r["date"] < FIRST_23_5_DAY),
                        ("since 23/5 trading (from %s)" % FIRST_23_5_DAY, lambda r: r["date"] >= FIRST_23_5_DAY)):
        group = [r for r in rows if keep(r)]
        if not group:
            continue
        count = Counter(" = ".join(r["best_volume"]) for r in group)
        out.append("%s: daily volume matches %s (of %d symbol-days)" % (
            label, "; ".join("'%s' on %d" % (n, c) for n, c in count.most_common()), len(group)))
        late = sum(1 for r in group if r["sessions"]["overnight_late"]["count"] or r["sessions"]["evening"]["count"]
                   or r["evening_before"]["count"])
        out.append("%s: %d of %d symbol-days have 30-minute bars before 04:00 or after 20:00 ET" % (label, late, len(group)))
    return out


def collect(env, tag, start, end, opener=urllib.request.urlopen, sleep=time.sleep, now=None) -> dict:
    key, secret = env.get("ALPACA_KEY_ID", ""), env.get("ALPACA_SECRET_KEY", "")
    report = {"tag": tag, "symbols": list(SYMBOLS)}
    missing = [n for n, v in (("ALPACA_KEY_ID", key), ("ALPACA_SECRET_KEY", secret)) if not v]
    if missing:
        report["error"] = "missing env: " + ", ".join(missing)
        return report
    first, last = window(start, end, now or datetime.now(timezone.utc))
    report["window"] = {"first_date": start, "last_date": end, "start": first, "end": last}
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret, "Accept": "application/json"}
    daily, p1, e1 = fetch_bars(headers, SYMBOLS, "1Day", first, last, opener, sleep)
    intraday, p2, e2 = fetch_bars(headers, SYMBOLS, "30Min", first, last, opener, sleep)
    report["probes"] = p1 + p2
    report["errors"] = [e for e in (e1, e2) if e]
    report["days"] = analyse(daily, intraday) if not e1 and not e2 else []
    report["verdict"] = verdict(report["days"])
    report["raw"] = {"daily": daily, "intraday_30min": {s: [[b["t"], b["o"], b["h"], b["l"], b["c"], b["v"]] for b in rows]
                                                       for s, rows in intraday.items()}}
    return report


def summary_lines(report: dict) -> list:
    if report.get("error"):
        return ["us-bar-check: " + report["error"]]
    lines = ["us-bar-check %s .. %s (fetched %s to %s) %s" % (report["window"]["first_date"], report["window"]["last_date"],
                                                          report["window"]["start"], report["window"]["end"], report.get("tag", ""))]
    lines += ["ERROR " + e for e in report.get("errors", [])]
    for r in report.get("days", []):
        c = r["combos"]
        sess = r["sessions"]
        lines.append("%s %s daily v=%s | regular %s%% | pre+reg+after %s%% | +evening %s%% | evening-before+day %s%% | best: %s | bars late %d pre %d reg %d after %d eve %d, eve-before %d" % (
            r["sym"], r["date"], format(r["daily"]["v"], ","),
            c["regular"]["v_diff_pct"], c["pre+regular+after"]["v_diff_pct"], c["pre+regular+after+that evening"]["v_diff_pct"],
            c["evening before + day until 20:00"]["v_diff_pct"], " = ".join(r["best_volume"]),
            sess["overnight_late"]["count"], sess["pre"]["count"], sess["regular"]["count"], sess["after"]["count"],
            sess["evening"]["count"], r["evening_before"]["count"]))
    lines += report.get("verdict", [])
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Alpaca daily bar contents since 23/5 trading")
    ap.add_argument("--out", default="us-bar-check.json")
    ap.add_argument("--start", default="2026-11-30")
    ap.add_argument("--end", default="2026-12-11", help="last date to include")
    ap.add_argument("--tag", default="")
    args = ap.parse_args(argv)
    env = dict(os.environ)
    report = collect(env, args.tag, args.start, args.end)
    secrets = {n: env.get(n, "") for n in ("ALPACA_KEY_ID", "ALPACA_SECRET_KEY")}
    written, leaked = base.write_report(report, secrets, args.out)
    if not written:
        print("REFUSED: report contained secret(s) %s; nothing written." % ", ".join(leaked))
        return 2
    print("\n".join(summary_lines(report)))
    print("wrote", args.out)
    return 1 if report.get("error") or report.get("errors") else 0


if __name__ == "__main__":
    sys.exit(main())
