# SPDX-License-Identifier: Apache-2.0
"""US series and meta in the memory store and in Redis: identical behaviour, replaced as a unit, NSE keys untouched."""
import fakeredis
import pytest

from briany.store import MemoryStore, RedisStore

ROWS = [["2026-11-25", 113.9, 114.83, 110.5, 109.63, 1500000], ["2026-11-27", 1105.0, 1150.25, 1096.33, 1139.01, 12]]


@pytest.fixture(params=["memory", "redis"])
def store(request):
    return MemoryStore() if request.param == "memory" else RedisStore(fakeredis.FakeRedis(decode_responses=True))


def test_a_series_and_its_meta_come_back_exactly(store):
    meta = {"v": 1, "latest_day": "2026-11-27", "splits": {"NVDA": [["2024-06-10", 10.0, 1.0]]}}
    store.put_us_source("alpaca", {"NVDA": ROWS}, meta)
    assert store.get_us_series("NVDA") == ROWS
    assert store.get_us_meta("alpaca") == meta
    assert store.us_series_bytes("NVDA") > 0


def test_what_was_never_stored_is_empty_not_an_error(store):
    assert store.get_us_series("NOPE") == [] and store.get_us_meta("alpaca") is None and store.us_series_bytes("NOPE") == 0


def test_a_new_refresh_replaces_the_series_and_leaves_the_other_source_alone(store):
    store.put_us_source("alpaca", {"SPY": ROWS}, {"latest_day": "old"})
    store.put_us_source("yahoo", {"^GSPC": ROWS[:1]}, {"latest_day": "idx"})
    store.put_us_source("alpaca", {"SPY": ROWS[1:]}, {"latest_day": "new"})
    assert store.get_us_series("SPY") == ROWS[1:] and store.get_us_meta("alpaca") == {"latest_day": "new"}
    assert store.get_us_series("^GSPC") == ROWS[:1] and store.get_us_meta("yahoo") == {"latest_day": "idx"}


def test_the_us_keys_never_touch_the_nse_keys():
    client = fakeredis.FakeRedis(decode_responses=True)
    s = RedisStore(client)
    s.put_us_source("alpaca", {"SPY": ROWS, "AAPL": ROWS}, {"latest_day": "2026-11-27"})
    assert sorted(client.keys("*")) == ["usz:meta:alpaca", "usz:s:AAPL", "usz:s:SPY"]
    assert s.latest_day() is None and s.flow_days() == []


class SpyPipe:
    def __init__(self, real, log):
        self.real, self.log = real, log

    def set(self, key, value):
        self.log.append(key)
        return self.real.set(key, value)

    def execute(self):
        return self.real.execute()


def test_redis_replaces_a_source_in_one_transaction_with_the_meta_last():
    client, order, flags = fakeredis.FakeRedis(decode_responses=True), [], []
    real_pipeline = client.pipeline

    def spy(transaction=True, **kw):
        flags.append(transaction)
        return SpyPipe(real_pipeline(transaction=transaction), order)

    client.pipeline = spy
    RedisStore(client).put_us_source("alpaca", {"A": ROWS, "B": ROWS}, {"latest_day": "x"})
    assert flags == [True]                                       # MULTI/EXEC: all of it or none of it
    assert order == ["usz:s:A", "usz:s:B", "usz:meta:alpaca"]    # the meta last: a reader never sees it ahead of its data
