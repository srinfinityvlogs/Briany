# SPDX-License-Identifier: Apache-2.0
"""Which US tool does a question want? Rules only: no model is involved, and a question that is not about a US instrument is left to the
normal router (us_route returns None). Dates are the IST date of the question (5 Dec 2026)."""
from briany.router import Context, Route
from briany.us_router import US_TOOLS, us_route
from test_evidence import RESOLVER

TODAY = "2026-12-05"
NVDA_CTX = Context("NVDA", "NVIDIA Corporation", market="us")
INDEX_CTX = Context("^GSPC", "S&P 500", market="us")


def route(q, ctx=None):
    r = us_route(q, RESOLVER, TODAY, ctx)
    return None if r is None else (r.tool, r.args)


def refused(reason):
    return ("unsupported", {"reason": reason})


# ================================================================ one stock or ETF
def test_a_named_stock_or_etf_gets_its_latest_move_by_default():
    for q in ("how did NVDA do today", "why is Apple down", "price of Microsoft", "NVDA", "what happened to Coca-Cola", "SPY yesterday"):
        tool, args = route(q)
        assert tool == "us_move" and "date" not in args, q
    assert route("why is Apple down") == ("us_move", {"symbol": "AAPL"}) and route("SPY yesterday") == ("us_move", {"symbol": "SPY"})


def test_a_day_the_user_names_is_passed_as_an_iso_date_and_yesterday_or_a_future_day_is_not():
    assert route("why did NVDA fall on 3 Dec") == ("us_move", {"symbol": "NVDA", "date": "2026-12-03"})
    assert route("NVDA on 2026-11-12") == ("us_move", {"symbol": "NVDA", "date": "2026-11-12"})
    assert route("NVDA on 3 Dec 2025") == ("us_move", {"symbol": "NVDA", "date": "2025-12-03"})
    assert route("NVDA on 15 Dec") == ("us_move", {"symbol": "NVDA", "date": "2025-12-15"})          # not yet this year: last year's, as for NSE
    assert route("NVDA yesterday") == ("us_move", {"symbol": "NVDA"})                                  # 'yesterday' means the latest close
    assert route("NVDA on 2026-12-20") == ("us_move", {"symbol": "NVDA"})                            # a future day names no day


def test_returns_over_each_period_and_from_year_start():
    assert route("Apple 1 month return") == ("us_return", {"symbol": "AAPL", "period": "1m"})
    assert route("NVDA ytd") == ("us_return", {"symbol": "NVDA", "period": "ytd"})
    assert route("NVDA performance last week") == ("us_return", {"symbol": "NVDA", "period": "1w"})
    assert route("how has Microsoft done over 6 months") == ("us_return", {"symbol": "MSFT", "period": "6m"})
    assert route("KO 1 year return") == ("us_return", {"symbol": "KO", "period": "1y"})
    assert route("JPM 3 months") == ("us_return", {"symbol": "JPM", "period": "3m"})


def test_a_return_without_a_usable_period_is_asked_for_one():
    assert route("NVDA return over 2 years") == refused("period") and route("NVDA 5 week return") == refused("period")
    assert route("NVDA return") == refused("period") and route("how much has Apple gained since") == refused("period")


def test_filings_and_results_go_to_the_filings_tool_unless_the_question_asks_why():
    for q in ("Apple filings", "NVDA latest 8-K", "Microsoft 10-K", "JPM quarterly report", "Coca-Cola earnings", "SPY filings"):
        assert route(q)[0] == "us_filings", q
    assert route("Apple filings") == ("us_filings", {"symbol": "AAPL"})
    assert route("why did NVDA fall after earnings")[0] == "us_move"


def test_dividends_advice_prediction_and_flows_are_refused_with_their_reasons():
    assert route("Apple dividend") == refused("us_dividends") and route("S&P 500 dividend yield") == refused("us_dividends")
    assert route("should I buy NVDA") == refused("advice") and route("is Apple worth buying") == refused("advice")
    assert route("will NVDA go up tomorrow") == refused("prediction") and route("why will Apple rise") == ("us_move", {"symbol": "AAPL"})
    assert route("FII buying in Apple") == refused("other") and route("bulk deals in NVDA") == refused("other")


# ================================================================ indices
def test_an_index_gets_its_close_and_a_return_when_a_period_is_named():
    assert route("S&P 500 close") == ("us_index", {"symbol": "^GSPC"}) and route("how is the nasdaq doing") == ("us_index", {"symbol": "^IXIC"})
    assert route("VIX on 3 Dec") == ("us_index", {"symbol": "^VIX", "date": "2026-12-03"})
    assert route("S&P 500 3 month return") == ("us_return", {"symbol": "^GSPC", "period": "3m"})
    assert route("why is the dow down") == ("us_index", {"symbol": "^DJI"})                          # an index close, with the note that moves are not explained
    assert route("S&P 500 ETF") == ("us_move", {"symbol": "SPY"})                                     # the ETF is not the index


# ================================================================ comparisons
def test_two_instruments_with_a_period_are_compared_in_the_order_they_appear():
    assert route("compare AAPL and MSFT over 1 year") == ("us_compare", {"symbols": ["AAPL", "MSFT"], "period": "1y"})
    assert route("Microsoft versus Apple 3 months") == ("us_compare", {"symbols": ["MSFT", "AAPL"], "period": "3m"})
    assert route("NVDA vs the S&P 500 ytd") == ("us_compare", {"symbols": ["NVDA", "^GSPC"], "period": "ytd"})
    assert route("SPY vs QQQ 1 month") == ("us_compare", {"symbols": ["SPY", "QQQ"], "period": "1m"})


def test_a_comparison_without_a_period_or_with_a_bad_one_or_with_too_many_is_refused():
    assert route("AAPL vs MSFT") == refused("compare_period") and route("compare AAPL and MSFT") == refused("compare_period")
    assert route("AAPL and MSFT") == refused("comparison")
    assert route("compare AAPL and MSFT over 2 years") == refused("period")
    assert route("compare AAPL, MSFT and NVDA over 1 year") == refused("comparison")


def test_a_us_instrument_with_an_nse_one_is_refused_as_mixed_markets():
    for q in ("compare AAPL and ACME over 1 year", "NVDA and Nifty 50", "NVDA vs Bank Nifty", "why did Apple and Tata Steel fall"):
        assert route(q) == refused("mixed_markets"), q


# ================================================================ what is left to the normal router
def test_nse_questions_and_smalltalk_are_not_ours():
    for q in ("why is ACME up today", "Tata Steel 1 year return", "Nifty 50 close", "India VIX today", "FII DII today", "bulk deals today",
              "hi", "what can you do", "thanks", "", "spy on the market", "tell me about the weather"):
        assert route(q) is None, q


def test_a_message_that_starts_with_a_greeting_is_small_talk_here_as_it_is_for_nse():
    for q in ("hello, how did NVDA do today", "hi NVDA", "thanks NVDA", "what can you do with NVDA"):
        assert route(q) is None, q
    assert route("good morning, why is Apple down") == ("us_move", {"symbol": "AAPL"})                # only a leading greeting word counts


def test_a_us_name_inside_a_longer_nse_name_belongs_to_the_nse_one():
    assert route("India VIX today") is None and route("India VIX 1 month return") is None                # 'VIX' is inside 'India VIX'
    assert route("VIX today") == ("us_index", {"symbol": "^VIX"})


# ================================================================ follow-ups
def test_a_follow_up_means_the_last_us_instrument_when_the_last_answer_was_about_one():
    assert route("and over a month?", NVDA_CTX) == ("us_return", {"symbol": "NVDA", "period": "1m"})
    assert route("why did it fall?", NVDA_CTX) == ("us_move", {"symbol": "NVDA"})
    assert route("what about 3 Dec?", NVDA_CTX) == ("us_move", {"symbol": "NVDA", "date": "2026-12-03"})
    assert route("and last month?", INDEX_CTX) == ("us_return", {"symbol": "^GSPC", "period": "1m"})
    assert route("how about 3 Dec?", INDEX_CTX) == ("us_index", {"symbol": "^GSPC", "date": "2026-12-03"})


def test_a_follow_up_needs_a_us_context_and_a_cue_and_no_other_market():
    assert route("and over a month?", Context("NVDA", "NVIDIA Corporation")) is None                  # the last answer was not a US one
    assert route("and over a month?", Context("TCS", "Tata", market="us")) is None                    # a stale or foreign symbol
    assert route("tell me more", NVDA_CTX) is None and route("hi", NVDA_CTX) is None                  # no cue
    assert route("and acme?", NVDA_CTX) is None and route("FII DII today", NVDA_CTX) is None and route("bulk deals today", NVDA_CTX) is None
    assert route("and the FII flows?", NVDA_CTX) is None and route("and the bulk deals?", NVDA_CTX) is None                  # a cue, but about NSE flows
    assert route("yesterday", NVDA_CTX) is None                                                       # 'yesterday' alone is not a cue
    assert route("and yesterday?", NVDA_CTX) == ("us_move", {"symbol": "NVDA"})                       # 'and ...' is one: the latest close


def test_compare_it_with_another_uses_the_last_instrument_as_the_first_side():
    assert route("compare it with MSFT over 1 year", NVDA_CTX) == ("us_compare", {"symbols": ["NVDA", "MSFT"], "period": "1y"})
    assert route("compare MSFT over 1 year", NVDA_CTX) == ("us_return", {"symbol": "MSFT", "period": "1y"})
    assert route("compare it with NVDA over 1 year", NVDA_CTX) == ("us_return", {"symbol": "NVDA", "period": "1y"})        # the same instrument twice is one


def test_a_question_naming_its_own_instrument_ignores_the_context():
    assert route("why is Apple down", NVDA_CTX) == ("us_move", {"symbol": "AAPL"})


def test_the_tool_list_and_the_source_label():
    assert US_TOOLS == ("us_move", "us_return", "us_compare", "us_index", "us_filings")
    r = us_route("how did NVDA do", RESOLVER, TODAY)
    assert isinstance(r, Route) and r.source == "us-rules"
