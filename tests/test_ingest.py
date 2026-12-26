# SPDX-License-Identifier: Apache-2.0
import pytest

from datetime import date

from briany.ingest import (backfill, ingest_day, memory_report, prune_history, redis_url_problem,
                           redis_url_structure_problem, calendar_days, verify_closes)
from briany.marketdata import DataError
from briany.nsefiles import FetchError
from briany.store import MemoryStore

from helpers import make_csv

PRICES = {"RELIANCE": (1311.0, 1307.9, 19451679)}


def fake_fetch(files):
    calls = []

    def fetch(day):
        calls.append(day)
        v = files.get(day)
        if isinstance(v, Exception):
            raise v
        return v
    fetch.calls = calls
    return fetch


NOSLEEP = lambda s: None  # noqa: E731


def test_ingest_day_outcomes():
    store = MemoryStore()
    fetch = fake_fetch({"2026-11-04": make_csv("2026-11-04", PRICES)})
    assert ingest_day(store, "2026-11-04", fetch=fetch) == "stored"
    assert store.get_row("2026-11-04", "RELIANCE").close == 1311.0
    assert ingest_day(store, "2026-11-04", fetch=fetch) == "exists"
    assert fetch.calls == ["2026-11-04"]                       # second run did not download
    assert ingest_day(store, "2026-11-05", fetch=fetch) == "no_file"
    assert not store.has_day("2026-11-05")
    assert ingest_day(store, "2026-11-04", fetch=fetch, force=True) == "stored"


def test_retry_then_success_and_final_failure():
    store, text = MemoryStore(), make_csv("2026-11-04", PRICES)
    state = {"n": 0}

    def flaky(day):
        state["n"] += 1
        if state["n"] == 1:
            raise FetchError("HTTP 500")
        return text
    assert ingest_day(store, "2026-11-04", fetch=flaky, sleep=NOSLEEP) == "stored"
    with pytest.raises(FetchError):
        ingest_day(MemoryStore(), "2026-11-04", fetch=fake_fetch({"2026-11-04": FetchError("HTTP 403")}),
                   sleep=NOSLEEP)


def test_refuses_suspiciously_small_or_wrong_files():
    with pytest.raises(DataError):
        ingest_day(MemoryStore(), "2026-11-04",
                   fetch=fake_fetch({"2026-11-04": make_csv("2026-11-04", PRICES, pad=10)}))
    with pytest.raises(DataError):
        ingest_day(MemoryStore(), "2026-11-04",
                   fetch=fake_fetch({"2026-11-04": make_csv("2026-11-03", PRICES)}))


def test_calendar_days_include_weekends():
    assert list(calendar_days("2026-11-06", "2026-11-10")) == [
        "2026-11-06", "2026-11-07", "2026-11-08", "2026-11-09", "2026-11-10"]


def test_backfill_counts_and_polite_sleeps():
    store, slept, logs = MemoryStore(), [], []
    files = {"2026-11-06": make_csv("2026-11-06", PRICES),
             "2026-11-09": None,                                   # holiday
             "2026-11-10": make_csv("2026-11-10", PRICES)}
    store.put_day("2026-11-10", {"X": None})                       # already stored
    counts = backfill(store, "2026-11-06", "2026-11-10", fetch=fake_fetch(files),
                      min_interval=1.0, sleep=slept.append, log=logs.append)
    # 06 stored; 07 (Sat), 08 (Sun) and 09 (holiday) have no file; 10 already stored
    assert dict(counts) == {"stored": 1, "no_file": 3, "exists": 1}
    assert slept == [1.0] * 4                                      # no sleep for the skipped day
    assert len(logs) == 5


def test_backfill_stores_a_special_weekend_session():
    files = {"2026-02-01": make_csv("2026-02-01", PRICES)}         # a Sunday special session
    store = MemoryStore()
    backfill(store, "2026-01-31", "2026-02-02", fetch=fake_fetch(files), sleep=NOSLEEP,
             log=lambda *_: None)
    assert store.all_days() == ["2026-02-01"]


def test_backfill_stops_on_block():
    files = {"2026-11-06": FetchError("HTTP 403 for 2026-11-06")}
    with pytest.raises(FetchError):
        backfill(MemoryStore(), "2026-11-06", "2026-11-10", fetch=fake_fetch(files),
                 sleep=NOSLEEP, log=lambda *_: None)


def test_redis_url_problem_hints_never_echo_the_value():
    assert redis_url_problem("rediss://default:pw@host:6379") is None
    assert redis_url_problem("redis://localhost:6379") is None
    cases = {
        "https://abc.upstash.io": "REST",
        "redis-cli --tls -u rediss://default:SECRETPW@h:6379": "spaces",
        '"rediss://default:SECRETPW@h:6379"': "quote",
        "REDIS_URL=rediss://default:SECRETPW@h:6379": "NAME=",
        "SECRETPW@host.upstash.io": "host and a password",
    }
    for value, word in cases.items():
        msg = redis_url_problem(value)
        assert word in msg and "SECRETPW" not in msg and "upstash" not in msg


def test_structure_check_catches_missing_host_and_never_echoes():
    ok = "rediss://default:pw@host.example.com:6379"
    assert redis_url_structure_problem(ok) is None
    assert redis_url_structure_problem("redis://default:pw@host.example.com") is None   # default port
    bad = {
        "redis://default:SECRETPW": "no @HOST:PORT",                       # the real-world mistake
        "redis://default:SECRETPW@host:notaport": "not a number",
        "redis://default:SECRETPW@:6379": "host is missing",
    }
    for value, word in bad.items():
        msg = redis_url_structure_problem(value)
        assert word in msg and "SECRETPW" not in msg


def test_memory_report_handles_unsupported_servers():
    class Ok:
        def info(self, section):
            return {"used_memory": 5_000_000, "maxmemory": 30_000_000}

    class Broken:
        def info(self, section):
            raise RuntimeError("INFO not supported")
    assert memory_report(Ok()) == (5_000_000, 30_000_000)
    assert memory_report(Broken()) is None


def test_memory_report_falls_back_to_configured_cap():
    class NoLimit:
        def info(self, section):
            return {"used_memory": 2_400_000, "maxmemory": 0}
    assert memory_report(NoLimit()) == (2_400_000, 0)
    assert memory_report(NoLimit(), 30) == (2_400_000, 30_000_000)


def test_prune_history_uses_latest_stored_day_not_the_clock():
    from briany.marketdata import PriceRow
    s = MemoryStore()
    for d in ("2025-01-02", "2025-10-01", "2026-01-02", "2026-02-06"):
        s.put_day(d, {"A": PriceRow(1.0)})
    # latest = 2026-02-06; 380 days earlier = 2025-01-22 -> only 2025-01-02 is older
    assert prune_history(s, 380) == ["2025-01-02"]
    assert s.all_days() == ["2025-10-01", "2026-01-02", "2026-02-06"]
    assert prune_history(MemoryStore(), 380) == []


def test_prune_history_never_exceeds_per_run_cap():
    from briany.marketdata import PriceRow
    s = MemoryStore()
    for i in range(60):
        s.put_day(f"2024-01-{i % 28 + 1:02d}" if i < 28 else f"2024-02-{i - 27:02d}", {"A": PriceRow(1.0)})
    s.put_day("2026-02-06", {"A": PriceRow(1.0)})
    assert len(prune_history(s, 380, max_per_run=10)) == 10


# ---------------------------------------------------------------- verify_closes (the watchdog behind verify-prices)
class Days:
    def __init__(self, days):
        self.days = set(days)

    def has_day(self, day):
        return day in self.days


MON = date(2026, 12, 14)                      # a Monday; the weekdays before it are 11, 10, 9, 8, 7, 4, 3, 2, 1 Dec and 30 Nov
WEEKDAYS = ["2026-12-11", "2026-12-10", "2026-12-09", "2026-12-08", "2026-12-07",
            "2026-12-04", "2026-12-03", "2026-12-02", "2026-12-01", "2026-11-30"]


def test_when_every_weekday_is_stored_nothing_is_asked_of_nse_and_weekends_are_skipped():
    fetch = fake_fetch({})
    assert verify_closes(Days(WEEKDAYS), MON, fetch=fetch, log=lambda s: None) == []
    assert fetch.calls == []                                   # nothing to ask; 12-13 and 12-12 (Sun, Sat) never looked at


def test_a_day_that_is_not_stored_and_has_no_nse_file_is_a_holiday_not_a_problem():
    stored = [d for d in WEEKDAYS if d != "2026-12-03"]
    fetch = fake_fetch({})                                     # NSE answers 404 (None) for 3 Dec
    assert verify_closes(Days(stored), MON, fetch=fetch, log=lambda s: None) == [] and fetch.calls == ["2026-12-03"]


def test_a_day_that_NSE_has_but_the_store_lacks_is_a_problem():
    stored = [d for d in WEEKDAYS if d != "2026-12-10"]
    fetch = fake_fetch({"2026-12-10": "csv text"})
    assert verify_closes(Days(stored), MON, fetch=fetch, log=lambda s: None) == ["2026-12-10: NSE has the file but it is not stored"]


def test_a_refused_question_to_nse_is_a_problem_with_the_reason():
    stored = [d for d in WEEKDAYS if d != "2026-12-11"]
    fetch = fake_fetch({"2026-12-11": FetchError("network timeout")})
    assert verify_closes(Days(stored), MON, fetch=fetch, log=lambda s: None) == [
        "2026-12-11: could not ask NSE whether it has the file (network timeout)"]


def test_four_newest_weekdays_in_a_row_without_any_file_is_a_problem_but_three_is_not():
    four = [d for d in WEEKDAYS if d not in WEEKDAYS[:4]]      # 11, 10, 9, 8 Dec missing and no files
    assert verify_closes(Days(four), MON, fetch=fake_fetch({}), log=lambda s: None) == [
        "NSE has no file for the newest 4 weekdays (2026-12-08 .. 2026-12-11): a very long holiday, or NSE moved its files"]
    three = [d for d in WEEKDAYS if d not in WEEKDAYS[:3]]
    assert verify_closes(Days(three), MON, fetch=fake_fetch({}), log=lambda s: None) == []


def test_only_the_newest_run_of_quiet_days_counts_toward_the_limit():
    # 11 Dec stored, then 10, 9, 8, 7 Dec all without files: an old gap, not a current silence
    stored = ["2026-12-11"] + WEEKDAYS[5:]
    assert verify_closes(Days(stored), MON, fetch=fake_fetch({}), log=lambda s: None) == []


def test_the_window_is_the_last_ten_weekdays_by_default_and_can_be_changed():
    fetch = fake_fetch({})
    verify_closes(Days([]), MON, fetch=fetch, window=3, log=lambda s: None)
    assert fetch.calls == ["2026-12-11", "2026-12-10", "2026-12-09"]
