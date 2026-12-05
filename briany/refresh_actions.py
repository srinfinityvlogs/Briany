# SPDX-License-Identifier: Apache-2.0
"""Keep a compact copy of NSE corporate actions in Redis so answers never call NSE for them.

  python -m briany.ingest --refresh-actions
Replaces the stored copy only if ALL indexes (equities, sme, mf) downloaded and the result
is plausibly large. On any failure the previous copy stays untouched.
"""
from __future__ import annotations

import time
from datetime import date, timedelta

from briany.marketdata import ACTIONS_FRESH_DAYS, ACTIONS_MAX_AGE_DAYS
from briany.nse import NseError

MIN_RECORDS = 500
RETRY_WAITS = (30, 90)                      # seconds to wait before asking again after NSE refuses (403) or sends a block page
RED_AFTER_DAYS = ACTIONS_FRESH_DAYS - 1     # the run goes red when the kept copy is this old: one day before answers start to carry a warning


def refresh_actions(store, nse, today: str, back_days: int = 400, ahead_days: int = 60,
                    min_records: int = MIN_RECORDS, log=print) -> dict:
    start = (date.fromisoformat(today) - timedelta(days=back_days)).isoformat()
    end = (date.fromisoformat(today) + timedelta(days=ahead_days)).isoformat()
    actions, report = nse.corporate_actions_all(start=start, end=end, strict=True)
    if len(actions) < min_records:
        raise RuntimeError(f"only {len(actions)} corporate actions fetched (expected at least {min_records}); "
                           "keeping the previous copy")
    meta = {"updated": today, "start": start, "end": end, "count": len(actions),
            "blocking": sum(1 for a in actions if a.blocking),
            "symbols": len({a.symbol for a in actions}), "report": report}
    store.set_actions(actions, meta)
    log(f"corporate actions refreshed: {meta['count']} records ({meta['blocking']} blocking) for "
        f"{meta['symbols']} symbols, window {start}..{end}; per index {report}")
    return meta


def is_fresh(store, today: str) -> bool:
    """True when the stored copy was refreshed today (IST). The scheduled refresh-actions workflow tries many times a day, because NSE
    refuses some GitHub addresses and a new run usually gets another one; once one attempt has worked, the rest need not call NSE."""
    meta = store.get_actions_meta()
    return bool(meta) and meta.get("updated") == today


def _days(n: int) -> str:
    return "1 day" if n == 1 else f"{n} days"


def refresh_job(store, nse, today: str, sleep=time.sleep, waits=None, log=print, min_records=None) -> int:
    """The scheduled refresh. Returns the exit code: 0 or 1.

    NSE sometimes answers a GitHub runner with HTTP 403 or a block page for minutes at a time. This job is not waiting for a person,
    so it waits and asks again (waits, default RETRY_WAITS); a 5xx or a network error was already retried inside NseClient, and
    a result that is too small is a data problem, not a block, so neither is retried here.
    A failure never touches the stored copy. The run is red only when that copy is RED_AFTER_DAYS old (or missing): until the copy is
    older than ACTIONS_FRESH_DAYS the bot answers price questions without a word, and the next scheduled run tries again. A red run is
    therefore a warning one day ahead of the first caveat line in answers, not a message about one refused request."""
    waits = RETRY_WAITS if waits is None else waits
    min_records = MIN_RECORDS if min_records is None else min_records
    error, blocked = None, False
    for attempt in range(len(waits) + 1):
        try:
            refresh_actions(store, nse, today, min_records=min_records, log=log)
            return 0
        except (NseError, RuntimeError) as e:
            error = e
            blocked = isinstance(e, NseError) and ("HTTP 403" in str(e) or "non-JSON" in str(e))
            if not blocked or attempt == len(waits):
                break
            sleep(waits[attempt])
    log(f"WARN corporate actions not refreshed: {error}" + (f" (still refused after {len(waits)} retries)" if blocked and waits else ""))
    meta = store.get_actions_meta()
    if not meta:
        log("ERROR no corporate-actions copy is stored; the bot cannot answer price questions.")
        return 1
    age = (date.fromisoformat(today) - date.fromisoformat(meta["updated"])).days
    if age >= RED_AFTER_DAYS:
        log(f"ERROR the stored copy is from {meta['updated']} ({_days(age)} old). Beyond {_days(ACTIONS_FRESH_DAYS)} every price-move and "
            f"return answer carries a warning that an action may be missing; beyond {_days(ACTIONS_MAX_AGE_DAYS)} the bot refuses them.")
        return 1
    log(f"WARN the stored copy from {meta['updated']} ({_days(age)} old) is still good; the next scheduled run will try again.")
    return 0
