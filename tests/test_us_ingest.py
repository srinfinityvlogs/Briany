# SPDX-License-Identifier: Apache-2.0
"""US ingest: what is stored, and above all what is NOT stored when something is off. HTTP is faked; payloads come from
us_helpers (shapes seen in the capture runs of 28 and 29 Nov 2026) and every expectation is written by hand."""
import copy
from datetime import datetime
from types import SimpleNamespace

import fakeredis
import pytest

import briany.ingest as ingest_module
from briany import us_data as D
from briany import us_sources as S
from briany.store import MemoryStore, RedisStore
from briany.us_ingest import ingest_alpaca, ingest_us, ingest_yahoo, main, us_report, verify_us
from us_helpers import (AAPL_SPLIT, FakeSession, FakeYahoo, Resp, alpaca_payload, good_session, good_yahoo, shift,
                        splits_payload, yahoo_payload)

HEADERS = S.alpaca_headers("KEYID", "SECRETVALUE")
NOW = datetime(2026, 11, 28, 9, 0, tzinfo=D.ET)          # Saturday morning in New York: Friday 27 Nov is final
LATER = datetime(2026, 11, 28, 10, 0, tzinfo=D.ET)
NOSLEEP = lambda s: None


@pytest.fixture(params=["memory", "redis"])
def store(request):
    return MemoryStore() if request.param == "memory" else RedisStore(fakeredis.FakeRedis(decode_responses=True))


def run_alpaca(store, session=None, now=NOW, sleeps=None):
    return ingest_alpaca(store, session or good_session(), HEADERS, now, sleep=(sleeps.append if sleeps is not None else NOSLEEP))


def run_all(store, session=None, yahoo=None, now=NOW, sleeps=None):
    return ingest_us(store, session or good_session(), HEADERS, yahoo or good_yahoo(), now=now,
                     sleep=(sleeps.append if sleeps is not None else NOSLEEP))


def route(**kw):
    return FakeSession({"/v2/stocks/bars": kw.get("bars", [Resp(200, alpaca_payload())]),
                        "/v1/corporate-actions": kw.get("splits", [Resp(200, splits_payload())])})


# ================================================================ a good day
def test_a_good_run_stores_nine_series_and_the_meta(store):
    session = good_session(splits=splits_payload(AAPL_SPLIT))
    lines, errors, latest = run_alpaca(store, session)
    assert (errors, latest) == (0, "2026-11-27")
    assert lines == ["ok   alpaca: 9 symbols, 2340 bars, newest day 2026-11-27"]
    spy = store.get_us_series("SPY")
    assert len(spy) == 260 and spy[0][0] == "2025-12-01"
    assert spy[-1] == ["2026-11-27", 358.5, 360.0, 358.0, 359.0, 1259]
    meta = store.get_us_meta("alpaca")
    assert meta["symbols"]["KO"] == {"first": "2025-12-01", "last": "2026-11-27", "rows": 260}
    assert (meta["feed"], meta["adjustment"], meta["latest_day"]) == ("sip", "split", "2026-11-27")
    assert meta["splits"] == {"AAPL": [["2026-02-02", 4.0, 1.0]]}


def test_the_requests_ask_for_the_sip_feed_with_split_adjustment_and_keep_the_keys_in_headers():
    session = good_session()
    run_alpaca(MemoryStore(), session)
    bars, splits = session.calls_to("/v2/stocks/bars")[0], session.calls_to("/v1/corporate-actions")[0]
    assert bars["params"] == {"symbols": "SPY,QQQ,DIA,IWM,AAPL,MSFT,NVDA,JPM,KO", "timeframe": "1Day", "start": "2025-10-24",
                              "adjustment": "split", "feed": "sip", "limit": 10000, "sort": "asc"}
    assert splits["params"] == {"symbols": "SPY,QQQ,DIA,IWM,AAPL,MSFT,NVDA,JPM,KO", "types": "forward_split",
                                "start": "2025-10-24", "end": "2026-11-28"}
    for call in session.calls:
        assert call["headers"]["APCA-API-KEY-ID"] == "KEYID" and call["headers"]["APCA-API-SECRET-KEY"] == "SECRETVALUE"
        assert "KEYID" not in call["url"] and "SECRETVALUE" not in str(call["params"])


def test_every_run_replaces_the_whole_window(store):
    run_alpaca(store)
    first_asof = store.get_us_meta("alpaca")["asof"]
    session = good_session(alpaca_payload(last_day="2026-12-04"))
    lines, errors, latest = run_alpaca(store, session, now=datetime(2026, 12, 5, 9, 0, tzinfo=D.ET))
    assert (errors, latest) == (0, "2026-12-04") and not [l for l in lines if l.startswith(("WARN", "ERROR"))]
    assert len(store.get_us_series("SPY")) == 265 and store.get_us_series("SPY")[-1][0] == "2026-12-04"
    assert store.get_us_meta("alpaca")["asof"] == "2026-12-05T14:00:00+00:00" != first_asof


# ================================================================ what is refused (and the old data stays)
def test_a_missing_symbol_writes_nothing_and_keeps_the_old_data(store):
    run_alpaca(store)
    before = (store.get_us_meta("alpaca"), store.get_us_series("KO"))
    payload = alpaca_payload(symbols=[s for s in D.ALPACA_SYMBOLS if s != "KO"], last_day="2026-12-04")
    lines, errors, latest = run_alpaca(store, good_session(payload), now=datetime(2026, 12, 5, 9, 0, tzinfo=D.ET))
    assert errors == 1 and latest is None
    assert lines == ["ERROR KO: no bars returned", "nothing written: the stored data is unchanged"]
    assert (store.get_us_meta("alpaca"), store.get_us_series("KO")) == before
    assert store.get_us_series("SPY")[-1][0] == "2026-11-27"


def test_symbols_that_end_on_different_days_write_nothing(store):
    payload = alpaca_payload()
    payload["bars"]["AAPL"] = alpaca_payload(last_day="2026-11-25")["bars"]["AAPL"]
    lines, errors, _ = run_alpaca(store, good_session(payload))
    assert errors == 1 and lines[0] == "ERROR AAPL: newest bar 2026-11-25 differs from SPY's 2026-11-27"
    assert store.get_us_meta("alpaca") is None and store.get_us_series("SPY") == []


def test_a_response_older_than_the_stored_data_is_refused(store):
    run_alpaca(store)
    meta = store.get_us_meta("alpaca")
    lines, errors, _ = run_alpaca(store, good_session(alpaca_payload(last_day="2026-11-25")), now=LATER)
    assert errors == 1
    assert lines[0] == "ERROR newest bar 2026-11-25 is older than the stored 2026-11-27; the response looks stale"
    assert store.get_us_meta("alpaca") == meta


def test_a_bar_dated_today_is_not_stored_until_18_00_eastern(store):
    friday_3pm = datetime(2026, 11, 27, 15, 0, tzinfo=D.ET)
    lines, errors, latest = run_alpaca(store, now=friday_3pm)
    assert (errors, latest) == (0, "2026-11-26")
    assert lines[0] == "note dropped 9 bar(s) dated today: not final before 18:00 ET"
    assert len(store.get_us_series("SPY")) == 259
    lines, errors, latest = run_alpaca(store, now=datetime(2026, 11, 27, 18, 0, tzinfo=D.ET))
    assert (errors, latest) == (0, "2026-11-27") and not any("dropped" in l for l in lines)
    assert len(store.get_us_series("SPY")) == 260


def test_bad_bars_write_nothing(store):
    cases = []
    p = alpaca_payload(); del p["bars"]["SPY"][0]["o"]; cases.append((p, "ERROR SPY 2025-12-01: bad open None"))
    p = alpaca_payload(); p["bars"]["SPY"][0]["t"] = "2025-12-01T14:30:00Z"
    cases.append((p, "ERROR unexpected bar timestamp '2025-12-01T14:30:00Z' (expected Eastern midnight, 04:00Z or 05:00Z)"))
    p = alpaca_payload(); p["bars"]["SPY"][5]["c"] = 0; cases.append((p, "ERROR SPY 2025-12-08: bad close 0"))
    cases.append(({"oops": 1}, "ERROR alpaca bars: unexpected response shape"))
    for payload, expected in cases:
        lines, errors, _ = run_alpaca(store, good_session(payload))
        assert (errors, lines) == (1, [expected])
        assert store.get_us_meta("alpaca") is None


# ================================================================ pages, retries, errors
def test_pages_are_followed_and_merged_in_order(store):
    full = alpaca_payload()["bars"]
    page1 = {"bars": {s: rows[:130] for s, rows in full.items()}, "next_page_token": "abc"}
    page2 = {"bars": {s: rows[130:] for s, rows in full.items()}, "next_page_token": None}
    session = route(bars=[Resp(200, page1), Resp(200, page2)])
    lines, errors, _ = run_alpaca(store, session)
    calls = session.calls_to("/v2/stocks/bars")
    assert errors == 0 and len(calls) == 2
    assert "page_token" not in calls[0]["params"] and calls[1]["params"]["page_token"] == "abc"
    assert store.get_us_series("SPY") == [[b["t"][:10], b["o"], b["h"], b["l"], b["c"], b["v"]] for b in full["SPY"]]


def test_a_source_that_never_stops_paging_is_an_error(store):
    page = {"bars": {s: rows[:3] for s, rows in alpaca_payload()["bars"].items()}, "next_page_token": "again"}
    session = route(bars=[Resp(200, page)])
    lines, errors, _ = run_alpaca(store, session)
    assert lines == ["ERROR alpaca bars: still more pages after 20"] and errors == 1
    assert len(session.calls_to("/v2/stocks/bars")) == S.MAX_PAGES and store.get_us_meta("alpaca") is None


def test_a_429_is_waited_out_and_a_persistent_one_is_an_error(store):
    sleeps = []
    lines, errors, _ = run_alpaca(store, route(bars=[Resp(429), Resp(429), Resp(200, alpaca_payload())]), sleeps=sleeps)
    assert errors == 0 and sleeps == [15, 60] and S.RETRY_WAITS == (15, 60)
    sleeps.clear()
    lines, errors, _ = run_alpaca(MemoryStore(), route(bars=[Resp(429)]), sleeps=sleeps)
    assert lines == ["ERROR alpaca bars: HTTP 429 (still refused after 2 retries)"] and errors == 1 and sleeps == [15, 60]


def test_other_http_errors_are_not_retried():
    sleeps = []
    for status in (401, 403, 404, 422):
        lines, errors, _ = run_alpaca(MemoryStore(), route(bars=[Resp(status)]), sleeps=sleeps)
        assert lines == [f"ERROR alpaca bars: HTTP {status}"] and errors == 1
    assert sleeps == []


def test_a_server_error_is_retried_and_a_non_json_answer_is_named():
    sleeps = []
    lines, errors, _ = run_alpaca(MemoryStore(), route(bars=[Resp(503), Resp(200, alpaca_payload())]), sleeps=sleeps)
    assert errors == 0 and sleeps == [15]
    lines, errors, _ = run_alpaca(MemoryStore(), route(bars=[Resp(200, None)]))
    assert lines == ["ERROR alpaca bars: the response is not JSON"]


def test_a_network_error_prints_its_type_and_never_its_text():
    sleeps = []
    boom = ConnectionError("failed to reach https://data.alpaca.markets with SECRETVALUE and KEYID")
    lines, errors, _ = run_alpaca(MemoryStore(), route(bars=[boom]), sleeps=sleeps)
    assert lines == ["ERROR alpaca bars: network error (ConnectionError)"] and sleeps == [15, 60]
    assert "SECRETVALUE" not in str(lines) and "KEYID" not in str(lines)


# ================================================================ splits and re-adjusted history
def test_a_splits_failure_keeps_the_previous_list_and_still_refreshes_the_prices(store):
    run_alpaca(store, good_session(splits=splits_payload(AAPL_SPLIT)))
    first = store.get_us_meta("alpaca")
    session = route(bars=[Resp(200, alpaca_payload(last_day="2026-12-04"))], splits=[Resp(503)])
    lines, errors, _ = run_alpaca(store, session, now=datetime(2026, 12, 5, 9, 0, tzinfo=D.ET))
    assert errors == 0
    assert "WARN alpaca splits: HTTP 503 (still refused after 2 retries); keeping the previous split list" in lines
    meta = store.get_us_meta("alpaca")
    assert meta["splits"] == first["splits"] and meta["splits_asof"] == first["splits_asof"]
    assert meta["latest_day"] == "2026-12-04"
    lines, errors, _ = run_alpaca(MemoryStore(), route(splits=[Resp(403)]))
    assert errors == 0 and "WARN alpaca splits: HTTP 403; keeping the previous split list" in lines


def test_earlier_closes_that_change_without_a_new_split_are_a_warning_but_are_stored(store):
    run_alpaca(store)
    lines, errors, _ = run_alpaca(store, good_session(shift(alpaca_payload(), "AAPL", 50)), now=LATER)
    assert errors == 0
    assert lines == ["WARN AAPL: 260 earlier close(s) changed by more than 0.5% and no new split is listed",
                     "ok   alpaca: 9 symbols, 2340 bars, newest day 2026-11-27"]
    assert store.get_us_series("AAPL")[-1][4] == 409.0 and store.get_us_series("SPY")[-1][4] == 359.0


def test_earlier_closes_that_change_with_a_new_split_are_only_a_note(store):
    run_alpaca(store)
    session = good_session(shift(alpaca_payload(), "AAPL", 50), splits_payload(AAPL_SPLIT))
    lines, errors, _ = run_alpaca(store, session, now=LATER)
    assert errors == 0
    assert lines[0] == "note AAPL: 260 earlier close(s) re-adjusted for the split ex-dated 2026-02-02"
    assert not any(l.startswith("WARN") for l in lines)
    # the split is stored now, so it is no longer new: a history that changes again is a warning
    again, _, _ = run_alpaca(store, good_session(alpaca_payload(), splits_payload(AAPL_SPLIT)), now=LATER)
    assert again[0] == "WARN AAPL: 260 earlier close(s) changed by more than 0.5% and no new split is listed"


# ================================================================ Yahoo index levels (optional)
def test_four_indices_are_stored_lined_up_with_the_stocks(store):
    sleeps, yahoo = [], FakeYahoo({s: yahoo_payload(last_day="2026-11-30") for s in D.YAHOO_INDICES})   # Monday: one day too many
    lines, errors = run_all(store, yahoo=yahoo, sleeps=sleeps)
    assert errors == 0 and lines[-1] == "ok   yahoo: 4 indices, newest day 2026-11-27"
    meta = store.get_us_meta("yahoo")
    assert sorted(meta["symbols"]) == sorted(D.YAHOO_INDICES) and meta["latest_day"] == "2026-11-27"
    assert len(store.get_us_series("^GSPC")) == 260                      # 30 Nov is after the stocks' newest day: dropped
    assert store.get_us_series("^VIX")[-1] == ["2026-11-27", 358.5, 360.0, 358.0, 359.0, 1259]
    assert len(yahoo.calls) == 4 and "%5EGSPC" in yahoo.calls[0] and sleeps == [1.0, 1.0, 1.0]


def test_a_yahoo_failure_is_a_warning_and_never_an_error(store):
    sleeps = []
    lines, errors = run_all(store, yahoo=FakeYahoo({s: Resp(429) for s in D.YAHOO_INDICES}), sleeps=sleeps)
    assert errors == 0 and store.get_us_meta("alpaca")["latest_day"] == "2026-11-27"
    assert "WARN yahoo ^GSPC: HTTP 429 (still refused after 2 retries)" in lines
    assert lines[-1] == "WARN yahoo: not every index could be read; nothing written, the stored index data is unchanged"
    assert store.get_us_meta("yahoo") is None and S.YAHOO_WAITS == (5, 20)
    assert sleeps[:3] == [5, 20, 1.0]


def test_indices_are_replaced_all_or_nothing(store):
    run_all(store)
    before = (store.get_us_meta("yahoo"), store.get_us_series("^GSPC"))
    charts = {s: yahoo_payload() for s in D.YAHOO_INDICES}
    charts["^VIX"] = Resp(429)
    lines, errors = run_all(store, yahoo=FakeYahoo(charts), now=LATER)
    assert errors == 0 and "WARN yahoo ^VIX: HTTP 429 (still refused after 2 retries)" in lines
    assert (store.get_us_meta("yahoo"), store.get_us_series("^GSPC")) == before


def test_a_missing_curl_cffi_is_one_warning_and_not_retried(store):
    def no_library(url, timeout=25):
        raise ImportError("No module named 'curl_cffi'")
    sleeps = []
    lines, errors = run_all(store, yahoo=no_library, sleeps=sleeps)
    assert errors == 0 and lines[-1] == "WARN yahoo: curl_cffi is not installed; index levels skipped"
    assert sleeps == [] and store.get_us_meta("alpaca") is not None


def test_yahoo_is_skipped_when_there_is_no_alpaca_day_to_line_it_up_with(store):
    yahoo = good_yahoo()
    lines, errors = run_all(store, session=route(bars=[Resp(401)]), yahoo=yahoo)
    assert errors == 1 and lines == ["ERROR alpaca bars: HTTP 401", "WARN yahoo: skipped, no Alpaca data to line it up with"]
    assert yahoo.calls == []


def test_yahoo_lines_up_with_the_stored_day_when_alpaca_fails_today(store):
    run_all(store)
    yahoo = good_yahoo()
    lines, errors = run_all(store, session=route(bars=[Resp(503)]), yahoo=yahoo, now=LATER)
    assert errors == 1 and len(yahoo.calls) == 4 and lines[-1] == "ok   yahoo: 4 indices, newest day 2026-11-27"


def test_a_short_index_window_is_not_stored(store):
    lines, errors = run_all(store, yahoo=FakeYahoo({s: yahoo_payload(first_day="2026-04-01") for s in D.YAHOO_INDICES}))
    assert errors == 0 and "WARN yahoo ^GSPC: only 173 rows in the window (at least 200 expected)" in lines
    assert store.get_us_meta("yahoo") is None


def test_duplicate_index_days_are_merged_and_noted(store):
    charts = {s: yahoo_payload() for s in D.YAHOO_INDICES}
    res = charts["^GSPC"]["chart"]["result"][0]
    res["timestamp"].append(res["timestamp"][-1] + 3600)                     # a second row for 27 Nov, an hour later
    for k, v in (("open", 1.0), ("high", 2.0), ("low", 0.5), ("close", 500.0), ("volume", 7)):
        res["indicators"]["quote"][0][k].append(v)
    lines, errors = run_all(store, yahoo=FakeYahoo(charts))
    assert errors == 0 and "note yahoo ^GSPC: 1 duplicate day(s) merged" in lines
    assert len(store.get_us_series("^GSPC")) == 260 and store.get_us_series("^GSPC")[-1] == ["2026-11-27", 1.0, 2.0, 0.5, 500.0, 7]


# ================================================================ verify
def test_verify_is_green_after_a_good_run(store):
    run_all(store)
    lines, ok = verify_us(store, now=NOW)
    assert ok is True
    assert lines == ["alpaca: newest day 2026-11-27, 260 SPY bars from 2025-12-01, refreshed 2026-11-28T14:00:00+00:00",
                     "ok   the stored US prices are fresh, complete and agree on the newest day"]


def test_verify_with_nothing_stored_is_red(store):
    assert verify_us(store, now=NOW) == (["PROBLEM no US price data is stored (alpaca)"], False)


def test_verify_allows_four_days_and_no_more(store):
    run_all(store)
    assert verify_us(store, now=datetime(2026, 12, 1, 9, 0, tzinfo=D.ET))[1] is True           # 4 days after 27 Nov
    lines, ok = verify_us(store, now=datetime(2026, 12, 2, 9, 0, tzinfo=D.ET))
    assert ok is False and "PROBLEM the newest stored day 2026-11-27 is 5 days old (more than 4)" in lines


def test_verify_names_a_short_series_and_a_symbol_that_ends_early(store):
    run_all(store)
    meta = store.get_us_meta("alpaca")
    store.put_us_source("alpaca", {"KO": store.get_us_series("KO")[-100:], "JPM": store.get_us_series("JPM")[:-1]}, meta)
    lines, ok = verify_us(store, now=NOW)
    assert ok is False
    assert "PROBLEM KO: only 100 bars stored (at least 200 expected)" in lines
    assert "PROBLEM JPM: newest stored bar 2026-11-26 differs from 2026-11-27" in lines


def test_verify_finds_a_hole_of_six_days_but_not_of_five(store):
    run_all(store)
    meta, spy = store.get_us_meta("alpaca"), store.get_us_series("SPY")
    # Friday 6 Mar 2026 .. Wednesday 11 Mar is 5 days (Monday and Tuesday missing); .. Thursday 12 Mar is 6 days
    five = [r for r in spy if r[0] not in ("2026-03-09", "2026-03-10")]
    six = [r for r in spy if r[0] not in ("2026-03-09", "2026-03-10", "2026-03-11")]
    store.put_us_source("alpaca", {"SPY": five}, meta)
    assert verify_us(store, now=NOW)[1] is True
    store.put_us_source("alpaca", {"SPY": six}, meta)
    lines, ok = verify_us(store, now=NOW)
    assert ok is False and "PROBLEM SPY has no bar between 2026-03-06 and 2026-03-12 (6 days)" in lines


def test_missing_or_lagging_index_levels_are_only_a_note(store):
    run_alpaca(store)
    lines, ok = verify_us(store, now=NOW)
    assert ok is True and "note index levels (yahoo) are not stored" in lines
    store.put_us_source("yahoo", {}, {"latest_day": "2026-11-24", "symbols": {}})
    lines, ok = verify_us(store, now=NOW)
    assert ok is True and "note index levels end on 2026-11-24, behind the stocks' 2026-11-27" in lines


# ================================================================ the report
def test_the_report_lists_sources_spans_sizes_and_splits(store):
    assert us_report(store) == ["alpaca: nothing stored", "yahoo: nothing stored"]
    run_all(store, session=good_session(splits=splits_payload(AAPL_SPLIT)))
    lines = us_report(store)
    assert "alpaca: refreshed 2026-11-28T14:00:00+00:00, newest day 2026-11-27" in lines
    assert any(l.startswith("  SPY: 260 bars 2025-12-01 .. 2026-11-27 (") and l.endswith(" KB)") for l in lines)
    assert "  splits AAPL: 2026-02-02 4-for-1" in lines
    assert any(l.startswith("yahoo: refreshed") for l in lines) and any(l.startswith("  ^GSPC: 260 bars") for l in lines)
    assert sum(1 for l in lines if l.startswith("  stored size:")) == 2
    assert ("  latest closes (2026-11-27): AAPL 359.00, DIA 359.00, IWM 359.00, JPM 359.00, KO 359.00, MSFT 359.00, "
            "NVDA 359.00, QQQ 359.00, SPY 359.00") in lines
    assert "  latest closes (2026-11-27): ^DJI 359.00, ^GSPC 359.00, ^IXIC 359.00, ^VIX 359.00" in lines
    assert [l for l in lines if "trading days as" in l] == [f"  {s}: same trading days as SPY" for s in sorted(D.YAHOO_INDICES)]


def test_the_report_names_index_days_that_spy_lacks_and_the_reverse(store):
    run_all(store)
    meta_alpaca, meta_yahoo = store.get_us_meta("alpaca"), store.get_us_meta("yahoo")
    spy = [r for r in store.get_us_series("SPY") if r[0] != "2026-03-09"]               # SPY has no bar that Monday
    gspc = [r for r in store.get_us_series("^GSPC") if r[0] != "2026-03-10"]            # ^GSPC has no row the next day
    store.put_us_source("alpaca", {"SPY": spy}, meta_alpaca)
    store.put_us_source("yahoo", {"^GSPC": gspc}, meta_yahoo)
    lines = us_report(store)
    assert "  ^GSPC: 1 day(s) with no SPY bar: 2026-03-09" in lines
    assert "  ^GSPC: 1 SPY day(s) with no index row: 2026-03-10" in lines
    assert "  ^VIX: 1 day(s) with no SPY bar: 2026-03-09" in lines                      # the other indices still have the 9th
    assert not any("same trading days" in l for l in lines)


def test_an_index_window_that_starts_later_is_not_reported_as_missing_days(store):
    run_all(store, yahoo=FakeYahoo({s: yahoo_payload(first_day="2026-01-05") for s in D.YAHOO_INDICES}))
    lines = us_report(store)
    assert [l for l in lines if "trading days as" in l] == [f"  {s}: same trading days as SPY" for s in sorted(D.YAHOO_INDICES)]
    assert store.get_us_series("^GSPC")[0][0] == "2026-01-05"


# ================================================================ the command line
@pytest.fixture
def cli(monkeypatch):
    class Client:
        def info(self, section):
            raise RuntimeError("no memory report")
    store = MemoryStore()
    monkeypatch.setattr(ingest_module, "connect", lambda: (Client(), store, SimpleNamespace(redis_max_memory_mb=0.0)))
    return store


def test_check_and_verify_read_the_connected_store(cli, capsys):
    main(["--check"])
    assert "alpaca: nothing stored" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        main(["--verify"])
    assert e.value.code == 1 and "PROBLEM no US price data is stored (alpaca)" in capsys.readouterr().out


def test_ingesting_without_the_keys_names_the_variables_only(cli, monkeypatch):
    monkeypatch.delenv("ALPACA_KEY_ID", raising=False)
    monkeypatch.delenv("ALPACA_SECRET_KEY", raising=False)
    with pytest.raises(SystemExit) as e:
        main([])
    assert e.value.code == "ALPACA_KEY_ID and ALPACA_SECRET_KEY must be set (GitHub Actions secrets)"


def test_ingesting_refuses_when_redis_is_nearly_full(cli, monkeypatch):
    monkeypatch.setenv("ALPACA_KEY_ID", "k")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "s")
    monkeypatch.setattr(ingest_module, "memory_report", lambda client, limit: (29_000_000, 30_000_000))
    with pytest.raises(SystemExit) as e:
        main([])
    assert "more than 90% full" in e.value.code and cli.get_us_meta("alpaca") is None


def test_a_full_run_through_the_command_line_stores_and_exits_green(cli, monkeypatch, capsys):
    import requests

    class Frozen(datetime):                                   # the window depends on the clock; a fixed date keeps this test honest
        @classmethod
        def now(cls, tz=None):
            return NOW
    monkeypatch.setattr("briany.us_ingest.datetime", Frozen)
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setenv("ALPACA_KEY_ID", "k")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "s")
    monkeypatch.setattr(requests, "Session", lambda: good_session())
    monkeypatch.setattr(S, "curl_get", good_yahoo())
    with pytest.raises(SystemExit) as e:
        main([])
    out = capsys.readouterr().out
    assert e.value.code == 0 and "ok   alpaca: 9 symbols, 2340 bars" in out and "alpaca: refreshed" in out
    assert cli.get_us_meta("alpaca") is not None and cli.get_us_meta("yahoo") is not None
