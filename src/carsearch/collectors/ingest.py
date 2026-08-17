"""Persist canonical listings with full history (snapshots + change events).

`ingest_listing` is the single write path used by every collector. It:
  * upserts the seller and the listing row
  * detects changes vs. the stored state (price, mileage, description, seller, photos, status)
  * writes a `ListingSnapshot` when something changed (or once per SNAPSHOT_MIN_INTERVAL otherwise)
  * writes discrete `ListingEvent` rows for downstream alerting/analytics
  * stores the compressed raw payload (deduplicated by hash)
  * links/creates the physical `Vehicle` through the dedupe engine
"""
from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from carsearch.database.schema import Listing, ListingEvent, ListingSnapshot, Photo, RawPayload, Seller, utcnow
from carsearch.logging_setup import get_logger
from carsearch.models import ListingStatus, VehicleListing
from carsearch.normalization.normalize import build_search_text, description_hash

log = get_logger(__name__)

SNAPSHOT_MIN_INTERVAL = timedelta(hours=24)
PRICE_EPSILON = 0.5  # CAD


@dataclass
class IngestResult:
    listing_id: int
    outcome: str  # added | updated | unchanged
    changes: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    is_new: bool = False


def _json_default(o: Any) -> Any:
    if isinstance(o, datetime):
        return o.isoformat()
    return str(o)


def store_raw(session: Session, source: str, source_listing_id: Optional[str], kind: str, payload: Any) -> Optional[int]:
    """Store a compressed raw payload unless an identical one already exists for this listing."""
    try:
        blob = json.dumps(payload, default=_json_default, sort_keys=True, ensure_ascii=False).encode()
    except Exception:
        blob = repr(payload).encode()
    sha = hashlib.sha256(blob).hexdigest()
    existing = session.execute(select(RawPayload.id).where(RawPayload.sha256 == sha, RawPayload.source == source).limit(1)).scalar()
    if existing:
        return existing
    row = RawPayload(source=source, source_listing_id=source_listing_id, kind=kind, sha256=sha, payload_gz=gzip.compress(blob, 6), size_bytes=len(blob))
    session.add(row)
    session.flush()
    return row.id


def upsert_seller(session: Session, listing: VehicleListing, now: datetime) -> Optional[Seller]:
    s = listing.seller
    if s is None:
        return None
    row = None
    if s.source_seller_id:
        row = session.execute(select(Seller).where(Seller.source == s.source, Seller.source_seller_id == s.source_seller_id)).scalar_one_or_none()
    if row is None and s.phone:
        row = session.execute(select(Seller).where(Seller.source == s.source, Seller.phone == s.phone, Seller.source_seller_id.is_(None))).scalar_one_or_none()
    if row is None:
        row = Seller(source=s.source, source_seller_id=s.source_seller_id, name=s.name, seller_type=s.seller_type.value, phone=s.phone, city=s.city, province=s.province, url=s.url, first_seen=now, last_seen=now, listing_count=0, raw=_slim(s.raw))
        session.add(row)
        session.flush()
    else:
        row.last_seen = now
        row.name = s.name or row.name
        row.phone = s.phone or row.phone
        row.city = s.city or row.city
        row.province = s.province or row.province
        row.url = s.url or row.url
        if s.seller_type.value != "unknown":
            row.seller_type = s.seller_type.value
    return row


def _slim(raw: dict[str, Any]) -> dict[str, Any]:
    try:
        json.dumps(raw)
        return raw
    except TypeError:
        return json.loads(json.dumps(raw, default=_json_default))


def _apply_fields(row: Listing, l: VehicleListing, overwrite_all: bool) -> list[str]:
    """Copy canonical fields onto the ORM row. Returns names of fields that changed."""
    mapping = {
        "canonical_url": l.canonical_url or None,
        "title": l.title,
        "year": l.year,
        "make": l.make,
        "model": l.model,
        "trim": l.trim,
        "generation": l.generation,
        "body_style": None if l.body_style.value == "unknown" else l.body_style.value,
        "original_price_cad": l.original_price_cad,
        "mileage_km": l.mileage_km,
        "transmission": None if l.transmission.value == "unknown" else l.transmission.value,
        "transmission_raw": l.transmission_raw,
        "drivetrain": None if l.drivetrain.value == "unknown" else l.drivetrain.value,
        "drivetrain_raw": l.drivetrain_raw,
        "engine": l.engine,
        "displacement_l": l.displacement_l,
        "cylinders": l.cylinders,
        "horsepower": l.horsepower,
        "fuel_type": None if l.fuel_type.value == "unknown" else l.fuel_type.value,
        "exterior_colour": l.exterior_colour,
        "interior_colour": l.interior_colour,
        "vin": l.vin,
        "doors": l.doors,
        "seller_type": None if l.seller_type.value == "unknown" else l.seller_type.value,
        "dealer_name": l.dealer_name,
        "dealer_id": l.dealer_id,
        "city": l.city,
        "province": l.province,
        "postal_code": l.postal_code,
        "latitude": l.latitude,
        "longitude": l.longitude,
        "description": l.description,
        "features": l.features or None,
        "history_report_url": l.history_report_url,
        "is_damaged": l.is_damaged,
        "listing_created_at": l.listing_created_at,
    }
    changed: list[str] = []
    enum_fields = {"body_style", "transmission", "drivetrain", "fuel_type", "seller_type"}
    for k, v in mapping.items():
        if v is None and k in enum_fields:
            continue  # 'unknown' never overwrites known data; row default is 'unknown'
        if v is None:
            continue  # never erase stored data with an empty value (raw payloads keep the full record)
        old = getattr(row, k)
        if isinstance(v, list) and isinstance(old, list):
            if v != old:
                setattr(row, k, v)
                changed.append(k)
            continue
        if old != v:
            setattr(row, k, v)
            changed.append(k)
    if l.latitude is not None and l.longitude is not None:
        row.geo_precision = "exact"
    if l.extra:
        merged = dict(row.extra or {})
        merged.update({k: v for k, v in l.extra.items() if v is not None})
        row.extra = _slim(merged)
    row.search_text = build_search_text(str(row.year or ""), row.make, row.model, row.trim, row.generation, row.title, row.transmission, row.drivetrain, row.body_style, row.exterior_colour, row.city, row.province, row.dealer_name, row.description, " ".join(row.features or []))
    return changed


def _sync_photos(session: Session, row: Listing, l: VehicleListing) -> bool:
    if not l.photos:
        return False
    existing = {p.url: p for p in row.photos}
    changed = False
    for p in l.photos:
        if p.url in existing:
            continue
        session.add(Photo(listing_id=row.id, url=p.url, position=p.position))
        changed = True
    return changed


def _event(session: Session, listing_id: int, etype: str, now: datetime, old: Any = None, new: Any = None, details: dict[str, Any] | None = None, run_id: int | None = None) -> dict[str, Any]:
    ev = ListingEvent(listing_id=listing_id, event_type=etype, observed_at=now, old_value=None if old is None else str(old)[:512], new_value=None if new is None else str(new)[:512], details=details, provider_run_id=run_id)
    session.add(ev)
    return {"type": etype, "old": old, "new": new, **(details or {})}


def ingest_listing(session: Session, l: VehicleListing, *, run_id: int | None = None, observed_at: datetime | None = None, store_raw_payload: bool = True, link_vehicle: bool = True) -> IngestResult:
    now = observed_at or utcnow()
    seller_row = upsert_seller(session, l, now)
    row = session.execute(select(Listing).where(Listing.source == l.source, Listing.source_listing_id == l.source_listing_id)).scalar_one_or_none()
    desc_hash = description_hash(l.description)
    photo_count = len(l.photos)
    events: list[dict[str, Any]] = []
    changes: list[str] = []

    if row is None:
        row = Listing(source=l.source, source_listing_id=l.source_listing_id, canonical_url=l.canonical_url, first_seen=now, last_seen=now, status=ListingStatus.ACTIVE.value)
        session.add(row)
        session.flush()
        _apply_fields(row, l, overwrite_all=True)
        row.price_cad = l.price_cad
        row.initial_price_cad = l.price_cad
        row.min_price_cad = l.price_cad
        row.max_price_cad = l.price_cad
        row.description_hash = desc_hash
        row.photo_count = photo_count
        row.seller_id = seller_row.id if seller_row else None
        if seller_row:
            seller_row.listing_count = (seller_row.listing_count or 0) + 1
        if l.is_detail:
            row.detail_fetched_at = now
        _sync_photos(session, row, l)
        session.add(ListingSnapshot(listing_id=row.id, observed_at=now, price_cad=l.price_cad, mileage_km=l.mileage_km, status=row.status, description_hash=desc_hash, photo_count=photo_count, seller_id=row.seller_id, changes=["new"], provider_run_id=run_id))
        row.snapshot_count = 1
        events.append(_event(session, row.id, "new_listing", now, new=l.price_cad, details={"price_cad": l.price_cad, "source": l.source}, run_id=run_id))
        if store_raw_payload:
            store_raw(session, l.source, l.source_listing_id, "detail" if l.is_detail else "search", l.raw)
        if link_vehicle:
            from carsearch.dedupe.engine import link_listing_to_vehicle

            link_listing_to_vehicle(session, row)
        session.flush()
        log.debug("ingest.added", listing_id=row.id, key=l.key)
        return IngestResult(listing_id=row.id, outcome="added", changes=["new"], events=events, is_new=True)

    # ---- existing listing: detect changes ---------------------------------
    old_status = row.status
    old_price = row.price_cad
    old_mileage = row.mileage_km
    old_desc_hash = row.description_hash
    old_seller_id = row.seller_id
    old_photo_count = row.photo_count or 0
    old_raw_source = row.source

    if old_status != ListingStatus.ACTIVE.value and l.status == ListingStatus.ACTIVE:
        row.status = ListingStatus.ACTIVE.value
        row.reappeared_count = (row.reappeared_count or 0) + 1
        row.removed_at = None
        changes.append("relisted")
        events.append(_event(session, row.id, "relisted", now, old=old_status, new="active", details={"gap_days": round((now - row.last_seen).total_seconds() / 86400, 1) if row.last_seen else None}, run_id=run_id))
    elif l.status != ListingStatus.ACTIVE and old_status == ListingStatus.ACTIVE.value:
        row.status = l.status.value
        row.removed_at = now
        changes.append("removed")
        events.append(_event(session, row.id, "removed", now, old="active", new=l.status.value, run_id=run_id))

    if l.price_cad is not None and (old_price is None or abs(l.price_cad - old_price) > PRICE_EPSILON):
        row.price_cad = l.price_cad
        row.min_price_cad = min(v for v in [row.min_price_cad, l.price_cad] if v is not None)
        row.max_price_cad = max(v for v in [row.max_price_cad, l.price_cad] if v is not None)
        if row.initial_price_cad is None:
            row.initial_price_cad = l.price_cad
        if old_price is not None:
            row.price_change_count = (row.price_change_count or 0) + 1
            row.last_price_change_at = now
            pct = round(100.0 * (l.price_cad - old_price) / old_price, 2) if old_price else None
            if l.price_cad < old_price:
                row.price_drop_count = (row.price_drop_count or 0) + 1
                changes.append("price_drop")
                events.append(_event(session, row.id, "price_drop", now, old=old_price, new=l.price_cad, details={"pct": pct, "delta": round(l.price_cad - old_price, 2)}, run_id=run_id))
            else:
                changes.append("price_increase")
                events.append(_event(session, row.id, "price_increase", now, old=old_price, new=l.price_cad, details={"pct": pct, "delta": round(l.price_cad - old_price, 2)}, run_id=run_id))
        else:
            changes.append("price_set")

    if l.mileage_km is not None and old_mileage is not None and l.mileage_km != old_mileage:
        changes.append("mileage_changed")
        events.append(_event(session, row.id, "mileage_changed", now, old=old_mileage, new=l.mileage_km, run_id=run_id))

    if desc_hash and old_desc_hash and desc_hash != old_desc_hash:
        changes.append("description_changed")
        events.append(_event(session, row.id, "description_changed", now, old=old_desc_hash[:12], new=desc_hash[:12], run_id=run_id))
    if desc_hash:
        row.description_hash = desc_hash

    if seller_row and old_seller_id and seller_row.id != old_seller_id:
        changes.append("seller_changed")
        events.append(_event(session, row.id, "seller_changed", now, old=old_seller_id, new=seller_row.id, run_id=run_id))
    if seller_row:
        if row.seller_id != seller_row.id:
            row.seller_id = seller_row.id
            seller_row.listing_count = (seller_row.listing_count or 0) + 1

    field_changes = _apply_fields(row, l, overwrite_all=l.is_detail)
    if l.photos and photo_count != old_photo_count:
        row.photo_count = photo_count
        changes.append("photos_changed")
    _sync_photos(session, row, l)
    if l.is_detail:
        row.detail_fetched_at = now

    row.last_seen = now
    material = [c for c in changes if c not in ("price_set",)]
    interesting_fields = [f for f in field_changes if f in ("vin", "transmission", "drivetrain", "generation", "trim", "latitude", "year", "make", "model")]
    if material or interesting_fields:
        row.last_changed_at = now
    if material and old_raw_source and store_raw_payload:
        store_raw(session, l.source, l.source_listing_id, "detail" if l.is_detail else "search", l.raw)

    last_snapshot_at = session.execute(select(ListingSnapshot.observed_at).where(ListingSnapshot.listing_id == row.id).order_by(ListingSnapshot.observed_at.desc()).limit(1)).scalar()
    need_snapshot = bool(material) or last_snapshot_at is None or (now - last_snapshot_at) >= SNAPSHOT_MIN_INTERVAL
    if need_snapshot:
        session.add(ListingSnapshot(listing_id=row.id, observed_at=now, price_cad=row.price_cad, mileage_km=row.mileage_km, status=row.status, description_hash=row.description_hash, photo_count=row.photo_count, seller_id=row.seller_id, changes=material or ["observed"], provider_run_id=run_id))
        row.snapshot_count = (row.snapshot_count or 0) + 1

    if link_vehicle and (row.vehicle_id is None or "vin" in field_changes):
        from carsearch.dedupe.engine import link_listing_to_vehicle

        link_listing_to_vehicle(session, row)
    session.flush()
    outcome = "updated" if (material or interesting_fields or (l.is_detail and field_changes)) else "unchanged"
    return IngestResult(listing_id=row.id, outcome=outcome, changes=material + interesting_fields, events=events, is_new=False)


def mark_not_observed(session: Session, listing: Listing, now: datetime | None = None, run_id: int | None = None, reason: str = "not_in_results") -> None:
    now = now or utcnow()
    if listing.status != ListingStatus.ACTIVE.value:
        return
    listing.status = ListingStatus.NOT_OBSERVED.value
    listing.removed_at = now
    listing.last_changed_at = now
    session.add(ListingSnapshot(listing_id=listing.id, observed_at=now, price_cad=listing.price_cad, mileage_km=listing.mileage_km, status=listing.status, description_hash=listing.description_hash, photo_count=listing.photo_count, seller_id=listing.seller_id, changes=["not_observed"], provider_run_id=run_id))
    listing.snapshot_count = (listing.snapshot_count or 0) + 1
    _event(session, listing.id, "not_observed", now, old="active", new="not_observed", details={"reason": reason, "days_on_market": listing.days_on_market}, run_id=run_id)


def mark_removed(session: Session, listing: Listing, now: datetime | None = None, run_id: int | None = None, reason: str = "detail_404") -> None:
    now = now or utcnow()
    if listing.status == ListingStatus.REMOVED.value:
        return
    old = listing.status
    listing.status = ListingStatus.REMOVED.value
    listing.removed_at = listing.removed_at or now
    listing.last_changed_at = now
    session.add(ListingSnapshot(listing_id=listing.id, observed_at=now, price_cad=listing.price_cad, mileage_km=listing.mileage_km, status=listing.status, description_hash=listing.description_hash, photo_count=listing.photo_count, seller_id=listing.seller_id, changes=["removed"], provider_run_id=run_id))
    listing.snapshot_count = (listing.snapshot_count or 0) + 1
    _event(session, listing.id, "removed", now, old=old, new="removed", details={"reason": reason, "days_on_market": listing.days_on_market}, run_id=run_id)
