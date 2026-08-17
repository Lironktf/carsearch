"""Cross-marketplace vehicle deduplication.

Strong signals first (VIN), then weighted soft signals. Confident matches
(>= AUTO_MERGE_THRESHOLD) share a `vehicles` row; uncertain ones are recorded in
`vehicle_candidates` for review and never silently merged.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from carsearch.database.schema import Listing, Vehicle, VehicleCandidate, utcnow
from carsearch.logging_setup import get_logger

log = get_logger(__name__)

AUTO_MERGE_THRESHOLD = 0.85
CANDIDATE_THRESHOLD = 0.5
MAX_CANDIDATES = 300


@dataclass
class MatchResult:
    confidence: float
    signals: dict[str, Any] = field(default_factory=dict)


def _shingles(text: Optional[str], n: int = 3) -> set[str]:
    if not text:
        return set()
    words = re.findall(r"[a-z0-9]+", text.lower())
    if len(words) < n:
        return set(words)
    return {" ".join(words[i : i + n]) for i in range(len(words) - n + 1)}


def description_similarity(a: Optional[str], b: Optional[str]) -> Optional[float]:
    sa, sb = _shingles(a), _shingles(b)
    if len(sa) < 5 or len(sb) < 5:
        return None
    return len(sa & sb) / len(sa | sb)


def _norm(s: Optional[str]) -> Optional[str]:
    return s.strip().lower() if s else None


def score_pair(a: Listing, b: Listing, phash_match: Optional[bool] = None) -> MatchResult:
    """Score how likely two listings describe the same physical vehicle."""
    sig: dict[str, Any] = {}
    if a.vin and b.vin:
        if a.vin == b.vin:
            return MatchResult(1.0, {"vin": "exact"})
        return MatchResult(0.0, {"vin": "different"})

    if a.year != b.year or _norm(a.make) != _norm(b.make) or _norm(a.model) != _norm(b.model):
        return MatchResult(0.0, {"ymm": "different"})
    conf = 0.35
    sig["ymm"] = "same"

    if a.trim and b.trim:
        if _norm(a.trim) == _norm(b.trim):
            conf += 0.10
            sig["trim"] = "same"
        else:
            conf -= 0.05
            sig["trim"] = "different"

    if a.transmission != "unknown" and b.transmission != "unknown":
        if a.transmission == b.transmission:
            conf += 0.05
            sig["transmission"] = "same"
        else:
            conf -= 0.35
            sig["transmission"] = "different"

    if a.mileage_km and b.mileage_km:
        diff = abs(a.mileage_km - b.mileage_km) / max(a.mileage_km, b.mileage_km)
        sig["mileage_diff_pct"] = round(diff * 100, 2)
        if diff <= 0.01:
            conf += 0.25
        elif diff <= 0.05:
            conf += 0.15
        elif diff <= 0.10:
            conf += 0.03
        elif diff > 0.15:
            conf -= 0.30

    pa, pb = (a.seller.phone if a.seller else None), (b.seller.phone if b.seller else None)
    if pa and pb:
        if pa == pb:
            conf += 0.35
            sig["phone"] = "same"
        else:
            sig["phone"] = "different"
            if a.source == b.source:
                conf -= 0.10  # same marketplace, different phone -> more likely different owner

    if a.city and b.city and _norm(a.city) == _norm(b.city):
        conf += 0.10
        sig["city"] = "same"
    elif a.province and b.province:
        if a.province == b.province:
            conf += 0.03
            sig["province"] = "same"
        else:
            conf -= 0.20
            sig["province"] = "different"

    if a.exterior_colour and b.exterior_colour:
        if _norm(a.exterior_colour) == _norm(b.exterior_colour):
            conf += 0.05
            sig["colour"] = "same"
        else:
            conf -= 0.15
            sig["colour"] = "different"

    dsim = description_similarity(a.description, b.description)
    if dsim is not None:
        sig["description_similarity"] = round(dsim, 3)
        if dsim >= 0.6:
            conf += 0.20
        elif dsim >= 0.3:
            conf += 0.10

    if phash_match is True:
        conf += 0.35
        sig["photo_hash"] = "match"
    elif phash_match is False:
        sig["photo_hash"] = "no_match"

    return MatchResult(max(0.0, min(1.0, round(conf, 3))), sig)


def _photo_hash_match(session: Session, a: Listing, b: Listing) -> Optional[bool]:
    from carsearch.database.schema import Photo

    ha = {p.phash for p in session.execute(select(Photo).where(Photo.listing_id == a.id, Photo.phash.isnot(None))).scalars()}
    hb = {p.phash for p in session.execute(select(Photo).where(Photo.listing_id == b.id, Photo.phash.isnot(None))).scalars()}
    if not ha or not hb:
        return None
    from carsearch.images.hashing import hamming

    for x in ha:
        for y in hb:
            if hamming(x, y) <= 6:
                return True
    return False


def find_candidates(session: Session, row: Listing) -> list[Listing]:
    if not (row.year and row.make and row.model):
        return []
    q = (
        select(Listing)
        .where(Listing.id != row.id, Listing.year == row.year, func.lower(Listing.make) == row.make.lower(), func.lower(Listing.model) == row.model.lower())
        .order_by(Listing.last_seen.desc())
        .limit(MAX_CANDIDATES)
    )
    return list(session.execute(q).scalars())


def _new_vehicle_for(session: Session, row: Listing) -> Vehicle:
    v = Vehicle(vin=row.vin, year=row.year, make=row.make, model=row.model, trim=row.trim, generation=row.generation, transmission=row.transmission, drivetrain=row.drivetrain, exterior_colour=row.exterior_colour, fingerprint=fingerprint(row), listing_count=1)
    session.add(v)
    session.flush()
    return v


def fingerprint(row: Listing) -> str:
    return "|".join(str(x or "").lower() for x in [row.year, row.make, row.model, row.trim, row.transmission])


def _record_candidate(session: Session, a: Listing, b: Listing, m: MatchResult) -> None:
    lo, hi = sorted([a.id, b.id])
    existing = session.execute(select(VehicleCandidate).where(VehicleCandidate.listing_id_a == lo, VehicleCandidate.listing_id_b == hi)).scalar_one_or_none()
    if existing:
        existing.confidence = m.confidence
        existing.signals = m.signals
        return
    session.add(VehicleCandidate(listing_id_a=lo, listing_id_b=hi, confidence=m.confidence, signals=m.signals))


def link_listing_to_vehicle(session: Session, row: Listing, use_photo_hashes: bool = True) -> tuple[int, float, dict[str, Any]]:
    """Attach `row` to a Vehicle. Returns (vehicle_id, confidence, signals)."""
    # 1. VIN exact
    if row.vin:
        v = session.execute(select(Vehicle).where(Vehicle.vin == row.vin)).scalar_one_or_none()
        if v is not None:
            if row.vehicle_id != v.id:
                _reassign(session, row, v)
            return v.id, 1.0, {"vin": "exact"}
        # a listing might already have a vehicle (created before VIN was known): claim it with the VIN
        if row.vehicle_id:
            v = session.get(Vehicle, row.vehicle_id)
            if v and not v.vin:
                v.vin = row.vin
                return v.id, 1.0, {"vin": "assigned"}

    best: tuple[Optional[Listing], MatchResult] = (None, MatchResult(0.0))
    for cand in find_candidates(session, row):
        m = score_pair(row, cand)
        if use_photo_hashes and CANDIDATE_THRESHOLD <= m.confidence < AUTO_MERGE_THRESHOLD:
            pm = _photo_hash_match(session, row, cand)
            if pm is not None:
                m = score_pair(row, cand, phash_match=pm)
        if m.confidence > best[1].confidence:
            best = (cand, m)
        if CANDIDATE_THRESHOLD <= m.confidence < AUTO_MERGE_THRESHOLD:
            _record_candidate(session, row, cand, m)

    cand, m = best
    if cand is not None and m.confidence >= AUTO_MERGE_THRESHOLD and cand.vehicle_id:
        v = session.get(Vehicle, cand.vehicle_id)
        if v is not None:
            if row.vehicle_id != v.id:
                _reassign(session, row, v)
            log.debug("dedupe.merged", listing_id=row.id, with_listing=cand.id, confidence=m.confidence)
            return v.id, m.confidence, m.signals

    if row.vehicle_id:
        return row.vehicle_id, 0.0, {"existing": True}
    v = _new_vehicle_for(session, row)
    row.vehicle_id = v.id
    return v.id, 0.0, {"new_vehicle": True}


def _reassign(session: Session, row: Listing, v: Vehicle) -> None:
    old_id = row.vehicle_id
    row.vehicle_id = v.id
    v.listing_count = (v.listing_count or 0) + 1
    v.updated_at = utcnow()
    if not v.vin and row.vin:
        v.vin = row.vin
    if old_id:
        old = session.get(Vehicle, old_id)
        if old is not None:
            old.listing_count = max(0, (old.listing_count or 1) - 1)
            if old.listing_count == 0:
                session.delete(old)


def rescan_candidates(session: Session, limit: int = 5000) -> dict[str, int]:
    """Re-run matching for listings (useful after phash computation or rule changes)."""
    stats = {"scanned": 0, "merged": 0, "candidates": 0}
    rows = list(session.execute(select(Listing).order_by(Listing.id.desc()).limit(limit)).scalars())
    for r in rows:
        before = r.vehicle_id
        vid, conf, sig = link_listing_to_vehicle(session, r)
        stats["scanned"] += 1
        if before != vid:
            stats["merged"] += 1
    stats["candidates"] = session.execute(select(func.count(VehicleCandidate.id))).scalar() or 0
    return stats
