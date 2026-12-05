# SPDX-License-Identifier: Apache-2.0
"""US news headlines and SEC filings: parsing, storage, ingest, notes. Shapes are those of the capture run of 5 Dec 2026 (Alpaca news
keys: author, content, created_at, headline, id, images, source, summary, symbols, updated_at, url; SEC submissions recent columns:
accessionNumber, filingDate, form, items, primaryDocument, primaryDocDescription, reportDate ...). Expectations are written by hand."""
import json
from datetime import datetime, timezone

import fakeredis
import pytest

import briany.us_ingest as ui
from briany import us_data as D
from briany import us_sources as S
from briany.store import MemoryStore, RedisStore
from us_helpers import FakeSession, Resp

NOW = datetime(2026, 12, 5, 9, 0, tzinfo=D.ET)               # 14:00 UTC
LATER_NOW = datetime(2026, 12, 5, 10, 0, tzinfo=D.ET)
UA = "Jane Roe jane.roe@example.org"
HEADERS = S.alpaca_headers("KEYID", "SECRETVALUE")


@pytest.fixture(params=["memory", "redis"])
def store(request):
    return MemoryStore() if request.param == "memory" else RedisStore(fakeredis.FakeRedis(decode_responses=True))


def item(i, symbol="AAPL", created="2026-12-04T13:05:09Z", headline="A headline", url="https://example.test/a", source="fiscal.ai", **kw):
    return {"id": i, "created_at": created, "updated_at": created, "headline": headline, "summary": "s", "content": "", "author": "",
            "images": [], "source": source, "symbols": [symbol], "url": url, **kw}


def news_payload(items, token=None):
    return {"news": items, "next_page_token": token}


# ================================================================ parse_news
def test_news_rows_keep_headline_time_link_source_and_id_newest_first_in_utc():
    rows = D.parse_news([item(1, created="2026-12-03T10:00:00Z", headline="Older"),
                         item(2, created="2026-12-04T18:35:09+05:30", headline="Newer", source="fiscal.ai"),
                         item(3, created="2026-12-04T13:05:09.123456Z", headline="Fractional")], "AAPL", NOW)
    assert rows == [["2026-12-04T13:05:09Z", "Newer", "https://example.test/a", "fiscal.ai", "2"],      # +05:30 became UTC
                    ["2026-12-04T13:05:09Z", "Fractional", "https://example.test/a", "fiscal.ai", "3"],
                    ["2026-12-03T10:00:00Z", "Older", "https://example.test/a", "fiscal.ai", "1"]]
    assert all(len(r) == 5 for r in rows)                                                              # no summary, no body


def test_items_that_cannot_be_shown_are_dropped():
    good = item(1)
    bad = [item(2, headline="  "), item(3, url=""), item(4, url="javascript:alert(1)"), item(5, url="ftp://x/a"),
           item(6, created="not a time"), item(7, symbol="MSFT"), item(1, headline="same id as the first"), "text", None]
    bad_no_time = {k: v for k, v in item(8).items() if k != "created_at"}
    assert [r[4] for r in D.parse_news([good, *bad, bad_no_time], "AAPL", NOW)] == ["1"]
    no_symbols_field = {k: v for k, v in item(9).items() if k != "symbols"}
    assert [r[4] for r in D.parse_news([no_symbols_field], "AAPL", NOW)] == ["9"]                  # an unlabelled item is kept


def test_the_window_is_14_days_to_the_second():
    on = item(1, created="2026-11-21T14:00:00Z")                  # exactly 14 days before NOW
    before = item(2, created="2026-11-21T13:59:59Z")
    assert [r[4] for r in D.parse_news([on, before], "AAPL", NOW)] == ["1"]


def test_only_30_headlines_are_kept_and_long_text_is_cut():
    items = [item(i, created=f"2026-12-04T{h:02d}:{m:02d}:00Z") for i, (h, m) in enumerate(((h, m) for h in range(24) for m in (0, 30)), 1)]
    rows = D.parse_news(items, "AAPL", NOW)
    assert len(rows) == 30 == D.NEWS_MAX and rows[0][0] == "2026-12-04T23:30:00Z" and rows[-1][0] == "2026-12-04T09:00:00Z"
    long_ = D.parse_news([item(1, headline="word  " * 100, source="s" * 80)], "AAPL", NOW)[0]
    assert len(long_[1]) == D.HEADLINE_MAX == 300 and "  " not in long_[1] and len(long_[3]) == 40


# ================================================================ parse_filings
RECENT = {
    "form": ["4", "8-K", "10-K", "8-K", "10-Q", "SC 13G"],
    "filingDate": ["2026-11-20", "2026-11-09", "2026-11-03", "2026-11-02", "2026-07-31", "2026-02-01"],
    "accessionNumber": ["0000320193-26-000030", "0001140361-26-042798", "0000320193-26-000026", "0000320193-26-000024",
                        "0000320193-26-000020", "0000320193-26-000001"],
    "reportDate": ["", "2026-11-05", "2026-09-26", "2026-11-02", "2026-06-27", ""],
    "items": ["", "8.01,9.01", "", "2.02,9.01", "", ""],
    "primaryDocument": ["x.xml", "ef20085077_8k.htm", "aapl-20260926.htm", "aapl-20261102.htm", "aapl-20260627.htm", "y.htm"]}
AAPL = {"cik": "0000320193", "name": "Apple Inc.", "tickers": ["AAPL"], "exchanges": ["Nasdaq"], "filings": {"recent": RECENT}}


def test_filings_are_the_8k_10q_10k_entries_newest_first():
    assert D.parse_filings(AAPL, "AAPL", 320193) == [
        ["2026-11-09", "8-K", "2026-11-05", "8.01,9.01", "0001140361-26-042798", "ef20085077_8k.htm"],
        ["2026-11-03", "10-K", "2026-09-26", "", "0000320193-26-000026", "aapl-20260926.htm"],
        ["2026-11-02", "8-K", "2026-11-02", "2.02,9.01", "0000320193-26-000024", "aapl-20261102.htm"],
        ["2026-07-31", "10-Q", "2026-06-27", "", "0000320193-26-000020", "aapl-20260627.htm"]]


def test_unsorted_input_is_sorted_and_only_ten_are_kept_and_missing_columns_become_empty():
    n = 12
    recent = {"form": ["8-K"] * n, "filingDate": [f"2026-10-{i + 1:02d}" for i in range(n)],
              "accessionNumber": [f"0000320193-26-{i + 1:06d}" for i in range(n)], "primaryDocument": [f"d{i}.htm" for i in range(n)]}
    rows = D.parse_filings({**AAPL, "filings": {"recent": recent}}, "AAPL", 320193)
    assert len(rows) == 10 == D.FILINGS_KEEP and rows[0][0] == "2026-10-12" and rows[-1][0] == "2026-10-03"
    assert rows[0][2:4] == ["", ""]                                 # no reportDate or items column at all


def test_a_malformed_row_of_another_form_is_ignored_not_fatal():
    bad_form4 = {**AAPL, "filings": {"recent": {**RECENT, "filingDate": ["November"] + RECENT["filingDate"][1:]}}}      # row 0 is a Form 4
    assert len(D.parse_filings(bad_form4, "AAPL", 320193)) == 4


def test_a_filings_answer_that_is_not_what_was_verified_is_refused():
    def broken(**kw):
        return {**AAPL, **kw}
    def with_recent(**kw):
        return broken(filings={"recent": {**RECENT, **kw}})
    cases = [(broken(cik="0000789019"), "another company"), (broken(cik=None), "another company"), ("text", "another company"),
             (broken(tickers=["MSFT"]), "not among the tickers"), (broken(tickers=None), "not among the tickers"),
             (with_recent(filingDate=RECENT["filingDate"][:-1]), "do not line up"),
             (with_recent(accessionNumber=RECENT["accessionNumber"][:-1]), "do not line up"),
             (with_recent(form=["8-K"] * 6, filingDate=["November"] + RECENT["filingDate"][1:]), "has the date"),
             (with_recent(form=["8-K"] * 6, accessionNumber=["12345"] + RECENT["accessionNumber"][1:]), "accession"),
             (with_recent(form=["8-K"] * 6, primaryDocument=["../x.htm"] + RECENT["primaryDocument"][1:]), "document"),
             (with_recent(form=["4"] * 6), "no 8-K")]
    for obj, text in cases:
        with pytest.raises(D.UsDataError, match=text):
            D.parse_filings(obj, "AAPL", 320193)


def test_the_filing_address_is_the_one_the_capture_confirmed():
    assert D.filing_url(320193, "0001140361-26-042798", "ef20085077_8k.htm") == \
        "https://www.sec.gov/Archives/edgar/data/320193/000114036126042798/ef20085077_8k.htm"      # answered 200 on 5 Dec 2026
    assert D.filing_url("0000320193", "0001140361-26-042798", "a.htm").startswith("https://www.sec.gov/Archives/edgar/data/320193/")
    assert D.EDGAR_CIKS == {"AAPL": 320193, "MSFT": 789019, "NVDA": 1045810, "JPM": 19617, "KO": 21344}


def test_item_codes_become_titles_and_unknown_codes_stay():
    assert D.describe_items("2.02,9.01") == ["2.02 Results of Operations and Financial Condition", "9.01 Financial Statements and Exhibits"]
    assert D.describe_items(" 5.02 , 9.99 ,, ") == [
        "5.02 Departure of Directors or Certain Officers; Election of Directors; Appointment of Certain Officers; Compensatory Arrangements", "9.99"]
    assert D.describe_items("") == D.describe_items(None) == []
    for code in ("2.02", "5.02", "7.01", "8.01", "9.01"):          # every code the capture showed
        assert code in D.ITEM_TITLES


# ================================================================ the store keeps the three kinds apart
def test_bars_news_and_filings_of_one_symbol_do_not_collide(store):
    store.put_us_source("alpaca", {"AAPL": [["2026-12-04", 1, 2, 1, 1.5, 9]]}, {"latest_day": "x"})
    store.put_us_source("news", {"AAPL": [["t", "h", "u", "s", "1"]]}, {"asof": "x"}, kind="n")
    store.put_us_source("edgar", {"AAPL": [["d", "8-K", "", "", "a", "f"]]}, {"asof": "y"}, kind="f")
    assert store.get_us_series("AAPL")[0][0] == "2026-12-04" and store.get_us_series("AAPL", "n")[0][1] == "h"
    assert store.get_us_series("AAPL", "f")[0][1] == "8-K" and store.get_us_series("AAPL", "x") == []
    assert all(store.us_series_bytes("AAPL", k) > 0 for k in ("s", "n", "f"))
    assert store.get_us_meta("news") == {"asof": "x"} and store.get_us_meta("edgar") == {"asof": "y"}


def test_the_redis_keys_are_one_family_per_kind():
    client = fakeredis.FakeRedis(decode_responses=True)
    s = RedisStore(client)
    s.put_us_source("news", {"AAPL": []}, {"asof": "x"}, kind="n")
    s.put_us_source("edgar", {"AAPL": []}, {"asof": "y"}, kind="f")
    s.put_us_source("alpaca", {"AAPL": []}, {"asof": "z"})
    assert sorted(client.keys("*")) == ["usz:f:AAPL", "usz:meta:alpaca", "usz:meta:edgar", "usz:meta:news", "usz:n:AAPL", "usz:s:AAPL"]


# ================================================================ HTTP
class PerSymbol(FakeSession):
    """Alpaca news: answers by the symbol asked for. answers: {symbol: payload dict, Resp or Exception}"""

    def __init__(self, answers):
        super().__init__({})
        self.answers = answers

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": dict(params or {}), "headers": dict(headers or {})})
        a = self.answers.get(params["symbols"], news_payload([]))
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, Resp) else Resp(200, a)


def test_the_news_request_asks_newest_first_from_the_window_start_and_follows_two_more_pages():
    pages = [news_payload([item(i)], f"t{i}") for i in range(1, 6)]
    session = FakeSession({"/v1beta1/news": [Resp(200, p) for p in pages]})
    got = S.fetch_alpaca_news(session, HEADERS, "AAPL", "2026-11-21T14:00:00Z", sleep=lambda s: None)
    assert len(got) == 3 == S.NEWS_PAGES * 1 and len(session.calls) == 3                 # stops quietly: newest first, so only the oldest are lost
    assert session.calls[0]["params"] == {"symbols": "AAPL", "start": "2026-11-21T14:00:00Z", "limit": 50, "sort": "desc"}
    assert "page_token" not in session.calls[0]["params"] and session.calls[1]["params"]["page_token"] == "t1"
    assert session.calls[0]["headers"]["APCA-API-KEY-ID"] == "KEYID"


def test_a_news_answer_of_the_wrong_shape_is_a_fetch_error():
    for body in ({"oops": 1}, {"news": "x"}, []):
        with pytest.raises(S.UsFetchError, match="unexpected response shape"):
            S.fetch_alpaca_news(FakeSession({"/v1beta1/news": [Resp(200, body)]}), HEADERS, "AAPL", "s", sleep=lambda s: None)


def test_the_sec_request_names_the_caller_and_prints_neither_it_nor_an_exception_text():
    session = FakeSession({"data.sec.gov": [Resp(200, AAPL)]})
    assert S.fetch_submissions(session, UA, 320193, sleep=lambda s: None) == AAPL
    call = session.calls[0]
    assert call["url"] == "https://data.sec.gov/submissions/CIK0000320193.json"
    assert call["headers"] == {"User-Agent": UA, "Accept": "application/json"}
    for route in ([Resp(403)], [ConnectionError(f"could not reach with {UA}")]):
        with pytest.raises(S.UsFetchError) as e:
            S.fetch_submissions(FakeSession({"data.sec.gov": route}), UA, 320193, sleep=lambda s: None)
        assert UA not in str(e.value) and "jane.roe" not in str(e.value)
    with pytest.raises(S.UsFetchError, match="unexpected response shape"):
        S.fetch_submissions(FakeSession({"data.sec.gov": [Resp(200, [1])]}), UA, 320193, sleep=lambda s: None)


# ================================================================ ingest
def run_news(store, answers, now=NOW):
    sleeps = []
    lines = ui.ingest_news(store, PerSymbol(answers), HEADERS, now, sleep=sleeps.append)
    return lines, sleeps


def test_news_for_nine_symbols_is_stored_with_the_window_start_and_a_meta(store):
    session = PerSymbol({"AAPL": news_payload([item(1), item(2, created="2026-12-05T08:00:00Z")]), "SPY": news_payload([])})
    sleeps = []
    lines = ui.ingest_news(store, session, HEADERS, NOW, sleep=sleeps.append)
    assert lines == ["ok   news: 9 of 9 symbols, 2 headlines"] and sleeps == [0.4] * 8
    assert [c["params"]["start"] for c in session.calls] == ["2026-11-21T14:00:00Z"] * 9
    assert [r[4] for r in store.get_us_series("AAPL", "n")] == ["2", "1"] and store.get_us_series("SPY", "n") == []
    meta = store.get_us_meta("news")
    assert meta["asof"] == "2026-12-05T14:00:00Z" and meta["symbols"]["AAPL"]["count"] == 2
    assert meta["symbols"]["AAPL"]["newest"] == "2026-12-05T08:00:00Z" and meta["symbols"]["SPY"] == {
        "count": 0, "newest": None, "fetched": "2026-12-05T14:00:00Z"}


def test_one_unreadable_symbol_keeps_its_old_headlines_and_the_rest_are_refreshed(store):
    run_news(store, {"MSFT": news_payload([item(1, symbol="MSFT", headline="Old MSFT")])})
    before = store.get_us_meta("news")["symbols"]["MSFT"]
    lines, _ = run_news(store, {"MSFT": Resp(429), "AAPL": news_payload([item(5)])}, now=datetime(2026, 12, 5, 10, 0, tzinfo=D.ET))
    assert "WARN alpaca news: HTTP 429 (still refused after 2 retries) (MSFT); keeping the previous headlines" in lines
    assert lines[-1] == "ok   news: 8 of 9 symbols, 1 headlines"
    assert store.get_us_series("MSFT", "n")[0][1] == "Old MSFT" and store.get_us_meta("news")["symbols"]["MSFT"] == before
    assert store.get_us_series("AAPL", "n")[0][4] == "5" and store.get_us_meta("news")["asof"] == "2026-12-05T15:00:00Z"


def test_when_no_symbol_can_be_read_nothing_is_written(store):
    lines, _ = run_news(store, {s: Resp(401) for s in D.ALPACA_SYMBOLS})
    assert lines[-1] == "WARN news: no symbol could be read; nothing written, the stored headlines are unchanged"
    assert store.get_us_meta("news") is None and len([l for l in lines if l.startswith("WARN alpaca news: HTTP 401")]) == 9


class SecSession(FakeSession):
    """SEC submissions by CIK. answers: {cik: payload dict, Resp or Exception}; the default is a synthetic company for that CIK."""

    def __init__(self, answers=None):
        super().__init__({})
        self.answers = answers or {}

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": {}, "headers": dict(headers or {})})
        cik = int(url.rsplit("CIK", 1)[1].split(".")[0])
        a = self.answers.get(cik)
        if a is None:
            sym = [s for s, c in D.EDGAR_CIKS.items() if c == cik][0]
            a = AAPL if sym == "AAPL" else {**AAPL, "cik": f"{cik:010d}", "tickers": [sym]}
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, Resp) else Resp(200, a)


def test_filings_for_five_companies_are_stored_and_the_caller_is_named_on_every_request(store):
    session, sleeps = SecSession(), []
    lines = ui.ingest_filings(store, session, UA, NOW, sleep=sleeps.append)
    assert lines == ["ok   filings: 5 of 5 companies, 20 entries"] and sleeps == [0.3] * 4
    assert [c["url"] for c in session.calls] == [f"https://data.sec.gov/submissions/CIK{c:010d}.json" for c in D.EDGAR_CIKS.values()]
    assert all(c["headers"]["User-Agent"] == UA for c in session.calls)
    assert store.get_us_series("AAPL", "f")[0] == ["2026-11-09", "8-K", "2026-11-05", "8.01,9.01", "0001140361-26-042798", "ef20085077_8k.htm"]
    meta = store.get_us_meta("edgar")
    assert meta["asof"] == "2026-12-05T14:00:00Z" and sorted(meta["symbols"]) == sorted(D.EDGAR_CIKS)
    assert meta["symbols"]["KO"] == {"count": 4, "newest": "2026-11-09", "fetched": "2026-12-05T14:00:00Z"}


def test_a_company_that_answers_for_another_cik_is_refused_alone(store):
    session = SecSession({789019: {**AAPL, "cik": "0000320193", "tickers": ["MSFT"]}})            # MSFT's request returns Apple's CIK
    lines = ui.ingest_filings(store, session, UA, NOW, sleep=lambda s: None)
    assert "WARN MSFT: SEC answered for another company than CIK 789019 (MSFT); keeping the previous filings" in lines
    assert lines[-1] == "ok   filings: 4 of 5 companies, 16 entries" and store.get_us_series("MSFT", "f") == []


def test_the_contact_string_never_reaches_a_report_line_or_the_store(store):
    session = SecSession({21344: ConnectionError(f"failed with header {UA}"), 19617: Resp(403)})
    lines = ui.ingest_filings(store, session, UA, NOW, sleep=lambda s: None)
    assert "WARN sec submissions: network error (ConnectionError) (KO); keeping the previous filings" in lines
    assert "WARN sec submissions: HTTP 403 (JPM); keeping the previous filings" in lines
    blob = json.dumps(lines) + json.dumps(store.get_us_meta("edgar"))
    assert UA not in blob and "jane.roe" not in blob


def test_when_no_company_can_be_read_nothing_is_written_and_the_old_filings_stay(store):
    ui.ingest_filings(store, SecSession(), UA, NOW, sleep=lambda s: None)
    before = (store.get_us_meta("edgar"), store.get_us_series("AAPL", "f"))
    lines = ui.ingest_filings(store, SecSession({c: Resp(403) for c in D.EDGAR_CIKS.values()}), UA, LATER_NOW, sleep=lambda s: None)
    assert lines[-1] == "WARN filings: no company could be read; nothing written, the stored filings are unchanged"
    assert len([l for l in lines if l.startswith("WARN sec submissions: HTTP 403")]) == 5
    assert (store.get_us_meta("edgar"), store.get_us_series("AAPL", "f")) == before


def test_extras_never_return_an_error_and_skip_filings_without_a_contact_string(store):
    session = PerSymbol({})
    lines = ui.ingest_extras(store, session, HEADERS, sec_ua="", now=NOW, sleep=lambda s: None)
    assert lines[-2] == "ok   news: 9 of 9 symbols, 0 headlines"
    assert lines[-1] == "WARN edgar: SEC_USER_AGENT is not set; filings skipped" and store.get_us_meta("edgar") is None
    assert not any(c["url"].startswith("https://data.sec.gov") for c in session.calls)


# ================================================================ notes and report
def test_the_notes_say_what_is_missing_or_older_than_three_days(store):
    assert ui.extras_notes(store, now=NOW) == ["note headlines are not stored", "note filings are not stored"]
    run_news(store, {})
    ui.ingest_filings(store, SecSession(), UA, datetime(2026, 11, 30, 9, 0, tzinfo=D.ET), sleep=lambda s: None)       # 5 days before NOW
    assert ui.extras_notes(store, now=NOW) == ["note filings were last refreshed 5 days ago (2026-11-30)"]
    assert ui.extras_notes(store, now=NOW, max_age_days=5) == []
    assert ui.extras_notes(store, now=datetime(2026, 12, 3, 9, 0, tzinfo=D.ET)) == []                                # exactly 3 days: fine


def test_the_report_lists_counts_newest_dates_and_sizes(store):
    assert ui.extras_report(store) == ["headlines: nothing stored", "filings: nothing stored"]
    run_news(store, {"AAPL": news_payload([item(1)])})
    ui.ingest_filings(store, SecSession(), UA, NOW, sleep=lambda s: None)
    lines = ui.extras_report(store)
    assert "headlines: refreshed 2026-12-05T14:00:00Z" in lines and "filings: refreshed 2026-12-05T14:00:00Z" in lines
    assert any(l.startswith("  AAPL: 1 stored, newest 2026-12-04T13:05:09Z (") and l.endswith(" KB)") for l in lines)
    assert any(l.startswith("  SPY: 0 stored, newest - (") for l in lines) and any(l.startswith("  KO: 4 stored, newest 2026-11-09 (") for l in lines)


# ================================================================ the command line
@pytest.fixture
def cli(monkeypatch):
    import briany.ingest as ingest_module

    class Client:
        def info(self, section):
            raise RuntimeError("no memory report")
    s = MemoryStore()
    monkeypatch.setattr(ingest_module, "connect", lambda: (Client(), s, type("S", (), {"redis_max_memory_mb": 0.0})()))
    monkeypatch.setattr("time.sleep", lambda x: None)
    return s


def test_a_full_run_stores_news_and_filings_and_still_exits_green(cli, monkeypatch, capsys):
    import requests
    from us_helpers import good_session, good_yahoo, splits_payload

    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    class Everything(SecSession):
        def get(self, url, params=None, headers=None, timeout=None):
            if "data.sec.gov" in url:
                return SecSession.get(self, url, params, headers, timeout)
            self.calls.append({"url": url, "params": dict(params or {}), "headers": dict(headers or {})})
            return good.get(url, params, headers, timeout)

    good = good_session()
    good.routes["/v1beta1/news"] = [Resp(200, news_payload([item(1)]))]
    session = Everything()
    monkeypatch.setattr("briany.us_ingest.datetime", Frozen)
    monkeypatch.setattr(requests, "Session", lambda: session)
    monkeypatch.setattr(S, "curl_get", good_yahoo())
    monkeypatch.setenv("ALPACA_KEY_ID", "k")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "s")
    monkeypatch.setenv("SEC_USER_AGENT", "Jane Roe\njane.roe@example.org")
    with pytest.raises(SystemExit) as e:
        ui.main([])
    out = capsys.readouterr().out
    assert e.value.code == 0 and "ok   news: 9 of 9 symbols" in out and "ok   filings: 5 of 5 companies" in out
    assert "headlines: refreshed" in out and "filings: refreshed" in out and "jane.roe" not in out
    sec_calls = [c for c in session.calls if "data.sec.gov" in c["url"]]
    assert len(sec_calls) == 5 and all(c["headers"]["User-Agent"] == UA for c in sec_calls)       # the line break was collapsed


def test_check_and_verify_show_the_extras_without_changing_the_exit_code(cli, capsys):
    with pytest.raises(SystemExit) as e:
        ui.main(["--verify"])
    out = capsys.readouterr().out
    assert e.value.code == 1 and "PROBLEM no US price data is stored (alpaca)" in out and "note headlines are not stored" in out
    ui.main(["--check"])
    assert "headlines: nothing stored" in capsys.readouterr().out
