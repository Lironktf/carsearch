"""Backfill coordinates for listings that only have city/postal information.

Two passes, each with short write transactions so other writers (HTTP cache,
concurrent crawls) are never blocked:
  1. local lookups (seed table / learned centroids / geocode_cache) for every
     listing missing coordinates;
  2. marketplace resolver for the most common still-unresolved cities — the
     network call happens *outside* any DB transaction.
"""
from __future__ import annotations

from typing import Any, Optional

from sqlalchemy import func, select

from carsearch.database.engine import session_scope
from carsearch.database.schema import Listing
from carsearch.geo.geo import Geocoder
from carsearch.logging_setup import get_logger

log = get_logger(__name__)


def _apply(session, city: str, prov: Optional[str], lat: float, lon: float, precision: str) -> int:
    q = select(Listing).where(Listing.latitude.is_(None), func.lower(Listing.city) == city.lower())
    if prov:
        q = q.where(Listing.province == prov)
    n = 0
    for r in session.execute(q).scalars():
        r.latitude, r.longitude, r.geo_precision = lat, lon, precision
        n += 1
    return n


def backfill_coordinates(limit_provider_lookups: int = 50, batch: int = 5000) -> dict[str, Any]:
    from carsearch.providers import get_provider

    stats = {"scanned": 0, "resolved_local": 0, "resolved_provider": 0, "unresolved_cities": 0, "provider_lookups": 0}
    unresolved: dict[str, int] = {}
    # pass 1: local, one short transaction
    with session_scope() as s:
        g_local = Geocoder(s, None)
        rows = s.execute(select(Listing).where(Listing.latitude.is_(None)).limit(batch)).scalars().all()
        for r in rows:
            stats["scanned"] += 1
            res = None
            if r.postal_code:
                res = g_local.geocode(r.postal_code, r.province)
            if res is None and r.city:
                res = g_local.geocode(f"{r.city}, {r.province}" if r.province else r.city, r.province)
            if res:
                r.latitude, r.longitude, r.geo_precision = res[0], res[1], res[2]
                stats["resolved_local"] += 1
            elif r.city:
                key = f"{r.city}, {r.province}" if r.province else r.city
                unresolved[key] = unresolved.get(key, 0) + 1
    stats["unresolved_cities"] = len(unresolved)
    if not unresolved or limit_provider_lookups <= 0:
        return stats
    try:
        resolver = get_provider("autotrader").resolve_location
    except Exception:  # noqa: BLE001
        return stats
    # pass 2: provider lookups outside transactions, then a short write per city
    for key, _n in sorted(unresolved.items(), key=lambda kv: -kv[1])[:limit_provider_lookups]:
        stats["provider_lookups"] += 1
        try:
            res = resolver(key)  # network; no DB transaction held
        except Exception as e:  # noqa: BLE001
            log.warning("geocode.provider_failed", query=key, error=str(e))
            continue
        if not res:
            continue
        lat, lon, name = res
        city, prov = (key.split(", ")[0], key.split(", ")[1]) if ", " in key else (key, None)
        with session_scope() as s:
            Geocoder(s, lambda _t, _r=res: _r).geocode(key)  # stores in geocode_cache with the canonical key
            stats["resolved_provider"] += _apply(s, city, prov, lat, lon, "city")
    return stats
