"""Deal detection: compound signals -> deal_score / confidence / reasons / risks.

Rules (all configurable constants below):
  below comparable median, large recent price drop, new + priced unusually low,
  long time on market, multiple price cuts, private seller, rare transmission,
  low mileage vs peers, description suggests easy DIY issue, poor listing
  quality but good fundamentals. Nothing is called a "good deal" solely for
  being cheap: risks are listed alongside reasons.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from carsearch.analysis.comps import Subject, comparables
from carsearch.analysis.description import SEVERITY_ORDER, analyze_description, flag_names
from carsearch.database.engine import session_scope
from carsearch.database.schema import Listing, ListingEvent, Score, utcnow
from carsearch.search.engine import LocalSearch, SearchQuery, parse_since
from carsearch.search.serialize import listing_summary

EASY_DIY_FLAGS = {"brakes", "tires_needed", "window_issue", "ac_not_working", "exhaust_issue", "suspension_issue", "clutch", "interior_issues", "needs_bodywork", "timing_belt"}
HARD_FLAGS = {"head_gasket", "transmission_issue", "transfer_case", "doesnt_run", "overheating", "frame_rust", "salvage_title", "rebuilt_title", "flood_or_water", "mileage_uncertain", "theft_recovery_or_vandalism", "timing_chain", "engine_swap"}


def _recent_price_drop(session: Session, listing_id: int, days: int = 14) -> Optional[dict[str, Any]]:
    since = utcnow() - timedelta(days=days)
    ev = session.execute(select(ListingEvent).where(ListingEvent.listing_id == listing_id, ListingEvent.event_type == "price_drop", ListingEvent.observed_at >= since).order_by(ListingEvent.observed_at.desc())).scalars().first()
    if not ev:
        return None
    return {"observed_at": ev.observed_at.isoformat(), "old": ev.old_value, "new": ev.new_value, "pct": (ev.details or {}).get("pct")}


def deal_signals_for_listing(session: Session, row: Listing, *, comps: Optional[dict[str, Any]] = None, flags_result: Optional[dict[str, Any]] = None, score: Optional[dict[str, Any]] = None, persist: bool = True) -> dict[str, Any]:
    flags_result = flags_result or analyze_description(row.description, row.title)
    flags = flag_names(flags_result)
    if comps is None and row.make and row.model:
        comps = comparables(session, Subject.from_listing(row), include_list=False)
    reasons: list[str] = []
    risks: list[str] = []
    pts = 0.0
    conf = 0.3

    # 1. price vs comparables ---------------------------------------------------
    pos = (comps or {}).get("subject_position") or {}
    n = (comps or {}).get("sample_size", 0)
    diff = pos.get("diff_from_mileage_adjusted_median_pct")
    if diff is None:
        diff = pos.get("diff_from_median_pct")
    if diff is not None and n >= 4:
        ref = pos.get("reference_used", "median")
        comp_conf = float((comps or {}).get("confidence") or 0.5)
        scale = 0.6 + 0.4 * comp_conf  # weak comps -> smaller bonus
        if diff <= -25:
            pts += 25 * scale
            reasons.append(f"{abs(diff):.0f}% below {ref} of {n} comparables")
        elif diff <= -15:
            pts += 15 * scale
            reasons.append(f"{abs(diff):.0f}% below {ref} of {n} comparables")
        elif diff <= -7:
            pts += 8 * scale
            reasons.append(f"{abs(diff):.0f}% below {ref} of {n} comparables")
        elif diff >= 15:
            pts -= 15
            risks.append(f"{diff:.0f}% ABOVE {ref} of {n} comparables")
        conf += 0.25 if n >= 10 else 0.12
        if diff <= -35:
            pts -= 8
            risks.append("Priced far below market: verify title/mechanical condition (too-cheap listings often have a reason)")
    else:
        risks.append(f"Few comparables ({n}); market position unknown")

    # 2. price drops ------------------------------------------------------------
    drop = _recent_price_drop(session, row.id)
    if drop and drop.get("pct") is not None:
        pct = abs(float(drop["pct"]))
        if pct >= 15:
            pts += 15
            reasons.append(f"recent price drop {pct:.0f}% ({drop['old']}→{drop['new']})")
        elif pct >= 8:
            pts += 8
            reasons.append(f"recent price drop {pct:.0f}%")
        conf += 0.05
    if (row.price_drop_count or 0) >= 2:
        pts += 8
        reasons.append(f"{row.price_drop_count} price cuts so far (motivated seller)")
    if row.initial_price_cad and row.price_cad and row.initial_price_cad > row.price_cad:
        total_drop = 100 * (row.initial_price_cad - row.price_cad) / row.initial_price_cad
        if total_drop >= 20:
            pts += 5
            reasons.append(f"{total_drop:.0f}% below initial asking price")

    # 3. time on market ----------------------------------------------------------
    dom = row.days_on_market or 0
    if row.status == "active":
        if dom >= 45:
            pts += 8
            reasons.append(f"on market {dom:.0f} days (negotiation leverage)")
        elif dom >= 30:
            pts += 4
            reasons.append(f"on market {dom:.0f} days")
        elif dom <= 2 and row.listing_created_at is not None and diff is not None and diff <= -10:
            pts += 8
            reasons.append("brand-new listing priced under market (act fast)")

    # 4. seller / transmission / mileage ---------------------------------------
    if row.seller_type == "private":
        pts += 5
        reasons.append("private seller")
    if row.transmission == "manual":
        manual_prem = (comps or {}).get("manual_premium") or {}
        if manual_prem.get("measurable") and manual_prem.get("premium_pct", 0) > 5:
            pts += 6
            reasons.append(f"manual (observed premium ~{manual_prem['premium_pct']}%)")
        else:
            pts += 3
            reasons.append("manual transmission")
    mb = (comps or {}).get("mileage", {}).get("median_comparable_mileage_km")
    if mb and row.mileage_km and row.mileage_km < 0.7 * mb:
        pts += 8
        reasons.append(f"mileage {row.mileage_km:,} km vs comparable median {mb:,} km")

    # 5. description signals -------------------------------------------------------
    easy = sorted(flags & EASY_DIY_FLAGS)
    hard = sorted(flags & HARD_FLAGS)
    if easy and not hard:
        pts += 4
        reasons.append(f"description mentions likely-DIY items: {', '.join(easy)}")
    for h in hard:
        risks.append(f"description flag: {h}")
    critical = [h for h in hard if h in ("salvage_title", "flood_or_water", "frame_rust", "doesnt_run", "theft_recovery_or_vandalism")]
    if hard:
        pts -= 20 * len(critical) + 6 * (len(hard) - len(critical))
    if "rust" in flags or "rocker_rust" in flags or "quarter_panel_rust" in flags:
        risks.append("rust mentioned in description")
    if row.is_damaged:
        risks.append("marketplace flags vehicle as damaged")
        pts -= 10
    if flags & {"service_records", "one_owner", "stored_indoors"}:
        pts += 3
        reasons.append("positive history signals: " + ", ".join(sorted(flags & {"service_records", "one_owner", "stored_indoors"})))

    # 6. poor listing quality but good fundamentals ----------------------------------
    poor_listing = (row.photo_count or 0) <= 3 or len(row.description or "") < 80
    if poor_listing and diff is not None and diff <= -10 and not hard:
        pts += 4
        reasons.append("poorly presented listing with good fundamentals (less competition)")
    if poor_listing:
        pts -= 5
        risks.append("thin listing (few photos / short description) - ask for more info")
    if len(row.description or "") < 40:
        conf -= 0.05
    if row.detail_fetched_at:
        conf += 0.05
    if score:
        conf += 0.05
        if score.get("total", 0) >= 70:
            pts += 5
            reasons.append(f"project score {score['total']}/100 ({score.get('profile')})")
        elif score.get("total", 0) < 40:
            pts -= 5
            risks.append(f"low project score {score['total']}/100")

    deal_score = 40 + pts
    if critical:
        deal_score = min(deal_score, 55.0)  # a non-runner/salvage/rotten car is never a headline "deal"
    deal_score = round(max(0.0, min(100.0, deal_score)), 1)
    conf = round(max(0.05, min(1.0, conf)), 2)
    out = {"deal_score": deal_score, "confidence": conf, "reasons": reasons, "risks": risks, "signals": {"vs_comparables_pct": diff, "comparables": n, "recent_price_drop": drop, "price_drops": row.price_drop_count, "days_on_market": dom, "easy_diy_flags": easy, "hard_flags": hard}, "caveat": "deal_score aggregates observable signals; it is not a verdict. Cheap ≠ good: check risks and inspect."}
    if persist:
        session.add(Score(listing_id=row.id, profile="deal", kind="deal", scored_at=utcnow(), total=deal_score, confidence=conf, components=out["signals"], explanations={"reasons": reasons, "risks": risks}, version="1"))
    return out


def find_deals(*, provinces: Optional[list[str]] = None, max_price: Optional[float] = None, min_price: Optional[float] = None, make: Optional[str] = None, model: Optional[str] = None, transmission: Optional[str] = None, location: Optional[str] = None, radius_km: Optional[float] = None, since: Optional[str] = None, profile: str | dict[str, Any] | None = "default", limit: int = 25, candidate_limit: int = 300, min_deal_score: float = 0.0, keywords: Optional[str] = None, year_min: Optional[int] = None, year_max: Optional[int] = None, seller_type: Optional[str] = None, exclude_flags: Optional[list[str]] = None, sort_by: str = "deal") -> dict[str, Any]:
    """sort_by: 'deal' (deal_score x confidence), 'project' (project score under profile), 'combined' (mean of both)."""
    from carsearch.scoring.engine import score_listing

    q = SearchQuery(make=make, model=model, transmission=transmission, price_max=max_price, price_min=min_price, provinces=provinces or [], location=location, radius_km=radius_km, newly_listed_since=since, keywords=keywords, year_min=year_min, year_max=year_max, seller_type=seller_type, status="active", sort="newest", limit=candidate_limit)
    excluded = set(exclude_flags or [])
    skipped_flagged = 0
    from carsearch.geo.geo import haversine_km

    with session_scope() as s:
        ls = LocalSearch(s)
        rows = ls.rows(q)
        clat, clon, _resolved, _notes = ls._resolve_center(q)
        items = []
        for row in rows:
            row = s.execute(select(Listing).where(Listing.id == row.id).options(selectinload(Listing.seller))).scalar_one()
            flags = analyze_description(row.description, row.title)
            if excluded and (flag_names(flags) & excluded):
                skipped_flagged += 1
                continue
            comps = comparables(s, Subject.from_listing(row), include_list=False) if (row.make and row.model) else None
            sc = score_listing(s, row, profile=profile, flags_result=flags, comps=comps, persist=False)
            deal = deal_signals_for_listing(s, row, comps=comps, flags_result=flags, score=sc, persist=False)
            if deal["deal_score"] < min_deal_score:
                continue
            item = listing_summary(row, haversine_km(clat, clon, row.latitude, row.longitude) if (clat is not None and row.latitude is not None) else None)
            item.update({"deal_score": deal["deal_score"], "confidence": deal["confidence"], "reasons": deal["reasons"], "risks": deal["risks"], "project_score": sc["total"], "project_caps": sc["caps_applied"], "risk_flags": flags["summary"].get("risk_flag_names", []), "positive_flags": flags["summary"].get("positive_flag_names", []), "vs_comparables_pct": deal["signals"]["vs_comparables_pct"], "comparables": deal["signals"]["comparables"]})
            items.append(item)
        if sort_by == "project":
            items.sort(key=lambda x: (x["project_score"], x["deal_score"]), reverse=True)
        elif sort_by == "combined":
            items.sort(key=lambda x: (0.5 * x["project_score"] + 0.5 * x["deal_score"] * (0.5 + 0.5 * x["confidence"])), reverse=True)
        else:
            items.sort(key=lambda x: (x["deal_score"] * (0.5 + 0.5 * x["confidence"])), reverse=True)
        return {"candidates": len(rows), "skipped_by_exclude_flags": skipped_flagged, "returned": min(limit, len(items)), "profile": profile if isinstance(profile, str) else "custom", "sort_by": sort_by, "items": items[:limit], "caveat": "Ranked by " + {"project": "project score under the profile", "combined": "mean of project score and confidence-weighted deal score", "deal": "deal_score weighted by confidence"}[sort_by if sort_by in ("project", "combined") else "deal"] + ". Verify risks; scores are heuristic."}
