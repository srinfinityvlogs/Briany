# SPDX-License-Identifier: Apache-2.0
"""What does NSE's website API refuse, and what does it accept? A probe, so that the next change rests on observation.

  python -m briany.nse_probe [--out nse-probe.json]     on your Mac, and the nse-probe workflow on a GitHub runner

From 3 Dec 2026 NSE answered HTTP 403 to the corporate-actions and the FII/DII and deals feeds from GitHub runners, from Vercel and
from a home connection, though the same code had worked until 2 Dec. So the cause is not only the address. This sends about 20
public GET requests, 1.5 seconds apart, in three variants, and prints one row per request: status, content type, size, the start of
a page that is not JSON, and the NAMES of the cookies the site set (never their values):
  current            exactly what the bot sends today (no cookies)
  site-cookies       first open the NSE home page the way any browser does, keep the cookies the site itself sets, then ask
  site-cookies+page  the same, after also opening the corporate-actions page, which then is the Referer
A control request for an archive file shows whether the network itself is fine. No secrets are read or written. This is ordinary
session handling; it does not hide where a request comes from or imitate a browser's network fingerprint, and it is not extended to do so.
"""
from __future__ import annotations

import argparse
import http.cookiejar
import json
import os
import platform
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from briany.nse import HEADERS

HOME = "https://www.nseindia.com/"
PAGE = "https://www.nseindia.com/companies-listing/corporate-filings-actions"
API = "https://www.nseindia.com/api/"
CONTROL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
VARIANTS = ("current", "site-cookies", "site-cookies+page")
HTML_HEADERS = {"User-Agent": HEADERS["User-Agent"], "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
                "Accept-Language": HEADERS["Accept-Language"]}
HEAD_CHARS = 160


def endpoints(today: date):
    a, b = (today - timedelta(days=14)).strftime("%d-%m-%Y"), today.strftime("%d-%m-%Y")
    return [("corporate_actions", f"corporates-corporateActions?index=equities&from_date={a}&to_date={b}"),
            ("fii_dii", "fiidiiTradeReact"),
            ("large_deals", "snapshot-capital-market-largedeal"),
            ("announcements", f"corporate-announcements?index=equities&symbol=RELIANCE&from_date={a}&to_date={b}")]


def cookie_names(jar) -> list:
    """Only the names: a cookie's value is a session credential and is never recorded."""
    return sorted({c.name for c in jar}) if jar is not None else []


def describe(variant, step, status, headers, body: bytes, started: float, jar=None, error=None) -> dict:
    """One row. A page that is not JSON (or any non-200 answer) keeps its first characters, which is what shows who refused us."""
    ctype = ((headers.get("Content-Type") if headers else "") or "").split(";")[0].strip().lower()
    shape, ok_json = "", False
    try:
        obj = json.loads(body.decode("utf-8"))
        ok_json = True
        shape = type(obj).__name__ + (f"[{len(obj)}]" if isinstance(obj, (list, dict)) else "")
    except (ValueError, UnicodeDecodeError):
        pass
    head = "" if (ok_json and status == 200) else " ".join(body[:600].decode("utf-8", "replace").split())[:HEAD_CHARS]
    return {"variant": variant, "step": step, "status": status, "content_type": ctype, "bytes": len(body), "json": ok_json,
            "shape": shape, "head": head, "cookies": cookie_names(jar), "ms": round((time.monotonic() - started) * 1000),
            "error": error}


def fetch(opener, url, headers, timeout=30):
    """(status, headers, body, error). Never raises; an exception is reduced to its type name (its text can hold a URL or a token)."""
    try:
        with opener.open(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
            return r.status, r.headers, r.read(), None
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read() or b"", None
    except Exception as e:  # noqa: BLE001
        return None, {}, b"", type(e).__name__


def default_opener(jar):
    handlers = [urllib.request.HTTPCookieProcessor(jar)] if jar is not None else []
    return urllib.request.build_opener(*handlers)


def run(today=None, sleep=time.sleep, opener_factory=default_opener, pause=1.5, variants=VARIANTS):
    today = today or datetime.now(ZoneInfo("Asia/Kolkata")).date()
    rows, sent = [], [0]

    def step(opener, variant, name, url, headers, jar):
        if sent[0]:
            sleep(pause)
        sent[0] += 1
        started = time.monotonic()
        status, hdrs, body, error = fetch(opener, url, headers)
        rows.append(describe(variant, name, status, hdrs, body, started, jar, error))

    step(opener_factory(None), "control", "archive_file", CONTROL, HTML_HEADERS, None)
    for variant in variants:
        jar = http.cookiejar.CookieJar() if variant != "current" else None
        opener = opener_factory(jar)
        referer = HOME
        if variant != "current":
            step(opener, variant, "home_page", HOME, HTML_HEADERS, jar)
        if variant == "site-cookies+page":
            step(opener, variant, "filings_page", PAGE, {**HTML_HEADERS, "Referer": HOME}, jar)
            referer = PAGE
        for name, path in endpoints(today):
            step(opener, variant, name, API + path, {**HEADERS, "Referer": referer}, jar)
    return {"tool": "nse-probe", "captured_at_ist": datetime.now(ZoneInfo("Asia/Kolkata")).isoformat(timespec="seconds"),
            "where": "github-runner" if os.environ.get("GITHUB_ACTIONS") else "local", "python": platform.python_version(),
            "rows": rows}


def table(report: dict) -> list:
    lines = [f"{'variant':<18} {'step':<18} {'status':<6} {'content-type':<24} {'bytes':>8}  {'json':<10} cookies / start of a non-JSON answer"]
    for r in report["rows"]:
        tail = ",".join(r["cookies"]) if r["cookies"] else ""
        extra = (f" | {r['head']}" if r["head"] else "") + (f" | error: {r['error']}" if r["error"] else "")
        lines.append(f"{r['variant']:<18} {r['step']:<18} {r['status']!s:<6} {r['content_type'] or '-':<24} {r['bytes']:>8}  "
                     f"{r['shape'] or '-':<10} {tail}{extra}")
    return lines


def main(argv=None):
    ap = argparse.ArgumentParser(description="Probe what NSE's website API accepts (no secrets involved).")
    ap.add_argument("--out", default="nse-probe.json")
    a = ap.parse_args(argv)
    report = run()
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)
    print(f"where: {report['where']}   at: {report['captured_at_ist']}")
    print("\n".join(table(report)))
    print("wrote", a.out)


if __name__ == "__main__":
    main()
