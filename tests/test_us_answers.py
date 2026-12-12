# SPDX-License-Identifier: Apache-2.0
"""US answers: resolver, evidence and text. The fixture (us_fixture) is built around the real closes of 3 and 4 Dec 2026; every expected number
below was worked out by hand from it (for example NVDA 138.81 / 150.57 - 1 = -7.81%)."""
import pytest

from briany.us_answer import render_us, us_footer, us_premise_note
from briany.us_evidence import UsAssembler
from briany.us_resolver import find_us, get_us
from us_fixture import ASOF, KEY, NOW, us_store


def asm(**kw):
    return UsAssembler(us_store(**kw), now=lambda: NOW)


def codes(p):
    return [g.code for g in p.gaps]


def symbols(text):
    return [i.symbol for i in find_us(text)]


# ================================================================ resolver
def test_names_tickers_and_aliases_find_the_instrument():
    assert symbols("why did NVDA fall today") == ["NVDA"] and symbols("how is nvidia doing") == ["NVDA"]
    assert symbols("apple's results") == ["AAPL"] and symbols("jp morgan chase & co") == ["JPM"] and symbols("coca-cola vs Coca Cola") == ["KO"]
    assert symbols("the dow, nasdaq and vix") == ["^DJI", "^IXIC", "^VIX"] and symbols("compare AAPL and microsoft") == ["AAPL", "MSFT"]


def test_the_longest_name_wins_so_an_etf_is_not_its_index():
    assert symbols("S&P 500 ETF vs the S&P 500") == ["SPY", "^GSPC"]
    assert symbols("nasdaq-100 etf") == ["QQQ"] and symbols("nasdaq 100 etf versus nasdaq") == ["QQQ", "^IXIC"]
    assert symbols("dow jones etf and dow jones industrial average") == ["DIA", "^DJI"]


def test_short_tickers_that_are_ordinary_words_count_only_in_capitals():
    assert symbols("spy on the market") == [] and symbols("a dia of sun") == [] and symbols("ko") == []
    assert symbols("SPY vs QQQ") == ["SPY", "QQQ"] and symbols("DIA vs IWM") == ["DIA", "IWM"] and symbols("KO and ko") == ["KO"]


def test_whole_words_only_and_each_instrument_once_in_order_of_appearance():
    assert symbols("Pineapple and snapple stock") == [] and symbols("Apple vs AAPL vs Microsoft") == ["AAPL", "MSFT"]
    assert symbols("") == [] and symbols(None) == []


def test_get_us_normalises_the_symbol():
    assert get_us("aapl").name == "Apple Inc." and get_us("^gspc").kind == "index" and get_us("%5Egspc").symbol == "^GSPC"
    assert get_us("TCS") is None and get_us("") is None


# ================================================================ a day's move
def test_the_nvda_move_of_4_dec_has_its_numbers_context_and_factors():
    p = asm().move("nvda")
    assert (p.kind, p.status, p.symbol, p.name, p.as_of) == ("us_move", "ok", "NVDA", "NVIDIA Corporation", "2026-12-04")
    assert [(f.label, f.value) for f in p.facts] == [
        ("Close", "$138.81"), ("Previous close", "$150.57"), ("Change from the previous close", "-7.81%"),
        ("Day range", "$136.20 to $150.00"), ("Volume", "123,456,789 shares")]
    assert [(c.label, c.value) for c in p.context] == [
        ("SPY (S&P 500 ETF)", "-1.50%"), ("QQQ (Nasdaq-100 ETF)", "-2.64%"), ("VIX (Cboe Volatility Index)", "21.67 (+17.39%, +3.21 points)")]
    assert [f.title for f in p.factors] == [
        "Exactly at the close", "Analyst cuts NVIDIA price target", "NVIDIA shares slide as chip stocks sell off",
        "8-K (current report): 2.02 Results of Operations and Financial Condition; 9.01 Financial Statements and Exhibits"]
    assert p.evidence_complete is True and p.no_clear_evidence is False and codes(p) == []


def test_the_full_text_of_the_nvda_answer():
    assert render_us(asm().move("NVDA")) == "\n".join([
        "NVIDIA Corporation (NVDA) closed at $138.81 on 4 Dec 2026, down 7.81% from the previous close of $150.57 (3 Dec 2026).",
        "Day range $136.20 to $150.00; volume 123,456,789 shares, counting all trading hours and not only the regular session.",
        "Market that day: SPY (S&P 500 ETF) fell 1.50%; QQQ (Nasdaq-100 ETF) fell 2.64%; "
        "VIX (Cboe Volatility Index) closed at 21.67 (+17.39%, +3.21 points).",
        "Possible contributing factors (not confirmed causes):",
        "- 4 Dec, 16:00 ET (during the session): Exactly at the close [fiscal.ai]",
        "- 4 Dec, 10:00 ET (during the session): Analyst cuts NVIDIA price target [fiscal.ai]",
        "- 4 Dec, 06:31 ET (before the open): NVIDIA shares slide as chip stocks sell off [fiscal.ai]",
        "- 8-K (current report): 2.02 Results of Operations and Financial Condition; 9.01 Financial Statements and Exhibits (filed 4 Dec 2026)"])


def test_headlines_are_taken_from_the_previous_close_to_this_close_both_in_us_eastern_time():
    p = asm().move("NVDA")
    whens = [f.when for f in p.factors if f.kind == "news"]
    assert "2026-12-03T20:59:59Z" not in whens and "2026-12-04T21:00:01Z" not in whens          # a second outside, either side
    assert "2026-12-03T21:00:00Z" not in whens                  # the previous close itself belongs to the previous day's window
    assert "2026-12-04T21:00:00Z" in whens                                                       # the close itself is inside
    assert [f.timing for f in p.factors if f.kind == "news"] == ["during the session", "during the session", "before the open"]
    # in summer time the same 16:00 ET is 20:00Z: Alpaca stamps shift and so must the window
    summer = [["2026-07-02T19:59:59Z", "inside", "https://x/1", "s", "a"], ["2026-07-02T20:00:01Z", "outside", "https://x/2", "s", "b"]]
    s = us_store(news={"NVDA": summer})
    s.put_us_source("alpaca", {"SPY": [[d, 1, 2, 1, 1.5, 1] for d in ("2026-07-01", "2026-07-02")],
                               "NVDA": [[d, 1, 2, 1, 1.5, 1] for d in ("2026-07-01", "2026-07-02")]}, {"latest_day": "2026-07-02", "asof": ASOF})
    q = UsAssembler(s, now=lambda: NOW).move("NVDA", on="2026-07-02")
    assert [f.title for f in q.factors if f.kind == "news"] == ["inside"]


def test_the_session_starts_at_half_past_nine_eastern():
    news = {"NVDA": [["2026-12-04T14:29:59Z", "a second before the open", "https://x/1", "s", "a"],
                     ["2026-12-04T14:30:00Z", "at the open", "https://x/2", "s", "b"]]}
    p = asm(news=news).move("NVDA")
    assert [(f.title, f.timing) for f in p.factors if f.kind == "news"] == [("at the open", "during the session"),
                                                                           ("a second before the open", "before the open")]


def test_a_headline_from_the_evening_before_is_after_the_previous_close_not_during_the_session():
    news = {"NVDA": [["2026-12-03T21:31:00Z", "evening before", "https://x/1", "fiscal.ai", "a"],            # 16:31 ET on 3 Dec
                     ["2026-12-04T03:00:00Z", "late evening", "https://x/2", "fiscal.ai", "b"],             # 22:00 ET on 3 Dec
                     ["2026-12-04T04:59:59Z", "last second of 3 Dec", "https://x/3", "fiscal.ai", "c"],      # 23:59:59 ET on 3 Dec
                     ["2026-12-04T05:00:00Z", "first second of 4 Dec", "https://x/4", "fiscal.ai", "d"]]}    # 00:00:00 ET on 4 Dec
    p = asm(news=news).move("NVDA")
    assert [(f.title, f.timing) for f in p.factors if f.kind == "news"] == [
        ("first second of 4 Dec", "before the open"), ("last second of 3 Dec", "after the previous close"),
        ("late evening", "after the previous close"), ("evening before", "after the previous close")]
    assert "- 3 Dec, 16:31 ET (after the previous close): evening before [fiscal.ai]" in render_us(p).splitlines()


def test_only_five_headlines_are_listed_and_the_rest_are_counted():
    many = [[f"2026-12-04T1{h}:00:00Z", f"headline {h}", f"https://x/{h}", "fiscal.ai", f"i{h}"] for h in range(8)]
    p = asm(news={"NVDA": many}).move("NVDA")
    assert [f.title for f in p.factors if f.kind == "news"] == ["headline 7", "headline 6", "headline 5", "headline 4", "headline 3"]
    assert [g.text for g in p.gaps if g.code == "more_headlines"] == ["3 more headlines in that window are not listed."]


def test_no_headline_and_no_filing_says_so_instead_of_inventing_a_cause():
    p = UsAssembler(us_store(news={}, filings={}), now=lambda: NOW).move("AAPL")
    assert p.factors == () and p.no_clear_evidence is True and p.evidence_complete is True
    assert render_us(p).splitlines()[-1] == "No headline or filing in the stored data falls in that window, so I can't point to a specific cause."


def test_an_etf_without_headlines_gets_the_thin_coverage_note_and_no_filings_check():
    p = asm().move("QQQ")
    assert codes(p) == ["etf_headlines_thin"] and p.factors == () and [c.label for c in p.context][0] == "SPY (S&P 500 ETF)"
    assert "QQQ (Nasdaq-100 ETF)" not in [c.label for c in p.context]                           # an ETF is not compared with itself
    assert render_us(p).splitlines()[-1] == "Headline coverage for ETFs is thin: none is stored for QQQ in that window."
    assert "VIX (Cboe Volatility Index)" in [c.label for c in asm().move("SPY").context] and "SPY (S&P 500 ETF)" not in [c.label for c in asm().move("SPY").context]


def test_missing_news_or_filing_data_is_a_visible_gap_and_the_evidence_is_incomplete():
    p = UsAssembler(us_store(with_news_meta=False), now=lambda: NOW).move("NVDA")
    assert "news_unavailable" in codes(p) and p.evidence_complete is False and "Headlines could not be checked." in render_us(p)
    q = UsAssembler(us_store(with_edgar_meta=False), now=lambda: NOW).move("NVDA")
    assert "filings_unavailable" in codes(q) and q.evidence_complete is False and q.no_clear_evidence is False
    assert "filings_unavailable" not in codes(UsAssembler(us_store(with_edgar_meta=False), now=lambda: NOW).move("QQQ"))   # ETFs file none


def test_an_earlier_day_can_be_asked_for_and_uses_the_trading_day_before_it():
    p = asm().move("AAPL", on="2026-12-03")
    assert [f.value for f in p.facts][:3] == ["$346.85", "$100.00", "+246.85%"] and p.as_of == "2026-12-03"        # the day before has the default close
    q = asm().move("NVDA", on="2026-11-27")                                                    # the day after Thanksgiving: previous trading day is the 25th
    assert q.facts[1].date == "2026-11-25" and q.facts[0].value == "$160.00"


def test_days_that_cannot_be_answered_are_refused_with_the_reason():
    a = asm()
    cases = [(a.move("NVDA", on="2026-11-26"), "not_a_trading_day", "26 Nov 2026 was not a US trading day (a weekend or a market holiday)."),
             (a.move("NVDA", on="2026-11-28"), "not_a_trading_day", "28 Nov 2026 was not a US trading day (a weekend or a market holiday)."),
             (a.move("NVDA", on="2026-12-07"), "no_us_data", "The newest US close stored is 4 Dec 2026; 7 Dec 2026 is later than that."),
             (a.move("NVDA", on="2025-01-02"), "no_us_data", "US prices are stored from 31 Oct 2025; 2 Jan 2025 is earlier than that."),
             (a.move("NVDA", on="2025-10-31"), "no_us_data", "There is no stored close for NVDA on 31 Oct 2025 with an earlier close to compare it with."),
             (a.move("^GSPC"), "unknown_symbol", "^GSPC is not a stock or ETF I cover."),
             (a.move("TCS"), "unknown_symbol", "TCS is not a stock or ETF I cover.")]
    for p, code, text in cases:
        assert (p.status, codes(p), render_us(p)) == ("refused", [code], text)
    from briany.store import MemoryStore
    empty = UsAssembler(MemoryStore(), now=lambda: NOW).move("NVDA")
    assert render_us(empty) == "No US prices are stored yet."


def test_a_split_before_the_day_is_not_part_of_the_days_change():
    s = us_store(splits={"NVDA": [["2026-12-03", 10.0, 1.0]]})                                  # ex-dated the previous day: already in both closes
    assert "split_adjusted" not in codes(UsAssembler(s, now=lambda: NOW).move("NVDA"))


def test_a_split_on_the_day_is_explained_and_an_old_cache_is_flagged():
    s = us_store(splits={"NVDA": [["2026-12-04", 10.0, 1.0], ["2026-06-01", 2.0, 1.0]]})
    p = UsAssembler(s, now=lambda: NOW).move("NVDA")
    assert [g.text for g in p.gaps if g.code == "split_adjusted"] == [
        "NVDA had a 10-for-1 split effective 4 Dec 2026; prices are adjusted for it, so the change shown is the market's, not the split's."]
    from datetime import datetime
    from us_fixture import ET
    old = UsAssembler(us_store(), now=lambda: datetime(2026, 12, 9, 10, 0, tzinfo=ET)).move("NVDA")      # 5 days after the newest close
    assert [g.text for g in old.gaps if g.code == "us_data_may_be_stale"] == ["The newest US close stored is 4 Dec 2026; newer sessions may exist."]
    near = UsAssembler(us_store(), now=lambda: datetime(2026, 12, 8, 10, 0, tzinfo=ET)).move("NVDA")        # 4 days: a holiday weekend is normal
    assert "us_data_may_be_stale" not in codes(near)


def test_a_change_that_rounds_to_zero_is_unchanged_in_the_move_and_in_the_context():
    s = us_store()
    s.put_us_source("alpaca", {"SPY": [["2026-12-03", 1, 2, 1, 100.0, 1], ["2026-12-04", 1, 2, 1, 100.001, 1]],
                               "KO": [["2026-12-03", 1, 2, 1, 50.0, 1], ["2026-12-04", 1, 2, 1, 50.001, 7]]}, {"latest_day": "2026-12-04", "asof": ASOF})
    lines = render_us(UsAssembler(s, now=lambda: NOW).move("KO")).splitlines()
    assert lines[0].endswith("unchanged from the previous close of $50.00 (3 Dec 2026).")
    assert lines[2] == ("Market that day: SPY (S&P 500 ETF) was unchanged; QQQ (Nasdaq-100 ETF) fell 2.64%; "
                       "VIX (Cboe Volatility Index) closed at 21.67 (+17.39%, +3.21 points).")


def test_a_flat_day_is_called_unchanged():
    s = us_store()
    s.put_us_source("alpaca", {"SPY": [["2026-12-03", 1, 2, 1, 100.0, 1], ["2026-12-04", 1, 2, 1, 100.004, 1]],
                               "KO": [["2026-12-03", 1, 2, 1, 50.0, 1], ["2026-12-04", 1, 2, 1, 50.0, 7]]}, {"latest_day": "2026-12-04", "asof": ASOF})
    assert render_us(UsAssembler(s, now=lambda: NOW).move("KO")).splitlines()[0].endswith("unchanged from the previous close of $50.00 (3 Dec 2026).")


# ================================================================ price return over a period
def test_returns_over_each_label_from_the_trading_day_on_or_before_the_target():
    a = asm()
    got = {lab: a.period_return("NVDA", lab) for lab in ("1w", "1m", "3m", "6m", "1y", "ytd")}
    expected = {"1w": ("2026-11-27", "$160.00", "-13.24%"), "1m": ("2026-11-04", "$125.00", "+11.05%"), "3m": ("2026-09-04", "$100.00", "+38.81%"),
                "6m": ("2026-06-04", "$100.00", "+38.81%"), "1y": ("2025-12-04", "$111.00", "+25.05%"), "ytd": ("2025-12-31", "$90.00", "+54.23%")}
    for lab, (day, close, ret) in expected.items():
        p = got[lab]
        assert (p.status, p.facts[0].date, p.facts[0].value, p.facts[1].date, p.facts[1].value, p.facts[2].value) == (
            "ok", day, close, "2026-12-04", "$138.81", ret), lab


def test_the_return_text_and_its_caveats():
    p = asm().period_return("NVDA", "1m")
    assert render_us(p) == ("NVIDIA Corporation (NVDA): price return of +11.05% from the close on 4 Nov 2026 ($125.00) to the close on 4 Dec 2026 "
                            "($138.81).\nPrice return only: dividends are not included.")
    assert codes(p) == ["dividends_not_included"]


def test_a_month_back_from_a_month_end_clamps_to_the_shorter_month():
    p = asm().period_return("NVDA", "1m", end="2026-03-31")                                     # 28 Feb 2026 is a Saturday
    assert p.facts[0].date == "2026-02-27" and [g.text for g in p.gaps if g.code == "start_adjusted"] == [
        "28 Feb 2026 was not a trading day; the close of 27 Feb 2026 was used."]
    q = asm().period_return("NVDA", "1m", end="2026-10-30")                                     # 30 Sep is a Wednesday and a trading day
    assert q.facts[0].date == "2026-09-30" and "start_adjusted" not in codes(q)


def test_a_period_may_start_on_the_first_stored_day_but_not_before_it():
    p = asm().period_return("NVDA", start="2025-10-31")
    assert (p.status, p.facts[0].date) == ("ok", "2025-10-31") and codes(asm().period_return("NVDA", start="2025-10-30")) == ["history_too_short"]


def test_a_period_may_end_on_a_day_earlier_than_the_newest():
    p = asm().period_return("NVDA", "1m", end="2026-12-03")
    assert (p.facts[0].date, p.facts[1].date, p.facts[1].value) == ("2026-11-03", "2026-12-03", "$150.57")


def test_a_target_that_is_not_a_trading_day_uses_the_close_before_and_says_so():
    p = asm().period_return("NVDA", start="2026-11-28")                                         # a Saturday
    assert p.facts[0].date == "2026-11-27" and [g.text for g in p.gaps if g.code == "start_adjusted"] == [
        "28 Nov 2026 was not a trading day; the close of 27 Nov 2026 was used."]
    assert "start_adjusted" not in codes(asm().period_return("NVDA", start="2026-11-27"))
    thanks = asm().period_return("NVDA", start="2026-11-26")                                    # Thanksgiving: the 25th
    assert thanks.facts[0].date == "2026-11-25"


def test_periods_that_cannot_be_answered_are_refused():
    a = asm()
    for p, code, text in [
        (a.period_return("NVDA", start="2025-01-02"), "history_too_short", "US prices are stored from 31 Oct 2025, which is later than 2 Jan 2025."),
        (a.period_return("NVDA", start="2026-12-04"), "empty_period", "The period contains no trading day after its start."),
        (a.period_return("NVDA", "2y"), "unsupported_period", "I can give returns over 1w, 1m, 3m, 6m, 1y, year to date, or from a date you name."),
        (a.period_return("NVDA", None), "unsupported_period", "I can give returns over 1w, 1m, 3m, 6m, 1y, year to date, or from a date you name."),
        (a.period_return("TCS", "1m"), "unknown_symbol", "TCS is not an instrument I cover."),
        (a.period_return("NVDA", "1m", end="2026-12-07"), "no_us_data", "The newest US close stored is 4 Dec 2026; 7 Dec 2026 is later than that.")]:
        assert (p.status, codes(p), render_us(p)) == ("refused", [code], text)


def test_an_end_date_and_a_split_inside_the_period():
    p = asm().period_return("NVDA", "1w", end="2026-12-03")
    assert (p.facts[0].date, p.facts[1].date, p.facts[2].value) == ("2026-11-25", "2026-12-03", "+50.57%")
    s = us_store(splits={"AAPL": [["2026-11-15", 4.0, 1.0], ["2026-10-01", 2.0, 1.0], ["2026-11-04", 3.0, 1.0]]})
    q = UsAssembler(s, now=lambda: NOW).period_return("AAPL", "1m")                             # the 1m period starts on 4 Nov: that split is in its start close
    assert [g.text for g in q.gaps if g.code == "split_adjusted"] == [
        "AAPL had a 4-for-1 split effective 15 Nov 2026; prices are adjusted for it, so the change shown is the market's, not the split's."]


def test_an_index_return_uses_us_trading_days_only_and_names_its_source():
    p = asm().period_return("^VIX", start="2026-11-26")                                         # the holiday row exists for the VIX only
    assert p.facts[0].date == "2026-11-25" and p.facts[0].value == "16.00" and p.facts[1].value == "21.67" and p.facts[2].value == "+35.44%"
    assert codes(p) == ["start_adjusted", "index_source"] and p.facts[0].source == "Yahoo Finance index data (unofficial)"


# ================================================================ comparisons
def test_two_instruments_over_the_same_days_with_the_difference_in_points():
    p = asm().compare_returns(["NVDA", "AAPL"], "1m")
    assert (p.kind, p.status, p.symbol) == ("us_compare", "ok", "NVDA vs AAPL")
    assert [(f.label, f.value) for f in p.facts] == [
        ("NVDA price return", "+11.05%"), ("AAPL price return", "+15.29%"), ("Difference", "4.24 percentage points"),
        ("Start day", "4 Nov 2026"), ("End day", "4 Dec 2026")]
    assert render_us(p) == ("From the close on 4 Nov 2026 to the close on 4 Dec 2026: NVDA +11.05%, AAPL +15.29%. "
                            "NVDA returned 4.24 percentage points less than AAPL.\nPrice return only: dividends are not included.")
    assert "AAPL returned 4.24 percentage points more than NVDA." in render_us(asm().compare_returns(["AAPL", "NVDA"], "1m"))
    assert codes(p) == ["dividends_not_included"]                                               # one caveat, not one per side


def test_a_comparison_of_equal_returns_and_of_a_stock_with_an_index():
    p = asm().compare_returns(["MSFT", "JPM"], "1m")                                            # both flat at 100.00
    assert render_us(p).splitlines()[0].endswith("MSFT +0.00%, JPM +0.00%. MSFT and JPM returned the same to two decimals.")
    mixed = asm().compare_returns(["NVDA", "^GSPC"], "1m")
    assert mixed.status == "ok" and sorted(codes(mixed)) == ["dividends_not_included", "index_source"]


def test_a_comparison_needs_two_different_covered_instruments_and_both_sides_must_answer():
    a = asm()
    for syms in (["NVDA"], ["NVDA", "NVDA"], ["NVDA", "TCS"], ["NVDA", "AAPL", "KO"]):
        p = a.compare_returns(syms, "1m")
        assert (p.status, codes(p)) == ("refused", ["bad_comparison"]), syms
    p = a.compare_returns(["NVDA", "AAPL"], "2y")
    assert (p.status, codes(p)) == ("refused", ["unsupported_period"])


# ================================================================ index levels
def test_an_index_close_with_its_change_in_points():
    p = asm().index_level("^GSPC")
    assert [(f.label, f.value) for f in p.facts] == [("Close", "7,297.07"), ("Previous close", "7,405.98"),
                                                       ("Change from the previous close", "-1.47%"), ("Change in points", "-108.91")]
    assert render_us(p) == ("S&P 500 closed at 7,297.07 on 4 Dec 2026, down 1.47% (-108.91 points) from the previous close of 7,405.98 "
                            "(3 Dec 2026).\nIndex levels come from Yahoo Finance (unofficial) and may differ slightly from official closes.")


def test_the_vix_skips_its_holiday_row_when_looking_for_the_previous_close():
    p = asm().index_level("^VIX", on="2026-11-27")
    assert p.facts[1].date == "2026-11-25" and p.facts[2].value == "+10.00%" and p.facts[3].value == "+1.60"
    assert render_us(p).splitlines()[0] == ("Cboe Volatility Index (VIX) closed at 17.60 on 27 Nov 2026, up 10.00% (+1.60 points) from the previous "
                                            "close of 16.00 (25 Nov 2026).")
    holiday = asm().index_level("^VIX", on="2026-11-26")
    assert (holiday.status, codes(holiday)) == ("refused", ["not_a_trading_day"])


def test_index_level_refusals():
    a = asm()
    assert codes(a.index_level("NVDA")) == ["unknown_symbol"] and render_us(a.index_level("NVDA")) == "NVDA is not an index I cover."
    assert codes(a.index_level("^DJI", on="2025-10-31")) == ["no_us_data"]


# ================================================================ SEC filings
def test_the_latest_filings_with_item_titles_and_links():
    p = asm().filings("NVDA")
    assert (p.kind, p.status, p.as_of) == ("us_filings", "ok", "2026-12-05")
    assert [f.url for f in p.factors] == [
        "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000099/nvda-8k.htm",
        "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000090/nvda-10q.htm",
        "https://www.sec.gov/Archives/edgar/data/1045810/000104581026000010/nvda-10k.htm"]
    assert render_us(p) == "\n".join([
        "NVIDIA Corporation (NVDA): latest 8-K, 10-Q and 10-K filings on SEC EDGAR.",
        "- 4 Dec 2026: 8-K (current report): 2.02 Results of Operations and Financial Condition; 9.01 Financial Statements and Exhibits",
        "- 23 Nov 2026: 10-Q (quarterly report)", "- 25 Feb 2026: 10-K (annual report)",
        "Only 8-K, 10-Q and 10-K filings are listed, not insider forms or other filings. Upcoming earnings dates are not available."])


def test_an_etf_has_no_filings_and_missing_data_is_said():
    p = asm().filings("SPY")
    assert (p.status, codes(p)) == ("refused", ["etf_has_no_8k"])
    assert render_us(p) == "SPY is an ETF. ETFs do not file 8-K, 10-Q or 10-K reports, so there are none to list."
    assert render_us(UsAssembler(us_store(with_edgar_meta=False), now=lambda: NOW).filings("NVDA")) == "SEC filings could not be checked."
    assert codes(asm().filings("^VIX")) == ["unknown_symbol"]
    none = render_us(asm().filings("AAPL"))
    assert none.splitlines()[0] == "No 8-K, 10-Q or 10-K filings are stored for Apple Inc. (AAPL)."


def test_filings_older_than_three_days_are_flagged_and_only_five_are_listed():
    many = [[f"2026-11-{d:02d}", "8-K", "", "8.01", f"0001045810-26-0000{d:02d}", f"d{d}.htm"] for d in range(20, 8, -1)]
    s = us_store(filings={"NVDA": many}, edgar_asof="2026-12-01T09:00:00Z")
    p = UsAssembler(s, now=lambda: NOW).filings("NVDA")
    assert len(p.factors) == 5 and p.factors[0].when == "2026-11-20"
    assert [g.text for g in p.gaps if g.code == "filings_aging"] == ["Filings were last refreshed on 1 Dec 2026; newer ones may exist."]
    assert "filings_aging" not in codes(asm().filings("NVDA"))
    three = UsAssembler(us_store(edgar_asof="2026-12-02T09:00:00Z"), now=lambda: NOW).filings("NVDA")        # 3 days and 6 hours before NOW
    assert "filings_aging" not in codes(three)
    four = UsAssembler(us_store(edgar_asof="2026-12-01T15:00:00Z"), now=lambda: NOW).filings("NVDA")         # exactly 4 days
    assert "filings_aging" in codes(four)


# ================================================================ footer and premise note
def test_the_footer_names_sources_links_the_close_and_when_the_data_was_stored():
    p = asm().move("NVDA")
    plain = us_footer(p, ASOF).splitlines()
    assert plain[0] == "Sources: Alpaca consolidated daily bars (SIP); Yahoo Finance index data (unofficial); Alpaca news (fiscal.ai); SEC EDGAR."
    assert plain[1] == "Links:" and plain[2] == "- Exactly at the close: https://example.test/nvda-4" and len(plain) == 8
    assert plain[-2] == ("US end-of-day data for 4 Dec 2026 (US Eastern time), refreshed 6 Dec 2026, 00:14 IST. Consolidated closes adjusted for "
                         "splits, not live quotes.")
    assert plain[-1] == "Information only, not investment advice."


def test_an_index_answer_does_not_claim_split_adjusted_consolidated_closes():
    for p in (asm().index_level("^GSPC"), asm().period_return("^VIX", "1m")):
        last = us_footer(p, ASOF).splitlines()[-2]
        assert last.startswith("US end-of-day index levels for 4 Dec 2026 (US Eastern time), refreshed 6 Dec 2026, 00:14 IST.") and last.endswith("Not live quotes.")
        assert "Consolidated" not in us_footer(p, ASOF) and us_footer(p, ASOF).startswith("Sources: Yahoo Finance index data (unofficial).")
    assert "Consolidated closes adjusted for splits" in us_footer(asm().compare_returns(["NVDA", "^GSPC"], "1m"), ASOF)       # a mix keeps the stock wording
    assert us_footer(asm().index_level("^GSPC"), "").splitlines()[-2] == "US end-of-day index levels for 4 Dec 2026 (US Eastern time). Not live quotes."


def test_a_filing_link_says_the_form_and_the_day_not_a_cut_off_title():
    p = asm().move("NVDA")
    plain = us_footer(p, ASOF).splitlines()
    assert "- 8-K (current report), filed 4 Dec 2026: https://www.sec.gov/Archives/edgar/data/1045810/000104581026000099/nvda-8k.htm" in plain
    html = us_footer(p, ASOF, html_links=True)
    assert '>8-K (current report), filed 4 Dec 2026</a>' in html


def test_the_html_footer_escapes_titles_and_urls():
    news = {"NVDA": [["2026-12-04T15:00:00Z", "Profit <up> & \"more\"", "https://x.test/a?b=1&c=2", "fiscal.ai", "1"]]}
    p = UsAssembler(us_store(news=news, filings={}), now=lambda: NOW).move("NVDA")
    links = [l for l in us_footer(p, ASOF, html_links=True).splitlines() if l.startswith("Links:")][0]
    assert links == 'Links: <a href="https://x.test/a?b=1&amp;c=2">Profit &lt;up&gt; &amp; &quot;more&quot;</a>'


def test_at_most_five_links_and_a_refusal_has_only_the_disclaimer():
    many = [[f"2026-12-04T1{h}:00:00Z", f"h{h}", f"https://x/{h}", "s", f"i{h}"] for h in range(8)]
    p = UsAssembler(us_store(news={"NVDA": many}), now=lambda: NOW).move("NVDA")                # five headlines and a filing: six links exist
    assert len([f for f in p.factors if f.url]) == 6
    assert len([l for l in us_footer(p, ASOF).splitlines() if l.startswith("- ")]) == 5
    assert us_footer(asm().move("TCS"), ASOF) == "Information only, not investment advice."


def test_the_filings_footer_does_not_claim_a_price_close():
    footer = us_footer(asm().filings("NVDA"), ASOF)
    assert "SEC filings as stored on 5 Dec 2026; US prices are not part of this answer." in footer and "US end-of-day data" not in footer


def test_a_question_that_assumes_the_wrong_direction_gets_a_note():
    p, idx = asm().move("NVDA"), asm().index_level("^GSPC")
    assert us_premise_note("why is NVDA up today", p) == ["Note: the change from the previous close was -7.81%, which is not an increase."]
    assert us_premise_note("why is NVDA down today", p) == []
    assert us_premise_note("why did the S&P 500 rise", idx) == ["Note: the change from the previous close was -1.47%, which is not an increase.",
                                                                 "I can show where an index closed, but I don't explain index moves."]
    assert us_premise_note("up or down?", p) == [] and us_premise_note("why is AAPL down", asm().period_return("AAPL", "1m")) == []
    assert us_premise_note("why is x up", asm().move("TCS")) == []
