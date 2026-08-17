"""Reusable market analytics over the historical database."""
from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import timedelta
from typing import Any, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from carsearch.database.engine import session_scope
from carsearch.database.schema import Listing, ListingEvent, ListingSnapshot, utcnow
from carsearch.search.engine import LocalSearch, SearchQuery, parse_since
from carsearch.search.serialize import listing_summary


def _pct(vals: list[float], p: float) -> Optional[float]:
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * p
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return round(s[f] + (s[c] - s[f]) * (k - f))


def _summary(prices: list[float]) -> dict[str, Any]:
    if not prices:
        return {"n": 0}
    return {"n": len(prices), "median": round(statistics.median(prices)), "mean": round(statistics.fmean(prices)), "p25": _pct(prices, 0.25), "p75": _pct(prices, 0.75), "min": round(min(prices)), "max": round(max(prices))}


def _base_rows(session: Session, *, make=None, model=None, generation=None, year_min=None, year_max=None, provinces=None, transmission=None, seller_type=None, status="any", days=365, price_max=None, price_min=None, keywords=None, location=None, radius_km=None, limit=20000) -> list[Listing]:
    q = SearchQuery(make=make, model=model, generation=generation, year_min=year_min, year_max=year_max, provinces=provinces or [], transmission=transmission, seller_type=seller_type, status=status, price_max=price_max, price_min=price_min, keywords=keywords, location=location, radius_km=radius_km, limit=limit, sort="last_seen")
    rows = LocalSearch(session).rows(q)
    if days:
        cutoff = utcnow() - timedelta(days=days)
        rows = [r for r in rows if r.last_seen >= cutoff]
    return [r for r in rows if r.price_cad]


def _group_key(r: Listing, group_by: Optional[str]) -> str:
    if not group_by:
        return "all"
    if group_by == "month":
        return (r.listing_created_at or r.first_seen).strftime("%Y-%m")
    if group_by == "mileage_band":
        km = r.mileage_km
        if km is None:
            return "unknown"
        for lo, hi in [(0, 50000), (50000, 100000), (100000, 150000), (150000, 200000), (200000, 250000), (250000, 300000), (300000, 10**9)]:
            if lo <= km < hi:
                return f"{lo//1000}-{hi//1000 if hi < 10**9 else '+'}k"
    if group_by == "year":
        return str(r.year or "unknown")
    v = getattr(r, group_by, None)
    return str(v) if v not in (None, "") else "unknown"


def analyze_market(*, metric: str = "summary", make=None, model=None, generation=None, year_min=None, year_max=None, provinces=None, transmission=None, seller_type=None, group_by: Optional[str] = None, days: int = 365, status: str = "any", price_max=None, price_min=None, keywords=None, location=None, radius_km=None, limit_groups: int = 50) -> dict[str, Any]:
    with session_scope() as s:
        scope = {"make": make, "model": model, "generation": generation, "year_min": year_min, "year_max": year_max, "provinces": provinces, "transmission": transmission, "seller_type": seller_type, "days": days, "status": status, "price_max": price_max, "price_min": price_min, "keywords": keywords, "location": location, "radius_km": radius_km}
        if metric == "price_over_time":
            return price_over_time(s, **{k: v for k, v in scope.items() if k not in ("status",)})
        if metric == "long_sitting":
            return find_long_sitting(session=s, min_days=45, provinces=provinces, make=make, model=model, max_price=price_max)
        if metric == "cheapening":
            return cheapening_models(s, days=days, provinces=provinces, price_max=price_max)
        if metric == "turnover":
            return turnover(s, days=days, provinces=provinces, make=make, model=model, price_max=price_max)
        rows = _base_rows(s, **scope)
        base = {"metric": metric, "scope": {k: v for k, v in scope.items() if v not in (None, [], "")}, "listings_considered": len(rows), "note": "Asking prices from observed listings (current + historical within `days`)."}
        if not rows:
            base["result"] = {}
            base["warning"] = "No listings match; crawl more data first."
            return base
        if metric == "summary":
            groups: dict[str, list[float]] = defaultdict(list)
            for r in rows:
                groups[_group_key(r, group_by)].append(r.price_cad)
            res = {k: _summary(v) for k, v in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:limit_groups]}
            base["group_by"] = group_by
            base["result"] = res
            base["active_now"] = sum(1 for r in rows if r.status == "active")
            return base
        if metric == "price_by_mileage":
            groups = defaultdict(list)
            for r in rows:
                groups[_group_key(r, "mileage_band")].append(r.price_cad)
            order = ["0-50k", "50-100k", "100-150k", "150-200k", "200-250k", "250-300k", "300-+k", "unknown"]
            base["result"] = {k: _summary(groups[k]) for k in order if k in groups}
            return base
        if metric == "price_distribution":
            prices = [r.price_cad for r in rows]
            step = 1000 if (max(prices) - min(prices)) < 30000 else 5000
            hist: dict[str, int] = defaultdict(int)
            for p in prices:
                b = int(p // step) * step
                hist[f"{b}-{b+step}"] += 1
            base["result"] = {"summary": _summary(prices), "histogram_step": step, "histogram": dict(sorted(hist.items(), key=lambda kv: int(kv[0].split('-')[0])))}
            return base
        if metric == "manual_premium":
            base["result"] = premium_report(rows, "transmission", "manual", "automatic", group_by)
            return base
        if metric == "awd_premium":
            base["result"] = premium_report(rows, "drivetrain", "awd", "rwd", group_by)
            return base
        if metric == "dealer_vs_private":
            base["result"] = premium_report(rows, "seller_type", "dealer", "private", group_by)
            return base
        raise ValueError(f"unknown metric {metric}")


def premium_report(rows: list[Listing], attr: str, a: str, b: str, group_by: Optional[str] = None) -> dict[str, Any]:
    groups: dict[str, dict[str, list[float]]] = defaultdict(lambda: {"a": [], "b": []})
    for r in rows:
        v = getattr(r, attr)
        key = _group_key(r, group_by)
        if v == a:
            groups[key]["a"].append(r.price_cad)
        elif v == b:
            groups[key]["b"].append(r.price_cad)
    out = {}
    for k, g in groups.items():
        if len(g["a"]) >= 4 and len(g["b"]) >= 4:
            ma, mb = statistics.median(g["a"]), statistics.median(g["b"])
            out[k] = {f"n_{a}": len(g["a"]), f"n_{b}": len(g["b"]), f"median_{a}": round(ma), f"median_{b}": round(mb), "premium_cad": round(ma - mb), "premium_pct": round(100 * (ma - mb) / mb, 1), "measurable": True}
        else:
            out[k] = {f"n_{a}": len(g["a"]), f"n_{b}": len(g["b"]), "measurable": False, "note": "need >=4 of each"}
    return {"comparison": f"{a} vs {b} ({attr})", "groups": out, "caveat": "Median asking price differences; not controlled for year/mileage/trim unless the scope is narrow (use make/model/generation filters)."}


def price_over_time(session: Session, *, make=None, model=None, generation=None, year_min=None, year_max=None, provinces=None, transmission=None, seller_type=None, days=365, bucket: str = "week", **_) -> dict[str, Any]:
    """Median asking price per time bucket using snapshots (so re-priced listings count at their price at the time)."""
    rows = _base_rows(session, make=make, model=model, generation=generation, year_min=year_min, year_max=year_max, provinces=provinces, transmission=transmission, seller_type=seller_type, days=days, status="any")
    if not rows:
        return {"metric": "price_over_time", "result": {}, "warning": "no listings match"}
    ids = [r.id for r in rows]
    cutoff = utcnow() - timedelta(days=days)
    snaps = session.execute(select(ListingSnapshot.listing_id, ListingSnapshot.observed_at, ListingSnapshot.price_cad).where(ListingSnapshot.listing_id.in_(ids), ListingSnapshot.observed_at >= cutoff, ListingSnapshot.price_cad.isnot(None))).all()
    buckets: dict[str, dict[int, float]] = defaultdict(dict)  # bucket -> listing_id -> last price in bucket
    for lid, ts, price in snaps:
        key = ts.strftime("%Y-W%V") if bucket == "week" else ts.strftime("%Y-%m")
        buckets[key][lid] = price
    # carry each listing forward while it is active between snapshots is complex; report per-bucket observed medians
    result = {k: {**_summary(list(v.values())), "listings": len(v)} for k, v in sorted(buckets.items())}
    return {"metric": "price_over_time", "bucket": bucket, "scope": {"make": make, "model": model, "generation": generation, "year_min": year_min, "year_max": year_max, "provinces": provinces, "transmission": transmission, "days": days}, "result": result, "note": "Per-bucket median of prices observed in snapshots during that bucket; a bucket only contains listings observed (crawled) in it, so density depends on crawl frequency."}


def find_price_drops(*, min_pct: float = 10.0, since: str = "7d", provinces: Optional[list[str]] = None, max_price: Optional[float] = None, make: Optional[str] = None, model: Optional[str] = None, transmission: Optional[str] = None, limit: int = 50, offset: int = 0, location: Optional[str] = None, radius_km: Optional[float] = None) -> dict[str, Any]:
    """Listings with a price_drop event >= min_pct within the window (either a single drop or cumulative since window start)."""
    since_dt = parse_since(since)
    with session_scope() as s:
        events = s.execute(select(ListingEvent).where(ListingEvent.event_type == "price_drop", ListingEvent.observed_at >= since_dt).order_by(ListingEvent.observed_at.desc())).scalars().all()
        by_listing: dict[int, list[ListingEvent]] = defaultdict(list)
        for e in events:
            by_listing[e.listing_id].append(e)
        if not by_listing:
            return {"total": 0, "items": [], "since": since_dt.isoformat(), "min_pct": min_pct}
        q = SearchQuery(ids=list(by_listing.keys()), provinces=provinces or [], price_max=max_price, make=make, model=model, transmission=transmission, status="any", limit=100000, location=location, radius_km=radius_km)
        rows = LocalSearch(s).rows(q)
        items = []
        for r in rows:
            evs = sorted(by_listing[r.id], key=lambda e: e.observed_at)
            first_old = float(evs[0].old_value) if evs[0].old_value else None
            last_new = float(evs[-1].new_value) if evs[-1].new_value else r.price_cad
            if not first_old or not last_new:
                continue
            cum_pct = 100 * (first_old - last_new) / first_old
            biggest = max((abs((e.details or {}).get("pct") or 0) for e in evs), default=0)
            if max(cum_pct, biggest) < min_pct:
                continue
            item = listing_summary(r)
            item.update({"drop_pct": round(cum_pct, 1), "drop_cad": round(first_old - last_new), "from_price": first_old, "to_price": last_new, "drops_in_window": len(evs), "last_drop_at": evs[-1].observed_at.isoformat()})
            items.append(item)
        items.sort(key=lambda x: -x["drop_pct"])
        return {"total": len(items), "since": since_dt.isoformat(), "min_pct": min_pct, "items": items[offset : offset + limit], "offset": offset, "limit": limit}


def find_long_sitting(*, session: Optional[Session] = None, min_days: float = 30, min_price_drops: int = 0, provinces: Optional[list[str]] = None, make: Optional[str] = None, model: Optional[str] = None, max_price: Optional[float] = None, transmission: Optional[str] = None, limit: int = 50, offset: int = 0, location: Optional[str] = None, radius_km: Optional[float] = None) -> dict[str, Any]:
    q = SearchQuery(min_days_on_market=min_days, min_price_drops=min_price_drops or None, provinces=provinces or [], make=make, model=model, price_max=max_price, transmission=transmission, status="active", sort="days_on_market", limit=limit, offset=offset, location=location, radius_km=radius_km)

    def run(s: Session) -> dict[str, Any]:
        res = LocalSearch(s).search(q)
        return {"total": res.total, "items": res.items, "min_days": min_days, "min_price_drops": min_price_drops, "offset": offset, "limit": limit, "note": "days_on_market uses the marketplace creation date when known, else our first observation."}

    if session is not None:
        return run(session)
    with session_scope() as s:
        return run(s)


def cheapening_models(session: Session, *, days: int = 90, provinces: Optional[list[str]] = None, price_max: Optional[float] = None, min_listings: int = 8) -> dict[str, Any]:
    """Which make/model(/generation) groups show falling median asking prices: compare first half vs second half of the window."""
    rows = _base_rows(session, days=days, provinces=provinces, price_max=price_max, status="any", limit=100000)
    mid = utcnow() - timedelta(days=days / 2)
    groups: dict[str, dict[str, list[float]]] = defaultdict(lambda: {"early": [], "late": [], "drops": []})
    for r in rows:
        key = f"{r.make} {r.model}" + (f" ({r.generation})" if r.generation else "")
        g = groups[key]
        ((g["late"] if (r.listing_created_at or r.first_seen) >= mid else g["early"])).append(r.price_cad)
        if r.initial_price_cad and r.price_cad and r.initial_price_cad > r.price_cad:
            g["drops"].append(100 * (r.initial_price_cad - r.price_cad) / r.initial_price_cad)
    out = []
    for k, g in groups.items():
        n = len(g["early"]) + len(g["late"])
        if n < min_listings:
            continue
        item: dict[str, Any] = {"group": k, "listings": n, "listings_with_price_cuts": len(g["drops"]), "avg_cut_pct": round(statistics.fmean(g["drops"]), 1) if g["drops"] else 0.0}
        if len(g["early"]) >= 4 and len(g["late"]) >= 4:
            me, ml = statistics.median(g["early"]), statistics.median(g["late"])
            item.update({"median_early": round(me), "median_late": round(ml), "median_change_pct": round(100 * (ml - me) / me, 1)})
        out.append(item)
    out.sort(key=lambda x: (x.get("median_change_pct", 0), -x["avg_cut_pct"]))
    return {"metric": "cheapening", "days": days, "result": out[:50], "note": "median_change_pct compares listings first seen in the first vs second half of the window; avg_cut_pct is the mean intra-listing price cut. Both are asking-price signals with survivorship bias."}


def turnover(session: Session, *, days: int = 90, provinces=None, make=None, model=None, price_max=None, min_listings: int = 6) -> dict[str, Any]:
    """Models whose listings disappear fastest (median days observed for listings no longer active)."""
    rows = _base_rows(session, days=days, provinces=provinces, make=make, model=model, price_max=price_max, status="any", limit=100000)
    groups: dict[str, dict[str, list[float]]] = defaultdict(lambda: {"gone": [], "active": []})
    for r in rows:
        key = f"{r.make} {r.model}"
        dom = r.days_on_market or 0
        (groups[key]["gone"] if r.status != "active" else groups[key]["active"]).append(dom)
    out = []
    for k, g in groups.items():
        n = len(g["gone"]) + len(g["active"])
        if n < min_listings:
            continue
        out.append({"group": k, "listings": n, "no_longer_observed": len(g["gone"]), "median_days_before_disappearing": round(statistics.median(g["gone"]), 1) if g["gone"] else None, "median_days_active_listings": round(statistics.median(g["active"]), 1) if g["active"] else None, "disappearance_rate": round(len(g["gone"]) / n, 2)})
    out.sort(key=lambda x: (x["median_days_before_disappearing"] if x["median_days_before_disappearing"] is not None else 1e9))
    return {"metric": "turnover", "days": days, "result": out[:50], "note": "Disappearance ≠ sale. Requires repeated crawls (with --mark-missing or refresh) to be meaningful."}
