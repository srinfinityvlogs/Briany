# SPDX-License-Identifier: Apache-2.0
"""refresh-actions: many small attempts a day, each a no-op once the copy was refreshed today. NSE refuses some GitHub addresses; a
new run usually gets another address, so the way to get through is more runs, not longer waits."""
import re
from pathlib import Path

import pytest

import briany.ingest as ingest_module
import briany.nse as nse_module
import briany.refresh_actions as ra
from briany.refresh_actions import is_fresh
from briany.store import MemoryStore
from test_actions_store import ACTIONS, META
from test_refresh_job import Scripted

yaml = pytest.importorskip("yaml")
WF = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "refresh-actions.yml"


def today_ist():
    return ingest_module.datetime.now(ingest_module.ZoneInfo("Asia/Kolkata")).date().isoformat()


@pytest.fixture
def cli(monkeypatch):
    class Client:
        def info(self, section):
            raise RuntimeError("no memory report")
    store = MemoryStore()
    monkeypatch.setattr(ingest_module, "connect", lambda: (Client(), store, type("S", (), {
        "redis_max_memory_mb": 0.0, "nse_min_interval_seconds": 0.0})()))
    monkeypatch.setattr(ra, "RETRY_WAITS", ())
    monkeypatch.setattr(ra, "MIN_RECORDS", 3)
    return store


def test_a_copy_is_fresh_only_when_refreshed_today():
    s = MemoryStore()
    assert is_fresh(s, "2026-11-08") is False                          # nothing stored
    s.set_actions(ACTIONS, {**META, "updated": "2026-11-08"})
    assert is_fresh(s, "2026-11-08") is True
    assert is_fresh(s, "2026-11-09") is False                          # yesterday's copy is not fresh today


def test_skip_if_fresh_does_not_call_nse_when_the_copy_is_from_today(cli, monkeypatch, capsys):
    cli.set_actions(ACTIONS, {**META, "updated": today_ist()})
    monkeypatch.setattr(nse_module, "NseClient", lambda **kw: pytest.fail("NSE must not be called"))
    ingest_module.main(["--refresh-actions", "--skip-if-fresh"])
    assert f"corporate actions already refreshed today ({today_ist()}); nothing to do" in capsys.readouterr().out


def test_skip_if_fresh_still_refreshes_an_older_copy_and_the_flag_is_needed_to_skip(cli, monkeypatch):
    calls = Scripted(ACTIONS)
    monkeypatch.setattr(nse_module, "NseClient", lambda **kw: calls)
    cli.set_actions(ACTIONS, {**META, "updated": "2026-11-06"})
    ingest_module.main(["--refresh-actions", "--skip-if-fresh"])
    assert calls.calls == 1 and cli.get_actions_meta()["updated"] == today_ist()
    ingest_module.main(["--refresh-actions"])                           # without the flag a fresh copy is refreshed anyway
    assert calls.calls == 2


def test_a_blocked_attempt_with_a_fresh_enough_copy_stays_green_so_the_next_slot_can_try(cli, monkeypatch):
    monkeypatch.setattr(nse_module, "NseClient", lambda **kw: Scripted(ra.NseError("HTTP 403 from NSE (corporates-corporateActions)")))
    cli.set_actions(ACTIONS, {**META, "updated": "2026-11-06"})         # far older than 2 days today: red
    with pytest.raises(SystemExit) as e:
        ingest_module.main(["--refresh-actions", "--skip-if-fresh"])
    assert e.value.code == 1
    cli.set_actions(ACTIONS, {**META, "updated": "2999-01-01"})         # a copy from "the future" is never old: green
    ingest_module.main(["--refresh-actions"])


def test_the_workflow_tries_about_every_three_hours_and_never_at_minute_zero():
    doc = yaml.safe_load(WF.read_text())
    crons = [e["cron"].split() for e in (doc.get(True) or doc["on"])["schedule"]]
    assert len(crons) == 8 and all(c[0] != "0" and c[2:] == ["*", "*", "*"] for c in crons)
    hours = sorted(int(c[1]) for c in crons)
    assert max(b - a for a, b in zip(hours, hours[1:] + [hours[0] + 24])) <= 3      # no gap longer than three hours


def test_the_workflow_skips_when_fresh_has_its_own_lock_and_only_the_redis_secret():
    doc = yaml.safe_load(WF.read_text())
    step = [s for s in doc["jobs"]["refresh"]["steps"] if "briany.ingest" in s.get("run", "")][0]
    assert step["run"] == "python -m briany.ingest --refresh-actions --skip-if-fresh"
    assert step["env"]["REDIS_URL"] == "${{ secrets.REDIS_URL }}" and not any("ALPACA" in k for k in step["env"])
    assert doc["concurrency"]["group"] == "refresh-actions" and doc["jobs"]["refresh"]["timeout-minutes"] <= 10
    assert not re.search(r"secrets\.", step["run"])
