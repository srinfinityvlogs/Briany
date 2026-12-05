# SPDX-License-Identifier: Apache-2.0
"""Builders for the US-data tests: Alpaca- and Yahoo-shaped payloads from simple numbers, and fake HTTP.

Prices are whole numbers so every expectation can be written by hand: the bar of the i-th weekday since Monday 2025-12-01
(i = 0, 1, 2, ...) closes at 100.0 + i, opens 0.5 lower, highs 1 above, lows 1 below, and trades 1000 + i shares. So a bar's price
depends on its date, and two payloads that overlap agree on the days they share. Friday 2026-11-27 is i = 259 (52 whole weeks, 260
weekdays). The shapes are those the capture runs of 28 and 29 Nov 2026 showed.
"""
from datetime import date, datetime, timedelta, timezone

from briany import us_data as D


BASE_DAY = "2025-12-01"


def weekdays(last_day, n):
    out, d = [], date.fromisoformat(last_day)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return out[::-1]


def days_between(first_day, last_day):
    """(index since BASE_DAY, ISO date) for every weekday from first_day to last_day inclusive."""
    base, d, out = date.fromisoformat(BASE_DAY), date.fromisoformat(first_day), []
    while d <= date.fromisoformat(last_day):
        if d.weekday() < 5:
            out.append((sum(1 for k in range((d - base).days) if (base + timedelta(days=k)).weekday() < 5), d.isoformat()))
        d += timedelta(days=1)
    return out


def alpaca_bar(day, i):
    c = 100.0 + i
    return {"t": f"{day}T05:00:00Z", "o": c - 0.5, "h": c + 1, "l": c - 1, "c": c, "v": 1000 + i, "n": 10, "vw": c}


def alpaca_payload(symbols=D.ALPACA_SYMBOLS, last_day="2026-11-27", first_day=BASE_DAY, token=None):
    days = days_between(first_day, last_day)
    return {"bars": {s: [alpaca_bar(d, i) for i, d in days] for s in symbols}, "next_page_token": token}


def shift(payload, symbol, delta):
    """Add delta to every price of one symbol (a re-adjusted history)."""
    for b in payload["bars"][symbol]:
        for k in ("o", "h", "l", "c"):
            b[k] += delta
    return payload


def splits_payload(*records):
    return {"corporate_actions": {"forward_splits": list(records)}, "next_page_token": None}


# a synthetic record shaped like the real NVDA one captured on 29 Nov 2026 (the symbol and date here are made up)
AAPL_SPLIT = {"symbol": "AAPL", "ex_date": "2026-02-02", "new_rate": 4, "old_rate": 1, "record_date": "2026-01-30",
              "process_date": "2026-02-02", "payable_date": "2026-02-02", "due_bill_redemption_date": "2026-02-02",
              "cusip": "000000000", "id": "synthetic"}
# the real one, from the capture of 29 Nov 2026
NVDA_SPLIT = {"cusip": "67066G104", "due_bill_redemption_date": "2024-06-10", "ex_date": "2024-06-10",
              "id": "50199fac-0af8-43ef-9846-eaf64c6d322d", "new_rate": 10, "old_rate": 1, "payable_date": "2024-06-10",
              "process_date": "2024-06-10", "record_date": "2024-06-07", "symbol": "NVDA"}


def yahoo_payload(last_day="2026-11-27", first_day=BASE_DAY, offset=-18000):
    days = days_between(first_day, last_day)
    n = len(days)
    stamps = [int(datetime.fromisoformat(d + "T14:30:00+00:00").timestamp()) for _, d in days]
    closes = [100.0 + i for i, _ in days]
    return {"chart": {"error": None, "result": [{
        "meta": {"gmtoffset": offset, "currency": "USD", "exchangeTimezoneName": "America/New_York"},
        "timestamp": stamps,
        "indicators": {"quote": [{"open": [c - 0.5 for c in closes], "high": [c + 1 for c in closes],
                                  "low": [c - 1 for c in closes], "close": closes,
                                  "volume": [1000 + i for i, _ in days]}]}}]}}


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code, self._body = status, body

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body


class FakeSession:
    """routes: {url fragment: [Resp or Exception, ...]}. Items are used in order; the last one repeats."""

    def __init__(self, routes):
        self.routes = {k: list(v) for k, v in routes.items()}
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params or {}), "headers": dict(headers or {})})
        for fragment, queue in self.routes.items():
            if fragment in url:
                item = queue.pop(0) if len(queue) > 1 else queue[0]
                if isinstance(item, Exception):
                    raise item
                return item
        raise AssertionError(f"no route for {url}")

    def calls_to(self, fragment):
        return [c for c in self.calls if fragment in c["url"]]


class FakeYahoo:
    """charts: {symbol: payload dict, Resp or Exception}; one answer per symbol, repeated."""

    def __init__(self, charts):
        self.charts, self.calls = charts, []

    def __call__(self, url, timeout=25):
        self.calls.append(url)
        for sym, item in self.charts.items():
            if f"/chart/{sym.replace('^', '%5E')}?" in url:
                if isinstance(item, Exception):
                    raise item
                return item if isinstance(item, Resp) else Resp(200, item)
        raise AssertionError(f"no chart for {url}")


def good_session(payload=None, splits=None):
    return FakeSession({"/v2/stocks/bars": [Resp(200, payload or alpaca_payload())],
                        "/v1/corporate-actions": [Resp(200, splits or splits_payload())],
                        "/v1beta1/news": [Resp(200, {"news": [], "next_page_token": None})]})


def good_yahoo(**kw):
    return FakeYahoo({s: yahoo_payload(**kw) for s in D.YAHOO_INDICES})
