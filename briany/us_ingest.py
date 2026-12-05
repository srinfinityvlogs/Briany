# SPDX-License-Identifier: Apache-2.0
"""Daily US end-of-day prices into Redis (usz:*), for a fixed watchlist. Runs on a GitHub runner, never on Vercel.

  python -m briany.us_ingest            fetch and store (needs REDIS_URL, ALPACA_KEY_ID and ALPACA_SECRET_KEY)
  python -m briany.us_ingest --check    read-only report on what is stored
  python -m briany.us_ingest --verify   read-only: exit 1 if the stored US data is stale, short or inconsistent

Every run re-reads the whole window (about 400 calendar days) and replaces the stored copy, so a split, which rewrites every
earlier price, heals itself and no day can be skipped for good (unlike NSE's flow feeds, nothing here is latest-day-only).
Primary: Alpaca SIP daily bars for 9 stocks and ETFs. If they cannot all be read and agree on the newest day, nothing is written
and the exit code is 1. Optional: four index levels from Yahoo; a problem there is a WARN line and never changes the exit code,
and the stored index data is replaced all-or-nothing.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date as Date, datetime, timedelta, timezone

from briany import us_data as D
from briany import us_sources as S


def _split_note(old_splits: dict, splits: dict, sym: str):
    return [s for s in splits.get(sym, []) if s not in old_splits.get(sym, [])]


def ingest_alpaca(store, session, headers, now_et, sleep=time.sleep, waits=S.RETRY_WAITS):
    """(report lines, error count, newest day or None). Errors are the reasons nothing was written; WARN/note lines are not errors."""
    start, lines = D.window_start(now_et), []
    try:
        series = D.parse_bars(S.fetch_alpaca_bars(session, headers, D.ALPACA_SYMBOLS, start, sleep, waits))
    except (S.UsFetchError, D.UsDataError) as e:
        return [f"ERROR {e}"], 1, None
    dropped = 0
    for sym in list(series):
        series[sym], n = D.drop_in_progress(series[sym], now_et)
        dropped += n
    if dropped:
        lines.append(f"note dropped {dropped} bar(s) dated today: not final before {D.FINAL_AFTER_ET[0]:02d}:{D.FINAL_AFTER_ET[1]:02d} ET")
    prev = store.get_us_meta("alpaca")
    problems = D.check_alpaca_series(series, prev)
    if problems:
        return lines + [f"ERROR {p}" for p in problems] + ["nothing written: the stored data is unchanged"], len(problems), None
    old_splits = (prev or {}).get("splits", {})
    try:
        splits = D.parse_splits(S.fetch_alpaca_splits(session, headers, D.ALPACA_SYMBOLS, start, now_et.date().isoformat(), sleep, waits))
        splits_asof = now_et.isoformat(timespec="seconds")
    except (S.UsFetchError, D.UsDataError) as e:
        splits, splits_asof = old_splits, (prev or {}).get("splits_asof")
        lines.append(f"WARN {e}; keeping the previous split list")
    for sym in D.ALPACA_SYMBOLS:
        changed = D.history_changes(store.get_us_series(sym), series[sym])
        if not changed:
            continue
        new = _split_note(old_splits, splits, sym)
        lines.append(f"note {sym}: {changed} earlier close(s) re-adjusted for the split ex-dated {new[0][0]}" if new else
                     f"WARN {sym}: {changed} earlier close(s) changed by more than {D.HISTORY_TOLERANCE:.1%} and no new split is listed")
    meta = D.build_meta("alpaca", series, now_et, feed="sip", adjustment="split", splits=splits, splits_asof=splits_asof)
    store.put_us_source("alpaca", series, meta)
    lines.append(f"ok   alpaca: {len(series)} symbols, {sum(len(r) for r in series.values())} bars, newest day {meta['latest_day']}")
    return lines, 0, meta["latest_day"]


def ingest_yahoo(store, get, now_et, anchor_day, sleep=time.sleep, waits=S.YAHOO_WAITS):
    """Report lines. All four indices or none are written. Rows after anchor_day (Alpaca's newest day) are dropped, so an index
    never shows a day the stocks do not have, and a partial day cannot slip in."""
    start, series, lines = D.window_start(now_et), {}, []
    for i, sym in enumerate(D.YAHOO_INDICES):
        if i:
            sleep(1.0)
        try:
            rows, merged = D.parse_yahoo_chart(S.fetch_yahoo_chart(sym, get, sleep, waits), sym)
        except ImportError:
            return ["WARN yahoo: curl_cffi is not installed; index levels skipped"]
        except (S.UsFetchError, D.UsDataError) as e:
            lines.append(f"WARN {e}")
            continue
        rows = [r for r in rows if start <= r[0] <= anchor_day]
        if len(rows) < D.MIN_ROWS:
            lines.append(f"WARN yahoo {sym}: only {len(rows)} rows in the window (at least {D.MIN_ROWS} expected)")
            continue
        if merged:
            lines.append(f"note yahoo {sym}: {merged} duplicate day(s) merged")
        series[sym] = rows
    if len(series) < len(D.YAHOO_INDICES):
        return lines + ["WARN yahoo: not every index could be read; nothing written, the stored index data is unchanged"]
    meta = D.build_meta("yahoo", series, now_et)
    store.put_us_source("yahoo", series, meta)
    return lines + [f"ok   yahoo: {len(series)} indices, newest day {meta['latest_day']}"]


def ingest_us(store, session, headers, get=S.curl_get, now=None, sleep=time.sleep, waits=S.RETRY_WAITS):
    """(report lines, error count). Alpaca first; Yahoo only if there is a newest day to line it up with."""
    now_et = now or datetime.now(D.ET)
    lines, errors, latest = ingest_alpaca(store, session, headers, now_et, sleep, waits)
    anchor = latest or (store.get_us_meta("alpaca") or {}).get("latest_day")
    if anchor:
        lines += ingest_yahoo(store, get, now_et, anchor, sleep)
    else:
        lines.append("WARN yahoo: skipped, no Alpaca data to line it up with")
    return lines, errors


def _utc(now_et, **delta):
    return (now_et.astimezone(timezone.utc) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


def ingest_news(store, session, headers, now_et, sleep=time.sleep, waits=S.RETRY_WAITS):
    """Headlines for the nine symbols, from the last NEWS_DAYS days. Optional: a symbol that cannot be read keeps its previous headlines
    (a WARN line) and nothing here ever changes the exit code. ETFs often have none (SPY and IWM had 0 on 5 Dec 2026)."""
    start = _utc(now_et, days=D.NEWS_DAYS)
    symbols, series, lines = dict((store.get_us_meta("news") or {}).get("symbols", {})), {}, []
    for i, sym in enumerate(D.ALPACA_SYMBOLS):
        if i:
            sleep(0.4)
        try:
            rows = D.parse_news(S.fetch_alpaca_news(session, headers, sym, start, sleep, waits), sym, now_et)
        except (S.UsFetchError, D.UsDataError) as e:
            lines.append(f"WARN {e} ({sym}); keeping the previous headlines")
            continue
        series[sym] = rows
        symbols[sym] = {"count": len(rows), "newest": rows[0][0] if rows else None, "fetched": _utc(now_et)}
    if not series:
        return lines + ["WARN news: no symbol could be read; nothing written, the stored headlines are unchanged"]
    store.put_us_source("news", series, {"v": 1, "source": "alpaca-news", "asof": _utc(now_et), "symbols": symbols}, kind="n")
    return lines + [f"ok   news: {len(series)} of {len(D.ALPACA_SYMBOLS)} symbols, {sum(len(r) for r in series.values())} headlines"]


def ingest_filings(store, session, user_agent, now_et, sleep=time.sleep, waits=S.RETRY_WAITS):
    """The latest 8-K, 10-Q and 10-K entries of the five companies, from SEC. Optional like the news; the ETFs file none of these."""
    symbols, series, lines = dict((store.get_us_meta("edgar") or {}).get("symbols", {})), {}, []
    for i, (sym, cik) in enumerate(D.EDGAR_CIKS.items()):
        if i:
            sleep(0.3)                                   # SEC allows 10 requests a second; this stays far below
        try:
            rows = D.parse_filings(S.fetch_submissions(session, user_agent, cik, sleep, waits), sym, cik)
        except (S.UsFetchError, D.UsDataError) as e:
            lines.append(f"WARN {e} ({sym}); keeping the previous filings")
            continue
        series[sym] = rows
        symbols[sym] = {"count": len(rows), "newest": rows[0][0], "fetched": _utc(now_et)}
    if not series:
        return lines + ["WARN filings: no company could be read; nothing written, the stored filings are unchanged"]
    store.put_us_source("edgar", series, {"v": 1, "source": "sec-edgar", "asof": _utc(now_et), "symbols": symbols}, kind="f")
    return lines + [f"ok   filings: {len(series)} of {len(D.EDGAR_CIKS)} companies, {sum(len(r) for r in series.values())} entries"]


def ingest_extras(store, session, headers, sec_ua="", now=None, sleep=time.sleep, waits=S.RETRY_WAITS):
    """News and filings: report lines only, never an error."""
    now_et = now or datetime.now(D.ET)
    lines = ingest_news(store, session, headers, now_et, sleep, waits)
    if sec_ua:
        return lines + ingest_filings(store, session, sec_ua, now_et, sleep, waits)
    return lines + ["WARN edgar: SEC_USER_AGENT is not set; filings skipped"]


def extras_notes(store, now=None, max_age_days=3):
    """Read-only notes for --verify. News and filings are optional, so these are never problems."""
    now_et, lines = now or datetime.now(D.ET), []
    for source, label in (("news", "headlines"), ("edgar", "filings")):
        meta = store.get_us_meta(source)
        if not meta:
            lines.append(f"note {label} are not stored")
            continue
        age = (now_et.astimezone(timezone.utc) - datetime.fromisoformat(meta["asof"])).days
        if age > max_age_days:
            lines.append(f"note {label} were last refreshed {age} days ago ({meta['asof'][:10]})")
    return lines


def extras_report(store):
    lines = []
    for source, kind, label in (("news", "n", "headlines"), ("edgar", "f", "filings")):
        meta = store.get_us_meta(source)
        if not meta:
            lines.append(f"{label}: nothing stored")
            continue
        lines.append(f"{label}: refreshed {meta['asof']}")
        total = 0
        for sym, info in sorted(meta["symbols"].items()):
            size = store.us_series_bytes(sym, kind)
            total += size
            lines.append(f"  {sym}: {info['count']} stored, newest {info['newest'] or '-'} ({size / 1000:.1f} KB)")
        lines.append(f"  stored size: {total / 1000:.1f} KB (compressed)")
    return lines


def verify_us(store, now=None):
    """(report lines, ok). Red when the primary data is missing, stale, short, ends on different days or has a hole. Index data
    (Yahoo) is optional: missing or behind it is only a note."""
    now_et = now or datetime.now(D.ET)
    meta = store.get_us_meta("alpaca")
    if not meta:
        return ["PROBLEM no US price data is stored (alpaca)"], False
    latest, problems = meta["latest_day"], []
    age = (now_et.date() - Date.fromisoformat(latest)).days
    if age > D.STALE_AFTER_DAYS:
        problems.append(f"the newest stored day {latest} is {age} days old (more than {D.STALE_AFTER_DAYS})")
    for sym in D.ALPACA_SYMBOLS:
        rows = store.get_us_series(sym)
        if len(rows) < D.MIN_ROWS:
            problems.append(f"{sym}: only {len(rows)} bars stored (at least {D.MIN_ROWS} expected)")
        elif rows[-1][0] != latest:
            problems.append(f"{sym}: newest stored bar {rows[-1][0]} differs from {latest}")
    days = [r[0] for r in store.get_us_series(D.ANCHOR)]
    for a, b in zip(days, days[1:]):
        gap = (Date.fromisoformat(b) - Date.fromisoformat(a)).days
        if gap > D.MAX_GAP_DAYS:
            problems.append(f"{D.ANCHOR} has no bar between {a} and {b} ({gap} days)")
    lines = [f"alpaca: newest day {latest}, {len(days)} {D.ANCHOR} bars from {days[0] if days else '-'}, refreshed {meta['asof']}"]
    ymeta = store.get_us_meta("yahoo")
    if not ymeta:
        lines.append("note index levels (yahoo) are not stored")
    elif ymeta["latest_day"] < latest:
        lines.append(f"note index levels end on {ymeta['latest_day']}, behind the stocks' {latest}")
    if problems:
        return lines + [f"PROBLEM {p}" for p in problems], False
    return lines + ["ok   the stored US prices are fresh, complete and agree on the newest day"], True


def us_report(store):
    lines = []
    for source in ("alpaca", "yahoo"):
        meta = store.get_us_meta(source)
        if not meta:
            lines.append(f"{source}: nothing stored")
            continue
        lines.append(f"{source}: refreshed {meta['asof']}, newest day {meta['latest_day']}")
        total = 0
        for sym, info in sorted(meta["symbols"].items()):
            size = store.us_series_bytes(sym)
            total += size
            lines.append(f"  {sym}: {info['rows']} bars {info['first']} .. {info['last']} ({size / 1000:.1f} KB)")
        lines.append(f"  stored size: {total / 1000:.1f} KB (compressed)")
        closes = [f"{sym} {store.get_us_series(sym)[-1][4]:,.2f}" for sym in sorted(meta["symbols"])]
        lines.append(f"  latest closes ({meta['latest_day']}): " + ", ".join(closes))
        for sym, items in sorted((meta.get("splits") or {}).items()):
            lines.append(f"  splits {sym}: " + ", ".join(f"{d} {n:g}-for-{o:g}" for d, n, o in items))
        if source == "yahoo":
            lines += _index_day_lines(store, meta)
    return lines


def _index_day_lines(store, meta):
    """Do the indices have the same trading days as SPY? (^VIX had 277 rows against 274 on the first real run.) Compared only
    inside each index's own span, so a window that starts a day earlier or later is not a difference."""
    spy = {r[0] for r in store.get_us_series(D.ANCHOR)}
    out = []
    for sym, info in sorted(meta["symbols"].items()):
        mine = {r[0] for r in store.get_us_series(sym)}
        inside = {d for d in spy if info["first"] <= d <= info["last"]}
        extra, missing = sorted(mine - spy), sorted(inside - mine)
        if extra:
            out.append(f"  {sym}: {len(extra)} day(s) with no {D.ANCHOR} bar: " + ", ".join(extra[:10]))
        if missing:
            out.append(f"  {sym}: {len(missing)} {D.ANCHOR} day(s) with no index row: " + ", ".join(missing[:10]))
        if not extra and not missing:
            out.append(f"  {sym}: same trading days as {D.ANCHOR}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Store daily US end-of-day prices for the fixed watchlist.")
    ap.add_argument("--check", action="store_true", help="read-only report on what is stored")
    ap.add_argument("--verify", action="store_true", help="read-only: exit 1 if the stored US data is stale or inconsistent")
    a = ap.parse_args(argv)
    from briany.ingest import connect, memory_report
    client, store, settings = connect()
    mem = memory_report(client, settings.redis_max_memory_mb)
    if mem:
        used, limit = mem
        print(f"redis memory: {used / 1e6:.1f} MB used" + (f" of {limit / 1e6:.1f} MB" if limit else " (no limit reported)"))
    if a.verify:
        lines, ok = verify_us(store)
        print("\n".join(lines + extras_notes(store)))
        sys.exit(0 if ok else 1)
    if a.check:
        print("\n".join(us_report(store) + extras_report(store)))
        return
    key, secret = os.environ.get("ALPACA_KEY_ID", "").strip(), os.environ.get("ALPACA_SECRET_KEY", "").strip()
    if not key or not secret:
        sys.exit("ALPACA_KEY_ID and ALPACA_SECRET_KEY must be set (GitHub Actions secrets)")
    if mem and mem[1] and mem[0] > 0.9 * mem[1]:
        sys.exit("Redis is more than 90% full; refusing to write. Free space first.")
    import requests
    session, headers = requests.Session(), S.alpaca_headers(key, secret)
    lines, errors = ingest_us(store, session, headers, get=S.curl_get)
    lines += ingest_extras(store, session, headers, " ".join(os.environ.get("SEC_USER_AGENT", "").split()), sleep=time.sleep)
    print("\n".join(lines))
    print("\n".join(us_report(store) + extras_report(store)))
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
