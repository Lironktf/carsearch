"""Comparable-price engine.

Given a subject vehicle, find comparable listings (current + historical) with a
progressive relaxation strategy, and report robust statistics with an explicit
methodology block. Small samples produce low-confidence results, never strong
conclusions.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from carsearch.database.engine import session_scope
from carsearch.database.schema import Listing, utcnow

MIN_SAMPLE = 8
MAX_POOL = 3000
LOOKBACK_DAYS = 365


@dataclass
class Subject:
    make: str
    model: str
    year: Optional[int] = None
    generation: Optional[str] = None
    trim: Optional[str] = None
    mileage_km: Optional[int] = None
    transmission: Optional[str] = None
    drivetrain: Optional[str] = None
    province: Optional[str] = None
    seller_type: Optional[str] = None
    price_cad: Optional[float] = None
    listing_id: Optional[int] = None
    vehicle_id: Optional[int] = None

    @classmethod
    def from_listing(cls, row: Listing) -> "Subject":
        return cls(make=row.make or "", model=row.model or "", year=row.year, generation=row.generation, trim=row.trim, mileage_km=row.mileage_km, transmission=row.transmission if row.transmission != "unknown" else None, drivetrain=row.drivetrain if row.drivetrain != "unknown" else None, province=row.province, seller_type=row.seller_type if row.seller_type != "unknown" else None, price_cad=row.price_cad, listing_id=row.id, vehicle_id=row.vehicle_id)


def _percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return float("nan")
    k = (len(sorted_vals) - 1) * p
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def _stats(prices: list[float]) -> dict[str, Any]:
    if not prices:
        return {"n": 0}
    s = sorted(prices)
    return {"n": len(s), "median": round(statistics.median(s)), "mean": round(statistics.fmean(s)), "p25": round(_percentile(s, 0.25)), "p75": round(_percentile(s, 0.75)), "min": round(s[0]), "max": round(s[-1])}


def _iqr_filter(rows: list[Listing]) -> tuple[list[Listing], int]:
    prices = sorted(r.price_cad for r in rows)
    if len(prices) < 8:
        return rows, 0
    q1, q3 = _percentile(prices, 0.25), _percentile(prices, 0.75)
    iqr = q3 - q1
    lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    kept = [r for r in rows if lo <= r.price_cad <= hi]
    return kept, len(rows) - len(kept)


def _linear_fit(xs: list[float], ys: list[float]) -> Optional[tuple[float, float]]:
    """Least squares y = a + b x. Returns (a, b) or None if degenerate."""
    n = len(xs)
    if n < 6:
        return None
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return None
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return my - b * mx, b


def _pool(session: Session, subj: Subject) -> list[Listing]:
    cutoff = utcnow() - timedelta(days=LOOKBACK_DAYS)
    q = select(Listing).where(func.lower(Listing.make) == subj.make.lower(), func.lower(Listing.model) == subj.model.lower(), Listing.price_cad.isnot(None), Listing.price_cad > 300, Listing.last_seen >= cutoff)
    if subj.listing_id:
        q = q.where(Listing.id != subj.listing_id)
    if subj.vehicle_id:
        q = q.where((Listing.vehicle_id != subj.vehicle_id) | (Listing.vehicle_id.is_(None)))
    return list(session.execute(q.order_by(Listing.last_seen.desc()).limit(MAX_POOL)).scalars())


LEVELS = [
    ("same generation/year±1, same trim, same transmission", 1, True, True),
    ("same generation/year±2, same transmission", 2, False, True),
    ("same generation/year±3", 3, False, False),
    ("same make/model, year±5", 5, False, False),
    ("same make/model, any year", 99, False, False),
]


def _matches(r: Listing, subj: Subject, year_tol: int, need_trim: bool, need_trans: bool) -> bool:
    if subj.generation and r.generation:
        if r.generation != subj.generation and year_tol < 99:
            return False
    elif subj.year and r.year:
        if abs(r.year - subj.year) > year_tol:
            return False
    elif year_tol < 99 and (subj.year or r.year):
        return False
    if need_trim and subj.trim and (r.trim or "").lower() != subj.trim.lower():
        return False
    if need_trans and subj.transmission and r.transmission != subj.transmission and r.transmission != "unknown":
        return False
    return True


def comparables(session: Session, subj: Subject, *, min_sample: int = MIN_SAMPLE, include_list: bool = True, max_list: int = 15) -> dict[str, Any]:
    if not subj.make or not subj.model:
        return {"error": "make and model are required", "sample_size": 0}
    pool = _pool(session, subj)
    chosen: list[Listing] = []
    level_desc = None
    for desc, tol, need_trim, need_trans in LEVELS:
        cand = [r for r in pool if _matches(r, subj, tol, need_trim, need_trans)]
        if len(cand) >= min_sample:
            chosen, level_desc = cand, desc
            break
        if cand and (chosen == [] or len(cand) > len(chosen)):
            chosen, level_desc = cand, desc  # keep the best we have; may still be < min_sample
    if not chosen:
        return {"sample_size": 0, "methodology": {"note": "No comparable listings observed yet for this make/model. Crawl more data (carsearch crawl --make ... --model ...)."}, "subject": subj.__dict__}

    kept, dropped = _iqr_filter(chosen)
    prices = [r.price_cad for r in kept]
    st = _stats(prices)
    active = [r for r in kept if r.status == "active"]
    st_active = _stats([r.price_cad for r in active])

    # mileage relationships
    with_km = [r for r in kept if r.mileage_km]
    fit = _linear_fit([r.mileage_km for r in with_km], [r.price_cad for r in with_km]) if len(with_km) >= 6 else None
    mileage_block: dict[str, Any] = {"comparables_with_mileage": len(with_km)}
    if fit and subj.mileage_km:
        a, b = fit
        median_km = statistics.median(r.mileage_km for r in with_km)
        adj = st["median"] + b * (subj.mileage_km - median_km)
        mileage_block.update({"price_per_1000km_slope": round(b * 1000, 1), "median_comparable_mileage_km": round(median_km), "mileage_adjusted_median": round(max(300.0, adj)), "method": "linear least-squares of price on mileage within the comparable set, applied to the subject's mileage offset from the median comparable mileage"})
    if subj.mileage_km:
        lo, hi = subj.mileage_km * 0.8, subj.mileage_km * 1.2
        band = [r.price_cad for r in with_km if lo <= r.mileage_km <= hi]
        mileage_block["similar_mileage_band"] = {"range_km": [round(lo), round(hi)], **_stats(band)}

    # premiums measured within the (broader) comparable set
    def premium(attr: str, a_val: str, b_val: str) -> Optional[dict[str, Any]]:
        A = [r.price_cad for r in kept if getattr(r, attr) == a_val]
        B = [r.price_cad for r in kept if getattr(r, attr) == b_val]
        if len(A) < 4 or len(B) < 4:
            return {"measurable": False, "n_a": len(A), "n_b": len(B)}
        return {"measurable": True, "n_a": len(A), "n_b": len(B), "median_a": round(statistics.median(A)), "median_b": round(statistics.median(B)), "premium_cad": round(statistics.median(A) - statistics.median(B)), "premium_pct": round(100 * (statistics.median(A) - statistics.median(B)) / statistics.median(B), 1)}

    manual_prem = premium("transmission", "manual", "automatic")
    awd_prem = premium("drivetrain", "awd", "rwd")
    if awd_prem and not awd_prem.get("measurable"):
        awd_prem = premium("drivetrain", "awd", "fwd") or awd_prem
    dealer_prem = premium("seller_type", "dealer", "private")

    subject_block: dict[str, Any] = {}
    if subj.price_cad is not None and st.get("n"):
        below = sum(1 for p in prices if p < subj.price_cad)
        pct = 100.0 * below / len(prices)
        ref = mileage_block.get("mileage_adjusted_median") or st["median"]
        subject_block = {"price_cad": subj.price_cad, "percentile_among_comparables": round(pct, 1), "diff_from_median_cad": round(subj.price_cad - st["median"]), "diff_from_median_pct": round(100 * (subj.price_cad - st["median"]) / st["median"], 1), "diff_from_mileage_adjusted_median_cad": round(subj.price_cad - ref), "diff_from_mileage_adjusted_median_pct": round(100 * (subj.price_cad - ref) / ref, 1), "reference_used": "mileage_adjusted_median" if "mileage_adjusted_median" in mileage_block else "median"}

    n = st["n"]
    dispersion = (st["p75"] - st["p25"]) / st["median"] if st["median"] else 1
    confidence = min(1.0, n / 40) * (0.6 if dispersion > 0.6 else 1.0) * (0.75 if "generation" not in (level_desc or "") and "trim" not in (level_desc or "") else 1.0)
    warnings = []
    if n < min_sample:
        warnings.append(f"Small sample ({n} < {min_sample}); treat statistics as indicative only.")
    if dispersion > 0.6:
        warnings.append("Wide price dispersion among comparables (IQR > 60% of median): condition/trim differences dominate.")
    if level_desc and level_desc.startswith("same make/model"):
        warnings.append("Comparables span multiple generations; generation-specific pricing may differ.")

    comp_list = []
    if include_list:
        ranked = sorted(kept, key=lambda r: (abs((r.year or 0) - (subj.year or 0)), abs((r.mileage_km or 0) - (subj.mileage_km or 0))))
        for r in ranked[:max_list]:
            comp_list.append({"id": r.id, "year": r.year, "trim": r.trim, "price_cad": r.price_cad, "mileage_km": r.mileage_km, "transmission": r.transmission, "drivetrain": r.drivetrain, "seller_type": r.seller_type, "province": r.province, "status": r.status, "days_on_market": r.days_on_market, "url": r.canonical_url})

    return {
        "subject": {k: v for k, v in subj.__dict__.items() if v is not None},
        "sample_size": n,
        "active_sample_size": st_active.get("n", 0),
        "stats_all": st,
        "stats_active_only": st_active,
        "mileage": mileage_block,
        "manual_premium": manual_prem,
        "awd_premium": awd_prem,
        "dealer_premium": dealer_prem,
        "subject_position": subject_block,
        "confidence": round(confidence, 2),
        "warnings": warnings,
        "methodology": {"comparable_definition": level_desc, "lookback_days": LOOKBACK_DAYS, "outliers_removed_iqr": dropped, "pool_size_before_matching": len(pool), "includes_historical": True, "note": "Asking prices, not transaction prices. Historical listings within the lookback window are included; 'stats_active_only' restricts to currently observed listings."},
        "comparables": comp_list,
    }


def comparables_for_listing(listing_ref: str | int, **kw) -> Optional[dict[str, Any]]:
    from carsearch.analysis.listing_report import resolve_listing_id

    with session_scope() as s:
        lid = resolve_listing_id(s, listing_ref)
        if lid is None:
            return None
        row = s.get(Listing, lid)
        return comparables(s, Subject.from_listing(row), **kw)
