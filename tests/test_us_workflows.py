# SPDX-License-Identifier: Apache-2.0
"""The US workflows: when they run, which secrets they get, that curl_cffi stays out of Vercel, and that a secret never sits in a command."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[1]
WF = ROOT / ".github" / "workflows"


def load(name):
    return yaml.safe_load((WF / name).read_text())


def crons(doc):
    return [e["cron"].split() for e in (doc.get(True, doc.get("on")) or {})["schedule"]]


def test_ingest_us_has_three_chances_and_the_first_is_after_the_us_close_in_winter_and_summer_time():
    cs = crons(load("ingest-us.yml"))
    assert len(cs) >= 3
    evening = [c for c in cs if c[4] == "1-5"]                       # the run on the evening of the US trading day itself
    assert len(evening) == 1
    minutes = int(evening[0][1]) * 60 + int(evening[0][0])
    assert minutes >= 21 * 60 + 30                                   # the winter close is 21:00 UTC; leave the 18:00 ET margin as well
    assert all(c[0] != "0" for c in cs)


def test_ingest_us_gets_redis_and_the_alpaca_keys_from_secrets_and_installs_the_ingest_requirements():
    job = load("ingest-us.yml")["jobs"]["ingest"]
    run_step = [s for s in job["steps"] if "briany.us_ingest" in s.get("run", "")][0]
    assert {k: run_step["env"][k] for k in ("REDIS_URL", "ALPACA_KEY_ID", "ALPACA_SECRET_KEY")} == {
        "REDIS_URL": "${{ secrets.REDIS_URL }}", "ALPACA_KEY_ID": "${{ secrets.ALPACA_KEY_ID }}",
        "ALPACA_SECRET_KEY": "${{ secrets.ALPACA_SECRET_KEY }}"}
    assert any("pip install -r requirements-ingest.txt" in s.get("run", "") for s in job["steps"])
    assert "--check" in run_step["run"]


def test_verify_us_shares_the_ingest_lock_and_judges_with_the_read_only_check():
    doc = load("verify-us.yml")
    assert doc["concurrency"]["group"] == load("ingest-us.yml")["concurrency"]["group"] == "ingest-us"
    steps = doc["jobs"]["verify"]["steps"]
    assert any(s.get("run", "").strip() == "python -m briany.us_ingest || true" for s in steps)
    assert steps[-1]["run"].strip() == "python -m briany.us_ingest --verify" and "ALPACA_KEY_ID" not in steps[-1]["env"]
    assert all(c[4] == "2-6" for c in crons(doc))


def test_the_sec_contact_string_reaches_both_jobs_as_a_secret_in_the_environment():
    ingest = [s for s in load("ingest-us.yml")["jobs"]["ingest"]["steps"] if "briany.us_ingest" in s.get("run", "")][0]
    verify = [s for s in load("verify-us.yml")["jobs"]["verify"]["steps"] if s.get("run", "").strip() == "python -m briany.us_ingest || true"][0]
    for step in (ingest, verify):
        assert step["env"]["SEC_USER_AGENT"] == "${{ secrets.SEC_USER_AGENT }}"
    read_only = [s for s in load("verify-us.yml")["jobs"]["verify"]["steps"] if s.get("run", "").strip().endswith("--verify")][0]
    assert "SEC_USER_AGENT" not in read_only["env"]


def test_no_secret_is_written_into_a_command_line():
    for name in ("ingest-us.yml", "verify-us.yml"):
        for job in load(name)["jobs"].values():
            for step in job["steps"]:
                assert "secrets." not in step.get("run", ""), f"{name}: a secret is expanded inside a run command"


def test_curl_cffi_is_installed_for_the_ingest_jobs_and_never_for_vercel():
    names = lambda f: {re.split(r"[<>=!~\[ ;]", l.split("#")[0].strip(), maxsplit=1)[0].lower()
                       for l in (ROOT / f).read_text().splitlines() if l.split("#")[0].strip()}
    assert "curl_cffi" in names("requirements-ingest.txt")
    assert "curl_cffi" not in names("requirements.txt") and "curl_cffi" not in names("requirements.in")


def test_the_us_modules_import_without_curl_cffi_or_the_phase_one_packages():
    code = ("import sys\n"
            "class Block:\n"
            "    def find_spec(self, name, path=None, target=None):\n"
            "        if name.split('.')[0] in ('curl_cffi', 'yfinance', 'pandas'):\n"
            "            raise ImportError('blocked: ' + name)\n"
            "sys.meta_path.insert(0, Block())\n"
            "import briany.us_data, briany.us_sources, briany.us_ingest, briany.store\n")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-800:]
