"""Saved searches: persisted marketplace queries that the scheduler reruns.

Each run creates a ProviderRun (checkpointed), detects only changes since the
previous successful run (new listings, price drops, ...) and evaluates alert rules.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from carsearch.database.engine import session_scope
from carsearch.database.schema import Listing, SavedSearch, utcnow
from carsearch.logging_setup import get_logger
from carsearch.models import SearchParams
from carsearch.search.serialize import listing_summary, saved_search_dict

log = get_logger(__name__)


def _resolve(session: Session, name_or_id: str | int) -> Optional[SavedSearch]:
    if isinstance(name_or_id, int) or str(name_or_id).isdigit():
        return session.get(SavedSearch, int(name_or_id))
    return session.execute(select(SavedSearch).where(SavedSearch.name == str(name_or_id))).scalar_one_or_none()


def create_saved_search(*, name: str, params: dict[str, Any], interval_minutes: int = 360, alert_rules: Optional[dict[str, Any]] = None, scoring_profile: Optional[str] = None, provider: str = "autotrader", fetch_details: bool = True, notes: Optional[str] = None, enabled: bool = True) -> dict[str, Any]:
    validated = SearchParams(**params)  # raises on bad params
    with session_scope() as s:
        existing = s.execute(select(SavedSearch).where(SavedSearch.name == name)).scalar_one_or_none()
        if existing:
            existing.params = validated.model_dump(mode="json", exclude_none=True)
            existing.interval_minutes = interval_minutes
            existing.alert_rules = alert_rules
            existing.scoring_profile = scoring_profile
            existing.provider = provider
            existing.fetch_details = fetch_details
            existing.notes = notes
            existing.enabled = enabled
            s.flush()
            return saved_search_dict(existing)
        row = SavedSearch(name=name, provider=provider, params=validated.model_dump(mode="json", exclude_none=True), interval_minutes=interval_minutes, alert_rules=alert_rules, scoring_profile=scoring_profile, fetch_details=fetch_details, notes=notes, enabled=enabled)
        s.add(row)
        s.flush()
        return saved_search_dict(row)


def list_saved_searches() -> list[dict[str, Any]]:
    with session_scope() as s:
        return [saved_search_dict(r) for r in s.execute(select(SavedSearch).order_by(SavedSearch.id)).scalars()]


def delete_saved_search(name_or_id: str | int) -> bool:
    with session_scope() as s:
        row = _resolve(s, name_or_id)
        if not row:
            return False
        s.delete(row)
        return True


def update_saved_search(name_or_id: str | int, **fields: Any) -> Optional[dict[str, Any]]:
    with session_scope() as s:
        row = _resolve(s, name_or_id)
        if not row:
            return None
        for k, v in fields.items():
            if k == "params" and v is not None:
                v = SearchParams(**v).model_dump(mode="json", exclude_none=True)
            if hasattr(row, k) and v is not None:
                setattr(row, k, v)
        s.flush()
        return saved_search_dict(row)


def run_saved_search(name_or_id: str | int, *, max_pages: Optional[int] = None, stop_when_seen: int = 3, dispatch_alerts: bool = True) -> dict[str, Any]:
    """Execute one saved search: crawl (incremental), evaluate alert rules on new/changed listings."""
    from carsearch.analysis.comps import Subject, comparables
    from carsearch.analysis.deals import deal_signals_for_listing
    from carsearch.analysis.description import analyze_description
    from carsearch.collectors.crawler import run_search
    from carsearch.notifications.alerts import evaluate_rules, persist_and_dispatch
    from carsearch.scoring.engine import score_listing

    with session_scope() as s:
        row = _resolve(s, name_or_id)
        if row is None:
            raise KeyError(f"saved search {name_or_id!r} not found")
        sid, name, provider, params, rules, profile, fetch_details = row.id, row.name, row.provider, dict(row.params), dict(row.alert_rules or {}), row.scoring_profile, row.fetch_details
        row.last_run_at = utcnow()
        row.run_count = (row.run_count or 0) + 1
    sp = SearchParams(**params)
    summary = run_search(provider, sp, search_id=sid, max_pages=max_pages or sp.max_pages, detail_policy="new" if fetch_details else "none", stop_when_seen=stop_when_seen)

    new_ids = list(dict.fromkeys(summary.new_listing_ids))
    changed_ids = [i for i in dict.fromkeys(summary.changed_listing_ids) if i not in new_ids]
    events_by_listing: dict[int, list[dict[str, Any]]] = {}
    for ev in summary.events:
        events_by_listing.setdefault(ev["listing_id"], []).append(ev)

    alerts_out: list[dict[str, Any]] = []
    new_items: list[dict[str, Any]] = []
    with session_scope() as s:
        for lid in new_ids + changed_ids:
            lrow = s.execute(select(Listing).where(Listing.id == lid).options(selectinload(Listing.seller))).scalar_one_or_none()
            if lrow is None:
                continue
            is_new = lid in new_ids
            flags = analyze_description(lrow.description, lrow.title)
            comps = comparables(s, Subject.from_listing(lrow), include_list=False) if (lrow.make and lrow.model) else None
            score = score_listing(s, lrow, profile=profile or "default", flags_result=flags, comps=comps, persist=is_new)
            deal = deal_signals_for_listing(s, lrow, comps=comps, flags_result=flags, score=score, persist=is_new)
            if is_new:
                item = listing_summary(lrow)
                item.update({"deal_score": deal["deal_score"], "project_score": score["total"], "reasons": deal["reasons"][:3], "risks": deal["risks"][:3]})
                new_items.append(item)
            triggered = evaluate_rules(s, lrow, rules=rules, is_new=is_new, events=events_by_listing.get(lid, []), search_id=sid, search_name=name, deal=deal, score=score)
            if triggered:
                alerts_out.extend(persist_and_dispatch(s, triggered) if dispatch_alerts else triggered)
        srow = s.get(SavedSearch, sid)
        srow.last_run_id = summary.run_id
        if summary.status in ("completed", "partial"):
            srow.last_success_at = utcnow()

    return {"search_id": sid, "name": name, "run": summary.as_dict(), "new_count": len(new_ids), "changed_count": len(changed_ids), "new_listings": new_items, "alerts": alerts_out}


DEFAULT_SEARCHES: list[dict[str, Any]] = [
    {"name": "manual E90 328i under $8k", "params": {"make": "BMW", "model": "3 Series", "min_year": 2006, "max_year": 2013, "max_price": 8000, "transmission": "manual"}, "interval_minutes": 240, "alert_rules": {"price_drop_pct": 10, "target_price": 6500, "min_deal_score": 65}, "scoring_profile": "project_car_enthusiast"},
    {"name": "Audi TT 225 manual under $7k", "params": {"make": "Audi", "model": "TT", "max_price": 7000, "transmission": "manual", "max_year": 2006}, "interval_minutes": 360, "alert_rules": {"price_drop_pct": 10, "min_deal_score": 65}, "scoring_profile": "project_car_enthusiast"},
    {"name": "clean Foresters under $8k", "params": {"make": "Subaru", "model": "Forester", "max_price": 8000, "min_year": 2009}, "interval_minutes": 360, "alert_rules": {"price_drop_pct": 10, "min_deal_score": 70}, "scoring_profile": "reliable_daily"},
    {"name": "interesting project cars under $6k (ON)", "params": {"max_price": 6000, "transmission": "manual", "province": "ON", "seller_type": "private"}, "interval_minutes": 180, "alert_rules": {"price_drop_pct": 12, "min_deal_score": 70, "min_project_score": 70}, "scoring_profile": "project_car_enthusiast", "max_pages": 15},
]


def seed_default_searches() -> list[dict[str, Any]]:
    out = []
    for d in DEFAULT_SEARCHES:
        d = dict(d)
        max_pages = d.pop("max_pages", None)
        if max_pages:
            d["params"] = {**d["params"], "max_pages": max_pages}
        out.append(create_saved_search(**d))
    return out
