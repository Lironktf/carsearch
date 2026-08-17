"""Scheduler: reruns enabled saved searches when due (persisted state in the DB, so restarts are safe).

Simple, dependency-light loop: every `poll_seconds` it checks which searches are
due (`last_run_at + interval <= now`) and runs them sequentially (providers are
rate-limited per client, so parallelism would not help). Also runs periodic
maintenance (stale-listing refresh, geocode backfill).
"""
from __future__ import annotations

import signal
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import select

from carsearch.database.engine import session_scope
from carsearch.database.schema import SavedSearch, utcnow
from carsearch.logging_setup import get_logger

log = get_logger(__name__)

_stop = False


def _handle_signal(signum, _frame):  # pragma: no cover
    global _stop
    _stop = True
    log.info("scheduler.stop_requested", signal=signum)


def due_searches() -> list[dict[str, Any]]:
    now = utcnow()
    with session_scope() as s:
        rows = s.execute(select(SavedSearch).where(SavedSearch.enabled.is_(True)).order_by(SavedSearch.last_run_at.asc().nulls_first())).scalars().all()
        due = []
        for r in rows:
            if r.last_run_at is None or r.last_run_at + timedelta(minutes=r.interval_minutes or 360) <= now:
                due.append({"id": r.id, "name": r.name})
        return due


def run_due_searches() -> list[dict[str, Any]]:
    from carsearch.monitoring.saved_searches import run_saved_search

    results = []
    for d in due_searches():
        if _stop:
            break
        log.info("scheduler.run", search=d["name"])
        try:
            res = run_saved_search(d["id"])
            results.append({"search": d["name"], "status": res["run"]["status"], "new": res["new_count"], "changed": res["changed_count"], "alerts": len(res["alerts"])})
        except Exception as e:  # noqa: BLE001 - one search must not kill the scheduler
            log.error("scheduler.search_failed", search=d["name"], error=str(e))
            results.append({"search": d["name"], "status": "error", "error": str(e)})
    return results


def maintenance(refresh_limit: int = 100) -> dict[str, Any]:
    from carsearch.collectors.crawler import refresh_stale_listings
    from carsearch.geo.backfill import backfill_coordinates

    out: dict[str, Any] = {}
    try:
        out["refresh"] = refresh_stale_listings("autotrader", older_than_days=4.0, limit=refresh_limit)
    except Exception as e:  # noqa: BLE001
        out["refresh_error"] = str(e)
    try:
        out["geocode"] = backfill_coordinates(limit_provider_lookups=20)
    except Exception as e:  # noqa: BLE001
        out["geocode_error"] = str(e)
    return out


def run_scheduler(once: bool = False, poll_seconds: int = 60, maintenance_every_s: int = 6 * 3600) -> None:
    global _stop
    _stop = False
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    last_maint = 0.0
    log.info("scheduler.start", once=once, poll_seconds=poll_seconds)
    while not _stop:
        results = run_due_searches()
        if results:
            log.info("scheduler.cycle", results=results)
        if time.monotonic() - last_maint > maintenance_every_s:
            log.info("scheduler.maintenance", result=maintenance())
            last_maint = time.monotonic()
        if once:
            break
        for _ in range(poll_seconds):
            if _stop:
                break
            time.sleep(1)
    log.info("scheduler.exit")
