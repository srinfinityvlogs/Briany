# SPDX-License-Identifier: Apache-2.0
"""HTTP for the US data sources. Used only by the ingest job (GitHub runner); the web app never calls these.

Alpaca (free Basic plan, paper keys sent as headers, never in a URL): GET /v2/stocks/bars and /v1/corporate-actions on
data.alpaca.markets. Both answered 200 on 28 and 29 Nov 2026; the bar fields o, h, l and n are the documented ones but the capture
only recorded t, c and v, so the parser fails loudly (and stores nothing) if one is missing.
Yahoo: the v8 chart endpoint through curl_cffi impersonating Chrome (plain HTTP gets 429 from a runner). curl_cffi is imported
only when a chart is fetched, so nothing that needs it is installed on Vercel.
Errors name the status or the exception type and never the exception text (a library message can echo a header or a URL).
"""
from __future__ import annotations

import time
from urllib.parse import quote

ALPACA_DATA = "https://data.alpaca.markets"
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=2y&interval=1d"
RETRY_WAITS = (15, 60)         # seconds before asking again after a 429, a 5xx or a network error
YAHOO_WAITS = (5, 20)
MAX_PAGES = 20
NEWS_PAGES = 3
SEC_SUBMISSIONS = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
PAGE_LIMIT = 10000             # unverified maximum; a next_page_token is followed whatever the limit is
RETRY_STATUS = (429, 500, 502, 503, 504)


class UsFetchError(RuntimeError):
    """A source could not be read; the message is safe to print."""


def alpaca_headers(key: str, secret: str) -> dict:
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret, "Accept": "application/json"}


def _json(label, get, waits, sleep):
    """get() -> response with .status_code and .json(). Retries RETRY_STATUS and network errors after each wait."""
    for attempt in range(len(waits) + 1):
        last = attempt == len(waits)
        try:
            resp = get()
        except ImportError:
            raise                                       # a missing library is not a network problem: do not retry
        except Exception as e:  # noqa: BLE001 - library text can hold secrets; only the type is shown
            if last:
                raise UsFetchError(f"{label}: network error ({type(e).__name__})") from None
            sleep(waits[attempt])
            continue
        status = resp.status_code
        if status in RETRY_STATUS:
            if last:
                raise UsFetchError(f"{label}: HTTP {status} (still refused after {len(waits)} retries)")
            sleep(waits[attempt])
            continue
        if status != 200:
            raise UsFetchError(f"{label}: HTTP {status}")
        try:
            return resp.json()
        except ValueError:
            raise UsFetchError(f"{label}: the response is not JSON") from None
    raise AssertionError("unreachable")


def _pages(label, session, url, params, headers, extract, waits, sleep, max_pages=MAX_PAGES, stop_quietly=False):
    out, token = [], None
    for _ in range(max_pages):
        page = dict(params)
        if token:
            page["page_token"] = token
        body = _json(label, lambda: session.get(url, params=page, headers=headers, timeout=30), waits, sleep)
        out.append(extract(body))
        token = body.get("next_page_token") if isinstance(body, dict) else None
        if not token:
            return out
    if stop_quietly:
        return out
    raise UsFetchError(f"{label}: still more pages after {max_pages}")


def fetch_alpaca_bars(session, headers, symbols, start, sleep=time.sleep, waits=RETRY_WAITS) -> dict:
    """{symbol: [bar dict, ...]} for one start date to now. feed=sip (consolidated close), adjustment=split (not dividends)."""
    params = {"symbols": ",".join(symbols), "timeframe": "1Day", "start": start, "adjustment": "split",
              "feed": "sip", "limit": PAGE_LIMIT, "sort": "asc"}

    def extract(body):
        bars = body.get("bars") if isinstance(body, dict) else None
        if not isinstance(bars, dict):
            raise UsFetchError("alpaca bars: unexpected response shape")
        return bars

    merged: dict = {}
    for bars in _pages("alpaca bars", session, ALPACA_DATA + "/v2/stocks/bars", params, headers, extract, waits, sleep):
        for sym, items in bars.items():
            merged.setdefault(sym, []).extend(items or [])
    return merged


def fetch_alpaca_splits(session, headers, symbols, start, end, sleep=time.sleep, waits=RETRY_WAITS) -> list:
    """Forward-split records [{symbol, ex_date, new_rate, old_rate, ...}] ex-dated from start to end. Reverse splits are not
    requested (the type name is unverified); their effect is still in the adjusted prices."""
    params = {"symbols": ",".join(symbols), "types": "forward_split", "start": start, "end": end}

    def extract(body):
        actions = body.get("corporate_actions") if isinstance(body, dict) else None
        if not isinstance(actions, dict):
            raise UsFetchError("alpaca splits: unexpected response shape")
        return actions.get("forward_splits") or []

    return [a for page in _pages("alpaca splits", session, ALPACA_DATA + "/v1/corporate-actions", params, headers,
                                 extract, waits, sleep) for a in page]


def fetch_alpaca_news(session, headers, symbol, start, sleep=time.sleep, waits=RETRY_WAITS) -> list:
    """News items for one symbol from `start` (UTC, RFC 3339), newest first, at most NEWS_PAGES pages of 50. Newest first, so cutting
    off at the page limit loses only the oldest items, which is not an error."""
    params = {"symbols": symbol, "start": start, "limit": 50, "sort": "desc"}

    def extract(body):
        news = body.get("news") if isinstance(body, dict) else None
        if not isinstance(news, list):
            raise UsFetchError("alpaca news: unexpected response shape")
        return news

    pages = _pages("alpaca news", session, ALPACA_DATA + "/v1beta1/news", params, headers, extract, waits, sleep,
                   max_pages=NEWS_PAGES, stop_quietly=True)
    return [n for page in pages for n in page]


def fetch_submissions(session, user_agent, cik, sleep=time.sleep, waits=RETRY_WAITS) -> dict:
    """SEC's submissions JSON for one CIK. SEC asks every automated request to identify itself in the User-Agent."""
    body = _json("sec submissions", lambda: session.get(SEC_SUBMISSIONS.format(cik=int(cik)), timeout=60,
                                                       headers={"User-Agent": user_agent, "Accept": "application/json"}), waits, sleep)
    if not isinstance(body, dict):
        raise UsFetchError("sec submissions: unexpected response shape")
    return body


def curl_get(url, timeout=25):
    """One Yahoo request the way a browser makes it. Raises ImportError if curl_cffi is not installed."""
    from curl_cffi import requests as cr
    return cr.get(url, impersonate="chrome", timeout=timeout)


def fetch_yahoo_chart(symbol, get=curl_get, sleep=time.sleep, waits=YAHOO_WAITS):
    url = YAHOO_CHART.format(sym=quote(symbol, safe=""))
    return _json(f"yahoo {symbol}", lambda: get(url), waits, sleep)
