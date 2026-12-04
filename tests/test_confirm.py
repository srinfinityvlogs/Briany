# SPDX-License-Identifier: Apache-2.0
"""'Did you mean X? Reply yes, or send the NSE symbol.' must be answerable. The screenshot of 3 Dec 2026: 'why is policy bazar PB
Fintech down today?' got 'Did you mean PB Fintech Limited (POLICYBZR)? Reply yes ...', and the reply 'yes' got the help text
because nothing remembered the question. Here a clarification keeps its question (and its options) in the Context; 'yes', or a
single word that names a company, answers it; anything else is a new question."""
import json

import fakeredis

from briany import bot as B
from briany.bot import Bot
from briany.evidence import Packet
from briany.llm import Chain, ToolCall
from briany.router import Context, Route
from briany.telegram_bot import State
from briany.webchat import WebChat
from test_bot import DIVIDEND, SUMMARY
from test_evidence import FULL_NEWS, FULL_NSE, NOW, RESOLVER, assembler, build_store

ONE = "the acme group of industries"          # the test resolver finds exactly one candidate for this, but is not sure: ACME
Q_ONE = "why is the acme group of industries up today"
Q_MANY = "why is tata up"                      # two candidates: TATAPOWER and TATASTEEL
Q_DOWN = "why is the acme group of industries down today"        # ACME rose in the test data: the premise note must survive a 'yes'


class Scripted:
    """A provider whose routing depends on the question text; counts every routing call."""

    def __init__(self, calls, texts=()):
        self.name, self.calls, self.texts, self.routed = "groq", calls, list(texts), []

    def route(self, system, user, tools):
        self.routed.append(user)
        return self.calls[user]

    def write(self, system, user, max_tokens=500):
        return self.texts.pop(0)


CALLS = {
    Q_ONE: ToolCall("why_moved", {"query": ONE}),
    Q_MANY: ToolCall("why_moved", {"query": "tata"}),
    Q_DOWN: ToolCall("why_moved", {"query": ONE}),
    "why is acme up today": ToolCall("why_moved", {"query": "acme"}),
    "give me advice": ToolCall("unsupported", {"reason": "advice"}),
    "yes": ToolCall("unsupported", {"reason": "other"}),
    "yes please": ToolCall("unsupported", {"reason": "other"}),
    "tata steel": ToolCall("why_moved", {"query": "tata steel"}),
    "tata": ToolCall("why_moved", {"query": "tata"}),
}


def make(texts=(SUMMARY, SUMMARY)):
    provider = Scripted(CALLS, texts)
    store = build_store(actions=DIVIDEND)
    return Bot(assembler(store, FULL_NSE(), FULL_NEWS()), Chain([provider]), RESOLVER, now=lambda: NOW), provider


def pending_of(ctx):
    return json.loads(ctx.pending)


# ================================================================ the screenshot case
def test_a_clarification_keeps_its_question_and_options():
    bot, _ = make()
    first = bot.ask(Q_ONE)
    assert first.kind == "clarify" and first.text == "Did you mean ACME INDUSTRIES LTD (ACME)? Reply yes, or send the NSE symbol."
    assert first.context.last_symbol == "" and pending_of(first.context) == {
        "tool": "why_moved", "args": {"query": ONE}, "q": Q_ONE, "choices": [["ACME", "ACME INDUSTRIES LTD"]]}


def test_yes_answers_the_waiting_question_for_the_offered_company_without_asking_the_router_again():
    bot, provider = make()
    first = bot.ask(Q_ONE)
    second = bot.ask("yes", first.context)
    assert provider.routed == [Q_ONE]                                          # 'yes' never reached the router
    assert second.kind == "move" and second.writer == "llm:groq" and second.text.startswith(SUMMARY)
    assert second.route == Route("why_moved", {"query": "ACME"}, "confirm")
    assert second.context == Context("ACME", "Acme Industries Limited")        # the company is now the follow-up context
    assert second.context.pending == ""


def test_the_usual_ways_of_saying_yes_all_confirm():
    for word in ("y", "Yes", " yes! ", "YEAH", "yep.", "ok", "Okay", "sure", "correct", "right"):
        bot, provider = make()
        first = bot.ask(Q_ONE)
        second = bot.ask(word, first.context)
        assert second.kind == "move" and provider.routed == [Q_ONE], word


def test_something_that_only_starts_like_yes_is_a_new_question():
    for text in ("yes please", "yesterday", "yes, acme", "yeses", "yes yes"):
        assert not B.YES.fullmatch(text), text
    for text in ("no way", "nothing", "not really", "no thanks"):
        assert not B.NO.fullmatch(text), text
    for text in ("n", "No", "nope.", "NAH!"):
        assert B.NO.fullmatch(text), text


def test_yes_please_is_a_new_question_not_a_confirmation():
    bot, provider = make()
    first = bot.ask(Q_ONE)
    second = bot.ask("yes please", first.context)
    assert provider.routed == [Q_ONE, "yes please"] and second.route.tool == "unsupported"


def test_the_confirmed_answer_keeps_the_wording_of_the_original_question():
    bot, _ = make()
    first = bot.ask(Q_DOWN)
    second = bot.ask("yes", first.context)
    assert "Note: the change from the previous close was +8.91%, which is not a decrease." in second.text


# ================================================================ a symbol answers a list of options
def test_a_single_word_naming_a_company_answers_a_list_of_options():
    bot, provider = make()
    first = bot.ask(Q_MANY)
    assert first.text == "Did you mean: TATA POWER CO LTD (TATAPOWER); TATA STEEL LIMITED (TATASTEEL)? Reply with the symbol."
    second = bot.ask("tatasteel", first.context)                               # lower case is fine
    assert provider.routed == [Q_MANY]
    assert second.route == Route("why_moved", {"query": "TATASTEEL"}, "confirm") and second.kind != "fixed"


def test_a_symbol_that_was_not_offered_also_answers_the_question():
    bot, provider = make()
    first = bot.ask(Q_MANY)
    second = bot.ask("ACME", first.context)
    assert second.route == Route("why_moved", {"query": "ACME"}, "confirm") and second.kind == "move"


def test_yes_to_a_list_asks_which_and_keeps_waiting():
    bot, provider = make()
    first = bot.ask(Q_MANY)
    second = bot.ask("yes", first.context)
    assert second.kind == "fixed" and provider.routed == [Q_MANY]
    assert second.text == "Which one do you mean: TATA POWER CO LTD (TATAPOWER); TATA STEEL LIMITED (TATASTEEL)? Reply with the symbol."
    assert second.context == first.context                                       # still waiting
    third = bot.ask("TATAPOWER", second.context)
    assert third.route.args == {"query": "TATAPOWER"}


def test_several_words_are_a_new_question_not_an_answer():
    bot, provider = make()
    first = bot.ask(Q_ONE)
    second = bot.ask("why is acme up today", first.context)
    assert provider.routed == [Q_ONE, "why is acme up today"] and second.route.source == "llm:groq"
    assert second.context == Context("ACME", "Acme Industries Limited")


def test_a_name_of_several_words_goes_to_the_router_because_it_may_be_a_whole_new_question():
    bot, provider = make()
    first = bot.ask(Q_MANY)
    second = bot.ask("tata steel", first.context)                                # the resolver is sure of it, but it has a space
    assert provider.routed == [Q_MANY, "tata steel"] and second.route.source == "llm:groq"


def test_a_word_that_is_still_ambiguous_is_not_taken_as_the_answer():
    bot, provider = make()
    first = bot.ask(Q_MANY)
    second = bot.ask("tata", first.context)
    assert provider.routed == [Q_MANY, "tata"] and second.kind == "clarify" and second.route.source == "llm:groq"


# ================================================================ no, and when the question stops waiting
def test_no_clears_the_waiting_question_and_keeps_the_company():
    bot, provider = make()
    first = bot.ask(Q_ONE)
    ctx = Context("ACME", "Acme Industries Limited", first.context.pending)
    second = bot.ask("No", ctx)
    assert second.text == B.NOT_THAT == "No problem. Send the company's full name or its NSE symbol."
    assert second.kind == "fixed" and second.context == Context("ACME", "Acme Industries Limited")
    assert provider.routed == [Q_ONE]


def test_a_fixed_answer_drops_the_waiting_question():
    bot, provider = make()
    first = bot.ask(Q_ONE)
    second = bot.ask("give me advice", first.context)
    assert second.kind == "fixed" and second.context.pending == ""
    third = bot.ask("yes", second.context)                                        # nothing waits any more: a new question
    assert provider.routed[-1] == "yes" and third.route.source == "llm:groq"


def test_a_yes_with_nothing_waiting_is_an_ordinary_question():
    bot, provider = make()
    ans = bot.ask("yes")
    assert provider.routed == ["yes"] and ans.route.tool == "unsupported"


# ================================================================ what may wait, and what is ignored
def test_only_single_company_questions_with_named_options_wait():
    ctx = Context("TCS", "Tata Consultancy Services")
    one = Packet("clarify", "clarify", choices=("Mahindra & Mahindra Limited (M&M)", "Bajaj Auto Limited (BAJAJ-AUTO)",
                                                 "Foo (India) Limited (FOO)", "no symbol here"))
    waits = Bot._with_pending(ctx, Route("period_return", {"query": "mahindra", "period": "1y"}, "x"), "q", one)
    assert pending_of(waits)["choices"] == [["M&M", "Mahindra & Mahindra Limited"], ["BAJAJ-AUTO", "Bajaj Auto Limited"],
                                            ["FOO", "Foo (India) Limited"]]
    assert pending_of(waits)["args"] == {"query": "mahindra", "period": "1y"} and waits.last_symbol == "TCS"
    for route in (Route("compare_returns", {"queries": ["a", "b"], "period": "1y"}, "x"), Route("fii_dii", {}, "x"),
                  Route("why_moved", {"query": ""}, "x")):
        assert Bot._with_pending(ctx, route, "q", one) == ctx
    assert Bot._with_pending(ctx, Route("why_moved", {"query": "zzz"}, "x"), "q", Packet("clarify", "clarify")) == ctx


def test_a_damaged_or_foreign_waiting_question_is_ignored():
    bad = ["not json", "[]", "{}", json.dumps({"tool": "fii_dii", "args": {}, "q": "q", "choices": [["A", "a"]]}),
           json.dumps({"tool": "why_moved", "args": [], "q": "q", "choices": [["A", "a"]]}),
           json.dumps({"tool": "why_moved", "args": {}, "q": 5, "choices": [["A", "a"]]}),
           json.dumps({"tool": "why_moved", "args": {}, "q": "q", "choices": []}),
           json.dumps({"tool": "why_moved", "args": {}, "q": "q", "choices": [["A"]]}),
           json.dumps({"tool": "why_moved", "args": {}, "q": "q", "choices": [["A", 7]]})]
    for text in bad:
        assert Bot._pending_of(Context(pending=text)) is None, text
    bot, provider = make()
    assert bot.ask("yes", Context(pending="not json")).route.tool == "unsupported" and provider.routed == ["yes"]


# ================================================================ it survives between messages
def test_the_state_stores_and_returns_the_waiting_question_with_the_context_ttl():
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    state = State(r)
    ctx = Context("", "", '{"tool":"why_moved"}')
    state.save_context(7, ctx)
    assert state.load_context(7) == ctx and json.loads(r.get("tg:ctx:7")) == {"s": "", "n": "", "p": '{"tool":"why_moved"}'}
    assert 1700 < r.ttl("tg:ctx:7") <= 1800
    state.save_context(7, Context("TCS", "Tata Consultancy Services"))
    assert json.loads(r.get("tg:ctx:7")) == {"s": "TCS", "n": "Tata Consultancy Services"}     # no "p" once nothing waits


def test_an_empty_context_removes_an_old_waiting_question():
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    state = State(r)
    state.save_context(7, Context("", "", '{"tool":"why_moved"}'))
    state.save_context(7, Context())
    assert r.get("tg:ctx:7") is None and state.load_context(7) == Context()


def test_the_web_chat_conversation_from_the_screenshot_now_works_end_to_end():
    r = fakeredis.FakeStrictRedis(decode_responses=True)
    bot, provider = make()
    chat = WebChat(bot, State(r))
    first = chat.ask("why is the acme group of industries up today")
    assert first["ok"] and first["kind"] == "clarify" and first["text"].endswith("Reply yes, or send the NSE symbol.")
    second = chat.ask("yes")
    assert second["ok"] and second["kind"] == "move" and second["text"].startswith(SUMMARY)
    third = chat.ask("yes")                                                      # nothing waits any more
    assert third["kind"] == "fixed" and provider.routed == [Q_ONE, "yes"]
    chat.ask(Q_ONE)
    chat.reset()                                                                 # the New chat button forgets the question too
    assert r.get("tg:ctx:" + str(chat.uid)) is None


def test_the_pending_text_stays_small():
    bot, _ = make()
    assert len(bot.ask(Q_MANY).context.pending) < 400
