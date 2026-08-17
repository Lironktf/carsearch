"""Convert ORM rows into compact, agent-friendly dicts."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from carsearch.database.schema import Listing, ListingEvent, ListingSnapshot, ProviderRun, SavedSearch, Seller, Vehicle


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.replace(microsecond=0).isoformat() if d else None


def listing_summary(row: Listing, distance_km: Optional[float] = None) -> dict[str, Any]:
    price_change_pct = None
    if row.initial_price_cad and row.price_cad is not None and row.initial_price_cad > 0:
        price_change_pct = round(100.0 * (row.price_cad - row.initial_price_cad) / row.initial_price_cad, 1)
    d: dict[str, Any] = {
        "id": row.id,
        "source": row.source,
        "source_listing_id": row.source_listing_id,
        "url": row.canonical_url,
        "title": row.title,
        "year": row.year,
        "make": row.make,
        "model": row.model,
        "trim": row.trim,
        "generation": row.generation,
        "body_style": row.body_style,
        "price_cad": row.price_cad,
        "initial_price_cad": row.initial_price_cad,
        "price_change_pct": price_change_pct,
        "price_drops": row.price_drop_count or 0,
        "mileage_km": row.mileage_km,
        "transmission": row.transmission,
        "drivetrain": row.drivetrain,
        "fuel_type": row.fuel_type,
        "engine": row.engine,
        "seller_type": row.seller_type,
        "dealer_name": row.dealer_name,
        "city": row.city,
        "province": row.province,
        "status": row.status,
        "first_seen": _iso(row.first_seen),
        "last_seen": _iso(row.last_seen),
        "listing_created_at": _iso(row.listing_created_at),
        "days_on_market": row.days_on_market,
        "vin": row.vin,
        "is_damaged": row.is_damaged,
        "photo_count": row.photo_count,
        "vehicle_id": row.vehicle_id,
    }
    if distance_km is not None:
        d["distance_km"] = round(distance_km, 1)
    return d


def listing_detail(row: Listing, distance_km: Optional[float] = None, include_description: bool = True, include_photos: bool = True) -> dict[str, Any]:
    d = listing_summary(row, distance_km)
    d.update(
        {
            "displacement_l": row.displacement_l,
            "cylinders": row.cylinders,
            "horsepower": row.horsepower,
            "exterior_colour": row.exterior_colour,
            "interior_colour": row.interior_colour,
            "doors": row.doors,
            "postal_code": row.postal_code,
            "latitude": row.latitude,
            "longitude": row.longitude,
            "geo_precision": row.geo_precision,
            "original_price_cad": row.original_price_cad,
            "min_price_cad": row.min_price_cad,
            "max_price_cad": row.max_price_cad,
            "price_change_count": row.price_change_count,
            "last_price_change_at": _iso(row.last_price_change_at),
            "history_report_url": row.history_report_url,
            "features": row.features or [],
            "removed_at": _iso(row.removed_at),
            "reappeared_count": row.reappeared_count,
            "detail_fetched_at": _iso(row.detail_fetched_at),
            "extra": {k: v for k, v in (row.extra or {}).items() if v not in (None, "", [])},
        }
    )
    if include_description:
        d["description"] = row.description
    if include_photos:
        d["photos"] = [p.url for p in sorted(row.photos, key=lambda p: p.position)]
    if row.seller is not None:
        d["seller"] = seller_dict(row.seller)
    return d


def seller_dict(s: Seller) -> dict[str, Any]:
    return {"id": s.id, "source": s.source, "source_seller_id": s.source_seller_id, "name": s.name, "seller_type": s.seller_type, "phone": s.phone, "city": s.city, "province": s.province, "url": s.url, "listing_count": s.listing_count, "first_seen": _iso(s.first_seen), "last_seen": _iso(s.last_seen)}


def vehicle_dict(v: Vehicle) -> dict[str, Any]:
    return {"id": v.id, "vin": v.vin, "year": v.year, "make": v.make, "model": v.model, "trim": v.trim, "generation": v.generation, "transmission": v.transmission, "drivetrain": v.drivetrain, "exterior_colour": v.exterior_colour, "listing_count": v.listing_count, "created_at": _iso(v.created_at), "updated_at": _iso(v.updated_at)}


def snapshot_dict(s: ListingSnapshot) -> dict[str, Any]:
    return {"observed_at": _iso(s.observed_at), "price_cad": s.price_cad, "mileage_km": s.mileage_km, "status": s.status, "photo_count": s.photo_count, "changes": s.changes or [], "seller_id": s.seller_id}


def event_dict(e: ListingEvent) -> dict[str, Any]:
    return {"id": e.id, "listing_id": e.listing_id, "type": e.event_type, "observed_at": _iso(e.observed_at), "old": e.old_value, "new": e.new_value, "details": e.details or {}}


def run_dict(r: ProviderRun) -> dict[str, Any]:
    return {"id": r.id, "provider": r.provider, "search_id": r.search_id, "kind": r.kind, "status": r.status, "started_at": _iso(r.started_at), "finished_at": _iso(r.finished_at), "pages_attempted": r.pages_attempted, "pages_completed": r.pages_completed, "listings_seen": r.listings_seen, "listings_added": r.listings_added, "listings_updated": r.listings_updated, "listings_unchanged": r.listings_unchanged, "listings_failed": r.listings_failed, "requests_made": r.requests_made, "error_count": r.error_count, "last_checkpoint": r.last_checkpoint, "stats": r.stats, "params": r.params, "recent_errors": (r.errors or [])[-5:]}


def saved_search_dict(s: SavedSearch) -> dict[str, Any]:
    return {"id": s.id, "name": s.name, "provider": s.provider, "params": s.params, "interval_minutes": s.interval_minutes, "enabled": s.enabled, "fetch_details": s.fetch_details, "alert_rules": s.alert_rules or {}, "scoring_profile": s.scoring_profile, "created_at": _iso(s.created_at), "last_run_at": _iso(s.last_run_at), "last_success_at": _iso(s.last_success_at), "last_run_id": s.last_run_id, "run_count": s.run_count, "notes": s.notes}
