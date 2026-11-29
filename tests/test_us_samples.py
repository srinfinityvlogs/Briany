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
