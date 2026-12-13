# SPDX-License-Identifier: Apache-2.0
"""The bot with US questions switched on: rules route them, code writes the answer, the model is never asked, and everything about NSE is
as before. Built on the fixture of us_fixture (real closes of 3 and 4 Dec 2026)."""
from datetime import datetime

import fakeredis
import pytest

from briany import bot as B
from briany.bot import Bot
from briany.evidence import IST
from briany.llm import Chain, ToolCall
from briany.router import Context
from briany.store import RedisStore
from briany.telegram_bot import State
from briany.us_answer import us_footer
from briany.us_evidence import UsAssembler
from briany.webchat import WebChat
from test_bot import SUMMARY
from test_confirm import Scripted
from test_evidence import FULL_NEWS, FULL_NSE, RESOLVER, assembler, build_store
from us_fixture import ASOF, NOW as US_NOW, fill, us_store

BOT_NOW = datetime(2026, 12, 5, 15, 30, tzinfo=IST)            # 5 Dec 2026, 15:30 IST
NVDA_CTX = Context("NVDA", "NVIDIA Corporation", "", "us")
CALLS = {
    "why is acme up today": ToolCall("why_moved", {"query": "acme"}),
    "India VIX today": ToolCall("index_close", {"query": "India VIX"}),
    "and over a month?": ToolCall("period_return", {"query": "acme", "period": "1m"}),
    "why is NVDA down": ToolCall("unsupported", {"reason": "other"}),
    "hello": ToolCall("smalltalk", {}),
}
FIRST = "NVIDIA Corporation (NVDA) closed at $138.81 on 4 Dec 2026, down 7.81% from the previous close of $150.57 (3 Dec 2026)."


def make(with_us=True, texts=(SUMMARY,), us=None):
    provider = Scripted(CALLS, texts)
    us = us if us is not None else (UsAssembler(us_store(), now=lambda: US_NOW) if with_us else None)
    bot = Bot(assembler(build_store(), FULL_NSE(), FULL_NEWS()), Chain([provider]), RESOLVER, now=lambda: BOT_NOW, us=us)
    return bot, provider


# ================================================================ a US answer
def test_a_us_question_is_answered_by_code_and_the_model_is_never_asked():
    bot, provider = make()
    ans = bot.ask("how did NVDA do today")
    assert provider.routed == [] and (ans.kind, ans.writer, ans.problems) == ("us_move", "code", ())
    assert (ans.route.tool, ans.route.args, ans.route.source) == ("us_move", {"symbol": "NVDA"}, "us-rules")
    assert ans.packet.symbol == "NVDA" and ans.body.splitlines()[0] == FIRST
    assert ans.text == ans.body + "\n\n" + us_footer(ans.packet, ASOF) and ans.footer_html == us_footer(ans.packet, ASOF, html_links=True)
    assert "refreshed 6 Dec 2026, 00:14 IST" in ans.text and ans.text.endswith("Information only, not investment advice.")
    assert ans.context == NVDA_CTX


def test_the_telegram_html_escapes_the_body_and_keeps_the_links():
    html = make()[0].ask("how did NVDA do today").telegram_html
    assert html.startswith("NVIDIA Corporation (NVDA) closed at $138.81") and "SPY (S&amp;P 500 ETF) fell 1.50%" in html
    assert '<a href="https://example.test/nvda-4">' in html and "S&P" not in html.split("\n\nSources:")[0]


def test_a_wrong_direction_in_the_question_gets_a_note_after_the_first_line():
    lines = make()[0].ask("why is NVDA up today").body.splitlines()
    assert lines[0] == FIRST and lines[1] == "Note: the change from the previous close was -7.81%, which is not an increase."
    assert lines[2].startswith("Day range")


def test_each_kind_of_us_answer():
    bot, provider = make()
    cases = [("Apple 1 month return", "us_return", "Apple Inc. (AAPL): price return of +15.29% from the close on 4 Nov 2026 ($300.00) to the close on 4 Dec 2026 ($345.87)."),
             ("compare NVDA and AAPL over 1 month", "us_compare",
              "From the close on 4 Nov 2026 to the close on 4 Dec 2026: NVDA +11.05%, AAPL +15.29%. NVDA returned 4.24 percentage points less than AAPL."),
             ("S&P 500 close", "us_index", "S&P 500 closed at 7,297.07 on 4 Dec 2026, down 1.47% (-108.91 points) from the previous close of 7,405.98 (3 Dec 2026)."),
             ("NVDA filings", "us_filings", "NVIDIA Corporation (NVDA): latest 8-K, 10-Q and 10-K filings on SEC EDGAR.")]
    for q, kind, first in cases:
        ans = bot.ask(q)
        assert (ans.kind, ans.writer) == (kind, "code") and ans.body.splitlines()[0] == first, q
    assert provider.routed == []


def test_questions_the_data_cannot_answer_are_refused_with_the_reason_and_only_the_disclaimer():
    bot, _ = make()
    holiday = bot.ask("NVDA on 26 Nov", NVDA_CTX)
    assert holiday.kind == "us_refused" and holiday.text == "26 Nov 2026 was not a US trading day (a weekend or a market holiday).\n\nInformation only, not investment advice."
    assert holiday.context == NVDA_CTX                                                         # a refusal keeps the earlier follow-up
    assert bot.ask("AAPL on 26 Nov", NVDA_CTX).context == NVDA_CTX                              # even a refusal about another instrument
    assert bot.ask("SPY filings", NVDA_CTX).context == NVDA_CTX
    etf = bot.ask("SPY filings")
    assert etf.body == "SPY is an ETF. ETFs do not file 8-K, 10-Q or 10-K reports, so there are none to list." and etf.kind == "us_refused"
    assert bot.ask("NVDA return over 2 years").text.startswith(B.UNSUPPORTED["period"])


# ================================================================ fixed refusals from the rules
def test_dividends_mixed_markets_advice_and_unsupported_comparisons_are_fixed_answers_without_the_model():
    bot, provider = make()
    for q, text in [("Apple dividend", B.UNSUPPORTED["us_dividends"]), ("compare AAPL and ACME over 1 year", B.UNSUPPORTED["mixed_markets"]),
                    ("should I buy NVDA", B.UNSUPPORTED["advice"]), ("AAPL vs MSFT", B.UNSUPPORTED["compare_period"])]:
        ans = bot.ask(q)
        assert (ans.text, ans.kind, ans.writer, ans.packet) == (text, "fixed", "fixed", None), q
    assert provider.routed == []
    assert "different" in B.UNSUPPORTED["mixed_markets"] and "not adjusted for dividends" in B.UNSUPPORTED["us_dividends"]


# ================================================================ conversations
def test_follow_ups_stay_with_the_last_us_instrument_and_a_comparison_does_not_move_it():
    bot, provider = make()
    first = bot.ask("how did NVDA do today")
    second = bot.ask("and over a month?", first.context)
    assert second.kind == "us_return" and second.body.startswith("NVIDIA Corporation (NVDA): price return of +11.05%")
    assert second.context == NVDA_CTX
    third = bot.ask("compare it with AAPL over 1 month", second.context)
    assert third.kind == "us_compare" and third.context == NVDA_CTX                              # the comparison leaves the follow-up as it was
    fourth = bot.ask("why did it fall on 3 Dec?", third.context)
    assert fourth.kind == "us_move" and fourth.packet.as_of == "2026-12-03"
    assert provider.routed == []


def test_an_nse_question_after_a_us_one_resets_the_market_and_goes_to_the_normal_router():
    bot, provider = make()
    us = bot.ask("how did NVDA do today")
    nse = bot.ask("why is acme up today", us.context)
    assert provider.routed == ["why is acme up today"] and nse.kind == "move" and nse.route.source.startswith("llm")
    assert nse.context.last_symbol == "ACME" and nse.context.market == ""
    follow = bot.ask("and over a month?", nse.context)                                          # the last answer was NSE: not a US follow-up
    assert provider.routed[-1] == "and over a month?" and follow.kind == "return"


def test_nse_index_and_company_questions_are_untouched_by_the_us_rules():
    bot, provider = make()
    ans = bot.ask("India VIX today")                                                              # 'VIX' belongs to the NSE index here
    assert provider.routed == ["India VIX today"] and ans.route.source.startswith("llm") and not ans.kind.startswith("us_")


def test_a_bot_without_us_leaves_every_question_to_the_normal_router():
    bot, provider = make(with_us=False)
    ans = bot.ask("why is NVDA down")
    assert provider.routed == ["why is NVDA down"] and ans.route.source.startswith("llm") and ans.kind == "fixed"


def test_the_help_text_lists_the_us_instruments_and_a_broken_us_store_gives_the_error_text():
    bot, _ = make()
    help_ = bot.ask("hello").text
    assert help_ == B.HELP and "US markets, in dollars" in help_ and "Coca-Cola and the S&P 500, Nasdaq, Dow and VIX" in help_
    assert help_.endswith("Prices are end-of-day closes, not live quotes. Information only, not investment advice.")

    class Broken(UsAssembler):
        def latest_day(self):
            raise RuntimeError("redis is down")
    ans = make(us=Broken(us_store(), now=lambda: US_NOW))[0].ask("how did NVDA do today")
    assert (ans.text, ans.kind, ans.writer) == (B.ERROR_TEXT, "error", "error")


# ================================================================ state and the web chat
def test_the_state_keeps_the_market_of_the_follow_up_and_leaves_it_out_for_nse():
    import json
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    state = State(r)
    state.save_context(7, NVDA_CTX)
    assert json.loads(r.get("tg:ctx:7")) == {"s": "NVDA", "n": "NVIDIA Corporation", "m": "us"} and state.load_context(7) == NVDA_CTX
    state.save_context(7, Context("TCS", "Tata Consultancy Services"))
    assert json.loads(r.get("tg:ctx:7")) == {"s": "TCS", "n": "Tata Consultancy Services"} and state.load_context(7).market == ""
    state.save_context(7, Context("NVDA", "NVIDIA Corporation", '{"tool":"why_moved"}', "us"))
    assert state.load_context(7) == Context("NVDA", "NVIDIA Corporation", '{"tool":"why_moved"}', "us")


def test_a_web_chat_conversation_about_nvidia_with_a_follow_up_and_a_new_chat():
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    bot, provider = make()
    chat = WebChat(bot, State(r))
    first = chat.ask("how did NVDA do today")
    assert first["ok"] and first["kind"] == "us_move" and first["text"].startswith(FIRST)
    second = chat.ask("and over a month?")
    assert second["kind"] == "us_return" and "+11.05%" in second["text"]
    chat.reset()
    third = chat.ask("and over a month?")                                                         # forgotten: now it is an ordinary question
    assert provider.routed == ["and over a month?"] and third["kind"] != "us_return"


def test_the_bse_tab_note_is_not_attached_to_a_us_answer_but_still_is_to_an_nse_one():
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    chat = WebChat(make()[0], State(r))
    us = chat.ask("how did NVDA do today", tab="bse")
    assert us["ok"] and us["kind"] == "us_move" and us["note"] == ""
    refused = chat.ask("NVDA on 26 Nov", tab="bse")                                              # a refusal is a US answer too
    assert refused["kind"] == "us_refused" and refused["note"] == ""
    nse = chat.ask("why is acme up today", tab="bse")
    assert nse["ok"] and nse["note"].startswith("All BSE tab: I only cover NSE-listed stocks")


def test_production_wiring_hands_the_us_assembler_to_the_bot(monkeypatch):
    from briany.runtime import build_webchat
    from test_app import ENV, fake_redis_with_instruments
    monkeypatch.setattr("briany.llm.GroqClient", lambda *a, **k: Scripted({}))                  # no network
    client = fake_redis_with_instruments()
    fill(RedisStore(client))
    chat = build_webchat(ENV, client=client)
    assert isinstance(chat.bot.us, UsAssembler)
    ans = chat.ask("how did NVDA do today")
    assert ans["ok"] and ans["kind"] == "us_move" and ans["text"].startswith(FIRST)


def test_the_help_and_refusal_texts_no_longer_say_nse_only():
    assert B.HELP.startswith("I answer questions about one stock or ETF at a time (NSE-listed, plus a few US names):")
    for reason in ("index_not_covered", "other"):
        assert "US" in B.UNSUPPORTED[reason], reason
    assert B.UNSUPPORTED["index_not_covered"].endswith("Other indices, such as the BSE Sensex, are not covered.")
