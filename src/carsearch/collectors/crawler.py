"""Resumable, checkpointed collection runs.

A `ProviderRun` row is created per crawl. After every page the page's listings
are committed and the run's checkpoint (`last_checkpoint`) is updated, so a
failure on page 400 keeps pages 1..399. `resume_run()` continues an
interrupted run from its checkpoint. Per-listing parse/ingest failures are
recorded in `errors` and never abort the crawl.
"""
from __future__ import annotations

import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from carsearch.collectors.ingest import IngestResult, ingest_listing, mark_not_observed, mark_removed, store_raw
from carsearch.config.settings import get_settings
from carsearch.database.engine import session_scope
from carsearch.database.schema import Listing, ProviderRun, utcnow
from carsearch.geo.geo import geocode_listing_location
from carsearch.logging_setup import get_logger
from carsearch.models import SearchParams, VehicleListing
from carsearch.providers import get_provider
from carsearch.providers.base import ProviderError, SearchPage

log = get_logger(__name__)

MAX_STORED_ERRORS = 100


@dataclass
class CrawlSummary:
    run_id: int
    provider: str
    status: str
    pages_completed: int = 0
    listings_seen: int = 0
    listings_added: int = 0
    listings_updated: int = 0
    listings_unchanged: int = 0
    listings_failed: int = 0
    details_fetched: int = 0
    marked_not_observed: int = 0
    new_listing_ids: list[int] = field(default_factory=list)
    changed_listing_ids: list[int] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    total_results: Optional[int] = None
    truncated: bool = False
    duration_s: float = 0.0
    errors: int = 0

    def as_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        d["new_listing_ids"] = self.new_listing_ids[:200]
        d["changed_listing_ids"] = self.changed_listing_ids[:200]
        d["events"] = self.events[:200]
        return d


def _append_error(run: ProviderRun, err: dict[str, Any]) -> None:
    errs = list(run.errors or [])
    errs.append(err)
    run.errors = errs[-MAX_STORED_ERRORS:]
    run.error_count = (run.error_count or 0) + 1


def _resolve_search_location(params: SearchParams, provider) -> SearchParams:
    """Fill lat/lon from city/postal/province so providers can do a radius search."""
    if params.latitude is not None and params.longitude is not None:
        return params
    from carsearch.geo.geo import PROVINCE_CENTROIDS, Geocoder

    text = params.postal_code or params.city
    if not text and params.province and params.radius_km is None:
        # province-only search: use centroid + covering radius; exact province filter happens locally
        p = params.province.upper()
        if p in PROVINCE_CENTROIDS:
            lat, lon, rad = PROVINCE_CENTROIDS[p]
            return params.model_copy(update={"latitude": lat, "longitude": lon, "radius_km": rad})
        return params
    if not text:
        return params
    with session_scope() as s:
        g = Geocoder(s, provider.resolve_location if hasattr(provider, "resolve_location") else None)
        res = g.geocode(text, params.province)
    if res:
        lat, lon, _, name = res
        log.info("crawl.geocoded", query=text, resolved=name, lat=lat, lon=lon)
        return params.model_copy(update={"latitude": lat, "longitude": lon, "radius_km": params.radius_km or 100})
    log.warning("crawl.geocode_failed", query=text)
    return params


def _fill_coordinates(session: Session, listing_id: int, resolver=None) -> None:
    row = session.get(Listing, listing_id)
    if row is None or row.latitude is not None:
        return
    res = geocode_listing_location(session, row.city, row.province, row.postal_code, resolver=None)
    if res:
        row.latitude, row.longitude, row.geo_precision = res[0], res[1], res[2]


def _needs_detail(row: Listing, policy: str, refresh_after: timedelta) -> bool:
    if policy == "none":
        return False
    if row.detail_fetched_at is None:
        return True
    if policy == "all":
        return (utcnow() - row.detail_fetched_at) > refresh_after
    return False


def run_search(
    provider_name: str,
    params: SearchParams,
    *,
    search_id: Optional[int] = None,
    max_pages: Optional[int] = None,
    detail_policy: str = "new",  # none | new | all
    detail_refresh_days: int = 7,
    resume_run_id: Optional[int] = None,
    stop_when_seen: int = 0,  # stop after N consecutive pages with no new/changed listings (0 = never)
    mark_missing: bool = False,
    force_refresh: bool = False,
    on_page: Optional[Callable[[SearchPage, CrawlSummary], None]] = None,
) -> CrawlSummary:
    settings = get_settings()
    provider = get_provider(provider_name)
    t0 = time.monotonic()
    params = _resolve_search_location(params, provider)

    # --- create or resume run ---------------------------------------------
    with session_scope() as s:
        run: Optional[ProviderRun] = None
        if resume_run_id:
            run = s.get(ProviderRun, resume_run_id)
            if run is None:
                raise ValueError(f"run {resume_run_id} not found")
            if run.status not in ("interrupted", "failed", "running", "partial"):
                raise ValueError(f"run {resume_run_id} is {run.status}; nothing to resume")
            run.status = "running"
            run.heartbeat_at = utcnow()
            params = SearchParams(**(run.params or {}).get("params", {}))
            start_page = int((run.last_checkpoint or {}).get("next_page", 1))
        else:
            run = ProviderRun(provider=provider_name, search_id=search_id, kind="search", params={"params": params.model_dump(mode="json", exclude_none=True), "detail_policy": detail_policy, "max_pages": max_pages}, status="running", started_at=utcnow(), heartbeat_at=utcnow(), errors=[], last_checkpoint={"next_page": 1})
            s.add(run)
            s.flush()
            start_page = 1
        run_id = run.id
        started_at = run.started_at

    summary = CrawlSummary(run_id=run_id, provider=provider_name, status="running")
    seen_ids: set[str] = set()
    quiet_pages = 0
    detail_refresh = timedelta(days=detail_refresh_days)
    status = "completed"
    fatal: Optional[str] = None
    truncated = False
    completed_all_pages = False

    try:
        pages = provider.search_pages(params, start_page=start_page, max_pages=max_pages, force_refresh=force_refresh)
        for page in pages:
            page_new = 0
            page_changed = 0
            with session_scope() as s:
                run = s.get(ProviderRun, run_id)
                run.pages_attempted = (run.pages_attempted or 0) + 1
                run.requests_made = (run.requests_made or 0) + (0 if page.from_cache else 1)
                run.heartbeat_at = utcnow()
                if page.total_results is not None:
                    summary.total_results = page.total_results
                truncated = truncated or page.truncated
                for issue in page.issues:
                    _append_error(run, {"page": page.page, "listing": issue.source_listing_id, "error": issue.error, "kind": "parse"})
                    run.listings_failed = (run.listings_failed or 0) + 1
                    summary.listings_failed += 1
                    if issue.raw is not None:
                        try:
                            store_raw(s, provider_name, issue.source_listing_id, "parse_error", issue.raw)
                        except Exception:
                            pass
                for listing in page.listings:
                    seen_ids.add(listing.source_listing_id)
                    summary.listings_seen += 1
                    run.listings_seen = (run.listings_seen or 0) + 1
                    try:
                        with s.begin_nested():
                            res: IngestResult = ingest_listing(s, listing, run_id=run_id)
                            _fill_coordinates(s, res.listing_id)
                    except Exception as e:  # per-listing failure handling
                        log.warning("crawl.listing_failed", key=listing.key, error=str(e))
                        _append_error(run, {"page": page.page, "listing": listing.source_listing_id, "error": f"{type(e).__name__}: {e}", "kind": "ingest", "trace": traceback.format_exc()[-800:]})
                        run.listings_failed = (run.listings_failed or 0) + 1
                        summary.listings_failed += 1
                        continue
                    if res.outcome == "added":
                        summary.listings_added += 1
                        run.listings_added = (run.listings_added or 0) + 1
                        summary.new_listing_ids.append(res.listing_id)
                        page_new += 1
                    elif res.outcome == "updated":
                        summary.listings_updated += 1
                        run.listings_updated = (run.listings_updated or 0) + 1
                        summary.changed_listing_ids.append(res.listing_id)
                        page_changed += 1
                    else:
                        summary.listings_unchanged += 1
                        run.listings_unchanged = (run.listings_unchanged or 0) + 1
                    for ev in res.events:
                        summary.events.append({"listing_id": res.listing_id, **ev})
                run.pages_completed = (run.pages_completed or 0) + 1
                run.last_checkpoint = {"next_page": page.page + 1, "last_page": page.page, "total_pages": page.total_pages, "total_results": page.total_results, "seen": len(seen_ids), "updated_at": utcnow().isoformat()}
                summary.pages_completed += 1
            log.info("crawl.page", run_id=run_id, page=page.page, of=page.total_pages, listings=len(page.listings), new=page_new, changed=page_changed, cached=page.from_cache)
            if on_page:
                on_page(page, summary)
            if page.total_pages is not None and page.page >= page.total_pages:
                completed_all_pages = True
            if stop_when_seen:
                quiet_pages = 0 if (page_new or page_changed) else quiet_pages + 1
                if quiet_pages >= stop_when_seen:
                    log.info("crawl.stop_when_seen", run_id=run_id, quiet_pages=quiet_pages)
                    status = "completed"
                    break
        else:
            pass
        if not completed_all_pages and summary.pages_completed and summary.total_results and summary.listings_seen < summary.total_results:
            status = "partial"  # page limit reached before the end of results
    except KeyboardInterrupt:
        status = "interrupted"
        fatal = "KeyboardInterrupt"
    except ProviderError as e:
        status = "failed"
        fatal = f"ProviderError: {e}"
        log.error("crawl.provider_error", run_id=run_id, error=str(e))
    except Exception as e:  # noqa: BLE001
        status = "failed"
        fatal = f"{type(e).__name__}: {e}"
        log.error("crawl.failed", run_id=run_id, error=str(e), trace=traceback.format_exc()[-1500:])

    # --- detail enrichment (best effort, its own checkpointing via detail_fetched_at) --------
    if status in ("completed", "partial") and detail_policy != "none":
        try:
            summary.details_fetched = enrich_details(provider_name, run_id=run_id, listing_ids=summary.new_listing_ids if detail_policy == "new" else None, policy=detail_policy, refresh_after=detail_refresh, seen_ids=seen_ids, force_refresh=force_refresh)
        except KeyboardInterrupt:
            status = "interrupted"
            fatal = "KeyboardInterrupt during detail enrichment"
        except Exception as e:  # noqa: BLE001
            log.error("crawl.details_failed", run_id=run_id, error=str(e))

    # --- mark listings that vanished from a fully-covered search -------------
    if mark_missing and status == "completed" and completed_all_pages and not truncated:
        try:
            summary.marked_not_observed = mark_missing_listings(provider_name, params, seen_ids, started_at, run_id)
        except Exception as e:  # noqa: BLE001
            log.error("crawl.mark_missing_failed", run_id=run_id, error=str(e))

    with session_scope() as s:
        run = s.get(ProviderRun, run_id)
        run.status = status
        run.finished_at = utcnow()
        run.stats = {"details_fetched": summary.details_fetched, "marked_not_observed": summary.marked_not_observed, "truncated": truncated, "total_results": summary.total_results, "duration_s": round(time.monotonic() - t0, 1)}
        if fatal:
            _append_error(run, {"kind": "fatal", "error": fatal})
        summary.errors = run.error_count or 0
    try:
        from carsearch.http.client import persist_all_metrics

        persist_all_metrics()
    except Exception:  # noqa: BLE001
        pass
    summary.status = status
    summary.truncated = truncated
    summary.duration_s = round(time.monotonic() - t0, 1)
    log.info("crawl.done", **{k: v for k, v in summary.as_dict().items() if k not in ("events", "new_listing_ids", "changed_listing_ids")})
    return summary


def enrich_details(provider_name: str, *, run_id: Optional[int] = None, listing_ids: Optional[list[int]] = None, policy: str = "new", refresh_after: timedelta = timedelta(days=7), seen_ids: Optional[set[str]] = None, limit: Optional[int] = None, force_refresh: bool = False, mark_removed_on_404: bool = True) -> int:
    """Fetch detail pages for listings lacking (fresh) detail data. Commits per listing."""
    provider = get_provider(provider_name)
    with session_scope() as s:
        q = select(Listing.id).where(Listing.source == provider_name)
        if listing_ids is not None:
            if not listing_ids:
                return 0
            q = q.where(Listing.id.in_(listing_ids))
        elif seen_ids:
            q = q.where(Listing.source_listing_id.in_(list(seen_ids)))
        else:
            q = q.where(Listing.status == "active")
        rows = [r for r in s.execute(q.order_by(Listing.first_seen.desc())).scalars()]
    fetched = 0
    for lid in rows:
        if limit and fetched >= limit:
            break
        with session_scope() as s:
            row = s.get(Listing, lid)
            if row is None or not _needs_detail(row, policy, refresh_after):
                continue
            url = row.canonical_url
            src_id = row.source_listing_id
        try:
            detail: VehicleListing = provider.fetch_detail(url, force_refresh=force_refresh)
        except ProviderError as e:
            with session_scope() as s:
                row = s.get(Listing, lid)
                if row is not None:
                    if mark_removed_on_404 and "not found or removed" in str(e):
                        mark_removed(s, row, run_id=run_id, reason="detail_404")
                    row.detail_fetched_at = utcnow()  # do not retry endlessly
                    row.extra = {**(row.extra or {}), "detail_error": str(e)[:300]}
                    if run_id:
                        run = s.get(ProviderRun, run_id)
                        if run:
                            _append_error(run, {"kind": "detail", "listing": src_id, "error": str(e)[:300]})
            continue
        except Exception as e:  # noqa: BLE001
            log.warning("details.failed", listing_id=lid, error=str(e))
            with session_scope() as s:
                if run_id:
                    run = s.get(ProviderRun, run_id)
                    if run:
                        _append_error(run, {"kind": "detail", "listing": src_id, "error": f"{type(e).__name__}: {e}"[:300]})
            continue
        with session_scope() as s:
            try:
                ingest_listing(s, detail, run_id=run_id)
                if run_id:
                    run = s.get(ProviderRun, run_id)
                    if run:
                        run.requests_made = (run.requests_made or 0) + 1
                        run.heartbeat_at = utcnow()
            except Exception as e:  # noqa: BLE001
                log.warning("details.ingest_failed", listing_id=lid, error=str(e))
                continue
        fetched += 1
    return fetched


def mark_missing_listings(provider_name: str, params: SearchParams, seen_ids: set[str], started_at: datetime, run_id: Optional[int]) -> int:
    """After a complete crawl, mark active listings that match the crawl scope but were not seen."""
    from carsearch.search.engine import LocalSearch, SearchQuery

    q = SearchQuery.from_search_params(params)
    q.status = "active"
    q.source = provider_name
    q.limit = 100000
    with session_scope() as s:
        result = LocalSearch(s).search(q)
        n = 0
        for item in result.items:
            row = s.get(Listing, item["id"])
            if row is None or row.source_listing_id in seen_ids:
                continue
            if row.last_seen >= started_at:
                continue
            mark_not_observed(s, row, run_id=run_id, reason="absent_from_full_search")
            n += 1
        return n


def resume_run(run_id: int, **kwargs) -> CrawlSummary:
    with session_scope() as s:
        run = s.get(ProviderRun, run_id)
        if run is None:
            raise ValueError(f"run {run_id} not found")
        provider = run.provider
        detail_policy = (run.params or {}).get("detail_policy", "new")
        max_pages = (run.params or {}).get("max_pages")
        params = SearchParams(**(run.params or {}).get("params", {}))
    return run_search(provider, params, resume_run_id=run_id, detail_policy=detail_policy, max_pages=max_pages, **kwargs)


def refresh_stale_listings(provider_name: str, *, older_than_days: float = 3.0, limit: int = 200) -> dict[str, int]:
    """Re-check active listings not seen recently via their detail endpoint; mark removed on 404."""
    cutoff = utcnow() - timedelta(days=older_than_days)
    with session_scope() as s:
        ids = [r for r in s.execute(select(Listing.id).where(Listing.source == provider_name, Listing.status == "active", Listing.last_seen < cutoff).order_by(Listing.last_seen.asc()).limit(limit)).scalars()]
    n = enrich_details(provider_name, listing_ids=ids, policy="all", refresh_after=timedelta(0), force_refresh=True)
    with session_scope() as s:
        removed = s.execute(select(Listing.id).where(Listing.id.in_(ids), Listing.status == "removed")).scalars().all() if ids else []
    return {"checked": len(ids), "refreshed": n, "removed": len(removed)}
