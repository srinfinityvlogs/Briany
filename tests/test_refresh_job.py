# SPDX-License-Identifier: Apache-2.0
"""The scheduled corporate-actions refresh. NSE answers a GitHub runner with HTTP 403 for a while now and then (seen on 24 Nov and on
3 Dec 2026, on the actions, FII/DII and deals feeds). Before: one 403 crashed the run with a traceback although the stored copy was
fine. Now: the job waits and asks again, never touches the stored copy on failure, and goes red only when that copy is about to
be too old (the bot refuses every price-move and return answer once it is more than 3 days old)."""
import fakeredis
import pytest

import briany.ingest as ingest_module
import briany.nse as nse_module
import briany.refresh_actions as ra
from briany.marketdata import ACTIONS_FRESH_DAYS, ACTIONS_MAX_AGE_DAYS, load_blockers
from briany.nse import NseError
from briany.refresh_actions import RED_AFTER_DAYS, refresh_job
from briany.store import MemoryStore, RedisStore
from test_actions_store import ACTIONS, META

TODAY = "2026-11-08"
FRESH = {**META, "updated": "2026-11-07"}      # 1 day old
AGING = {**META, "updated": "2026-11-06"}      # 2 days old
OLD = {**META, "updated": "2026-11-04"}        # 4 days old: answers already carry the caveat line
VERY_OLD = {**META, "updated": "2026-10-20"}   # 19 days old: the bot refuses


class Scripted:
    """corporate_actions_all answers from a script: an exception is raised, a list is returned as the actions."""

    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), 0

    def corporate_actions_all(self, symbol=None, start=None, end=None, indexes=None, strict=False):
        self.calls += 1
        item = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(item, Exception):
            raise item
        return item, {"equities": {"raw": 1, "parsed": 1}}


BLOCK = NseError("HTTP 403 from NSE (corporates-corporateActions)")


@pytest.fixture(params=["memory", "redis"])
def store(request):
    return MemoryStore() if request.param == "memory" else RedisStore(fakeredis.FakeRedis(decode_responses=True))


def job(store, nse, **kw):
    sleeps, lines = [], []
    code = refresh_job(store, nse, TODAY, sleep=sleeps.append, log=lines.append, min_records=3, **kw)
    return code, sleeps, lines


# ================================================================ it works, with or without a block on the way
def test_a_first_try_success_stores_the_copy_and_does_not_wait(store):
    code, sleeps, lines = job(store, Scripted(ACTIONS))
    assert (code, sleeps) == (0, []) and store.get_actions_meta()["updated"] == TODAY
    assert len(lines) == 1 and lines[0].startswith("corporate actions refreshed: 4 records")


def test_a_403_is_waited_out_30_then_90_seconds(store):
    code, sleeps, lines = job(store, Scripted(BLOCK, ACTIONS))
    assert (code, sleeps) == (0, [30]) and store.get_actions_meta()["updated"] == TODAY
    assert not any(l.startswith(("WARN", "ERROR")) for l in lines)
    code, sleeps, _ = job(MemoryStore(), Scripted(BLOCK, BLOCK, ACTIONS))
    assert (code, sleeps) == (0, [30, 90]) and ra.RETRY_WAITS == (30, 90)


def test_a_block_page_instead_of_json_is_retried_like_a_403():
    page = NseError("NSE returned a non-JSON page (corporates-corporateActions); possibly blocked")
    code, sleeps, _ = job(MemoryStore(), Scripted(page, ACTIONS))
    assert (code, sleeps) == (0, [30])


# ================================================================ it fails: the old copy stays, and red means "act now"
def test_a_persistent_block_with_a_fresh_copy_keeps_it_and_stays_green(store):
    store.set_actions(ACTIONS, FRESH)
    nse = Scripted(BLOCK)
    code, sleeps, lines = job(store, nse)
    assert (code, sleeps, nse.calls) == (0, [30, 90], 3)
    assert lines == ["WARN corporate actions not refreshed: HTTP 403 from NSE (corporates-corporateActions) (still refused after 2 retries)",
                     "WARN the stored copy from 2026-11-07 (1 day old) is still good; the next scheduled run will try again."]
    assert store.get_actions_meta() == FRESH and store.get_actions("AAA")[0].kind == "bonus"


def test_the_run_goes_red_one_day_before_answers_start_to_carry_a_caveat(store):
    assert (RED_AFTER_DAYS, ACTIONS_FRESH_DAYS, ACTIONS_MAX_AGE_DAYS) == (2, 3, 10)
    store.set_actions(ACTIONS, AGING)
    code, _, lines = job(store, Scripted(BLOCK))
    assert code == 1 and lines[-1] == ("ERROR the stored copy is from 2026-11-06 (2 days old). Beyond 3 days every price-move and "
                                       "return answer carries a warning that an action may be missing; beyond 10 days the bot refuses them.")
    assert load_blockers(store, "AAA", TODAY)[1] == "ok"                        # still answers without a word today
    store.set_actions(ACTIONS, OLD)
    assert job(store, Scripted(BLOCK))[0] == 1 and store.get_actions_meta() == OLD
    assert load_blockers(store, "AAA", TODAY)[1] == "ok"                        # 4 days old: answers, with the caveat line
    store.set_actions(ACTIONS, VERY_OLD)
    assert job(store, Scripted(BLOCK))[0] == 1
    assert load_blockers(store, "AAA", TODAY)[1].startswith("actions_unavailable")


def test_no_stored_copy_at_all_is_red(store):
    code, _, lines = job(store, Scripted(BLOCK))
    assert code == 1 and lines[-1] == "ERROR no corporate-actions copy is stored; the bot cannot answer price questions."


def test_only_blocks_are_retried_not_server_errors_or_an_implausibly_small_answer(store):
    store.set_actions(ACTIONS, FRESH)
    for err in (NseError("HTTP 500 from NSE (x)"), NseError("network error (URLError) from NSE (x)")):
        code, sleeps, lines = job(store, Scripted(err))
        assert (code, sleeps) == (0, []) and lines[0] == f"WARN corporate actions not refreshed: {err}"
    code, sleeps, lines = job(store, Scripted([ACTIONS[0]]))                       # 1 record < min_records
    assert (code, sleeps) == (0, []) and "only 1 corporate actions fetched" in lines[0]
    assert store.get_actions_meta() == FRESH


# ================================================================ the scheduled command
@pytest.fixture
def cli(monkeypatch):
    class Client:
        def info(self, section):
            raise RuntimeError("no memory report")
    store = MemoryStore()
    monkeypatch.setattr(ingest_module, "connect", lambda: (Client(), store, type("S", (), {
        "redis_max_memory_mb": 0.0, "nse_min_interval_seconds": 0.0})()))
    monkeypatch.setattr(ra, "RETRY_WAITS", ())                                      # no real waiting in a test
    return store


def test_the_command_exits_zero_on_success_and_with_a_fresh_copy_but_one_on_an_aging_copy(cli, monkeypatch):
    monkeypatch.setattr(nse_module, "NseClient", lambda **kw: Scripted(ACTIONS))
    monkeypatch.setattr(ra, "MIN_RECORDS", 3)
    ingest_module.main(["--refresh-actions"])                                         # returns: no SystemExit
    assert cli.get_actions_meta() is not None
    monkeypatch.setattr(nse_module, "NseClient", lambda **kw: Scripted(BLOCK))
    cli.set_actions(ACTIONS, {**META, "updated": ingest_module.datetime.now(ingest_module.ZoneInfo("Asia/Kolkata")).date().isoformat()})
    ingest_module.main(["--refresh-actions"])                                         # fresh copy: warning only
    cli.set_actions(ACTIONS, META)                                                    # 2026-11-06: far too old today
    with pytest.raises(SystemExit) as e:
        ingest_module.main(["--refresh-actions"])
    assert e.value.code == 1
