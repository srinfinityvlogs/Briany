# SPDX-License-Identifier: Apache-2.0
"""The NSE probe. Its baseline must send exactly what the bot sends, the cookie variants must open the home page first, it must record
cookie NAMES only, and an error must never put its text (a URL, a token) into the report."""
import http.cookiejar
import io
import json
import urllib.error
from datetime import date

import pytest

import briany.nse_probe as probe
from briany.nse import HEADERS


class FakeResp:
    def __init__(self, status, headers, body):
        self.status, self.headers, self._body = status, headers, body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    """Answers by URL fragment; records every request. A cookie jar, if given, receives a cookie after the home page is opened."""

    def __init__(self, log, jar=None, answers=None):
        self.log, self.jar, self.answers = log, jar, answers or {}

    def open(self, req, timeout=None):
        self.log.append({"url": req.full_url, "headers": {k.lower(): v for k, v in req.header_items()}, "jar": self.jar is not None})
        if req.full_url == probe.HOME and self.jar is not None:
            self.jar.set_cookie(http.cookiejar.Cookie(0, "nsit", "SECRETVALUE1", None, False, "www.nseindia.com", True, False, "/", True,
                                                      False, None, True, None, None, {}))
        for fragment, item in self.answers.items():
            if fragment in req.full_url:
                if isinstance(item, Exception):
                    raise item
                return item
        return FakeResp(200, {"Content-Type": "application/json"}, b'{"ok": 1}')


def run(answers=None, variants=probe.VARIANTS):
    log, sleeps = [], []
    report = probe.run(today=date(2026, 12, 4), sleep=sleeps.append, opener_factory=lambda jar: FakeOpener(log, jar, answers),
                       variants=variants)
    return report, log, sleeps


def test_the_endpoints_cover_the_failing_feeds_with_a_14_day_window():
    names = dict(probe.endpoints(date(2026, 12, 4)))
    assert list(names) == ["corporate_actions", "fii_dii", "large_deals", "announcements"]
    assert names["corporate_actions"] == "corporates-corporateActions?index=equities&from_date=20-11-2026&to_date=04-12-2026"
    assert names["fii_dii"] == "fiidiiTradeReact" and names["large_deals"] == "snapshot-capital-market-largedeal"
    assert names["announcements"].endswith("symbol=RELIANCE&from_date=20-11-2026&to_date=04-12-2026")


def test_the_current_variant_sends_what_the_bot_sends_and_opens_no_page_first():
    report, log, _ = run(variants=("current",))
    api = [r for r in log if r["url"].startswith(probe.API)]
    assert len(api) == 4 and all(not r["jar"] for r in api)
    assert [r["url"] for r in log if r["url"] in (probe.HOME, probe.PAGE)] == []                           # no home page, no filings page
    for r in api:
        for name, value in HEADERS.items():
            if name != "Referer":
                assert r["headers"][name.lower()] == value
        assert r["headers"]["referer"] == probe.HOME == HEADERS["Referer"]


def test_the_cookie_variants_open_the_pages_before_the_api_and_the_last_one_uses_the_page_as_referer():
    report, log, _ = run(variants=("site-cookies", "site-cookies+page"))
    urls = [r["url"] for r in log]
    first = urls.index(probe.HOME)
    assert urls[first + 1].startswith(probe.API)                                  # variant 2: home page, then straight to the API
    second = urls.index(probe.HOME, first + 1)
    assert urls[second + 1] == probe.PAGE and urls[second + 2].startswith(probe.API)
    last_api = [r for r in log if r["url"].startswith(probe.API)][-1]
    assert last_api["headers"]["referer"] == probe.PAGE and last_api["jar"] is True
    assert probe.CONTROL == urls[0]                                               # the control request comes first


def test_only_cookie_names_are_recorded_never_their_values():
    report, _, _ = run(variants=("site-cookies",))
    home = [r for r in report["rows"] if r["step"] == "home_page"][0]
    assert home["cookies"] == ["nsit"]
    assert "SECRETVALUE1" not in json.dumps(report)
    jar = http.cookiejar.CookieJar()
    assert probe.cookie_names(jar) == [] and probe.cookie_names(None) == []


def test_a_refusal_keeps_the_start_of_the_page_and_a_good_answer_does_not():
    page = b"<HTML>\n<HEAD><TITLE>Access Denied</TITLE></HEAD>\n<BODY>Reference&#32;&#35;18.abc" + b"x" * 900
    refusal = urllib.error.HTTPError("https://x/", 403, "Forbidden", {"Content-Type": "text/html; charset=utf-8"}, io.BytesIO(page))
    report, _, _ = run({"fiidiiTradeReact": refusal}, variants=("current",))
    bad = [r for r in report["rows"] if r["step"] == "fii_dii"][0]
    assert bad["status"] == 403 and bad["content_type"] == "text/html" and bad["json"] is False
    assert bad["head"].startswith("<HTML> <HEAD><TITLE>Access Denied</TITLE>") and len(bad["head"]) == probe.HEAD_CHARS
    good = [r for r in report["rows"] if r["step"] == "large_deals"][0]
    assert (good["status"], good["json"], good["shape"], good["head"]) == (200, True, "dict[1]", "")


def test_an_error_is_reduced_to_its_type_and_the_text_stays_out_of_the_report():
    report, _, _ = run({"corporates-corporateActions": OSError("could not reach https://www.nseindia.com/api/x?token=TOPSECRET")})
    row = [r for r in report["rows"] if r["step"] == "corporate_actions"][0]
    assert row["status"] is None and row["error"] == "OSError" and "TOPSECRET" not in json.dumps(report)


def test_requests_are_spaced_out_and_the_report_says_where_it_ran(monkeypatch):
    report, log, sleeps = run()
    assert len(log) == 1 + 4 + (1 + 4) + (2 + 4) and sleeps == [1.5] * (len(log) - 1)
    assert report["where"] == "local"
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert run()[0]["where"] == "github-runner"


def test_the_table_has_a_header_and_one_line_per_request_and_shows_cookies_and_errors():
    report, log, _ = run({"fiidiiTradeReact": OSError("x")}, variants=("site-cookies",))
    lines = probe.table(report)
    assert len(lines) == 1 + len(log) and lines[0].startswith("variant")
    assert any("home_page" in l and "nsit" in l for l in lines) and any("fii_dii" in l and "error: OSError" in l for l in lines)


def test_main_writes_the_json_and_prints_the_table(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(probe, "run", lambda: {"where": "local", "captured_at_ist": "t", "rows": [
        {"variant": "current", "step": "fii_dii", "status": 403, "content_type": "text/html", "bytes": 5, "json": False, "shape": "",
         "head": "Access Denied", "cookies": [], "ms": 1, "error": None}]})
    out = tmp_path / "p.json"
    probe.main(["--out", str(out)])
    assert json.loads(out.read_text())["rows"][0]["status"] == 403
    text = capsys.readouterr().out
    assert "where: local" in text and "Access Denied" in text and f"wrote {out}" in text
