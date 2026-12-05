#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""us-samples: capture tool for the US-markets feature (capture only, no bot code).

Probes each candidate source from wherever it runs (intended: a GitHub runner) and
writes one JSON report: status, latency, rows, dates, rate-limit headers, errors.

Arms: Alpaca market data (free Basic plan, paper keys), Yahoo (three client styles),
SEC EDGAR. Endpoints marked UNVERIFIED are guesses; a non-200 there is a finding.

Secrets come from the environment only: ALPACA_KEY_ID, ALPACA_SECRET_KEY,
SEC_USER_AGENT. Request headers are never recorded, response headers are
whitelisted, and the finished report is scanned for the secret values before it is
written; if one is found nothing is written.

Usage: python scripts/us_samples.py --out us-samples.json --tag sat-halfday
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ALPACA_DATA = "https://data.alpaca.markets"
ALPACA_SYMBOLS = ["SPY", "QQQ", "DIA", "IWM", "AAPL", "MSFT", "NVDA", "JPM", "KO"]
YAHOO_INDICES = ["^GSPC", "^IXIC", "^DJI", "^VIX"]
YAHOO_SYMBOLS = ALPACA_SYMBOLS + YAHOO_INDICES
SPLIT_SYMBOL, SPLIT_START, SPLIT_END = "NVDA", "2024-05-28", "2024-06-14"
SECRET_ENV_NAMES = ("ALPACA_KEY_ID", "ALPACA_SECRET_KEY", "SEC_USER_AGENT")

YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=1mo&interval=1d"
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
SEC_TICKERS = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS = "https://data.sec.gov/submissions/CIK0000320193.json"  # Apple
SEC_TICKERS_MF = "https://www.sec.gov/files/company_tickers_mf.json"       # UNVERIFIED path: the funds and ETFs list
EDGAR_STOCKS = ("AAPL", "MSFT", "NVDA", "JPM", "KO")                         # single companies: they file 8-K, 10-Q and 10-K
EDGAR_ETFS = ("SPY", "QQQ", "DIA", "IWM")                                    # funds: not expected in company_tickers.json


# ---------------------------------------------------------------- safety helpers

def safe_headers(headers: dict) -> dict:
    """Keep only rate-limit and harmless metadata headers (whitelist, lower-case keys)."""
    keep = {}
    for name, value in headers.items():
        low = str(name).lower()
        if low in ("content-type", "date", "server", "retry-after") or low.startswith(
            ("x-ratelimit", "ratelimit")
        ):
            keep[low] = str(value)
    return keep


def _secret_forms(value: str) -> set:
    """Ways a secret can show up in a report: as-is, JSON-escaped, repr-escaped,
    whitespace-collapsed, and (multi-line secrets) each substantial line alone."""
    bases = {value, " ".join(value.split())}
    bases.update(ln.strip() for ln in value.splitlines() if len(ln.strip()) >= 6)
    forms = set()
    for base in bases:
        if not base:
            continue
        forms.add(base)
        forms.add(json.dumps(base, ensure_ascii=False)[1:-1])
        forms.add(repr(base)[1:-1])
        forms.add(json.dumps(repr(base)[1:-1], ensure_ascii=False)[1:-1])
    return forms


def leak_check(text: str, secrets: dict) -> list:
    """Names of secrets (non-blank values) that appear in text in any common form."""
    return [name for name, value in secrets.items()
            if value and value.strip() and any(f in text for f in _secret_forms(value))]


def normalize_user_agent(ua: str) -> str:
    """A header value must be one line: collapse any whitespace, newlines included."""
    return " ".join(ua.split())


def write_report(report: dict, secrets: dict, out_path) -> tuple:
    """Write the report unless it contains a secret. Returns (written, leaked_names)."""
    text = json.dumps(report, indent=2, ensure_ascii=False)
    leaked = leak_check(text, secrets)
    if leaked:
        return False, leaked
    Path(out_path).write_text(text + "\n", encoding="utf-8")
    return True, []


# ---------------------------------------------------------------- http

def fetch(url, headers=None, timeout=25, opener=urllib.request.urlopen):
    """One GET. Returns (record, body_bytes). Never raises."""
    req = urllib.request.Request(url, headers=headers or {})
    rec = {"url": url, "status": None, "latency_ms": None, "bytes": 0,
           "headers": {}, "error": None}
    body = b""
    started = time.monotonic()
    try:
        with opener(req, timeout=timeout) as resp:
            rec["status"] = resp.status
            rec["headers"] = safe_headers(dict(resp.headers.items()))
            body = resp.read()
    except urllib.error.HTTPError as exc:
        rec["status"] = exc.code
        rec["error"] = "HTTP %d" % exc.code
        if exc.headers:
            rec["headers"] = safe_headers(dict(exc.headers.items()))
        body = exc.read() or b""
    except Exception as exc:  # network, TLS, timeout: record, do not crash
        rec["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
    rec["latency_ms"] = round((time.monotonic() - started) * 1000)
    rec["bytes"] = len(body)
    return rec, body


def parse_json(body: bytes):
    try:
        return json.loads(body.decode("utf-8"))
    except Exception:
        return None


def finish(rec: dict, body: bytes, summarize) -> dict:
    """Attach a summary (status 200 and JSON) or a short body snippet (anything else)."""
    obj = parse_json(body)
    if rec.get("status") == 200 and obj is not None:
        try:
            rec["summary"] = summarize(obj)
        except Exception as exc:
            rec["summary_error"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
    elif body:
        rec["body_snippet"] = body[:300].decode("utf-8", "replace")
    return rec


def run_probe(name, url, headers, summarize, opener=urllib.request.urlopen) -> dict:
    rec, body = fetch(url, headers, opener=opener)
    rec["name"] = name
    return finish(rec, body, summarize)


# ---------------------------------------------------------------- summarizers

def summarize_alpaca_bars(obj: dict) -> dict:
    """Works for /v2/stocks/bars (lists) and /bars/latest (one dict per symbol)."""
    bars = obj.get("bars") or {}
    if isinstance(bars, list):
        bars = {obj.get("symbol", "?"): bars}
    per, total = {}, 0
    for sym, rows in bars.items():
        rows = rows if isinstance(rows, list) else [rows]
        total += len(rows)
        last = rows[-1] if rows else {}
        per[sym] = {
            "rows": len(rows),
            "first_t": rows[0].get("t") if rows else None,
            "last_t": last.get("t"),
            "first_close": rows[0].get("c") if rows else None,
            "last_close": last.get("c"),
            "last_volume": last.get("v"),
            "last_dates": [str(r.get("t"))[:10] for r in rows[-6:]],
        }
        if len(rows) <= 16:  # short windows (split test): keep every close
            per[sym]["closes"] = [r.get("c") for r in rows]
    return {"rows": total, "symbols": len(bars), "per_symbol": per,
            "has_next_page": bool(obj.get("next_page_token"))}


def summarize_alpaca_news(obj: dict) -> dict:
    items = obj.get("news") or []
    stamps = [n.get("created_at") for n in items if n.get("created_at")]
    content = [len(str(n.get("content") or "")) for n in items]
    return {"rows": len(items),
            "keys": sorted(items[0].keys()) if items else [],
            "oldest": min(stamps) if stamps else None,
            "newest": max(stamps) if stamps else None,
            "sources": dict(collections.Counter(str(n.get("source")) for n in items).most_common(5)),
            "multi_symbol_items": sum(1 for n in items if len(n.get("symbols") or []) > 1),
            "empty_summary": sum(1 for n in items if not n.get("summary")),
            "avg_content_chars": round(sum(content) / len(content)) if content else 0,
            "has_next_page": bool(obj.get("next_page_token")),
            "sample": [{"created_at": n.get("created_at"), "source": n.get("source"),
                        "headline": str(n.get("headline", ""))[:120]} for n in items[:3]]}


def summarize_generic(obj) -> dict:
    """Shape only: top-level keys and list/dict sizes (for UNVERIFIED endpoints)."""
    if not isinstance(obj, dict):
        return {"type": type(obj).__name__}
    shape = {}
    for key, value in obj.items():
        shape[key] = len(value) if isinstance(value, (list, dict)) else type(value).__name__
    return {"shape": shape, "preview": json.dumps(obj, ensure_ascii=False)[:1500]}


def summarize_assets(obj, want=("SPY", "QQQ", "DIA", "IWM", "AAPL", "MSFT", "NVDA", "JPM", "KO")) -> dict:
    items = obj if isinstance(obj, list) else []
    by_exchange = {}
    for a in items:
        by_exchange[a.get("exchange")] = by_exchange.get(a.get("exchange"), 0) + 1
    samples = {a.get("symbol"): {k: a.get(k) for k in ("name", "exchange", "tradable", "status", "class")}
               for a in items if a.get("symbol") in want}
    return {"rows": len(items), "tradable": sum(1 for a in items if a.get("tradable")),
            "by_exchange": by_exchange, "samples": samples,
            "keys": sorted(items[0].keys()) if items else []}


def summarize_yahoo_chart(obj: dict) -> dict:
    chart = (obj or {}).get("chart") or {}
    err = chart.get("error")
    result = chart.get("result") or []
    if err or not result:
        err = err or {}
        return {"rows": 0, "error_code": err.get("code"),
                "error_description": str(err.get("description") or "")[:200]}
    res = result[0]
    meta = res.get("meta") or {}
    stamps = res.get("timestamp") or []
    ind = res.get("indicators") or {}
    closes = ((ind.get("quote") or [{}])[0]).get("close") or []
    adj = ((ind.get("adjclose") or [{}])[0]).get("adjclose") or []
    offset = meta.get("gmtoffset") or 0
    dates = [datetime.fromtimestamp(t + offset, tz=timezone.utc).strftime("%Y-%m-%d")
             for t in stamps]
    return {"rows": len(stamps),
            "first_date": dates[0] if dates else None,
            "last_date": dates[-1] if dates else None,
            "last_dates": dates[-6:],
            "last_close": closes[-1] if closes else None,
            "last_adjclose": adj[-1] if adj else None,
            "has_adjclose": bool(adj),
            "currency": meta.get("currency"),
            "exchange_timezone": meta.get("exchangeTimezoneName"),
            "regular_market_time": meta.get("regularMarketTime")}


def summarize_company_tickers(obj, want: str = "AAPL") -> dict:
    entries = list(obj.values()) if isinstance(obj, dict) else []
    hit = next((e for e in entries if isinstance(e, dict) and e.get("ticker") == want), None)
    return {"rows": len(entries), "sample": hit}


def _at(seq, i):
    return seq[i] if i < len(seq) else None


def summarize_submissions(obj: dict, limit: int = 5) -> dict:
    recent = ((obj or {}).get("filings") or {}).get("recent") or {}
    forms = recent.get("form") or []
    cols = {"filing_date": recent.get("filingDate") or [], "accession": recent.get("accessionNumber") or [],
            "report_date": recent.get("reportDate") or [], "items": recent.get("items") or [],
            "primary_document": recent.get("primaryDocument") or [], "description": recent.get("primaryDocDescription") or []}
    keep = []
    for i, form in enumerate(forms):
        if form in ("8-K", "10-Q", "10-K"):
            keep.append({"form": form, **{k: _at(v, i) for k, v in cols.items()}})
            if len(keep) == limit:
                break
    return {"name": (obj or {}).get("name"), "cik": (obj or {}).get("cik"), "tickers": (obj or {}).get("tickers"),
            "exchanges": (obj or {}).get("exchanges"), "recent_rows": len(forms), "recent_keys": sorted(recent.keys()),
            "latest_filings": keep}


def summarize_ticker_lookup(obj, symbols) -> dict:
    """Which of these tickers are in SEC's company_tickers.json, with their CIK and title."""
    entries = list(obj.values()) if isinstance(obj, dict) else []
    by_ticker = {e.get("ticker"): e for e in entries if isinstance(e, dict)}
    found = {s: {"cik": by_ticker[s].get("cik_str"), "title": by_ticker[s].get("title")} for s in symbols if s in by_ticker}
    return {"found": found, "missing": [s for s in symbols if s not in by_ticker]}


def summarize_mf_tickers(obj, want=EDGAR_ETFS) -> dict:
    fields, data = (obj or {}).get("fields") or [], (obj or {}).get("data") or []
    idx = fields.index("symbol") if "symbol" in fields else None
    found = {} if idx is None else {row[idx]: dict(zip(fields, row)) for row in data if len(row) > idx and row[idx] in want}
    return {"rows": len(data), "fields": fields, "found": found, "missing": [s for s in want if s not in found]}


def filing_document_url(cik, accession: str, document: str) -> str:
    """Where EDGAR serves a filing's main document: the CIK without leading zeros, the accession number without hyphens."""
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}"


# ---------------------------------------------------------------- alpaca arm

def bars_url(symbols, start, end=None, adjustment="raw", feed="iex", limit=None) -> str:
    query = {"symbols": ",".join(symbols), "timeframe": "1Day", "start": start,
             "adjustment": adjustment, "feed": feed, "sort": "asc"}
    if end:
        query["end"] = end
    if limit:
        query["limit"] = str(limit)
    return ALPACA_DATA + "/v2/stocks/bars?" + urllib.parse.urlencode(query)


def alpaca_probes(env, now, opener=urllib.request.urlopen, sleep=time.sleep, pause=0.4):
    key, secret = env.get("ALPACA_KEY_ID", ""), env.get("ALPACA_SECRET_KEY", "")
    missing = [n for n, v in (("ALPACA_KEY_ID", key), ("ALPACA_SECRET_KEY", secret)) if not v]
    if missing:
        return [{"name": "alpaca", "skipped": "missing env: " + ", ".join(missing)}]
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret,
               "Accept": "application/json"}
    recent_start = (now - timedelta(days=40)).strftime("%Y-%m-%d")
    sip_end = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sym = ALPACA_SYMBOLS
    latest = lambda feed: ALPACA_DATA + "/v2/stocks/bars/latest?" + urllib.parse.urlencode(
        {"symbols": ",".join(sym), "feed": feed})
    plan = [
        ("alpaca_bars_multi_raw_iex", bars_url(sym, recent_start), summarize_alpaca_bars),
        ("alpaca_bars_multi_split_iex", bars_url(sym, recent_start, adjustment="split"), summarize_alpaca_bars),
        ("alpaca_bars_multi_all_iex", bars_url(sym, recent_start, adjustment="all"), summarize_alpaca_bars),
        ("alpaca_bars_one_symbol_iex", bars_url(["AAPL"], recent_start), summarize_alpaca_bars),
        ("alpaca_bars_multi_limit5_iex", bars_url(sym, recent_start, limit=5), summarize_alpaca_bars),
        ("alpaca_bars_multi_sip_default_end", bars_url(sym, recent_start, feed="sip"), summarize_alpaca_bars),
        ("alpaca_bars_multi_sip_end_minus_20min", bars_url(sym, recent_start, end=sip_end, feed="sip"), summarize_alpaca_bars),
        ("alpaca_split_nvda_raw_sip", bars_url([SPLIT_SYMBOL], SPLIT_START, SPLIT_END, "raw", "sip"), summarize_alpaca_bars),
        ("alpaca_split_nvda_split_sip", bars_url([SPLIT_SYMBOL], SPLIT_START, SPLIT_END, "split", "sip"), summarize_alpaca_bars),
        ("alpaca_split_nvda_all_sip", bars_url([SPLIT_SYMBOL], SPLIT_START, SPLIT_END, "all", "sip"), summarize_alpaca_bars),
        ("alpaca_split_nvda_raw_iex", bars_url([SPLIT_SYMBOL], SPLIT_START, SPLIT_END, "raw", "iex"), summarize_alpaca_bars),
        ("alpaca_latest_bars_iex", latest("iex"), summarize_alpaca_bars),
        ("alpaca_latest_bars_sip", latest("sip"), summarize_alpaca_bars),
        # UNVERIFIED endpoints: a non-200 is a finding, not a bug.
        ("alpaca_news_aapl_UNVERIFIED", ALPACA_DATA + "/v1beta1/news?symbols=AAPL&limit=3", summarize_alpaca_news),
        ("alpaca_news_aapl_limit50_UNVERIFIED", ALPACA_DATA + "/v1beta1/news?symbols=AAPL&limit=50", summarize_alpaca_news),
        ("alpaca_news_aapl_since_7d_UNVERIFIED", ALPACA_DATA + "/v1beta1/news?" + urllib.parse.urlencode(
            {"symbols": "AAPL", "limit": 50, "sort": "desc", "start": (now - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")}),
         summarize_alpaca_news),
        *[(f"alpaca_news_{s}_limit50_UNVERIFIED", ALPACA_DATA + f"/v1beta1/news?symbols={s}&limit=50", summarize_alpaca_news)
          for s in ALPACA_SYMBOLS if s != "AAPL"],
        ("alpaca_corporate_actions_nvda_UNVERIFIED",
         ALPACA_DATA + "/v1/corporate-actions?" + urllib.parse.urlencode(
             {"symbols": SPLIT_SYMBOL, "types": "forward_split",
              "start": "2024-01-01", "end": "2024-12-31"}), summarize_generic),
        # UNVERIFIED: trading-API host with the same paper keys; the US name/ticker list.
        ("alpaca_assets_paper_UNVERIFIED",
         "https://paper-api.alpaca.markets/v2/assets?status=active&asset_class=us_equity",
         summarize_assets),
    ]
    out = []
    for name, url, summarize in plan:
        out.append(run_probe(name, url, headers, summarize, opener=opener))
        sleep(pause)
    return out


# ---------------------------------------------------------------- yahoo arm

def _yahoo_url(sym: str) -> str:
    return YAHOO_CHART.format(sym=urllib.parse.quote(sym, safe=""))


def yahoo_plain(sym, opener=urllib.request.urlopen) -> dict:
    return run_probe("yahoo_plain:" + sym, _yahoo_url(sym),
                     {"User-Agent": BROWSER_UA, "Accept": "application/json"},
                     summarize_yahoo_chart, opener=opener)


def yahoo_curl_cffi(sym) -> dict:
    name = "yahoo_curl_cffi:" + sym
    try:
        from curl_cffi import requests as cr
    except ImportError:
        return {"name": name, "skipped": "curl_cffi not installed"}
    url = _yahoo_url(sym)
    rec = {"name": name, "url": url, "status": None, "latency_ms": None,
           "bytes": 0, "headers": {}, "error": None}
    started = time.monotonic()
    body = b""
    try:
        resp = cr.get(url, impersonate="chrome", timeout=25)
        rec["status"] = resp.status_code
        rec["headers"] = safe_headers(dict(resp.headers))
        body = resp.content
    except Exception as exc:
        rec["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
    rec["latency_ms"] = round((time.monotonic() - started) * 1000)
    rec["bytes"] = len(body)
    return finish(rec, body, summarize_yahoo_chart)


def yahoo_yfinance(sym) -> dict:
    name = "yahoo_yfinance:" + sym
    try:
        import yfinance as yf
    except ImportError:
        return {"name": name, "skipped": "yfinance not installed"}
    rec = {"name": name, "status": None, "latency_ms": None, "error": None}
    started = time.monotonic()
    try:
        df = yf.Ticker(sym).history(period="1mo", interval="1d", auto_adjust=False)
        n = int(len(df))
        rec["status"] = "ok" if n else "empty"
        rec["summary"] = {
            "rows": n,
            "last_date": str(df.index[-1].date()) if n else None,
            "last_close": float(df["Close"].iloc[-1]) if n else None,
            "columns": [str(c) for c in df.columns],
            "yfinance_version": getattr(yf, "__version__", None)}
    except Exception as exc:
        rec["error"] = "%s: %s" % (type(exc).__name__, str(exc)[:200])
    rec["latency_ms"] = round((time.monotonic() - started) * 1000)
    return rec


def _worked(rec: dict) -> bool:
    return rec.get("status") in (200, "ok") and (rec.get("summary") or {}).get("rows", 0) > 0


def yahoo_probes(sleep=time.sleep, methods=None, tries=3, gap=3.0, sweep_gap=1.0):
    methods = methods or [("plain", yahoo_plain), ("yfinance", yahoo_yfinance),
                          ("curl_cffi", yahoo_curl_cffi)]
    out, winner = [], None
    for label, func in methods:
        for attempt in range(1, tries + 1):
            rec = func("AAPL")
            rec["try"] = attempt
            out.append(rec)
            if winner is None and _worked(rec):
                winner = (label, func)
            sleep(gap)
    if winner is None:
        out.append({"name": "yahoo_sweep", "skipped": "no client succeeded on AAPL"})
        return out
    label, func = winner
    for sym in YAHOO_SYMBOLS:
        rec = func(sym)
        rec["sweep_client"] = label
        out.append(rec)
        sleep(sweep_gap)
    return out


# ---------------------------------------------------------------- edgar arm

def edgar_probes(env, opener=urllib.request.urlopen, sleep=time.sleep, pause=0.2):
    ua = normalize_user_agent(env.get("SEC_USER_AGENT", ""))
    if not ua:
        return [{"name": "edgar", "skipped": "missing env: SEC_USER_AGENT"}]
    headers = {"User-Agent": ua, "Accept": "application/json"}
    rec, body = fetch(SEC_TICKERS, headers, opener=opener)
    rec["name"] = "edgar_company_tickers"
    finish(rec, body, summarize_company_tickers)
    parsed = parse_json(body) if rec.get("status") == 200 else None
    if "summary" in rec and isinstance(parsed, dict):
        rec["summary"].update(summarize_ticker_lookup(parsed, EDGAR_STOCKS + EDGAR_ETFS))
    out = [rec]
    sleep(pause)
    out.append(run_probe("edgar_company_tickers_mf_UNVERIFIED", SEC_TICKERS_MF, headers, summarize_mf_tickers, opener=opener))
    sleep(pause)
    found = (rec.get("summary") or {}).get("found", {})
    first_document = None
    for sym in EDGAR_STOCKS:
        if sym not in found:
            out.append({"name": f"edgar_submissions_{sym}", "skipped": f"{sym} is not in company_tickers.json"})
            continue
        url = f"https://data.sec.gov/submissions/CIK{int(found[sym]['cik']):010d}.json"
        r = run_probe(f"edgar_submissions_{sym}", url, headers, summarize_submissions, opener=opener)
        out.append(r)
        sleep(pause)
        if first_document is None and r.get("summary"):
            for f in r["summary"]["latest_filings"]:
                if f.get("primary_document") and f.get("accession"):
                    first_document = (found[sym]["cik"], f)
                    break
    if first_document:
        cik, f = first_document
        url = filing_document_url(cik, f["accession"], f["primary_document"])
        # UNVERIFIED: does the constructed address serve the document? Only the first kilobyte is asked for.
        out.append(run_probe("edgar_filing_document_check_UNVERIFIED", url, {"User-Agent": ua, "Range": "bytes=0-1023"},
                             summarize_generic, opener=opener))
    else:
        out.append({"name": "edgar_filing_document_check_UNVERIFIED", "skipped": "no filing with a primary document was found"})
    return out


# ---------------------------------------------------------------- driver

def collect(env, now, tag="", opener=urllib.request.urlopen, sleep=time.sleep) -> dict:
    probes = []
    probes += alpaca_probes(env, now, opener=opener, sleep=sleep)
    probes += yahoo_probes(sleep=sleep)
    probes += edgar_probes(env, opener=opener, sleep=sleep)
    return {"tool": "us-samples", "version": 1, "tag": tag,
            "captured_at_utc": now.isoformat(timespec="seconds"),
            "python": sys.version.split()[0],
            "runner_os": env.get("RUNNER_OS"), "github_run_id": env.get("GITHUB_RUN_ID"),
            "probes": probes}


def summary_lines(report: dict) -> list:
    lines = []
    for p in report["probes"]:
        if p.get("skipped"):
            lines.append("%-46s SKIPPED  %s" % (p["name"], p["skipped"]))
            continue
        s = p.get("summary") or {}
        last = s.get("last_date") or ""
        lines.append("%-46s %-7s %6sms rows=%-4s %s %s" % (
            p["name"], p.get("status"), p.get("latency_ms"), s.get("rows", "-"), last,
            p.get("error") or ""))
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="US-markets source capture")
    ap.add_argument("--out", default="us-samples.json")
    ap.add_argument("--tag", default="")
    args = ap.parse_args(argv)
    env = dict(os.environ)
    report = collect(env, datetime.now(timezone.utc), tag=args.tag)
    secrets = {n: env.get(n, "") for n in SECRET_ENV_NAMES}
    written, leaked = write_report(report, secrets, args.out)
    if not written:
        print("REFUSED: report contained secret(s) %s; nothing written." % ", ".join(leaked))
        return 2
    print("\n".join(summary_lines(report)))
    print("wrote", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
