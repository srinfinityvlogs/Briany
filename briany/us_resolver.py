# SPDX-License-Identifier: Apache-2.0
"""Which US instrument does a question name? A fixed table of the watchlist: 4 ETFs, 5 companies and 4 index levels.

Names and aliases are matched as whole words, the longest alias first, so "S&P 500 ETF" is SPY while "S&P 500" is the index. Short tickers
that are also ordinary words (SPY, DIA, KO) count only in capitals. Nothing here guesses: a name that is not in the table is not found.
Display names are Alpaca's names without the "Common Stock" suffix (capture of 5 Dec 2026), or the index's usual name.
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class UsInstrument:
    symbol: str                    # as stored: SPY, AAPL, ^GSPC
    name: str
    kind: str                      # stock | etf | index
    aliases: tuple = ()            # lower-case names, matched as whole words
    ticker_words: tuple = ()       # extra spellings of the ticker, matched case-insensitively
    capital_tickers: tuple = ()    # spellings that count only when written in capitals


INSTRUMENTS = (
    UsInstrument("SPY", "State Street SPDR S&P 500 ETF Trust", "etf", ("spdr s&p 500 etf", "spdr s&p 500", "s&p 500 etf", "s&p 500 spdr"),
                 (), ("SPY",)),
    UsInstrument("QQQ", "Invesco QQQ Trust", "etf", ("invesco qqq", "qqq trust", "nasdaq 100 etf", "nasdaq-100 etf"), ("qqq",)),
    UsInstrument("DIA", "State Street SPDR Dow Jones Industrial Average ETF Trust", "etf",
                 ("spdr dow jones", "dow jones etf", "dow etf"), (), ("DIA",)),
    UsInstrument("IWM", "iShares Russell 2000 ETF", "etf", ("ishares russell 2000", "russell 2000 etf"), ("iwm",)),
    UsInstrument("AAPL", "Apple Inc.", "stock", ("apple inc", "apple"), ("aapl",)),
    UsInstrument("MSFT", "Microsoft Corporation", "stock", ("microsoft",), ("msft",)),
    UsInstrument("NVDA", "NVIDIA Corporation", "stock", ("nvidia",), ("nvda",)),
    UsInstrument("JPM", "JPMorgan Chase & Co.", "stock", ("jpmorgan chase", "jpmorgan", "jp morgan"), ("jpm",)),
    UsInstrument("KO", "Coca-Cola Company", "stock", ("coca-cola", "coca cola"), (), ("KO",)),
    UsInstrument("^GSPC", "S&P 500", "index", ("s&p 500", "s&p500", "s and p 500", "sp500", "the s&p"), ("gspc",)),
    UsInstrument("^IXIC", "Nasdaq Composite", "index", ("nasdaq composite", "nasdaq"), ("ixic",)),
    UsInstrument("^DJI", "Dow Jones Industrial Average", "index", ("dow jones industrial average", "dow jones", "the dow", "djia", "dow"),
                 ("dji",)),
    UsInstrument("^VIX", "Cboe Volatility Index (VIX)", "index", ("cboe volatility index", "volatility index", "vix"), ()),
)
BY_SYMBOL = {i.symbol: i for i in INSTRUMENTS}
_WORD = r"(?<![A-Za-z0-9&]){}(?![A-Za-z0-9&])"


def get_us(symbol: str):
    return BY_SYMBOL.get(str(symbol or "").strip().upper().replace("%5E", "^"))


def _spans(text: str):
    low = text.lower()
    for inst in INSTRUMENTS:
        for alias in inst.aliases + inst.ticker_words:
            for m in re.finditer(_WORD.format(re.escape(alias)), low):
                yield m.start(), m.end(), inst
        for word in inst.capital_tickers:
            for m in re.finditer(_WORD.format(re.escape(word)), text):
                yield m.start(), m.end(), inst


def find_us_spans(text: str) -> list:
    """[(start, end, instrument)] for every non-overlapping mention, in order of appearance. Overlaps go to the longest match."""
    taken = []
    for start, end, inst in sorted(_spans(text or ""), key=lambda s: (-(s[1] - s[0]), s[0])):
        if all(end <= a or start >= b for a, b, _ in taken):
            taken.append((start, end, inst))
    return sorted(taken, key=lambda s: s[0])


def find_us(text: str) -> list:
    """The US instruments a text names, in the order they appear, each once."""
    seen, out = set(), []
    for _s, _e, inst in find_us_spans(text):
        if inst.symbol not in seen:
            seen.add(inst.symbol)
            out.append(inst)
    return out
