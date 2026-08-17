"""Local search over the historical listings database.

`SearchQuery` is the query object shared by CLI, MCP and analytics. Filtering
is done in SQL where cheap (indexes) and in Python for distance / keywords.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, selectinload

from carsearch.database.schema import Listing, utcnow
from carsearch.geo.geo import Geocoder, bounding_box, haversine_km
from carsearch.models import SearchParams
from carsearch.normalization.normalize import norm_province
from carsearch.search.serialize import listing_detail, listing_summary

_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhdw])\s*$", re.I)


def parse_since(value: str | datetime | None) -> Optional[datetime]:
    """Accepts '24h', '7d', '2w', ISO timestamps or datetimes; returns naive UTC datetime."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    v = str(value).strip()
    m = _DURATION_RE.match(v)
    if m:
        n, unit = float(m.group(1)), m.group(2).lower()
        secs = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]
        return utcnow() - timedelta(seconds=n * secs)
    try:
        return datetime.fromisoformat(v.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        raise ValueError(f"Unrecognised time value: {value!r} (use e.g. 24h, 7d, or ISO-8601)")


@dataclass
class SearchQuery:
    make: Optional[str] = None
    model: Optional[str] = None
    trim: Optional[str] = None
    generation: Optional[str] = None
    year_min: Optional[int] = None
    year_max: Optional[int] = None
    price_min: Optional[float] = None
    price_max: Optional[float] = None
    mileage_min: Optional[int] = None
    mileage_max: Optional[int] = None
    transmission: Optional[str] = None
    drivetrain: Optional[str] = None
    fuel_type: Optional[str] = None
    body_style: Optional[str] = None
    seller_type: Optional[str] = None
    provinces: list[str] = field(default_factory=list)
    location: Optional[str] = None  # free text ("Vaughan", "M5V 3L9", "Toronto, ON")
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    radius_km: Optional[float] = None
    keywords: Optional[str] = None  # words that must all appear (prefix '-' excludes, quotes for phrases)
    max_days_on_market: Optional[float] = None
    min_days_on_market: Optional[float] = None
    newly_listed_since: Optional[str | datetime] = None
    price_drop_min_pct: Optional[float] = None
    min_price_drops: Optional[int] = None
    status: Optional[str] = "active"  # active | any | not_observed | removed
    source: Optional[str] = None
    exclude_damaged: bool = False
    has_vin: Optional[bool] = None
    only_with_coordinates: bool = False
    ids: Optional[list[int]] = None
    sort: str = "newest"  # newest | price_asc | price_desc | mileage_asc | distance | days_on_market | price_drop | year_desc | last_seen
    limit: int = 50
    offset: int = 0
    include_details: bool = False

    @classmethod
    def from_search_params(cls, p: SearchParams) -> "SearchQuery":
        return cls(
            make=p.make,
            model=p.model,
            trim=p.trim,
            generation=p.generation,
            year_min=p.min_year,
            year_max=p.max_year,
            price_min=p.min_price,
            price_max=p.max_price,
            mileage_min=p.min_mileage,
            mileage_max=p.max_mileage,
            transmission=p.transmission.value if p.transmission else None,
            drivetrain=p.drivetrain.value if p.drivetrain else None,
            fuel_type=p.fuel_type.value if p.fuel_type else None,
            body_style=p.body_style.value if p.body_style else None,
            seller_type=p.seller_type.value if p.seller_type else None,
            provinces=[p.province] if p.province else [],
            location=p.postal_code or p.city,
            latitude=p.latitude,
            longitude=p.longitude,
            radius_km=p.radius_km,
            keywords=p.keywords,
            exclude_damaged=not p.include_damaged,
        )

    def to_search_params(self) -> SearchParams:
        from carsearch.models import BodyStyle, Drivetrain, FuelType, SellerType, Transmission

        def enum_or_none(enum_cls, v):
            try:
                return enum_cls(v) if v else None
            except ValueError:
                return None

        return SearchParams(
            make=self.make,
            model=self.model,
            trim=self.trim,
            generation=self.generation,
            min_year=self.year_min,
            max_year=self.year_max,
            min_price=self.price_min,
            max_price=self.price_max,
            min_mileage=self.mileage_min,
            max_mileage=self.mileage_max,
            transmission=enum_or_none(Transmission, self.transmission),
            drivetrain=enum_or_none(Drivetrain, self.drivetrain),
            fuel_type=enum_or_none(FuelType, self.fuel_type),
            body_style=enum_or_none(BodyStyle, self.body_style),
            seller_type=enum_or_none(SellerType, self.seller_type),
            province=self.provinces[0] if len(self.provinces) == 1 else None,
            city=None if (self.location and _looks_postal(self.location)) else self.location,
            postal_code=self.location if (self.location and _looks_postal(self.location)) else None,
            latitude=self.latitude,
            longitude=self.longitude,
            radius_km=int(self.radius_km) if self.radius_km else None,
            keywords=self.keywords,
            include_damaged=not self.exclude_damaged,
        )


def _looks_postal(s: str) -> bool:
    return bool(re.match(r"^[A-Za-z]\d[A-Za-z]\s?\d[A-Za-z]\d$", s.strip()) or re.match(r"^[A-Za-z]\d[A-Za-z]$", s.strip()))


@dataclass
class SearchResult:
    items: list[dict[str, Any]]
    total: int
    limit: int
    offset: int
    query: dict[str, Any]
    resolved_location: Optional[dict[str, Any]] = None
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"total": self.total, "count": len(self.items), "limit": self.limit, "offset": self.offset, "next_offset": self.offset + len(self.items) if self.offset + len(self.items) < self.total else None, "resolved_location": self.resolved_location, "notes": self.notes, "items": self.items}


def parse_keywords(kw: str) -> tuple[list[str], list[str]]:
    """'manual "e90" -salvage' -> (['manual','e90'], ['salvage'])"""
    include, exclude = [], []
    for m in re.finditer(r'(-?)"([^"]+)"|(-?)(\S+)', kw):
        neg = m.group(1) or m.group(3)
        term = (m.group(2) or m.group(4) or "").lower().strip()
        if not term:
            continue
        (exclude if neg else include).append(term)
    return include, exclude


class LocalSearch:
    def __init__(self, session: Session, geocode_resolver=None):
        self.session = session
        self.geocoder = Geocoder(session, geocode_resolver)

    # -- query construction ----------------------------------------------------
    def _resolve_center(self, q: SearchQuery) -> tuple[Optional[float], Optional[float], Optional[dict[str, Any]], list[str]]:
        notes: list[str] = []
        if q.latitude is not None and q.longitude is not None:
            return q.latitude, q.longitude, {"latitude": q.latitude, "longitude": q.longitude, "name": "coordinates"}, notes
        if q.location:
            res = self.geocoder.geocode(q.location, q.provinces[0] if q.provinces else None)
            if res:
                lat, lon, precision, name = res
                return lat, lon, {"latitude": lat, "longitude": lon, "name": name, "precision": precision}, notes
            notes.append(f"Could not geocode location '{q.location}'; distance filter not applied.")
        return None, None, None, notes

    def build_statement(self, q: SearchQuery, center: tuple[Optional[float], Optional[float]]):
        conds = []
        if q.ids:
            conds.append(Listing.id.in_(q.ids))
        if q.source:
            conds.append(Listing.source == q.source)
        if q.status and q.status != "any":
            conds.append(Listing.status == q.status)
        if q.make:
            conds.append(func.lower(Listing.make) == q.make.lower().strip())
        if q.model:
            m = q.model.lower().strip()
            like = f"%{m}%"
            conds.append(or_(func.lower(Listing.model) == m, func.lower(Listing.model).like(like), func.lower(Listing.trim).like(like), func.lower(Listing.title).like(like)))
        if q.trim:
            like = f"%{q.trim.lower().strip()}%"
            conds.append(or_(func.lower(Listing.trim).like(like), func.lower(Listing.title).like(like)))
        if q.generation:
            g = q.generation.lower().strip()
            conds.append(or_(func.lower(Listing.generation) == g, func.lower(Listing.generation).like(f"{g}%"), func.lower(Listing.generation).like(f"%/{g}%")))
        if q.year_min:
            conds.append(Listing.year >= q.year_min)
        if q.year_max:
            conds.append(Listing.year <= q.year_max)
        if q.price_min is not None:
            conds.append(Listing.price_cad >= q.price_min)
        if q.price_max is not None:
            conds.append(Listing.price_cad <= q.price_max)
        if q.mileage_min is not None:
            conds.append(Listing.mileage_km >= q.mileage_min)
        if q.mileage_max is not None:
            conds.append(Listing.mileage_km <= q.mileage_max)
        if q.transmission and q.transmission != "any":
            conds.append(Listing.transmission == q.transmission.lower())
        if q.drivetrain:
            if q.drivetrain.lower() in ("awd", "4wd", "awd/4wd", "4x4"):
                conds.append(Listing.drivetrain.in_(["awd", "4wd"]) if q.drivetrain.lower() in ("awd/4wd",) else Listing.drivetrain == ("4wd" if q.drivetrain.lower() in ("4wd", "4x4") else "awd"))
            else:
                conds.append(Listing.drivetrain == q.drivetrain.lower())
        if q.fuel_type:
            conds.append(Listing.fuel_type == q.fuel_type.lower())
        if q.body_style:
            conds.append(Listing.body_style == q.body_style.lower())
        if q.seller_type and q.seller_type != "any":
            conds.append(Listing.seller_type == q.seller_type.lower())
        provs = [p for p in (norm_province(x) for x in q.provinces) if p]
        if provs:
            conds.append(Listing.province.in_(provs))
        if q.exclude_damaged:
            conds.append(or_(Listing.is_damaged.is_(None), Listing.is_damaged.is_(False)))
        if q.has_vin is True:
            conds.append(Listing.vin.isnot(None))
        elif q.has_vin is False:
            conds.append(Listing.vin.is_(None))
        if q.only_with_coordinates:
            conds.append(Listing.latitude.isnot(None))
        since = parse_since(q.newly_listed_since)
        if since:
            # "appeared since": marketplace creation date when known (detail page), else our first observation
            conds.append(func.coalesce(Listing.listing_created_at, Listing.first_seen) >= since)
        now = utcnow()
        if q.max_days_on_market is not None:
            conds.append(func.coalesce(Listing.listing_created_at, Listing.first_seen) >= now - timedelta(days=q.max_days_on_market))
        if q.min_days_on_market is not None:
            conds.append(func.coalesce(Listing.listing_created_at, Listing.first_seen) <= now - timedelta(days=q.min_days_on_market))
        if q.min_price_drops:
            conds.append(Listing.price_drop_count >= q.min_price_drops)
        if q.price_drop_min_pct:
            conds.append(and_(Listing.initial_price_cad.isnot(None), Listing.price_cad.isnot(None), Listing.price_cad <= Listing.initial_price_cad * (1 - q.price_drop_min_pct / 100.0)))
        lat, lon = center
        if lat is not None and lon is not None and q.radius_km:
            min_lat, max_lat, min_lon, max_lon = bounding_box(lat, lon, q.radius_km)
            conds.append(and_(Listing.latitude.isnot(None), Listing.latitude.between(min_lat, max_lat), Listing.longitude.between(min_lon, max_lon)))
        if q.keywords:
            inc, exc = parse_keywords(q.keywords)
            for term in inc:
                conds.append(Listing.search_text.like(f"%{term}%"))
            for term in exc:
                conds.append(or_(Listing.search_text.is_(None), Listing.search_text.notlike(f"%{term}%")))
        stmt = select(Listing).where(*conds)
        return stmt

    def _order(self, stmt, q: SearchQuery):
        s = q.sort or "newest"
        if s == "price_asc":
            return stmt.order_by(Listing.price_cad.asc().nulls_last(), Listing.first_seen.desc())
        if s == "price_desc":
            return stmt.order_by(Listing.price_cad.desc().nulls_last())
        if s == "mileage_asc":
            return stmt.order_by(Listing.mileage_km.asc().nulls_last())
        if s == "year_desc":
            return stmt.order_by(Listing.year.desc().nulls_last(), Listing.price_cad.asc())
        if s == "days_on_market":
            return stmt.order_by(func.coalesce(Listing.listing_created_at, Listing.first_seen).asc())
        if s == "price_drop":
            return stmt.order_by((Listing.price_cad / func.nullif(Listing.initial_price_cad, 0)).asc().nulls_last())
        if s == "last_seen":
            return stmt.order_by(Listing.last_seen.desc())
        return stmt.order_by(func.coalesce(Listing.listing_created_at, Listing.first_seen).desc(), Listing.id.desc())

    # -- execute ---------------------------------------------------------------
    def search(self, q: SearchQuery) -> SearchResult:
        lat, lon, resolved, notes = self._resolve_center(q)
        stmt = self.build_statement(q, (lat, lon))
        needs_distance = lat is not None and lon is not None
        if needs_distance or q.sort == "distance":
            # distance must be computed exactly in Python; pull candidates (bounding-box limited) then filter/sort
            rows = list(self.session.execute(stmt.options(selectinload(Listing.photos), selectinload(Listing.seller))).scalars())
            scored: list[tuple[float, Listing]] = []
            for r in rows:
                if r.latitude is None or r.longitude is None:
                    if q.radius_km:
                        continue
                    scored.append((float("inf"), r))
                    continue
                d = haversine_km(lat, lon, r.latitude, r.longitude) if needs_distance else float("inf")
                if q.radius_km and d > q.radius_km:
                    continue
                scored.append((d, r))
            if q.sort == "distance":
                scored.sort(key=lambda t: t[0])
            else:
                ordered_ids = {r.id: i for i, r in enumerate(self.session.execute(self._order(select(Listing).where(Listing.id.in_([r.id for _, r in scored]) if scored else Listing.id < 0), q)).scalars())}
                scored.sort(key=lambda t: ordered_ids.get(t[1].id, 1 << 30))
            total = len(scored)
            page = scored[q.offset : q.offset + q.limit]
            items = [(listing_detail(r, None if d == float("inf") else d) if q.include_details else listing_summary(r, None if d == float("inf") else d)) for d, r in page]
            return SearchResult(items=items, total=total, limit=q.limit, offset=q.offset, query=_qdict(q), resolved_location=resolved, notes=notes)
        total = self.session.execute(select(func.count()).select_from(stmt.subquery())).scalar() or 0
        stmt = self._order(stmt, q).offset(q.offset).limit(q.limit)
        if q.include_details:
            stmt = stmt.options(selectinload(Listing.photos), selectinload(Listing.seller))
        rows = list(self.session.execute(stmt).scalars())
        items = [listing_detail(r) if q.include_details else listing_summary(r) for r in rows]
        return SearchResult(items=items, total=total, limit=q.limit, offset=q.offset, query=_qdict(q), resolved_location=resolved, notes=notes)

    def rows(self, q: SearchQuery) -> list[Listing]:
        """Return ORM rows (for analytics); applies distance filtering when a centre is given."""
        lat, lon, _, _ = self._resolve_center(q)
        stmt = self._order(self.build_statement(q, (lat, lon)), q)
        rows = list(self.session.execute(stmt).scalars())
        if lat is not None and lon is not None and q.radius_km:
            rows = [r for r in rows if r.latitude is not None and haversine_km(lat, lon, r.latitude, r.longitude) <= q.radius_km]
        return rows[q.offset : q.offset + q.limit] if q.limit else rows


def _qdict(q: SearchQuery) -> dict[str, Any]:
    d = {k: v for k, v in q.__dict__.items() if v not in (None, [], "", False)}
    if isinstance(d.get("newly_listed_since"), datetime):
        d["newly_listed_since"] = d["newly_listed_since"].isoformat()
    return d
