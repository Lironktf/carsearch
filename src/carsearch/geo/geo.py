"""Canadian geography: haversine distance, city/postal geocoding with caching,
province centroids/bounding radii for province-scoped searches.

Geocoding order: (1) exact lat/lon already on the listing, (2) local seed table
of Canadian cities, (3) learned centroids from listings that carried exact
coordinates (self-improving), (4) the marketplace's own location resolver
(AutoTrader echoes lat/lon for any city/postal code), all cached in
`geocode_cache`.
"""
from __future__ import annotations

import csv
import math
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from carsearch.database.schema import GeocodeCache, Listing, utcnow
from carsearch.logging_setup import get_logger
from carsearch.normalization.normalize import PROVINCES, norm_province

log = get_logger(__name__)

EARTH_RADIUS_KM = 6371.0088

# Approximate province centroids and a radius (km) that covers the populated area — used
# to pre-filter server-side searches; exact province matching happens locally.
PROVINCE_CENTROIDS: dict[str, tuple[float, float, int]] = {
    "ON": (44.5, -79.5, 900),
    "QC": (46.5, -72.5, 800),
    "BC": (50.5, -121.0, 900),
    "AB": (52.5, -113.8, 600),
    "MB": (50.0, -97.5, 500),
    "SK": (51.5, -105.5, 500),
    "NS": (45.0, -63.5, 300),
    "NB": (46.3, -66.0, 300),
    "PE": (46.3, -63.3, 150),
    "NL": (48.5, -55.5, 500),
    "YT": (61.0, -135.0, 500),
    "NT": (62.5, -114.5, 700),
    "NU": (63.7, -68.5, 900),
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def bounding_box(lat: float, lon: float, radius_km: float) -> tuple[float, float, float, float]:
    """(min_lat, max_lat, min_lon, max_lon) — cheap SQL pre-filter before exact haversine."""
    dlat = radius_km / 111.32
    dlon = radius_km / (111.32 * max(0.1, math.cos(math.radians(lat))))
    return lat - dlat, lat + dlat, lon - dlon, lon + dlon


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9 ]+", " ", s.lower().replace("-", " ").replace(".", ""))
    s = re.sub(r"^(st|ste|saint|sainte)\s+", "st ", s)
    return re.sub(r"\s+", " ", s).strip()


@lru_cache(maxsize=1)
def seed_cities() -> dict[str, tuple[float, float, str, str]]:
    """{folded name: (lat, lon, province, display name)}; also keyed by 'name prov'."""
    out: dict[str, tuple[float, float, str, str]] = {}
    path = Path(__file__).with_name("cities.csv")
    with path.open() as f:
        for r in csv.DictReader(f):
            key = _fold(r["name"])
            val = (float(r["lat"]), float(r["lon"]), r["province"], r["name"])
            out.setdefault(key, val)
            out[f"{key} {r['province'].lower()}"] = val
    return out


POSTAL_RE = re.compile(r"^[A-Za-z]\d[A-Za-z]\s?\d[A-Za-z]\d$")
FSA_RE = re.compile(r"^[A-Za-z]\d[A-Za-z]$")


def parse_location_text(text: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Return (city, province, postal) from strings like 'Vaughan, ON', 'Toronto', 'M5V 3L9', 'Ontario'."""
    t = text.strip()
    if POSTAL_RE.match(t.replace(" ", "")) or POSTAL_RE.match(t) or FSA_RE.match(t):
        return None, None, t.upper()
    prov = norm_province(t)
    if prov and t.upper() in PROVINCES:
        return None, prov, None
    parts = [p.strip() for p in re.split(r",", t) if p.strip()]
    if len(parts) >= 2:
        return parts[0], norm_province(parts[-1]), None
    words = t.split()
    if len(words) >= 2 and norm_province(words[-1]):
        return " ".join(words[:-1]), norm_province(words[-1]), None
    return t, None, None


class Geocoder:
    def __init__(self, session: Session, provider_resolver=None):
        self.session = session
        self.provider_resolver = provider_resolver  # callable(text) -> (lat, lon, name) | None

    def geocode(self, text: str, province_hint: Optional[str] = None) -> Optional[tuple[float, float, str, str]]:
        """Return (lat, lon, precision, resolved_name)."""
        if not text:
            return None
        city, prov, postal = parse_location_text(text)
        prov = prov or (province_hint.upper() if province_hint else None)
        key = _fold(text) + (f" {prov.lower()}" if prov and prov.lower() not in _fold(text) else "")

        cached = self.session.get(GeocodeCache, key)
        if cached is not None and cached.latitude is not None:
            return cached.latitude, cached.longitude, cached.precision, cached.resolved_name or text

        # province name alone -> centroid
        if city is None and prov and postal is None:
            lat, lon, _ = PROVINCE_CENTROIDS[prov]
            return lat, lon, "province", prov

        # seed table
        if city:
            seeds = seed_cities()
            hit = seeds.get(f"{_fold(city)} {prov.lower()}") if prov else None
            hit = hit or seeds.get(_fold(city))
            if hit:
                self._remember(key, hit[0], hit[1], hit[3] + ", " + hit[2], hit[2], "seed", "city")
                return hit[0], hit[1], "city", f"{hit[3]}, {hit[2]}"

        # learned from listings with exact coordinates (city-level centroid)
        learned = self._learned_centroid(city, prov, postal)
        if learned:
            self._remember(key, learned[0], learned[1], learned[2], prov, "learned", learned[3])
            return learned[0], learned[1], learned[3], learned[2]

        # marketplace resolver
        if self.provider_resolver is not None:
            try:
                res = self.provider_resolver(text)
            except Exception as e:  # never fatal
                log.warning("geocode.provider_failed", text=text, error=str(e))
                res = None
            if res:
                lat, lon, name = res
                precision = "postal" if postal else "city"
                self._remember(key, lat, lon, name, prov, "autotrader", precision)
                return lat, lon, precision, name
        return None

    def _learned_centroid(self, city: Optional[str], prov: Optional[str], postal: Optional[str]) -> Optional[tuple[float, float, str, str]]:
        q = select(func.avg(Listing.latitude), func.avg(Listing.longitude), func.count(Listing.id)).where(Listing.latitude.isnot(None))
        label = None
        precision = "city"
        if postal:
            fsa = postal.replace(" ", "")[:3].upper()
            q = q.where(func.upper(func.replace(Listing.postal_code, " ", "")).like(fsa + "%"))
            label = fsa
            precision = "postal"
        elif city:
            q = q.where(func.lower(Listing.city) == city.lower())
            if prov:
                q = q.where(Listing.province == prov)
            label = f"{city}, {prov}" if prov else city
        else:
            return None
        lat, lon, n = self.session.execute(q).one()
        if n and n >= 2 and lat is not None:
            return float(lat), float(lon), label, precision
        return None

    def _remember(self, key: str, lat: float, lon: float, name: str, prov: Optional[str], source: str, precision: str) -> None:
        row = self.session.get(GeocodeCache, key)
        if row is None:
            self.session.add(GeocodeCache(query=key, latitude=lat, longitude=lon, resolved_name=name, province=prov, source=source, precision=precision, created_at=utcnow()))
        else:
            row.latitude, row.longitude, row.resolved_name, row.source, row.precision = lat, lon, name, source, precision


def geocode_listing_location(session: Session, city: Optional[str], province: Optional[str], postal: Optional[str], resolver=None) -> Optional[tuple[float, float, str]]:
    """Best-effort coordinates for a listing that only has city/postal info. Returns (lat, lon, precision)."""
    g = Geocoder(session, resolver)
    if postal:
        r = g.geocode(postal, province)
        if r:
            return r[0], r[1], r[2]
    if city:
        r = g.geocode(f"{city}, {province}" if province else city, province)
        if r:
            return r[0], r[1], r[2]
    return None
