# SPDX-License-Identifier: Apache-2.0
"""Offline tests for scripts/us_samples.py. No network: HTTP is faked."""
import importlib.util
import io
import json
import sys
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "scripts" / "us_samples.py"
_spec = importlib.util.spec_from_file_location("us_samples", _PATH)
us = importlib.util.module_from_spec(_spec)
sys.modules["us_samples"] = us
_spec.loader.exec_module(us)

NOW = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)


class FakeResp:
    def __init__(self, status, headers, body):
        self.status, self.headers, self._body = status, headers, body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


# --- leak_check ---------------------------------------------------------------

def test_leak_check_finds_secret():
    assert us.leak_check("abc SECRET123 def", {"K": "SECRET123", "J": "nope"}) == ["K"]


def test_leak_check_ignores_empty_secret():
    assert us.leak_check("anything at all", {"K": ""}) == []


def test_leak_check_clean_text():
    assert us.leak_check("nothing here", {"K": "SECRET123"}) == []


# --- safe_headers -------------------------------------------------------------

def test_safe_headers_is_a_whitelist():
    got = us.safe_headers({
        "X-RateLimit-Remaining": "199", "Retry-After": "5", "Content-Type": "application/json",
        "Authorization": "Bearer x", "APCA-API-SECRET-KEY": "y", "Set-Cookie": "z"})
    assert got == {"x-ratelimit-remaining": "199", "retry-after": "5",
                   "content-type": "application/json"}


# --- summarizers (expectations written by hand from the fixtures) --------------

def test_summarize_alpaca_bars():
    obj = {"bars": {
        "AAA": [{"t": "2026-11-24T05:00:00Z", "c": 10.0, "v": 100},
                {"t": "2026-11-25T05:00:00Z", "c": 11.5, "v": 200}],
        "BBB": [{"t": "2026-11-25T05:00:00Z", "c": 3.0, "v": 5}]},
        "next_page_token": None}
    s = us.summarize_alpaca_bars(obj)
    assert s["rows"] == 3 and s["symbols"] == 2 and s["has_next_page"] is False
    assert s["per_symbol"]["AAA"]["last_t"] == "2026-11-25T05:00:00Z"
    assert s["per_symbol"]["AAA"]["last_close"] == 11.5
    assert s["per_symbol"]["AAA"]["last_dates"] == ["2026-11-24", "2026-11-25"]
    assert s["per_symbol"]["BBB"]["rows"] == 1


def test_summarize_alpaca_bars_next_page_and_latest_shape():
    obj = {"bars": {"AAA": {"t": "2026-11-25T05:00:00Z", "c": 1.0}}, "next_page_token": "abc"}
    s = us.summarize_alpaca_bars(obj)
    assert s["has_next_page"] is True and s["rows"] == 1


def test_summarize_yahoo_chart_applies_gmtoffset():
    obj = {"chart": {"error": None, "result": [{
        "meta": {"gmtoffset": 7200, "currency": "USD", "exchangeTimezoneName": "X"},
        "timestamp": [1700000000, 1700086400],
        "indicators": {"quote": [{"close": [1.0, 2.0]}], "adjclose": [{"adjclose": [0.9, 1.9]}]}}]}}
    s = us.summarize_yahoo_chart(obj)
    # 1700000000 is 2023-11-14 22:13:20 UTC; +2h rolls it into 2023-11-15
    assert s["first_date"] == "2023-11-15" and s["last_date"] == "2023-11-16"
    assert s["rows"] == 2 and s["last_close"] == 2.0 and s["last_adjclose"] == 1.9
    assert s["has_adjclose"] is True


def test_summarize_yahoo_chart_error():
    obj = {"chart": {"result": None, "error": {"code": "Not Found", "description": "No data"}}}
    s = us.summarize_yahoo_chart(obj)
    assert s["rows"] == 0 and s["error_code"] == "Not Found"


def test_summarize_submissions_keeps_only_8k_10q_10k_in_order():
    obj = {"name": "Apple Inc.", "filings": {"recent": {
        "form": ["4", "8-K", "10-Q", "SC 13G", "8-K"],
        "filingDate": ["2026-11-20", "2026-11-18", "2026-10-31", "2026-10-01", "2026-09-30"],
        "accessionNumber": ["a1", "a2", "a3", "a4", "a5"]}}}
    s = us.summarize_submissions(obj)
    assert s["recent_rows"] == 5
    assert [(f["form"], f["filing_date"]) for f in s["latest_filings"]] == [
        ("8-K", "2026-11-18"), ("10-Q", "2026-10-31"), ("8-K", "2026-09-30")]


def test_summarize_company_tickers_finds_symbol():
    obj = {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
           "1": {"cik_str": 789019, "ticker": "MSFT", "title": "Microsoft Corp"}}
    s = us.summarize_company_tickers(obj)
    assert s["rows"] == 2 and s["sample"]["cik_str"] == 320193


# --- fetch ---------------------------------------------------------------------

def test_fetch_records_http_error_and_whitelists_headers():
    def opener(req, timeout):
        raise urllib.error.HTTPError(
            req.full_url, 403, "Forbidden",
            {"Content-Type": "application/json", "X-RateLimit-Remaining": "0",
             "Set-Cookie": "secret"}, io.BytesIO(b'{"message":"forbidden"}'))
    rec, body = us.fetch("https://example.test/x", opener=opener)
    assert rec["status"] == 403 and rec["error"] == "HTTP 403"
    assert rec["headers"] == {"content-type": "application/json", "x-ratelimit-remaining": "0"}
    assert body == b'{"message":"forbidden"}'


def test_fetch_success_and_summary_via_run_probe():
    body = json.dumps({"news": [{"created_at": "t", "source": "s", "headline": "h"}]}).encode()
    opener = lambda req, timeout: FakeResp(200, {"Content-Type": "application/json"}, body)
    rec = us.run_probe("n", "https://example.test/n", {}, us.summarize_alpaca_news, opener=opener)
    assert rec["status"] == 200 and rec["summary"]["rows"] == 1 and rec["bytes"] == len(body)


# --- write_report: the secret safeguard -----------------------------------------

def test_write_report_refuses_when_a_secret_is_inside(tmp_path):
    out = tmp_path / "r.json"
    ok, leaked = us.write_report({"probes": [{"body_snippet": "key=TOPSECRET9"}]},
                                 {"ALPACA_SECRET_KEY": "TOPSECRET9"}, out)
    assert ok is False and leaked == ["ALPACA_SECRET_KEY"] and not out.exists()


def test_write_report_writes_clean_report(tmp_path):
    out = tmp_path / "r.json"
    ok, leaked = us.write_report({"probes": []}, {"ALPACA_SECRET_KEY": "TOPSECRET9"}, out)
    assert ok is True and leaked == [] and json.loads(out.read_text())["probes"] == []


# --- arms without credentials ----------------------------------------------------

def test_alpaca_skipped_without_env_names_the_missing_vars():
    got = us.alpaca_probes({"ALPACA_KEY_ID": "id-only"}, NOW)
    assert got == [{"name": "alpaca", "skipped": "missing env: ALPACA_SECRET_KEY"}]


def test_edgar_skipped_without_user_agent():
    assert us.edgar_probes({}) == [{"name": "edgar", "skipped": "missing env: SEC_USER_AGENT"}]


# --- step 25: the leak the first capture exposed, plus richer summaries --------------

MULTILINE_SECRET = "Jane Roe\njane.roe@example.org"


def test_leak_check_catches_multiline_secret_echoed_in_bytes_repr():
    # Real failure: a two-line header value was echoed inside an error message.
    text = json.dumps({"error": "ValueError: Invalid header value %r" % MULTILINE_SECRET.encode()})
    assert MULTILINE_SECRET not in text  # the old exact-match check would have passed this
    assert us.leak_check(text, {"SEC_USER_AGENT": MULTILINE_SECRET}) == ["SEC_USER_AGENT"]


def test_leak_check_flags_one_line_of_a_multiline_secret():
    assert us.leak_check("saw Jane Roe here", {"SEC_USER_AGENT": MULTILINE_SECRET}) == ["SEC_USER_AGENT"]


def test_leak_check_collapsed_form_alone():
    # lines too short for the per-line rule, so only the whitespace-collapsed form can match
    assert us.leak_check("contact Jo Ro today", {"SEC_USER_AGENT": "Jo\nRo"}) == ["SEC_USER_AGENT"]


def test_leak_check_double_escaped_form_alone():
    text = json.dumps({"e": repr("Jo\nRo")})  # the file holds backslash, backslash, n
    assert "Jo\\nRo" not in text  # premise: no singly-escaped copy (one backslash, n)
    assert us.leak_check(text, {"SEC_USER_AGENT": "Jo\nRo"}) == ["SEC_USER_AGENT"]


def test_leak_check_ignores_whitespace_only_secret():
    assert us.leak_check("a   b\n\n c", {"K": "   "}) == []


def test_normalize_user_agent_collapses_newlines():
    assert us.normalize_user_agent("Jane Roe\njane.roe@example.org ") == "Jane Roe jane.roe@example.org"


def test_edgar_sends_a_single_line_user_agent():
    seen = []

    def opener(req, timeout):
        seen.append(req.get_header("User-agent"))
        return FakeResp(200, {}, b"{}")

    us.edgar_probes({"SEC_USER_AGENT": MULTILINE_SECRET}, opener=opener, sleep=lambda s: None)
    assert seen == ["Jane Roe jane.roe@example.org"] * 2          # the ticker list and the funds list; no ticker found, so no more


def test_bars_summary_keeps_closes_only_for_short_series():
    def rows(n):
        return [{"t": "2026-01-%02dT05:00:00Z" % i, "c": float(i)} for i in range(1, n + 1)]
    short = us.summarize_alpaca_bars({"bars": {"AAA": rows(16)}})["per_symbol"]["AAA"]
    long_ = us.summarize_alpaca_bars({"bars": {"AAA": rows(17)}})["per_symbol"]["AAA"]
    assert short["closes"] == [float(i) for i in range(1, 17)] and short["first_close"] == 1.0
    assert "closes" not in long_ and long_["first_close"] == 1.0


def test_news_summary_reports_keys_and_time_span():
    obj = {"news": [
        {"created_at": "2026-11-28T14:00:00Z", "source": "s", "headline": "h1"},
        {"created_at": "2026-11-20T01:00:00Z", "source": "s", "headline": "h2"},
        {"created_at": "2026-11-25T09:00:00Z", "source": "s", "headline": "h3"}]}
    s = us.summarize_alpaca_news(obj)
    assert s["rows"] == 3 and s["keys"] == ["created_at", "headline", "source"]
    assert s["oldest"] == "2026-11-20T01:00:00Z" and s["newest"] == "2026-11-28T14:00:00Z"


def test_generic_summary_includes_truncated_preview():
    s = us.summarize_generic({"a": list(range(2000))})
    assert s["shape"] == {"a": 2000}
    assert len(s["preview"]) == 1500 and s["preview"].startswith('{"a": [0, 1, 2')


def test_assets_summary_samples_all_nine_watchlist_symbols():
    obj = [{"symbol": s, "name": "n-" + s, "exchange": "X", "tradable": True, "status": "active", "class": "us_equity"}
           for s in ("SPY", "QQQ", "DIA", "IWM", "AAPL", "MSFT", "NVDA", "JPM", "KO", "ZZZ")]
    s = us.summarize_assets(obj)
    assert sorted(s["samples"]) == sorted(["SPY", "QQQ", "DIA", "IWM", "AAPL", "MSFT", "NVDA", "JPM", "KO"])
    assert s["samples"]["KO"]["name"] == "n-KO" and s["rows"] == 10


def test_assets_summary_counts_exchanges_and_samples():
    obj = [{"symbol": "AAPL", "name": "Apple Inc. Common Stock", "exchange": "NASDAQ", "tradable": True, "status": "active", "class": "us_equity"},
           {"symbol": "SPY", "name": "SPDR S&P 500 ETF Trust", "exchange": "ARCA", "tradable": True, "status": "active", "class": "us_equity"},
           {"symbol": "ZZZ", "name": "Z Corp", "exchange": "NYSE", "tradable": False, "status": "active", "class": "us_equity"},
           {"symbol": "NVDA", "name": "NVIDIA Corporation Common Stock", "exchange": "NASDAQ", "tradable": True, "status": "active", "class": "us_equity"}]
    s = us.summarize_assets(obj)
    assert s["rows"] == 4 and s["tradable"] == 3
    assert s["by_exchange"] == {"NASDAQ": 2, "ARCA": 1, "NYSE": 1}
    assert sorted(s["samples"]) == ["AAPL", "NVDA", "SPY"]
    assert s["samples"]["AAPL"]["name"] == "Apple Inc. Common Stock"


# --- step 27a: what the first US release needs to know before it is built ---------------------------

def test_news_summary_counts_sources_multi_symbol_items_empty_summaries_and_content_size():
    obj = {"news": [
        {"created_at": "t1", "source": "a", "headline": "h", "summary": "s", "content": "x" * 100, "symbols": ["AAPL"]},
        {"created_at": "t2", "source": "a", "headline": "h", "summary": "", "content": "y" * 300, "symbols": ["AAPL", "MSFT"]},
        {"created_at": "t3", "source": "b", "headline": "h", "summary": "s", "symbols": []}], "next_page_token": "p"}
    s = us.summarize_alpaca_news(obj)
    assert s["sources"] == {"a": 2, "b": 1} and s["multi_symbol_items"] == 1 and s["empty_summary"] == 1
    assert s["avg_content_chars"] == round((100 + 300 + 0) / 3) == 133 and s["has_next_page"] is True
    assert us.summarize_alpaca_news({"news": []})["avg_content_chars"] == 0


SUBMISSIONS = {"name": "Synthetic Inc.", "cik": "0000001001", "tickers": ["SYN"], "exchanges": ["Nasdaq"], "filings": {"recent": {
    "form": ["4", "8-K", "10-Q"], "filingDate": ["2026-11-20", "2026-11-18", "2026-10-31"],
    "accessionNumber": ["0001001001-26-000009", "0001001001-26-000007", "0001001001-26-000003"],
    "reportDate": ["", "2026-11-17", "2026-09-30"], "items": ["", "2.02,9.01", ""],
    "primaryDocument": ["x.xml", "syn-8k.htm", "syn-10q.htm"], "primaryDocDescription": ["", "8-K", "10-Q"]}}}


def test_submissions_summary_keeps_items_report_date_and_document_name():
    s = us.summarize_submissions(SUBMISSIONS)
    assert s["cik"] == "0000001001" and s["tickers"] == ["SYN"] and s["exchanges"] == ["Nasdaq"] and s["recent_rows"] == 3
    assert s["latest_filings"] == [
        {"form": "8-K", "filing_date": "2026-11-18", "accession": "0001001001-26-000007", "report_date": "2026-11-17",
         "items": "2.02,9.01", "primary_document": "syn-8k.htm", "description": "8-K"},
        {"form": "10-Q", "filing_date": "2026-10-31", "accession": "0001001001-26-000003", "report_date": "2026-09-30",
         "items": "", "primary_document": "syn-10q.htm", "description": "10-Q"}]
    assert "primaryDocument" in s["recent_keys"]
    assert us.summarize_submissions({"filings": {"recent": {"form": ["8-K"]}}})["latest_filings"][0]["items"] is None   # absent column


def test_the_filing_document_address_drops_the_hyphens_and_the_leading_zeros():
    assert us.filing_document_url("0000001001", "0001001001-26-000007", "syn-8k.htm") == \
        "https://www.sec.gov/Archives/edgar/data/1001/000100100126000007/syn-8k.htm"
    assert us.filing_document_url(1001, "0001001001-26-000007", "a.htm").startswith("https://www.sec.gov/Archives/edgar/data/1001/")


def test_the_ticker_lookup_names_what_is_found_and_what_is_missing():
    obj = {"0": {"cik_str": 1001, "ticker": "AAPL", "title": "A"}, "1": {"cik_str": 1002, "ticker": "MSFT", "title": "M"}}
    assert us.summarize_ticker_lookup(obj, ("AAPL", "SPY")) == {"found": {"AAPL": {"cik": 1001, "title": "A"}}, "missing": ["SPY"]}
    assert us.summarize_ticker_lookup(None, ("AAPL",)) == {"found": {}, "missing": ["AAPL"]}


def test_the_funds_list_summary_finds_the_etfs_by_symbol():
    obj = {"fields": ["cik", "seriesId", "classId", "symbol"], "data": [[1, "S1", "C1", "SPY"], [2, "S2", "C2", "ZZZ"]]}
    s = us.summarize_mf_tickers(obj)
    assert s["rows"] == 2 and s["found"] == {"SPY": {"cik": 1, "seriesId": "S1", "classId": "C1", "symbol": "SPY"}}
    assert s["missing"] == ["QQQ", "DIA", "IWM"]
    assert us.summarize_mf_tickers({"fields": ["a"], "data": [[1]]})["found"] == {}          # no symbol column


class EdgarFake:
    """Answers EDGAR's addresses with synthetic JSON; records (url, headers) of every request."""

    def __init__(self, tickers, submissions=SUBMISSIONS):
        self.tickers, self.submissions, self.log = tickers, submissions, []

    def __call__(self, req, timeout=None):
        self.log.append((req.full_url, {k.lower(): v for k, v in req.header_items()}))
        u = req.full_url
        if u == us.SEC_TICKERS:
            return FakeResp(200, {}, json.dumps(self.tickers).encode())
        if u == us.SEC_TICKERS_MF:
            return FakeResp(200, {}, json.dumps({"fields": ["cik", "seriesId", "classId", "symbol"], "data": []}).encode())
        if u.startswith("https://data.sec.gov/submissions/"):
            return FakeResp(200, {}, json.dumps(self.submissions).encode())
        return FakeResp(206, {"Content-Type": "text/html"}, b"<html>" + b"x" * 40)


TICKERS = {str(i): {"cik_str": 1000 + i, "ticker": s, "title": s + " Inc."} for i, s in enumerate(us.EDGAR_STOCKS, start=1)}


def test_edgar_probes_look_up_each_stock_and_check_one_filing_document():
    fake = EdgarFake(TICKERS)
    out = us.edgar_probes({"SEC_USER_AGENT": "Jane Roe\njane.roe@example.org"}, opener=fake, sleep=lambda s: None)
    urls = [u for u, _ in fake.log]
    assert urls[:2] == [us.SEC_TICKERS, us.SEC_TICKERS_MF]
    assert urls[2:7] == [f"https://data.sec.gov/submissions/CIK{1000 + i:010d}.json" for i in range(1, 6)]
    assert urls[7] == "https://www.sec.gov/Archives/edgar/data/1001/000100100126000007/syn-8k.htm"      # CIK of the first stock, AAPL
    assert all(h["user-agent"] == "Jane Roe jane.roe@example.org" for _, h in fake.log) and fake.log[7][1]["range"] == "bytes=0-1023"
    assert [r["name"] for r in out] == ["edgar_company_tickers", "edgar_company_tickers_mf_UNVERIFIED"] + \
        [f"edgar_submissions_{s}" for s in us.EDGAR_STOCKS] + ["edgar_filing_document_check_UNVERIFIED"]
    tickers = out[0]["summary"]
    assert sorted(tickers["found"]) == sorted(us.EDGAR_STOCKS) and tickers["missing"] == list(us.EDGAR_ETFS)
    check = out[-1]
    assert check["status"] == 206 and check["body_snippet"].startswith("<html>")


def test_a_stock_missing_from_the_ticker_file_is_recorded_not_fatal():
    tickers = {k: v for k, v in TICKERS.items() if v["ticker"] != "KO"}
    fake = EdgarFake(tickers)
    out = us.edgar_probes({"SEC_USER_AGENT": "Jane Roe"}, opener=fake, sleep=lambda s: None)
    ko = [r for r in out if r["name"] == "edgar_submissions_KO"][0]
    assert ko == {"name": "edgar_submissions_KO", "skipped": "KO is not in company_tickers.json"}
    assert len(fake.log) == 2 + 4 + 1


def test_without_any_filing_document_the_check_is_skipped():
    bare = {"name": "X", "cik": "1", "filings": {"recent": {"form": ["8-K"], "filingDate": ["2026-11-18"],
                                                              "accessionNumber": ["0001001001-26-000007"]}}}
    out = us.edgar_probes({"SEC_USER_AGENT": "Jane Roe"}, opener=EdgarFake(TICKERS, bare), sleep=lambda s: None)
    assert out[-1] == {"name": "edgar_filing_document_check_UNVERIFIED", "skipped": "no filing with a primary document was found"}


def test_the_alpaca_plan_asks_for_news_for_every_symbol_and_for_the_last_seven_days():
    urls = []

    def opener(req, timeout=None):
        urls.append(req.full_url)
        return FakeResp(200, {}, b"{}")

    out = us.alpaca_probes({"ALPACA_KEY_ID": "k", "ALPACA_SECRET_KEY": "s"}, datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc),
                           opener=opener, sleep=lambda s: None)
    names = [r["name"] for r in out]
    expected = {"alpaca_news_aapl_limit50_UNVERIFIED"} | {f"alpaca_news_{s}_limit50_UNVERIFIED" for s in us.ALPACA_SYMBOLS if s != "AAPL"}
    assert expected <= set(names) and len(expected) == 9              # AAPL's probe has existed since the first capture
    assert sum(1 for n in names if n.startswith("alpaca_news_") and n.endswith("limit50_UNVERIFIED")) == 9
    week = [u for u in urls if "start=2026-11-28T09%3A00%3A00Z" in u]
    assert len(week) == 1 and "symbols=AAPL" in week[0] and "sort=desc" in week[0]
