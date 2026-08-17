"""MCP server exposing the platform to Claude Code / other agents.

All tools return structured JSON (dicts). Heavy payloads (descriptions, photos,
raw data) are opt-in via flags. Tools are thin wrappers over the same functions
used by the CLI, so behaviour is identical.
"""
from __future__ import annotations

from typing import Annotated, Any, Optional

from pydantic import Field

from carsearch.config.settings import get_settings
from carsearch.logging_setup import setup_logging

try:  # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as _Server
except ImportError:  # pragma: no cover - mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server  # type: ignore

INSTRUCTIONS = """carsearch: a persistent, searchable database of the Canadian used-car market (AutoTrader.ca live collection + history).
Workflow tips for agents:
- `search_cars` queries the LOCAL historical database (fast, no network). Use `search_live_marketplace` first when you need fresh marketplace results for a specific query (it crawls, stores, then searches locally).
- Locations: pass free text like "Toronto", "Vaughan, ON", "M5V 3L9", or a province code; combine with radius_km. Province lists (["ON","QC"]) filter exactly.
- Days-on-market and 'appeared in last N days' rely on our observation history plus the marketplace creation date when known.
- `analyze_listing` bundles description flags, comparables, project score and deal signals; scores are heuristics with stated evidence — do your own reasoning on top and never call something a great deal purely because it is cheap.
- Comparables use asking prices from observed listings; check sample_size/confidence before drawing conclusions.
- Data density depends on what has been crawled: `get_status` shows counts; `search_live_marketplace`/`run_saved_search` collect more.
"""

app = _Server(name="carsearch", instructions=INSTRUCTIONS, version="0.1.0")


def _init() -> None:
    s = get_settings()
    setup_logging(level=s.log_level, json_console=True, log_dir=s.log_dir, quiet_console=True)


_init()

Province = Annotated[Optional[list[str]], Field(description="Province codes to include, e.g. ['ON','QC']. Omit for Canada-wide.")]
Location = Annotated[Optional[str], Field(description="Free-text centre for radius search: city ('Vaughan'), 'City, PROV', or postal code ('M5V 3L9').")]
Radius = Annotated[Optional[float], Field(description="Radius in km around `location` (or latitude/longitude).", ge=1, le=5000)]
Limit = Annotated[int, Field(description="Page size (max 200).", ge=1, le=200)]
Offset = Annotated[int, Field(description="Pagination offset.", ge=0)]
ProfileArg = Annotated[Optional[str | dict[str, Any]], Field(description="Scoring profile name ('default','project_car_enthusiast','reliable_daily','flip_or_resale') or a custom dict {budget, likes[], does_not_prioritize[], major_negative[], weights{}, caps{}}.")]


def _sq(**kw):
    from carsearch.search.engine import SearchQuery

    provs = kw.pop("provinces", None) or []
    return SearchQuery(**{k: v for k, v in kw.items() if v is not None}, provinces=provs)


@app.tool()
def search_cars(
    make: Optional[str] = None,
    model: Annotated[Optional[str], Field(description="Model or trim text, e.g. '3 Series', '328i', 'TT', 'WRX' (matches model, trim and title)")] = None,
    trim: Optional[str] = None,
    generation: Annotated[Optional[str], Field(description="Chassis/generation code such as 'E90', 'Mk4', 'NA', '8N'. See get_generation_codes for supported labels.")] = None,
    year_min: Optional[int] = None,
    year_max: Optional[int] = None,
    price_min: Optional[float] = None,
    price_max: Optional[float] = None,
    mileage_min: Optional[int] = None,
    mileage_max: Optional[int] = None,
    transmission: Annotated[Optional[str], Field(description="manual | automatic | cvt | dct")] = None,
    drivetrain: Annotated[Optional[str], Field(description="fwd | rwd | awd | 4wd")] = None,
    fuel_type: Optional[str] = None,
    body_style: Annotated[Optional[str], Field(description="sedan | coupe | hatchback | wagon | convertible | suv | pickup | van | minivan")] = None,
    seller_type: Annotated[Optional[str], Field(description="private | dealer")] = None,
    provinces: Province = None,
    location: Location = None,
    latitude: Optional[float] = None,
    longitude: Optional[float] = None,
    radius_km: Radius = None,
    keywords: Annotated[Optional[str], Field(description='Words that must appear (in title/description/features); prefix - to exclude, quotes for phrases. e.g. \'"one owner" -salvage manual\'')] = None,
    max_days_on_market: Optional[float] = None,
    min_days_on_market: Optional[float] = None,
    newly_listed_since: Annotated[Optional[str], Field(description="Only listings first observed since: '24h', '7d', '2w' or ISO timestamp")] = None,
    price_drop_min_pct: Annotated[Optional[float], Field(description="Only listings whose current price is at least this % below their first observed price")] = None,
    min_price_drops: Optional[int] = None,
    status: Annotated[str, Field(description="active (default) | any | not_observed | removed")] = "active",
    source: Annotated[Optional[str], Field(description="Marketplace source filter, e.g. autotrader")] = None,
    exclude_damaged: bool = False,
    has_vin: Optional[bool] = None,
    sort: Annotated[str, Field(description="newest | price_asc | price_desc | mileage_asc | distance | days_on_market | price_drop | year_desc | last_seen")] = "newest",
    include_details: Annotated[bool, Field(description="Include description, photos, seller and all fields for each item (larger payload)")] = False,
    limit: Limit = 50,
    offset: Offset = 0,
) -> dict[str, Any]:
    """Search the local historical database of collected listings with rich filters, geography and pagination."""
    from carsearch.database.engine import session_scope
    from carsearch.search.engine import LocalSearch

    q = _sq(make=make, model=model, trim=trim, generation=generation, year_min=year_min, year_max=year_max, price_min=price_min, price_max=price_max, mileage_min=mileage_min, mileage_max=mileage_max, transmission=transmission, drivetrain=drivetrain, fuel_type=fuel_type, body_style=body_style, seller_type=seller_type, provinces=provinces, location=location, latitude=latitude, longitude=longitude, radius_km=radius_km, keywords=keywords, max_days_on_market=max_days_on_market, min_days_on_market=min_days_on_market, newly_listed_since=newly_listed_since, price_drop_min_pct=price_drop_min_pct, min_price_drops=min_price_drops, status=status, source=source, exclude_damaged=exclude_damaged, has_vin=has_vin, sort=sort, include_details=include_details, limit=limit, offset=offset)
    with session_scope() as s:
        return LocalSearch(s).search(q).as_dict()


@app.tool()
def search_live_marketplace(
    provider: Annotated[str, Field(description="autotrader (others: cargurus/kijiji/facebook are placeholders)")] = "autotrader",
    make: Optional[str] = None,
    model: Optional[str] = None,
    year_min: Optional[int] = None,
    year_max: Optional[int] = None,
    price_min: Optional[float] = None,
    price_max: Optional[float] = None,
    mileage_max: Optional[int] = None,
    transmission: Optional[str] = None,
    drivetrain: Optional[str] = None,
    body_style: Optional[str] = None,
    fuel_type: Optional[str] = None,
    seller_type: Optional[str] = None,
    location: Location = None,
    province: Annotated[Optional[str], Field(description="Single province code; without `location` the crawl uses the province centroid + covering radius, and results are filtered exactly to the province locally")] = None,
    radius_km: Annotated[Optional[int], Field(description="Radius km (marketplace supports up to ~1000)")] = None,
    keywords: Optional[str] = None,
    max_pages: Annotated[int, Field(description="Result pages to fetch (20 listings each). Politeness: ~1.5s per page.", ge=1, le=200)] = 5,
    fetch_details: Annotated[bool, Field(description="Fetch detail pages for NEW listings (VIN, coordinates, drivetrain, features; ~1.5s each)")] = True,
    sort: Annotated[str, Field(description="newest | price_asc | price_desc | mileage_asc | distance | relevance")] = "newest",
    limit: Limit = 50,
) -> dict[str, Any]:
    """Run a fresh marketplace search (stores everything with history), then return matching listings from the local DB including ones seen earlier. Use for up-to-the-minute results."""
    from carsearch.collectors.crawler import run_search
    from carsearch.database.engine import session_scope
    from carsearch.models import SearchParams
    from carsearch.search.engine import LocalSearch, SearchQuery

    is_postal = bool(location and location.replace(" ", "").isalnum() and len(location.replace(" ", "")) in (3, 6) and location[0].isalpha() and location[1].isdigit())
    params = SearchParams(make=make, model=model, min_year=year_min, max_year=year_max, min_price=price_min, max_price=price_max, max_mileage=mileage_max, transmission=transmission, drivetrain=drivetrain, body_style=body_style, fuel_type=fuel_type, seller_type=seller_type, city=None if is_postal else location, postal_code=location if is_postal else None, province=province, radius_km=radius_km, keywords=keywords, sort=sort)
    summary = run_search(provider, params, max_pages=max_pages, detail_policy="new" if fetch_details else "none")
    q = SearchQuery.from_search_params(params)
    q.limit = limit
    q.sort = "newest" if sort == "newest" else ("price_asc" if sort == "price_asc" else "newest")
    with session_scope() as s:
        res = LocalSearch(s).search(q).as_dict()
    res["crawl"] = {k: v for k, v in summary.as_dict().items() if k not in ("events",)}
    return res


@app.tool()
def get_listing(listing_id: Annotated[str, Field(description="Local numeric id, 'autotrader:<uuid>', the source listing id, or the listing URL")], include_photos: bool = True) -> dict[str, Any]:
    """Full listing record with price history, change events, description flags, vehicle link and same-vehicle candidates."""
    from carsearch.analysis.listing_report import get_listing_report

    rep = get_listing_report(listing_id, include_photos=include_photos)
    return rep or {"error": "not found", "listing_id": listing_id}


@app.tool()
def get_vehicle(vehicle_id: int) -> dict[str, Any]:
    """A physical vehicle (dedupe cluster) with all listings that were matched to it across marketplaces/time."""
    from sqlalchemy import select

    from carsearch.database.engine import session_scope
    from carsearch.database.schema import Listing, Vehicle
    from carsearch.search.serialize import listing_summary, vehicle_dict

    with session_scope() as s:
        v = s.get(Vehicle, vehicle_id)
        if not v:
            return {"error": "not found"}
        rows = s.execute(select(Listing).where(Listing.vehicle_id == vehicle_id).order_by(Listing.first_seen)).scalars().all()
        return {"vehicle": vehicle_dict(v), "listings": [listing_summary(r) for r in rows]}


@app.tool()
def get_new_listings(since: Annotated[str, Field(description="'24h', '48h', '7d' or ISO timestamp")] = "24h", provinces: Province = None, location: Location = None, radius_km: Radius = None, price_max: Optional[float] = None, make: Optional[str] = None, model: Optional[str] = None, transmission: Optional[str] = None, seller_type: Optional[str] = None, keywords: Optional[str] = None, limit: Limit = 50, offset: Offset = 0) -> dict[str, Any]:
    """Listings first observed since a given time (newest first)."""
    from carsearch.database.engine import session_scope
    from carsearch.search.engine import LocalSearch

    q = _sq(newly_listed_since=since, provinces=provinces, location=location, radius_km=radius_km, price_max=price_max, make=make, model=model, transmission=transmission, seller_type=seller_type, keywords=keywords, limit=limit, offset=offset, sort="newest")
    with session_scope() as s:
        return LocalSearch(s).search(q).as_dict()


@app.tool()
def get_price_history(listing_id: str) -> dict[str, Any]:
    """Price/mileage/status snapshots and the derived summary (days on market, drops, absolute/percent change)."""
    from carsearch.analysis.listing_report import get_history

    h = get_history(listing_id)
    return h or {"error": "not found"}


@app.tool()
def get_listing_changes(since: Annotated[str, Field(description="Window: '24h', '7d', ISO")] = "24h", event_types: Annotated[Optional[list[str]], Field(description="Filter: new_listing, price_drop, price_increase, removed, not_observed, relisted, description_changed, seller_changed, mileage_changed")] = None, listing_id: Optional[str] = None, provinces: Province = None, price_max: Optional[float] = None, make: Optional[str] = None, model: Optional[str] = None, limit: Limit = 100, offset: Offset = 0) -> dict[str, Any]:
    """Change events across the database (or for one listing) within a window."""
    from sqlalchemy import select

    from carsearch.analysis.listing_report import resolve_listing_id
    from carsearch.database.engine import session_scope
    from carsearch.database.schema import Listing, ListingEvent
    from carsearch.search.engine import parse_since
    from carsearch.search.serialize import event_dict, listing_summary

    since_dt = parse_since(since)
    with session_scope() as s:
        q = select(ListingEvent, Listing).join(Listing, Listing.id == ListingEvent.listing_id).where(ListingEvent.observed_at >= since_dt)
        if event_types:
            q = q.where(ListingEvent.event_type.in_(event_types))
        if listing_id:
            lid = resolve_listing_id(s, listing_id)
            q = q.where(ListingEvent.listing_id == (lid or -1))
        if provinces:
            q = q.where(Listing.province.in_([p.upper() for p in provinces]))
        if price_max is not None:
            q = q.where(Listing.price_cad <= price_max)
        if make:
            q = q.where(Listing.make.ilike(make))
        if model:
            q = q.where(Listing.model.ilike(f"%{model}%") | Listing.trim.ilike(f"%{model}%"))
        rows = s.execute(q.order_by(ListingEvent.observed_at.desc()).offset(offset).limit(limit)).all()
        return {"since": since_dt.isoformat(), "count": len(rows), "offset": offset, "items": [{**event_dict(e), "listing": listing_summary(l)} for e, l in rows]}


@app.tool()
def get_comparables(listing_id: Optional[str] = None, make: Optional[str] = None, model: Optional[str] = None, year: Optional[int] = None, generation: Optional[str] = None, trim: Optional[str] = None, mileage_km: Optional[int] = None, transmission: Optional[str] = None, drivetrain: Optional[str] = None, province: Optional[str] = None, seller_type: Optional[str] = None, price_cad: Annotated[Optional[float], Field(description="Asking price to position against comparables (e.g. the $6,200 Audi TT)")] = None, include_list: bool = True) -> dict[str, Any]:
    """Comparable-price analysis: sample size, median/mean/quartiles, mileage-adjusted median, manual/AWD/dealer premiums, subject percentile and methodology. Pass a listing_id OR a vehicle spec."""
    from carsearch.analysis.comps import Subject, comparables, comparables_for_listing
    from carsearch.database.engine import session_scope

    if listing_id:
        res = comparables_for_listing(listing_id, include_list=include_list)
        return res or {"error": "listing not found"}
    if not (make and model):
        return {"error": "provide listing_id or at least make and model"}
    subj = Subject(make=make, model=model, year=year, generation=generation, trim=trim, mileage_km=mileage_km, transmission=transmission, drivetrain=drivetrain, province=province, seller_type=seller_type, price_cad=price_cad)
    with session_scope() as s:
        return comparables(s, subj, include_list=include_list)


@app.tool()
def compare_cars(listing_ids: Annotated[list[str], Field(description="2-10 listing ids to compare side by side", min_length=2, max_length=10)], profile: ProfileArg = "default") -> dict[str, Any]:
    """Side-by-side comparison of several listings: key facts, comps position, project score, deal signals and description risk flags."""
    from carsearch.analysis.listing_report import analyze_listing

    items = []
    for lid in listing_ids:
        a = analyze_listing(lid, profile=profile, include_comparables_list=False)
        if a is None:
            items.append({"listing_id": lid, "error": "not found"})
            continue
        l = a["listing"]
        items.append({
            "listing_id": l["id"], "title": l["title"], "url": l["url"], "price_cad": l["price_cad"], "mileage_km": l["mileage_km"], "year": l["year"], "transmission": l["transmission"], "drivetrain": l["drivetrain"], "seller_type": l["seller_type"], "city": l["city"], "province": l["province"], "days_on_market": l["days_on_market"], "price_drops": l["price_drops"], "vin": l["vin"],
            "vs_comparables_pct": (a["comparables"] or {}).get("subject_position", {}).get("diff_from_mileage_adjusted_median_pct"), "comparables_n": (a["comparables"] or {}).get("sample_size"),
            "project_score": a["project_score"]["total"], "score_components": {k: v["score"] for k, v in a["project_score"]["components"].items()},
            "deal_score": a["deal"]["deal_score"], "deal_reasons": a["deal"]["reasons"][:4], "risks": a["deal"]["risks"][:4],
            "risk_flags": a["description_flags"]["summary"].get("risk_flag_names", []), "positive_flags": a["description_flags"]["summary"].get("positive_flag_names", []),
        })
    ranked = sorted([i for i in items if "error" not in i], key=lambda i: -(i["project_score"] or 0))
    return {"profile": profile if isinstance(profile, str) else "custom", "items": items, "ranking_by_project_score": [i["listing_id"] for i in ranked]}


@app.tool()
def find_deals(provinces: Province = None, location: Location = None, radius_km: Radius = None, price_max: Optional[float] = None, price_min: Optional[float] = None, make: Optional[str] = None, model: Optional[str] = None, transmission: Optional[str] = None, seller_type: Optional[str] = None, year_min: Optional[int] = None, year_max: Optional[int] = None, keywords: Optional[str] = None, since: Annotated[Optional[str], Field(description="Only listings that appeared since ('48h','7d')")] = None, profile: ProfileArg = "default", exclude_flags: Annotated[Optional[list[str]], Field(description="Drop listings whose description triggers any of these flags, e.g. ['salvage_title','frame_rust','rebuilt_title','doesnt_run','flood_or_water']")] = None, sort_by: Annotated[str, Field(description="deal (default) | project (rank by project-car score under profile) | combined")] = "deal", min_deal_score: float = 0, limit: Limit = 25, candidate_limit: Annotated[int, Field(description="How many newest matching listings to score (cost grows linearly)", ge=1, le=1000)] = 300) -> dict[str, Any]:
    """Rank listings by deal signals and/or project-car score: comps position, price drops, time on market, seller, description risk flags — each item carries reasons, risks, risk_flags, project_score. Use sort_by='project' + a profile to answer 'best project cars'."""
    from carsearch.analysis.deals import find_deals as _fd

    return _fd(provinces=provinces, location=location, radius_km=radius_km, max_price=price_max, min_price=price_min, make=make, model=model, transmission=transmission, seller_type=seller_type, year_min=year_min, year_max=year_max, keywords=keywords, since=since, profile=profile, limit=limit, candidate_limit=candidate_limit, min_deal_score=min_deal_score, exclude_flags=exclude_flags, sort_by=sort_by)


@app.tool()
def find_price_drops(min_pct: float = 10.0, since: str = "7d", provinces: Province = None, location: Location = None, radius_km: Radius = None, price_max: Optional[float] = None, make: Optional[str] = None, model: Optional[str] = None, transmission: Optional[str] = None, limit: Limit = 50, offset: Offset = 0) -> dict[str, Any]:
    """Listings whose asking price dropped by >= min_pct within the window (single or cumulative drops)."""
    from carsearch.analysis.market import find_price_drops as _fpd

    return _fpd(min_pct=min_pct, since=since, provinces=provinces, max_price=price_max, make=make, model=model, transmission=transmission, limit=limit, offset=offset, location=location, radius_km=radius_km)


@app.tool()
def find_long_sitting_listings(min_days: float = 30, min_price_drops: Annotated[int, Field(description="e.g. 2 = seller already cut the price twice")] = 0, provinces: Province = None, location: Location = None, radius_km: Radius = None, price_max: Optional[float] = None, make: Optional[str] = None, model: Optional[str] = None, transmission: Optional[str] = None, limit: Limit = 50, offset: Offset = 0) -> dict[str, Any]:
    """Active listings on the market for at least min_days (optionally with several price cuts)."""
    from carsearch.analysis.market import find_long_sitting

    return find_long_sitting(min_days=min_days, min_price_drops=min_price_drops, provinces=provinces, make=make, model=model, max_price=price_max, transmission=transmission, limit=limit, offset=offset, location=location, radius_km=radius_km)


@app.tool()
def analyze_listing(listing_id: str, profile: ProfileArg = "default", include_images: Annotated[bool, Field(description="Also cache photos and run the (pluggable) image-analysis hook")] = False, include_comparables_list: bool = False) -> dict[str, Any]:
    """Everything about one listing: full record, price history, description risk/positive flags with evidence, comparables, project-car score with component explanations, deal signals."""
    from carsearch.analysis.listing_report import analyze_listing as _al

    res = _al(listing_id, profile=profile, include_images=include_images, include_comparables_list=include_comparables_list)
    return res or {"error": "not found"}


@app.tool()
def score_listing(listing_id: str, profile: ProfileArg = "default") -> dict[str, Any]:
    """Project-car score (0-100) with per-component scores/weights/explanations under a named or custom profile."""
    from carsearch.scoring.engine import score_listing_by_id

    return score_listing_by_id(listing_id, profile=profile) or {"error": "not found"}


@app.tool()
def analyze_market(
    metric: Annotated[str, Field(description="summary | price_over_time | price_by_mileage | price_distribution | manual_premium | awd_premium | dealer_vs_private | long_sitting | cheapening | turnover")] = "summary",
    make: Optional[str] = None, model: Optional[str] = None, generation: Optional[str] = None, year_min: Optional[int] = None, year_max: Optional[int] = None,
    provinces: Province = None, transmission: Optional[str] = None, seller_type: Optional[str] = None,
    group_by: Annotated[Optional[str], Field(description="For summary: province | seller_type | transmission | month | year | generation | make | model | mileage_band | drivetrain | body_style")] = None,
    days: Annotated[int, Field(description="Lookback window in days", ge=1, le=3650)] = 365, status: Annotated[str, Field(description="any | active")] = "any", price_max: Optional[float] = None, price_min: Optional[float] = None, keywords: Optional[str] = None,
) -> dict[str, Any]:
    """Market analytics: median prices over time / by mileage / by group, manual & AWD premiums, dealer vs private, cheapening models, turnover, long-sitting."""
    from carsearch.analysis.market import analyze_market as _am

    return _am(metric=metric, make=make, model=model, generation=generation, year_min=year_min, year_max=year_max, provinces=provinces, transmission=transmission, seller_type=seller_type, group_by=group_by, days=days, status=status, price_max=price_max, price_min=price_min, keywords=keywords)


@app.tool()
def list_saved_searches() -> dict[str, Any]:
    """Saved (monitored) searches with schedule state."""
    from carsearch.monitoring.saved_searches import list_saved_searches as _ls

    return {"items": _ls()}


@app.tool()
def create_saved_search(
    name: str,
    params: Annotated[dict[str, Any], Field(description="SearchParams JSON: make, model, min_year, max_year, min_price, max_price, max_mileage, transmission, drivetrain, body_style, seller_type, city, postal_code, province, radius_km, keywords, max_pages")],
    interval_minutes: Annotated[int, Field(ge=15, le=10080)] = 360,
    alert_rules: Annotated[Optional[dict[str, Any]], Field(description="e.g. {price_drop_pct: 10, target_price: 6500, min_deal_score: 65, min_project_score: 70, rare_manual: true, new_listing: true}")] = None,
    scoring_profile: Optional[str] = None,
    provider: str = "autotrader",
    fetch_details: bool = True,
    notes: Optional[str] = None,
) -> dict[str, Any]:
    """Create or update a saved search that the scheduler reruns; alerts fire on new matches, price drops, deals."""
    from carsearch.monitoring.saved_searches import create_saved_search as _cs

    return _cs(name=name, params=params, interval_minutes=interval_minutes, alert_rules=alert_rules, scoring_profile=scoring_profile, provider=provider, fetch_details=fetch_details, notes=notes)


@app.tool()
def run_saved_search(name_or_id: str, max_pages: Optional[int] = None) -> dict[str, Any]:
    """Run a saved search now: crawls incrementally, returns new listings (with deal/project scores) and any alerts triggered."""
    from carsearch.monitoring.saved_searches import run_saved_search as _rs

    return _rs(name_or_id, max_pages=max_pages)


@app.tool()
def delete_saved_search(name_or_id: str) -> dict[str, Any]:
    """Delete a saved search."""
    from carsearch.monitoring.saved_searches import delete_saved_search as _ds

    return {"deleted": _ds(name_or_id)}


@app.tool()
def get_alerts(since: str = "7d", rule: Optional[str] = None, limit: Limit = 50) -> dict[str, Any]:
    """Recent alerts (new matches, price drops, target price, rare manuals, deal scores) with reasons."""
    from carsearch.notifications.alerts import list_alerts

    return {"items": list_alerts(since=since, limit=limit, rule=rule)}


@app.tool()
def get_status(check_providers: bool = False) -> dict[str, Any]:
    """Collector health: DB counts by source/province, recent runs, HTTP metrics, provider capabilities."""
    from carsearch.monitoring.status import system_status

    return system_status(check_providers=check_providers)


@app.tool()
def get_generation_codes() -> dict[str, Any]:
    """Supported generation/chassis labels per make/model (for the `generation` filter) and scoring profiles."""
    from carsearch.normalization.normalize import _generation_rules
    from carsearch.scoring.engine import list_profiles

    rules = [{"make": r["make"], "model_pattern": r["model_re"].pattern, "generations": [{"years": [lo, hi], "label": lab} for lo, hi, lab in r["ranges"]]} for r in _generation_rules()]
    return {"generations": rules, "scoring_profiles": list_profiles()}


@app.tool()
def analyze_listing_images(listing_id: str, force: bool = False) -> dict[str, Any]:
    """Cache the listing's photos (sha256 + perceptual hash) and run the pluggable vision backend (checklist: rust, rockers, paint mismatch, damage, interior, warning lights, mods, tires, stance, engine bay)."""
    from carsearch.images.pipeline import analyze_listing_images as _ai

    return _ai(listing_id, force=force)


def serve(transport: str = "stdio", port: int = 8765) -> None:
    if transport == "stdio":
        app.run("stdio")
    elif transport == "sse":
        app.run("sse", host="127.0.0.1", port=port)
    else:
        app.run("streamable-http", host="127.0.0.1", port=port)


if __name__ == "__main__":  # pragma: no cover
    serve()
