# SPDX-License-Identifier: Apache-2.0
"""A small US store for the answer tests, built around the real closes of 3 and 4 Dec 2026 from the ingest log of 5 Dec 2026.

Every weekday from 2025-10-31 to 2026-12-04 is a trading day except 2026-11-26 (Thanksgiving). A stock or ETF closes at 100.00 on any
day not listed in KEY, with high = close + 1, low = close - 1 and volume 1000. ^VIX has an extra row on 2026-11-26, as the real one had.
"""
from datetime import date, datetime, timedelta

from briany import us_data as D
from briany.store import MemoryStore

NOW = datetime(2026, 12, 5, 10, 0, tzinfo=D.ET)            # Saturday morning; the newest close is Friday 4 Dec
ASOF = "2026-12-05T18:44:49+00:00"
FIRST, LAST, HOLIDAY = "2025-10-31", "2026-12-04", "2026-11-26"

# (symbol, day) -> close, or (open, high, low, close, volume)
KEY = {
    ("SPY", "2026-12-03"): 739.18, ("SPY", "2026-12-04"): 728.08,
    ("QQQ", "2026-12-03"): 672.16, ("QQQ", "2026-12-04"): 654.41,
    ("NVDA", "2026-12-03"): 150.57, ("NVDA", "2026-12-04"): (149.00, 150.00, 136.20, 138.81, 123456789),
    ("NVDA", "2026-11-27"): 160.00, ("NVDA", "2026-11-04"): 125.00, ("NVDA", "2025-12-31"): 90.00, ("NVDA", "2025-12-04"): 111.00,
    ("AAPL", "2026-12-03"): 346.85, ("AAPL", "2026-12-04"): 345.87, ("AAPL", "2026-11-04"): 300.00,
    ("^GSPC", "2026-12-03"): 7405.98, ("^GSPC", "2026-12-04"): 7297.07,
    ("^VIX", "2026-12-03"): 18.46, ("^VIX", "2026-12-04"): 21.67,
    ("^VIX", "2026-11-25"): 16.00, ("^VIX", HOLIDAY): 17.00, ("^VIX", "2026-11-27"): 17.60,
}
STOCKS_AND_ETFS = ("SPY", "QQQ", "DIA", "IWM", "AAPL", "MSFT", "NVDA", "JPM", "KO")
INDICES = ("^GSPC", "^IXIC", "^DJI", "^VIX")
ET = D.ET

NEWS = {"NVDA": [
    ["2026-12-04T11:31:19Z", "NVIDIA shares slide as chip stocks sell off", "https://example.test/nvda-1", "fiscal.ai", "n1"],
    ["2026-12-04T15:00:00Z", "Analyst cuts NVIDIA price target", "https://example.test/nvda-2", "fiscal.ai", "n2"],
    ["2026-12-03T20:59:59Z", "Just before the window opens", "https://example.test/nvda-3", "fiscal.ai", "n3"],
    ["2026-12-03T21:00:00Z", "Exactly at the previous close", "https://example.test/nvda-7", "fiscal.ai", "n7"],
    ["2026-12-04T21:00:00Z", "Exactly at the close", "https://example.test/nvda-4", "fiscal.ai", "n4"],
    ["2026-12-04T21:00:01Z", "One second after the close", "https://example.test/nvda-5", "fiscal.ai", "n5"],
    ["2026-11-20T10:00:00Z", "An older headline", "https://example.test/nvda-6", "fiscal.ai", "n6"]]}
FILINGS = {"NVDA": [
    ["2026-12-04", "8-K", "2026-12-04", "2.02,9.01", "0001045810-26-000099", "nvda-8k.htm"],
    ["2026-11-23", "10-Q", "2026-10-26", "", "0001045810-26-000090", "nvda-10q.htm"],
    ["2026-02-25", "10-K", "2026-01-25", "", "0001045810-26-000010", "nvda-10k.htm"]]}


def weekdays(first=FIRST, last=LAST):
    d, end, out = date.fromisoformat(first), date.fromisoformat(last), []
    while d <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def row(symbol, day, extra=None):
    v = (extra or KEY).get((symbol, day), 100.0)
    if isinstance(v, tuple):
        o, h, l, c, vol = v
        return [day, o, h, l, c, vol]
    return [day, v, v + 1, v - 1, v, 1000]


def fill(store, news=NEWS, filings=FILINGS, splits=None, with_news_meta=True, with_edgar_meta=True, edgar_asof="2026-12-05T18:44:56Z"):
    """Write the fixture into any store (memory or Redis)."""
    days = [d for d in weekdays() if d != HOLIDAY]
    store.put_us_source("alpaca", {sym: [row(sym, d) for d in days] for sym in STOCKS_AND_ETFS},
                        {"latest_day": LAST, "asof": ASOF, "splits": splits or {}})
    idx_days = sorted(days + [HOLIDAY])
    store.put_us_source("yahoo", {sym: [row(sym, d) for d in (idx_days if sym == "^VIX" else days)] for sym in INDICES},
                        {"latest_day": LAST, "asof": ASOF})
    if with_news_meta:
        store.put_us_source("news", {sym: news.get(sym, []) for sym in STOCKS_AND_ETFS}, {"asof": "2026-12-05T18:44:56Z", "symbols": {}},
                            kind="n")
    if with_edgar_meta:
        store.put_us_source("edgar", {sym: filings.get(sym, []) for sym in ("AAPL", "MSFT", "NVDA", "JPM", "KO")},
                            {"asof": edgar_asof, "symbols": {}}, kind="f")
    return store


def us_store(**kw):
    return fill(MemoryStore(), **kw)
