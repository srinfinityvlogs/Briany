# SPDX-License-Identifier: Apache-2.0
"""Offline tests for scripts/us_bar_check.py. No network: HTTP is faked. Expected totals are written out by hand."""
import importlib.util
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

_PATH = Path(__file__).resolve().parent.parent / "scripts" / "us_bar_check.py"
_spec = importlib.util.spec_from_file_location("us_bar_check", _PATH)
bc = importlib.util.module_from_spec(_spec)
sys.modules["us_bar_check"] = bc
_spec.loader.exec_module(bc)


def half_hours(day, hh, mm, count, v, h=100.0, l=90.0):
    """30-minute bars starting at hh:mm Eastern on `day` (a date in December, so Eastern = UTC-5)."""
    out = []
    for i in range(count):
        et = datetime(day.year, day.month, day.day) + timedelta(minutes=hh * 60 + mm + 30 * i)
        out.append({"t": (et + timedelta(hours=5)).strftime("%Y-%m-%dT%H:%M:%SZ"), "o": 95.0, "h": h, "l": l, "c": 95.0, "v": v})
    return out


TUE = datetime(2026, 12, 8)
MON = datetime(2026, 12, 7)


def tuesday_bars(late_high=101.0, prev_evening_low=85.0):
    """Tuesday 8 Dec: 8 bars of 10 shares after midnight, 11 of 100 before the open, 13 of 1,000 in the session, 8 of 50 after
    the close, 6 of 20 in the evening; and Monday evening: 6 bars of 30."""
    return (half_hours(TUE, 0, 0, 8, 10, h=late_high) + half_hours(TUE, 4, 0, 11, 100) + half_hours(TUE, 9, 30, 13, 1000)
            + half_hours(TUE, 16, 0, 8, 50) + half_hours(TUE, 21, 0, 6, 20)
            + half_hours(MON, 21, 0, 6, 30, l=prev_evening_low))


def daily_bar(volume, high=100.0, low=90.0):
    return {"t": "2026-12-08T05:00:00Z", "o": 95.0, "h": high, "l": low, "c": 95.0, "v": volume}


def row(volume, **kw):
    cells = bc.bucket(tuesday_bars(**kw))
    return bc.analyse_day("SPY", daily_bar(volume), cells)


# regular 13 x 1,000 = 13,000; before the open 11 x 100 = 1,100; after the close 8 x 50 = 400; after midnight 8 x 10 = 80;
# that evening 6 x 20 = 120; Monday evening 6 x 30 = 180.
def test_the_sessions_add_up_the_way_the_bars_were_built():
    sessions = row(14500)["sessions"]
    assert {k: (v["count"], v["v"]) for k, v in sessions.items()} == {
        "overnight_late": (8, 80), "pre": (11, 1100), "regular": (13, 13000), "after": (8, 400), "evening": (6, 120)}
    assert (sessions["pre"]["first"], sessions["pre"]["last"]) == ("04:00", "09:00")
    assert row(14500)["evening_before"] == {"count": 6, "v": 180}


def test_a_daily_volume_of_regular_plus_extended_hours_matches_that_sum():
    r = row(13000 + 1100 + 400)
    assert r["best_volume"] == ["pre+regular+after"]
    assert r["combos"]["pre+regular+after"]["v_diff_pct"] == 0.0
    assert r["combos"]["regular"]["v_diff_pct"] == -10.345            # (13,000 - 14,500) / 14,500


def test_a_daily_volume_that_includes_the_evening_before_and_the_early_hours_matches_the_exchange_trade_date():
    r = row(180 + 80 + 13000 + 1100 + 400)                            # 14,760
    assert r["best_volume"] == ["evening before + day until 20:00"]


def test_a_daily_volume_of_the_session_alone_matches_regular():
    assert row(13000)["best_volume"] == ["regular"]


def test_the_whole_calendar_day_is_its_own_combination():
    assert row(80 + 1100 + 13000 + 400 + 120)["best_volume"] == ["whole calendar day"]   # 14,700


def test_highs_and_lows_are_matched_per_combination():
    # The built bars: the session, the early hours' high of 101.0 and Monday evening's low of 85.0 are the only odd ones out;
    # every other bar has high 100.0 and low 90.0.
    plain = bc.analyse_day("SPY", daily_bar(14500, high=100.0, low=90.0), bc.bucket(tuesday_bars()))
    assert plain["combos"]["regular"]["h_match"] and plain["combos"]["regular"]["l_match"]
    assert not plain["combos"]["whole calendar day"]["h_match"]        # it takes in the 101.0 of the early hours
    wide = bc.analyse_day("SPY", daily_bar(14760, high=101.0, low=85.0), bc.bucket(tuesday_bars()))
    c = wide["combos"]
    assert (c["evening before + day until 20:00"]["h_match"], c["evening before + day until 20:00"]["l_match"]) == (True, True)
    assert (c["regular"]["h_match"], c["regular"]["l_match"]) == (False, False)
    assert (c["pre+regular+after"]["h_match"], c["pre+regular+after"]["l_match"]) == (False, False)
    assert (c["whole calendar day"]["h_match"], c["whole calendar day"]["l_match"]) == (True, False)   # 101.0 yes, Monday's 85.0 no


def test_when_there_are_no_extended_hours_bars_every_combination_ties():
    cells = bc.bucket(half_hours(TUE, 9, 30, 13, 1000))
    r = bc.analyse_day("SPY", daily_bar(13000), cells)
    assert r["best_volume"] == list(bc.COMBOS)
    assert all(v["count"] == 0 for k, v in r["sessions"].items() if k != "regular")


def test_session_boundaries_by_start_time():
    from datetime import time as t
    assert [bc.session_of(t(*x)) for x in ((0, 0), (3, 30), (4, 0), (9, 0), (9, 30), (15, 30), (16, 0), (19, 30), (20, 0), (23, 30))] == [
        "overnight_late", "overnight_late", "pre", "pre", "regular", "regular", "after", "after", "evening", "evening"]


def test_utc_stamps_are_read_as_eastern_time():
    assert bc.parse_t("2026-12-08T14:30:00Z").strftime("%Y-%m-%d %H:%M") == "2026-12-08 09:30"
    assert bc.parse_t("2026-12-08T05:00:00Z").date().isoformat() == "2026-12-08"      # the daily bar's stamp is midnight Eastern


def test_the_request_asks_for_raw_sip_thirty_minute_bars_and_follows_the_page_token():
    q = parse_qs(urlparse(bc.bars_url(("SPY", "NVDA"), "30Min", "2026-11-30T00:00:00Z", "2026-12-12T00:00:00Z")).query)
    assert (q["timeframe"], q["feed"], q["adjustment"], q["limit"], q["symbols"]) == (["30Min"], ["sip"], ["raw"], ["10000"], ["SPY,NVDA"])
    assert "page_token" not in q
    assert parse_qs(urlparse(bc.bars_url(("SPY",), "1Day", "a", "b", "tok")).query)["page_token"] == ["tok"]


class FakeResp:
    def __init__(self, status, body):
        self.status, self.headers, self._body = status, {"content-type": "application/json"}, json.dumps(body).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def opener_from(handler):
    calls = []

    def opener(req, timeout=None):
        calls.append(req.full_url)
        return handler(req.full_url)
    return opener, calls


ENV = {"ALPACA_KEY_ID": "KEY123456", "ALPACA_SECRET_KEY": "SECRET987654"}
LATER = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)


def serve(url):
    q = parse_qs(urlparse(url).query)
    if q["timeframe"] == ["1Day"]:
        return FakeResp(200, {"bars": {"SPY": [daily_bar(14500)], "NVDA": []}, "next_page_token": None})
    bars = tuesday_bars()
    if q.get("page_token") == ["p2"]:
        return FakeResp(200, {"bars": {"SPY": bars[40:], "NVDA": []}, "next_page_token": None})
    return FakeResp(200, {"bars": {"SPY": bars[:40], "NVDA": []}, "next_page_token": "p2"})


def test_a_full_run_follows_the_pages_finds_the_match_and_keeps_secrets_out_of_the_report():
    opener, calls = opener_from(serve)
    report = bc.collect(ENV, "t", "2026-11-30", "2026-12-11", opener=opener, sleep=lambda s: None, now=LATER)
    assert len(calls) == 3                                              # one daily page and two 30-minute pages
    assert "page_token=p2" in calls[2]
    for url in calls:                                                   # both requests carry the same exact instants, not bare dates
        q = parse_qs(urlparse(url).query)
        assert (q["start"], q["end"]) == (["2026-11-30T05:00:00Z"], ["2026-12-12T06:00:00Z"])
    assert report["errors"] == [] and len(report["days"]) == 1
    day = report["days"][0]
    assert day["best_volume"] == ["pre+regular+after"] and sum(s["count"] for s in day["sessions"].values()) + day["evening_before"]["count"] == len(tuesday_bars())
    assert "since 23/5 trading (from 2026-12-07): daily volume matches 'pre+regular+after' on 1 (of 1 symbol-days)" in report["verdict"]
    assert "1 of 1 symbol-days have 30-minute bars before 04:00 or after 20:00 ET" in report["verdict"][1]
    text = json.dumps(report)
    assert "KEY123456" not in text and "SECRET987654" not in text


def test_a_refused_intraday_request_is_reported_without_crashing():
    def handler(url):
        return FakeResp(403, {"message": "subscription does not permit querying recent SIP data"}) if "30Min" in url else serve(url)
    opener, _ = opener_from(handler)
    report = bc.collect(ENV, "", "2026-11-30", "2026-12-11", opener=opener, sleep=lambda s: None, now=LATER)
    assert report["days"] == [] and len(report["errors"]) == 1 and report["errors"][0].startswith("30Min 403")
    assert any(line.startswith("ERROR 30Min 403") for line in bc.summary_lines(report))


def test_missing_keys_are_named_and_nothing_is_requested():
    opener, calls = opener_from(serve)
    report = bc.collect({"ALPACA_KEY_ID": "x"}, "", "a", "b", opener=opener)
    assert report["error"] == "missing env: ALPACA_SECRET_KEY" and calls == []
    assert bc.summary_lines(report) == ["us-bar-check: missing env: ALPACA_SECRET_KEY"]


def test_the_window_runs_from_midnight_eastern_to_the_morning_after_the_last_date():
    now = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    assert bc.window("2026-11-30", "2026-12-11", now) == ("2026-11-30T05:00:00Z", "2026-12-12T06:00:00Z")


def test_the_end_is_never_newer_than_twenty_minutes_ago_because_the_free_plan_refuses_recent_sip_data():
    now = datetime(2026, 12, 12, 5, 30, tzinfo=timezone.utc)
    assert bc.window("2026-11-30", "2026-12-11", now) == ("2026-11-30T05:00:00Z", "2026-12-12T05:10:00Z")
