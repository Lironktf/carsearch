"""Listing-level reports: full detail, history, and combined analysis."""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from carsearch.analysis.description import analyze_description
from carsearch.database.engine import session_scope
from carsearch.database.schema import Listing, ListingAnalysis, ListingEvent, ListingSnapshot, Vehicle, VehicleCandidate, utcnow
from carsearch.search.serialize import event_dict, listing_detail, listing_summary, snapshot_dict, vehicle_dict


def resolve_listing_id(session: Session, ref: str | int) -> Optional[int]:
    """Accept a local id, 'source:source_listing_id', a source listing id, or a canonical URL."""
    if isinstance(ref, int) or (isinstance(ref, str) and ref.isdigit()):
        row = session.get(Listing, int(ref))
        return row.id if row else None
    ref = str(ref).strip()
    if ref.startswith("http"):
        row = session.execute(select(Listing).where(Listing.canonical_url == ref)).scalar_one_or_none()
        if row is None:
            # try by trailing id in URL
            tail = ref.rstrip("/").split("-")[-1]
            row = session.execute(select(Listing).where(Listing.source_listing_id.like(f"%{tail}"))).scalar_one_or_none()
        return row.id if row else None
    if ":" in ref:
        src, sid = ref.split(":", 1)
        row = session.execute(select(Listing).where(Listing.source == src, Listing.source_listing_id == sid)).scalar_one_or_none()
        return row.id if row else None
    row = session.execute(select(Listing).where(Listing.source_listing_id == ref)).scalar_one_or_none()
    return row.id if row else None


def cached_description_flags(session: Session, row: Listing, force: bool = False) -> dict[str, Any]:
    """Description analysis is cached in listing_analysis and recomputed when the text changes."""
    existing = session.execute(select(ListingAnalysis).where(ListingAnalysis.listing_id == row.id, ListingAnalysis.kind == "description")).scalar_one_or_none()
    res = analyze_description(row.description, row.title)
    if existing and not force and existing.input_hash == res.get("input_hash"):
        return existing.result
    if existing:
        existing.result = res
        existing.input_hash = res.get("input_hash")
        existing.analyzed_at = utcnow()
    else:
        session.add(ListingAnalysis(listing_id=row.id, kind="description", input_hash=res.get("input_hash"), result=res))
    return res


def price_history(session: Session, listing_id: int) -> list[dict[str, Any]]:
    snaps = session.execute(select(ListingSnapshot).where(ListingSnapshot.listing_id == listing_id).order_by(ListingSnapshot.observed_at.asc())).scalars().all()
    hist: list[dict[str, Any]] = []
    last_price = object()
    for sn in snaps:
        if sn.price_cad != last_price:
            hist.append({"observed_at": sn.observed_at.replace(microsecond=0).isoformat(), "price_cad": sn.price_cad, "status": sn.status})
            last_price = sn.price_cad
    return hist


def get_listing_report(ref: str | int, include_photos: bool = True) -> Optional[dict[str, Any]]:
    with session_scope() as s:
        lid = resolve_listing_id(s, ref)
        if lid is None:
            return None
        row = s.execute(select(Listing).where(Listing.id == lid).options(selectinload(Listing.photos), selectinload(Listing.seller))).scalar_one()
        det = listing_detail(row, include_photos=include_photos)
        flags = cached_description_flags(s, row)
        events = s.execute(select(ListingEvent).where(ListingEvent.listing_id == lid).order_by(ListingEvent.observed_at.asc())).scalars().all()
        vehicle = s.get(Vehicle, row.vehicle_id) if row.vehicle_id else None
        siblings = []
        if vehicle:
            for other in s.execute(select(Listing).where(Listing.vehicle_id == vehicle.id, Listing.id != lid)).scalars():
                siblings.append(listing_summary(other))
        cands = s.execute(select(VehicleCandidate).where((VehicleCandidate.listing_id_a == lid) | (VehicleCandidate.listing_id_b == lid))).scalars().all()
        return {
            "listing": det,
            "price_history": price_history(s, lid),
            "events": [event_dict(e) for e in events],
            "description_flags": flags,
            "vehicle": vehicle_dict(vehicle) if vehicle else None,
            "other_listings_same_vehicle": siblings,
            "same_vehicle_candidates": [{"other_listing_id": (c.listing_id_b if c.listing_id_a == lid else c.listing_id_a), "confidence": c.confidence, "signals": c.signals, "resolution": c.resolution} for c in cands],
        }


def get_history(ref: str | int) -> Optional[dict[str, Any]]:
    with session_scope() as s:
        lid = resolve_listing_id(s, ref)
        if lid is None:
            return None
        row = s.get(Listing, lid)
        snaps = s.execute(select(ListingSnapshot).where(ListingSnapshot.listing_id == lid).order_by(ListingSnapshot.observed_at.asc())).scalars().all()
        events = s.execute(select(ListingEvent).where(ListingEvent.listing_id == lid).order_by(ListingEvent.observed_at.asc())).scalars().all()
        return {
            "listing_id": lid,
            "summary": {"first_seen": row.first_seen.isoformat(), "last_seen": row.last_seen.isoformat(), "status": row.status, "days_on_market": row.days_on_market, "initial_price_cad": row.initial_price_cad, "current_price_cad": row.price_cad, "min_price_cad": row.min_price_cad, "max_price_cad": row.max_price_cad, "absolute_price_change": (row.price_cad - row.initial_price_cad) if (row.price_cad is not None and row.initial_price_cad is not None) else None, "percentage_price_change": round(100 * (row.price_cad - row.initial_price_cad) / row.initial_price_cad, 1) if (row.price_cad is not None and row.initial_price_cad) else None, "price_change_count": row.price_change_count, "price_drop_count": row.price_drop_count, "removed_at": row.removed_at.isoformat() if row.removed_at else None, "reappeared_count": row.reappeared_count, "listing_created_at": row.listing_created_at.isoformat() if row.listing_created_at else None},
            "price_history": price_history(s, lid),
            "snapshots": [snapshot_dict(x) for x in snaps],
            "events": [event_dict(e) for e in events],
        }


def analyze_listing(ref: str | int, *, profile: str | dict[str, Any] | None = "default", include_images: bool = False, include_comparables_list: bool = False) -> Optional[dict[str, Any]]:
    """Everything an agent needs to reason about one car: facts, flags, comps, scores, deal signals."""
    from carsearch.analysis.comps import Subject, comparables
    from carsearch.analysis.deals import deal_signals_for_listing
    from carsearch.scoring.engine import score_listing

    with session_scope() as s:
        lid = resolve_listing_id(s, ref)
        if lid is None:
            return None
        row = s.execute(select(Listing).where(Listing.id == lid).options(selectinload(Listing.photos), selectinload(Listing.seller))).scalar_one()
        flags = cached_description_flags(s, row)
        comps = comparables(s, Subject.from_listing(row), include_list=include_comparables_list) if (row.make and row.model) else None
        score = score_listing(s, row, profile=profile, flags_result=flags, comps=comps)
        deal = deal_signals_for_listing(s, row, comps=comps, flags_result=flags, score=score)
        out = {
            "listing": listing_detail(row, include_photos=True),
            "price_history": price_history(s, lid),
            "description_flags": flags,
            "comparables": comps,
            "project_score": score,
            "deal": deal,
        }
        if include_images:
            from carsearch.images.pipeline import analyze_listing_images

            out["image_analysis"] = analyze_listing_images(lid)
        return out
