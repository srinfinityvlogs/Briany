# SPDX-License-Identifier: Apache-2.0
"""The corporate-actions copy in three bands (decided 5 Dec 2026 after NSE refused every request for about a day):
up to 3 days old: used without a word; 4 to 10 days: used, and every price-move, return, comparison and events answer carries a
'last refreshed' line saying an action announced since may be missing; more than 10 days: refused."""
import pytest

from briany.answer import REQUIRED_PHRASES, fallback_text, validate_text
from briany.bot import Bot
from briany.evidence import Assembler
from briany.llm import Chain, ToolCall
from briany.marketdata import ACTIONS_FRESH_DAYS, ACTIONS_MAX_AGE_DAYS
from test_bot import SUMMARY
from test_compare import NOW as COMPARE_NOW, RESOLVER as COMPARE_RESOLVER, make_store as compare_store, META as COMPARE_META
from test_confirm import Scripted
from test_evidence import FULL_NEWS, FULL_NSE, META, NOW, RESOLVER, FakeNews, FakeNse, assembler, build_store

TODAY = "2026-11-10"                       # NOW in test_evidence
GAP4 = ("Corporate actions were last refreshed on 6 Nov 2026 (4 days ago); a split, bonus or similar action announced since then "
        "may be missing, so a large move could partly be an adjustment.")


def meta(updated):
    return {**META, "updated": updated}


def codes(p):
    return [g.code for g in p.gaps]


def test_the_bands_are_3_and_10_days():
    assert (ACTIONS_FRESH_DAYS, ACTIONS_MAX_AGE_DAYS) == (3, 10) and REQUIRED_PHRASES["actions_aging"] == "may be missing"


# ================================================================ why did it move
@pytest.mark.parametrize("updated,age", [("2026-11-10", 0), ("2026-11-09", 1), ("2026-11-07", 3)])
def test_a_copy_up_to_three_days_old_gives_an_answer_without_a_caveat(updated, age):
    p = assembler(build_store(meta=meta(updated))).why_moved("acme")
    assert p.status == "ok" and "actions_aging" not in codes(p)


@pytest.mark.parametrize("updated,age", [("2026-11-06", 4), ("2026-11-01", 9), ("2026-10-31", 10)])
def test_a_copy_four_to_ten_days_old_gives_the_answer_with_a_last_refreshed_line(updated, age):
    p = assembler(build_store(meta=meta(updated))).why_moved("acme")
    assert p.status == "ok" and [f.value for f in p.facts][2] == "+8.91%"            # the number is still given
    gap = [g for g in p.gaps if g.code == "actions_aging"]
    assert len(gap) == 1 and gap[0].level == "limit" and f"({age} days ago)" in gap[0].text
    assert gap[0].text.startswith("Corporate actions were last refreshed on ") and "may be missing" in gap[0].text


def test_the_exact_wording_and_the_line_in_the_fallback_text():
    p = assembler(build_store(meta=meta("2026-11-06"))).why_moved("acme")
    assert [g.text for g in p.gaps if g.code == "actions_aging"] == [GAP4]
    text = fallback_text(p)
    assert GAP4 in text.splitlines() and validate_text(text, p) == []


def test_a_text_that_drops_the_caveat_is_rejected():
    p = assembler(build_store(meta=meta("2026-11-06"))).why_moved("acme")
    problems = validate_text(fallback_text(p).replace(GAP4, ""), p)
    assert "required caveat missing (actions_aging): include 'may be missing'" in problems


def test_a_copy_older_than_ten_days_is_refused():
    p = assembler(build_store(meta=meta("2026-10-30"))).why_moved("acme")
    assert p.status == "refused" and p.facts == () and codes(p) == ["actions_unavailable"]


def test_the_whole_bot_answer_carries_the_line():
    provider = Scripted({"why is acme up today": ToolCall("why_moved", {"query": "acme"})}, [SUMMARY])
    bot = Bot(assembler(build_store(meta=meta("2026-11-06")), FULL_NSE(), FULL_NEWS()), Chain([provider]), RESOLVER, now=lambda: NOW)
    ans = bot.ask("why is acme up today")
    assert ans.kind == "move" and ans.text.startswith(SUMMARY) and GAP4 in ans.text.splitlines()


# ================================================================ returns, comparisons, events
def test_a_return_carries_the_line_and_is_refused_when_too_old():
    p = assembler(build_store(meta=meta("2026-11-06"))).period_return("acme", start="2026-11-05")
    assert p.status == "ok" and [g.text for g in p.gaps if g.code == "actions_aging"] == [GAP4]
    assert GAP4 in fallback_text(p).splitlines()
    fresh = assembler(build_store(meta=meta("2026-11-09"))).period_return("acme", start="2026-11-05")
    assert fresh.status == "ok" and "actions_aging" not in codes(fresh)
    old = assembler(build_store(meta=meta("2026-10-30"))).period_return("acme", start="2026-11-05")
    assert old.status == "refused" and codes(old) == ["actions_unavailable"]


def test_a_comparison_of_two_stocks_carries_the_line_once():
    store = compare_store()
    store.set_actions([], {**COMPARE_META, "updated": "2026-11-16"})                 # 5 days before COMPARE_NOW (21 Nov)
    p = Assembler(store, FakeNse(), FakeNews(), COMPARE_RESOLVER, now=lambda: COMPARE_NOW).compare_returns(["tcs", "infosys"], "1y")
    assert p.status == "ok" and codes(p).count("actions_aging") == 1
    assert [g.text for g in p.gaps if g.code == "actions_aging"][0].endswith("(5 days ago); a split, bonus or similar action "
                                                                              "announced since then may be missing, so a large move could partly be an adjustment.")
    store.set_actions([], {**COMPARE_META, "updated": "2026-11-20"})
    q = Assembler(store, FakeNse(), FakeNews(), COMPARE_RESOLVER, now=lambda: COMPARE_NOW).compare_returns(["tcs", "infosys"], "1y")
    assert "actions_aging" not in codes(q)


def test_the_filings_answer_flags_an_aging_list_of_upcoming_actions():
    old = assembler(build_store(meta=meta("2026-11-06")), FULL_NSE(), FULL_NEWS()).events("acme")
    assert old.status == "ok" and codes(old).count("actions_aging") == 1
    fresh = assembler(build_store(meta=meta("2026-11-09")), FULL_NSE(), FULL_NEWS()).events("acme")
    assert "actions_aging" not in codes(fresh)
    assert old.evidence_complete == fresh.evidence_complete                           # the caveat does not make the answer 'incomplete'
