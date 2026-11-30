# SPDX-License-Identifier: Apache-2.0
"""US data, pure logic. Expectations are written by hand from the small inputs, not computed with the code under test."""
from datetime import datetime, timezone

import pytest

from briany import us_data as D
from us_helpers import NVDA_SPLIT, alpaca_bar, alpaca_payload, weekdays

ET = D.ET


def bar(day, o=9.5, h=11.0, l=9.0, c=10.0, v=5):
    return {"t": f"{day}T05:00:00Z", "o": o, "h": h, "l": l, "c": c, "v": v}


# ================================================================ timestamps
def test_a_bar_is_dated_by_eastern_midnight_in_summer_and_winter():
    assert D.bar_date("2026-07-01T04:00:00Z") == "2026-07-01"
    assert D.bar_date("2026-11-27T05:00:00Z") == "2026-11-27"


def test_any_other_timestamp_is_refused():
    for t in ("2026-11-27T00:00:00Z", "2026-11-27T14:30:00Z", "2026-11-27T06:00:00Z", "2026-11-27", "2026-13-45T05:00:00Z", None):
        with pytest.raises(D.UsDataError):
            D.bar_date(t)


# ================================================================ Alpaca bars
def test_bars_become_sorted_rows_of_floats():
    rows = D.parse_bars({"AAA": [bar("2026-11-27", c=11, v=7), bar("2026-11-25")]})["AAA"]
    assert rows == [["2026-11-25", 9.5, 11.0, 9.0, 10.0, 5], ["2026-11-27", 9.5, 11.0, 9.0, 11.0, 7]]
    assert isinstance(rows[1][4], float) and isinstance(rows[1][5], int)


def test_one_bad_value_refuses_the_whole_answer():
    day = "2026-11-25"
    bad = [
        bar(day, c=0), bar(day, c=-1), bar(day, c=True), bar(day, c="10"), bar(day, c=float("nan")),
        {k: v for k, v in bar(day).items() if k != "o"},            # a missing open
        bar(day, h=8.0),                                            # high below low
        bar(day, v=-1), bar(day, v=1.5), bar(day, v=None),
    ]
    for b in bad:
        with pytest.raises(D.UsDataError):
            D.parse_bars({"AAA": [b]})
    with pytest.raises(D.UsDataError, match="two bars for 2026-11-25"):
        D.parse_bars({"AAA": [bar(day), bar(day)]})


def test_a_whole_number_volume_sent_as_a_float_is_accepted():
    assert D.parse_bars({"A": [bar("2026-11-25", v=1200.0)]})["A"][0][5] == 1200


# ================================================================ bars that are not final
def test_a_bar_dated_today_is_dropped_until_18_00_eastern():
    rows = [["2026-11-25", 1, 2, 1, 1, 1], ["2026-11-26", 1, 2, 1, 1, 1], ["2026-11-27", 1, 2, 1, 1, 1]]
    kept, n = D.drop_in_progress(rows, datetime(2026, 11, 27, 15, 0, tzinfo=ET))
    assert [r[0] for r in kept] == ["2026-11-25", "2026-11-26"] and n == 1
    assert D.drop_in_progress(rows, datetime(2026, 11, 27, 17, 59, tzinfo=ET))[1] == 1
    kept, n = D.drop_in_progress(rows, datetime(2026, 11, 27, 18, 0, tzinfo=ET))
    assert len(kept) == 3 and n == 0
    assert D.drop_in_progress(rows, datetime(2026, 11, 28, 9, 0, tzinfo=ET))[1] == 0


def test_a_bar_dated_after_today_is_never_kept():
    rows = [["2026-11-27", 1, 2, 1, 1, 1], ["2026-11-30", 1, 2, 1, 1, 1]]
    for hour in (9, 19):                                  # before and after the 18:00 cutoff
        kept, n = D.drop_in_progress(rows, datetime(2026, 11, 28, hour, 0, tzinfo=ET))
        assert [r[0] for r in kept] == ["2026-11-27"] and n == 1


# ================================================================ Yahoo chart
def chart(stamps, closes, offset=-18000, **extra):
    quote = {"close": closes, **extra}
    return {"chart": {"error": None, "result": [{"meta": {"gmtoffset": offset}, "timestamp": stamps,
                                                  "indicators": {"quote": [quote]}}]}}


def ts(y, m, d, h, mi=0):
    return int(datetime(y, m, d, h, mi, tzinfo=timezone.utc).timestamp())


def test_yahoo_rows_use_the_exchange_local_day_and_skip_a_missing_close():
    obj = chart([ts(2026, 11, 24, 14, 30), ts(2026, 11, 25, 14, 30), ts(2026, 11, 27, 3, 0)], [1.0, None, 3.0],
                open=[0.5, None, 2.5], volume=[100, None, 300])
    rows, merged = D.parse_yahoo_chart(obj, "^X")
    # 03:00 UTC on the 27th is 22:00 on the 26th in New York (offset -18000)
    assert rows == [["2026-11-24", 0.5, None, None, 1.0, 100], ["2026-11-26", 2.5, None, None, 3.0, 300]]
    assert merged == 0


def test_two_rows_for_one_local_day_are_merged_keeping_the_later_one():
    obj = chart([ts(2026, 11, 24, 14, 30), ts(2026, 11, 24, 20, 0), ts(2026, 11, 25, 14, 30)], [1.0, 2.0, 3.0])
    rows, merged = D.parse_yahoo_chart(obj, "^X")
    assert [(r[0], r[4]) for r in rows] == [("2026-11-24", 2.0), ("2026-11-25", 3.0)] and merged == 1


def test_a_yahoo_answer_that_does_not_line_up_is_refused():
    good = chart([ts(2026, 11, 24, 14, 30)], [1.0])
    cases = [
        {"chart": {"result": None, "error": {"code": "Not Found", "description": "x"}}},
        {"chart": {"result": [], "error": None}},
        {},
        chart([ts(2026, 11, 24, 14, 30)], [1.0, 2.0]),                                   # one close too many
        chart([], []),
        {"chart": {"error": None, "result": [{**good["chart"]["result"][0], "meta": {}}]}},    # no time zone
        chart([ts(2026, 11, 24, 14, 30)], [-5.0]),                                       # a negative close
    ]
    for obj in cases:
        with pytest.raises(D.UsDataError):
            D.parse_yahoo_chart(obj, "^X")
    with pytest.raises(D.UsDataError, match=r"\(Not Found\)"):
        D.parse_yahoo_chart(cases[0], "^X")


# ================================================================ splits
def test_the_real_nvda_split_record_becomes_a_ten_for_one_entry():
    assert D.parse_splits([NVDA_SPLIT]) == {"NVDA": [["2024-06-10", 10.0, 1.0]]}


def test_splits_are_sorted_and_deduplicated_and_a_malformed_record_is_refused():
    a = {"symbol": "ZZZ", "ex_date": "2026-05-01", "new_rate": 2, "old_rate": 1}
    b = {"symbol": "ZZZ", "ex_date": "2025-03-01", "new_rate": 3, "old_rate": 1}
    assert D.parse_splits([a, b, dict(a)]) == {"ZZZ": [["2025-03-01", 3.0, 1.0], ["2026-05-01", 2.0, 1.0]]}
    assert D.parse_splits(None) == {} and D.parse_splits([]) == {}
    for bad in ({"symbol": "ZZZ", "ex_date": "2026-05-01", "new_rate": 2},
                {"symbol": "ZZZ", "ex_date": "May", "new_rate": 2, "old_rate": 1},
                {"symbol": "ZZZ", "ex_date": "2026-05-01", "new_rate": 0, "old_rate": 1}):
        with pytest.raises(D.UsDataError):
            D.parse_splits([bad])


# ================================================================ what forbids a write
def series(last_day="2026-11-27", n=260, **overrides):
    days = weekdays(last_day, n)
    out = {s: [[d, 1.0, 2.0, 1.0, 1.5, 1] for d in days] for s in D.ALPACA_SYMBOLS}
    out.update(overrides)
    return out


def test_a_complete_agreeing_series_has_no_problems():
    assert D.check_alpaca_series(series(), None) == []
    assert D.check_alpaca_series(series(), {"latest_day": "2026-11-27"}) == []     # the same newest day is not stale
    assert D.check_alpaca_series(series(), {"latest_day": "2026-11-25"}) == []


def test_each_reason_to_refuse_is_named():
    s = series()
    del s["KO"]
    assert D.check_alpaca_series(s, None) == ["KO: no bars returned"]
    assert D.check_alpaca_series(series(JPM=series()["JPM"][-199:]), None) == ["JPM: only 199 bars (at least 200 expected)"]
    assert D.check_alpaca_series(series(JPM=series()["JPM"][-200:]), None) == []         # exactly the minimum is fine
    short_day = series(last_day="2026-11-25")["AAPL"]
    assert D.check_alpaca_series(series(AAPL=short_day), None) == ["AAPL: newest bar 2026-11-25 differs from SPY's 2026-11-27"]
    stale = D.check_alpaca_series(series(last_day="2026-11-25"), {"latest_day": "2026-11-27"})
    assert stale == ["newest bar 2026-11-25 is older than the stored 2026-11-27; the response looks stale"]


# ================================================================ history, window, meta
def test_a_close_that_moves_more_than_half_a_percent_is_counted_and_other_dates_are_ignored():
    old = [["2026-11-24", 0, 0, 0, 100.0, 0], ["2026-11-25", 0, 0, 0, 100.0, 0], ["2026-11-26", 0, 0, 0, 100.0, 0]]
    new = [["2026-11-24", 0, 0, 0, 100.4, 0], ["2026-11-25", 0, 0, 0, 100.6, 0], ["2026-11-27", 0, 0, 0, 999.0, 0]]
    assert D.history_changes(old, new) == 1            # 100.4 is within 0.5%, 100.6 is not, 27 Nov is new
    assert D.history_changes([], new) == 0


def test_the_window_starts_400_calendar_days_before_today():
    assert D.window_start(datetime(2026, 11, 28, 9, 0, tzinfo=ET)) == "2025-10-24"


def test_meta_says_when_refreshed_the_newest_day_and_each_span():
    s = {"AAA": [["2026-11-24", 1, 1, 1, 1, 1], ["2026-11-27", 1, 1, 1, 1, 1]], "BBB": [["2026-11-25", 1, 1, 1, 1, 1]]}
    meta = D.build_meta("alpaca", s, datetime(2026, 11, 28, 9, 0, tzinfo=ET), feed="sip")
    assert meta["asof"] == "2026-11-28T14:00:00+00:00"           # 09:00 in New York in winter is 14:00 UTC
    assert meta["latest_day"] == "2026-11-27" and meta["feed"] == "sip" and meta["source"] == "alpaca"
    assert meta["symbols"] == {"AAA": {"first": "2026-11-24", "last": "2026-11-27", "rows": 2},
                               "BBB": {"first": "2026-11-25", "last": "2026-11-25", "rows": 1}}


def test_the_helper_bars_are_what_the_other_tests_assume():
    assert weekdays("2026-11-27", 260)[0] == "2025-12-01" and len(alpaca_payload()["bars"]["SPY"]) == 260
    assert alpaca_bar("2026-11-27", 259) == {"t": "2026-11-27T05:00:00Z", "o": 358.5, "h": 360.0, "l": 358.0, "c": 359.0,
                                             "v": 1259, "n": 10, "vw": 359.0}
