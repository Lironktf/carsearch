"""`carsearch status` — collector health and observability summary."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from carsearch.config.settings import get_settings
from carsearch.database.engine import get_engine, session_scope
from carsearch.database.schema import Alert, Listing, ListingEvent, ListingSnapshot, Photo, ProviderRun, RawPayload, SavedSearch, Seller, Vehicle, VehicleCandidate, utcnow
from carsearch.http.client import all_metrics
from carsearch.providers import get_provider, list_providers
from carsearch.search.serialize import run_dict


def recent_runs(limit: int = 20) -> list[dict[str, Any]]:
    with session_scope() as s:
        return [run_dict(r) for r in s.execute(select(ProviderRun).order_by(ProviderRun.started_at.desc()).limit(limit)).scalars()]


def system_status(check_providers: bool = False) -> dict[str, Any]:
    settings = get_settings()
    engine = get_engine()
    now = utcnow()
    with session_scope() as s:
        counts = {
            "listings": s.execute(select(func.count(Listing.id))).scalar(),
            "listings_active": s.execute(select(func.count(Listing.id)).where(Listing.status == "active")).scalar(),
            "listings_with_details": s.execute(select(func.count(Listing.id)).where(Listing.detail_fetched_at.isnot(None))).scalar(),
            "listings_with_coordinates": s.execute(select(func.count(Listing.id)).where(Listing.latitude.isnot(None))).scalar(),
            "listings_with_vin": s.execute(select(func.count(Listing.id)).where(Listing.vin.isnot(None))).scalar(),
            "new_last_24h": s.execute(select(func.count(Listing.id)).where(Listing.first_seen >= now - timedelta(hours=24))).scalar(),
            "snapshots": s.execute(select(func.count(ListingSnapshot.id))).scalar(),
            "events": s.execute(select(func.count(ListingEvent.id))).scalar(),
            "price_drops_7d": s.execute(select(func.count(ListingEvent.id)).where(ListingEvent.event_type == "price_drop", ListingEvent.observed_at >= now - timedelta(days=7))).scalar(),
            "vehicles": s.execute(select(func.count(Vehicle.id))).scalar(),
            "vehicle_candidates_unresolved": s.execute(select(func.count(VehicleCandidate.id)).where(VehicleCandidate.resolution.is_(None))).scalar(),
            "sellers": s.execute(select(func.count(Seller.id))).scalar(),
            "photos": s.execute(select(func.count(Photo.id))).scalar(),
            "photos_cached": s.execute(select(func.count(Photo.id)).where(Photo.local_path.isnot(None))).scalar(),
            "raw_payloads": s.execute(select(func.count(RawPayload.id))).scalar(),
            "alerts_7d": s.execute(select(func.count(Alert.id)).where(Alert.created_at >= now - timedelta(days=7))).scalar(),
        }
        by_source = {r[0]: r[1] for r in s.execute(select(Listing.source, func.count(Listing.id)).group_by(Listing.source)).all()}
        by_province = {r[0] or "?": r[1] for r in s.execute(select(Listing.province, func.count(Listing.id)).where(Listing.status == "active").group_by(Listing.province)).all()}
        runs = [run_dict(r) for r in s.execute(select(ProviderRun).order_by(ProviderRun.started_at.desc()).limit(8)).scalars()]
        running = [run_dict(r) for r in s.execute(select(ProviderRun).where(ProviderRun.status == "running")).scalars()]
        searches = s.execute(select(SavedSearch)).scalars().all()
        saved = {"total": len(searches), "enabled": sum(1 for x in searches if x.enabled), "due_now": sum(1 for x in searches if x.enabled and (x.last_run_at is None or x.last_run_at + timedelta(minutes=x.interval_minutes or 360) <= now)), "last_run_at": max((x.last_run_at for x in searches if x.last_run_at), default=None)}
        last_error_runs = [run_dict(r) for r in s.execute(select(ProviderRun).where(ProviderRun.status.in_(["failed", "interrupted"])).order_by(ProviderRun.started_at.desc()).limit(3)).scalars()]

    providers = []
    for name in list_providers():
        p = get_provider(name)
        info = {"name": name, "capabilities": p.capabilities.model_dump()}
        if check_providers:
            info["health"] = p.health()
        else:
            info["health"] = getattr(p, "_last_health", {"status": "not_checked"})
        providers.append(info)
    stale = [r for r in running if r.get("started_at")]
    return {
        "time": now.isoformat(),
        "database": {"url": str(engine.url), "counts": counts, "by_source": by_source, "active_by_province": by_province},
        "recent_runs": runs,
        "running_runs": stale,
        "recent_failures": last_error_runs,
        "saved_searches": {**saved, "last_run_at": saved["last_run_at"].isoformat() if saved["last_run_at"] else None},
        "http": all_metrics(),
        "providers": providers,
        "settings": {"data_dir": str(settings.data_dir), "log_dir": str(settings.log_dir), "default_page_limit": settings.default_page_limit, "autotrader_min_interval_s": settings.autotrader.min_interval_s},
    }
