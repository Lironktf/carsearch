"""carsearch CLI (Typer)."""
from __future__ import annotations

import json
import sys
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from carsearch.config.settings import get_settings
from carsearch.logging_setup import setup_logging

app = typer.Typer(help="Canadian used-car search, monitoring and market-analysis platform.", no_args_is_help=True, pretty_exceptions_enable=False)
saved_app = typer.Typer(help="Saved searches (monitoring).")
app.add_typer(saved_app, name="saved")
console = Console(width=None if sys.stdout.isatty() else 220)


def _init(quiet: bool = False) -> None:
    s = get_settings()
    setup_logging(level=s.log_level, json_console=s.log_json, log_dir=s.log_dir, quiet_console=quiet)


def _print_json(obj) -> None:
    typer.echo(json.dumps(obj, indent=2, default=str))


def _fmt_price(v) -> str:
    return f"${v:,.0f}" if v is not None else "-"


def _fmt_km(v) -> str:
    return f"{v:,} km" if v is not None else "-"


def _listing_table(items: list[dict], title: str = "Listings", extra_cols: Optional[list[str]] = None) -> Table:
    t = Table(title=title, show_lines=False, expand=False)
    for c in ["id", "year", "make", "model", "trim", "gen", "price", "km", "trans", "drive", "seller", "city", "prov", "dom", "Δ%"] + (extra_cols or []):
        t.add_column(c, overflow="fold", max_width=18 if c in ("trim", "city") else None)
    for it in items:
        row = [
            str(it.get("id")), str(it.get("year") or ""), it.get("make") or "", it.get("model") or "", (it.get("trim") or "")[:18], it.get("generation") or "",
            _fmt_price(it.get("price_cad")), _fmt_km(it.get("mileage_km")), (it.get("transmission") or "")[:6], (it.get("drivetrain") or "")[:4], (it.get("seller_type") or "")[:7],
            (it.get("city") or "")[:16], it.get("province") or "", str(it.get("days_on_market") if it.get("days_on_market") is not None else ""), str(it.get("price_change_pct") if it.get("price_change_pct") else ""),
        ]
        for c in extra_cols or []:
            v = it.get(c)
            row.append("" if v is None else (f"{v:.1f}" if isinstance(v, float) else str(v)))
        t.add_row(*row)
    return t


# ----------------------------------------------------------------------------- crawl

@app.command()
def crawl(
    provider: str = typer.Argument("autotrader", help="Provider name (autotrader, cargurus, kijiji, facebook)"),
    make: Optional[str] = typer.Option(None), model: Optional[str] = typer.Option(None),
    min_year: Optional[int] = typer.Option(None), max_year: Optional[int] = typer.Option(None),
    min_price: Optional[float] = typer.Option(None), max_price: Optional[float] = typer.Option(None),
    max_mileage: Optional[int] = typer.Option(None), min_mileage: Optional[int] = typer.Option(None),
    transmission: Optional[str] = typer.Option(None, help="manual|automatic"),
    seller_type: Optional[str] = typer.Option(None, help="private|dealer"),
    body_style: Optional[str] = typer.Option(None), drivetrain: Optional[str] = typer.Option(None), fuel_type: Optional[str] = typer.Option(None),
    location: Optional[str] = typer.Option(None, help="City, postal code or 'City, PROV'"),
    province: Optional[str] = typer.Option(None, help="Province code; without --location searches the province centroid + covering radius"),
    radius_km: Optional[int] = typer.Option(None),
    sort: str = typer.Option("newest", help="newest|price_asc|price_desc|mileage_asc|distance|relevance"),
    max_pages: Optional[int] = typer.Option(None, help="Page limit (20 listings/page). Default from settings."),
    details: str = typer.Option("new", help="Detail-page policy: none|new|all"),
    stop_when_seen: int = typer.Option(0, help="Stop after N consecutive pages with nothing new/changed (incremental crawls)"),
    mark_missing: bool = typer.Option(False, help="After a complete crawl, mark active listings in scope that were not seen as not_observed"),
    force_refresh: bool = typer.Option(False, help="Bypass the HTTP cache"),
    resume: Optional[int] = typer.Option(None, help="Resume an interrupted run id"),
    exclude_damaged: bool = typer.Option(False),
    json_out: bool = typer.Option(False, "--json"),
):
    """Run a marketplace search and store/refresh listings with full history."""
    _init(quiet=json_out)
    from carsearch.collectors.crawler import resume_run, run_search
    from carsearch.models import BodyStyle, Drivetrain, FuelType, SearchParams, SellerType, Transmission

    if resume:
        summary = resume_run(resume)
    else:
        params = SearchParams(
            make=make, model=model, min_year=min_year, max_year=max_year, min_price=min_price, max_price=max_price, max_mileage=max_mileage, min_mileage=min_mileage,
            transmission=Transmission(transmission) if transmission else None, seller_type=SellerType(seller_type) if seller_type else None,
            body_style=BodyStyle(body_style) if body_style else None, drivetrain=Drivetrain(drivetrain) if drivetrain else None, fuel_type=FuelType(fuel_type) if fuel_type else None,
            city=None if (location and _is_postal(location)) else location, postal_code=location if (location and _is_postal(location)) else None, province=province, radius_km=radius_km,
            sort=sort, include_damaged=not exclude_damaged,
        )
        summary = run_search(provider, params, max_pages=max_pages, detail_policy=details, stop_when_seen=stop_when_seen, mark_missing=mark_missing, force_refresh=force_refresh)
    if json_out:
        _print_json(summary.as_dict())
    else:
        d = summary.as_dict()
        console.print(f"[bold]run #{d['run_id']}[/bold] {d['provider']} status=[cyan]{d['status']}[/cyan] pages={d['pages_completed']} seen={d['listings_seen']} added=[green]{d['listings_added']}[/green] updated=[yellow]{d['listings_updated']}[/yellow] unchanged={d['listings_unchanged']} failed={d['listings_failed']} details={d['details_fetched']} not_observed={d['marked_not_observed']} errors={d['errors']} total_results={d['total_results']} truncated={d['truncated']} in {d['duration_s']}s")
        drops = [e for e in d["events"] if e["type"] == "price_drop"]
        if drops:
            console.print(f"[yellow]{len(drops)} price drops[/yellow] e.g. " + ", ".join(f"#{e['listing_id']} {e['old']}→{e['new']} ({e.get('pct')}%)" for e in drops[:5]))
    if summary.status == "failed":
        raise typer.Exit(code=1)


def _is_postal(s: str) -> bool:
    import re

    return bool(re.match(r"^[A-Za-z]\d[A-Za-z]\s?(\d[A-Za-z]\d)?$", s.strip()))


@app.command()
def refresh(provider: str = typer.Argument("autotrader"), older_than_days: float = typer.Option(3.0), limit: int = typer.Option(200), json_out: bool = typer.Option(False, "--json")):
    """Re-check active listings not seen for N days via their detail page; mark removed on 404."""
    _init(quiet=json_out)
    from carsearch.collectors.crawler import refresh_stale_listings

    res = refresh_stale_listings(provider, older_than_days=older_than_days, limit=limit)
    _print_json(res) if json_out else console.print(res)


@app.command()
def details(provider: str = typer.Argument("autotrader"), limit: int = typer.Option(100), policy: str = typer.Option("new", help="new|all"), json_out: bool = typer.Option(False, "--json")):
    """Fetch detail pages (VIN, coordinates, drivetrain, features) for listings that lack them."""
    _init(quiet=json_out)
    from carsearch.collectors.crawler import enrich_details

    n = enrich_details(provider, policy=policy, limit=limit)
    _print_json({"fetched": n}) if json_out else console.print(f"fetched {n} detail pages")


# ----------------------------------------------------------------------------- search

def _query_from_opts(**kw):
    from carsearch.search.engine import SearchQuery

    provs = kw.pop("province", None)
    q = SearchQuery(**{k: v for k, v in kw.items() if v is not None})
    if provs:
        q.provinces = [p.strip() for p in provs.split(",") if p.strip()]
    return q


@app.command()
def search(
    make: Optional[str] = typer.Option(None), model: Optional[str] = typer.Option(None), trim: Optional[str] = typer.Option(None), generation: Optional[str] = typer.Option(None),
    min_year: Optional[int] = typer.Option(None), max_year: Optional[int] = typer.Option(None),
    min_price: Optional[float] = typer.Option(None), max_price: Optional[float] = typer.Option(None),
    max_mileage: Optional[int] = typer.Option(None), min_mileage: Optional[int] = typer.Option(None),
    transmission: Optional[str] = typer.Option(None), drivetrain: Optional[str] = typer.Option(None), fuel_type: Optional[str] = typer.Option(None), body_style: Optional[str] = typer.Option(None),
    seller_type: Optional[str] = typer.Option(None), province: Optional[str] = typer.Option(None, help="Comma-separated province codes"),
    location: Optional[str] = typer.Option(None), radius_km: Optional[float] = typer.Option(None),
    keywords: Optional[str] = typer.Option(None, help='e.g. "manual -salvage \\"one owner\\""'),
    max_days_on_market: Optional[float] = typer.Option(None), min_days_on_market: Optional[float] = typer.Option(None),
    since: Optional[str] = typer.Option(None, help="Newly listed since (24h, 7d, ISO)"),
    price_drop_min_pct: Optional[float] = typer.Option(None), min_price_drops: Optional[int] = typer.Option(None),
    status: str = typer.Option("active"), source: Optional[str] = typer.Option(None), exclude_damaged: bool = typer.Option(False),
    sort: str = typer.Option("newest"), limit: int = typer.Option(50), offset: int = typer.Option(0),
    live: bool = typer.Option(False, help="Also run the marketplace search first (crawl) then query locally"),
    max_pages: int = typer.Option(3, help="Pages to fetch when --live"),
    json_out: bool = typer.Option(False, "--json"),
):
    """Search the local historical database (optionally refreshing from the marketplace first)."""
    _init(quiet=json_out)
    from carsearch.database.engine import session_scope
    from carsearch.search.engine import LocalSearch

    q = _query_from_opts(make=make, model=model, trim=trim, generation=generation, year_min=min_year, year_max=max_year, price_min=min_price, price_max=max_price, mileage_max=max_mileage, mileage_min=min_mileage, transmission=transmission, drivetrain=drivetrain, fuel_type=fuel_type, body_style=body_style, seller_type=seller_type, province=province, location=location, radius_km=radius_km, keywords=keywords, max_days_on_market=max_days_on_market, min_days_on_market=min_days_on_market, newly_listed_since=since, price_drop_min_pct=price_drop_min_pct, min_price_drops=min_price_drops, status=status, source=source, exclude_damaged=exclude_damaged, sort=sort, limit=limit, offset=offset)
    if live:
        from carsearch.collectors.crawler import run_search

        run_search(source or "autotrader", q.to_search_params(), max_pages=max_pages, detail_policy="none")
    with session_scope() as s:
        res = LocalSearch(s).search(q)
    if json_out:
        _print_json(res.as_dict())
        return
    console.print(_listing_table(res.items, title=f"{res.total} matches (showing {len(res.items)})", extra_cols=["distance_km"] if res.resolved_location else None))
    for n in res.notes:
        console.print(f"[yellow]{n}[/yellow]")


@app.command()
def listing(listing_id: str = typer.Argument(..., help="Local id, or source:source_listing_id"), json_out: bool = typer.Option(False, "--json")):
    """Show one listing in full (with price history and detected flags)."""
    _init(quiet=True)
    from carsearch.analysis.listing_report import get_listing_report

    rep = get_listing_report(listing_id)
    if rep is None:
        console.print("[red]not found[/red]")
        raise typer.Exit(1)
    if json_out:
        _print_json(rep)
        return
    l = rep["listing"]
    console.print(f"[bold]{l['title']}[/bold]  {_fmt_price(l['price_cad'])}  {_fmt_km(l['mileage_km'])}  {l['transmission']}/{l['drivetrain']}  {l['city']}, {l['province']}  [{l['seller_type']}]  status={l['status']}  dom={l['days_on_market']}")
    console.print(l["url"])
    if l.get("vin"):
        console.print(f"VIN {l['vin']}   history: {l.get('history_report_url')}")
    console.print(f"first_seen={l['first_seen']} last_seen={l['last_seen']} created={l.get('listing_created_at')} price_changes={l.get('price_change_count')} drops={l['price_drops']}")
    if rep.get("price_history"):
        console.print("price history: " + " → ".join(f"{h['observed_at'][:10]}: {_fmt_price(h['price_cad'])}" for h in rep["price_history"]))
    flags = rep.get("description_flags", {}).get("flags", [])
    if flags:
        console.print("flags: " + ", ".join(f"[red]{f['flag']}[/red]({f['severity']})" for f in flags))
    if l.get("description"):
        console.print("\n" + l["description"][:1500])


@app.command()
def history(listing_id: str = typer.Argument(...), json_out: bool = typer.Option(False, "--json")):
    """Show snapshots and change events for a listing."""
    _init(quiet=True)
    from carsearch.analysis.listing_report import get_history

    h = get_history(listing_id)
    if h is None:
        console.print("[red]not found[/red]")
        raise typer.Exit(1)
    if json_out:
        _print_json(h)
        return
    t = Table(title=f"snapshots for #{h['listing_id']}")
    for c in ["observed_at", "price", "km", "status", "photos", "changes"]:
        t.add_column(c)
    for sn in h["snapshots"]:
        t.add_row(sn["observed_at"], _fmt_price(sn["price_cad"]), _fmt_km(sn["mileage_km"]), sn["status"], str(sn["photo_count"]), ",".join(sn["changes"]))
    console.print(t)
    for e in h["events"]:
        console.print(f"  {e['observed_at']} {e['type']} {e['old'] or ''} → {e['new'] or ''} {e['details'] or ''}")


@app.command()
def new(since: str = typer.Option("24h"), province: Optional[str] = typer.Option(None), max_price: Optional[float] = typer.Option(None), make: Optional[str] = typer.Option(None), model: Optional[str] = typer.Option(None), transmission: Optional[str] = typer.Option(None), limit: int = typer.Option(50), json_out: bool = typer.Option(False, "--json")):
    """Listings first observed since a given time (e.g. 24h, 7d)."""
    _init(quiet=json_out)
    from carsearch.database.engine import session_scope
    from carsearch.search.engine import LocalSearch

    q = _query_from_opts(newly_listed_since=since, province=province, price_max=max_price, make=make, model=model, transmission=transmission, limit=limit, sort="newest")
    with session_scope() as s:
        res = LocalSearch(s).search(q)
    _print_json(res.as_dict()) if json_out else console.print(_listing_table(res.items, title=f"{res.total} new since {since}"))


@app.command(name="price-drops")
def price_drops(min: float = typer.Option(10.0, "--min", help="Minimum drop percent"), since: str = typer.Option("7d"), province: Optional[str] = typer.Option(None), max_price: Optional[float] = typer.Option(None), make: Optional[str] = typer.Option(None), model: Optional[str] = typer.Option(None), limit: int = typer.Option(50), json_out: bool = typer.Option(False, "--json")):
    """Listings whose price dropped by at least --min percent within the window."""
    _init(quiet=json_out)
    from carsearch.analysis.market import find_price_drops

    res = find_price_drops(min_pct=min, since=since, provinces=[p.strip() for p in province.split(",")] if province else None, max_price=max_price, make=make, model=model, limit=limit)
    _print_json(res) if json_out else console.print(_listing_table(res["items"], title=f"{res['total']} price drops ≥{min}% since {since}", extra_cols=["drop_pct", "drop_cad"]))


@app.command()
def deals(province: Optional[str] = typer.Option(None), max_price: Optional[float] = typer.Option(None), min_price: Optional[float] = typer.Option(None), make: Optional[str] = typer.Option(None), model: Optional[str] = typer.Option(None), transmission: Optional[str] = typer.Option(None), location: Optional[str] = typer.Option(None), radius_km: Optional[float] = typer.Option(None), since: Optional[str] = typer.Option(None), profile: str = typer.Option("default"), sort_by: str = typer.Option("deal", help="deal|project|combined"), exclude_flags: Optional[str] = typer.Option(None, help="comma-separated description flags to exclude, e.g. salvage_title,frame_rust"), seller_type: Optional[str] = typer.Option(None), limit: int = typer.Option(25), json_out: bool = typer.Option(False, "--json")):
    """Rank potentially interesting listings by deal score and/or project-car score."""
    _init(quiet=json_out)
    from carsearch.analysis.deals import find_deals

    res = find_deals(provinces=[p.strip() for p in province.split(",")] if province else None, max_price=max_price, min_price=min_price, make=make, model=model, transmission=transmission, location=location, radius_km=radius_km, since=since, profile=profile, limit=limit, sort_by=sort_by, exclude_flags=[f.strip() for f in exclude_flags.split(",")] if exclude_flags else None, seller_type=seller_type)
    if json_out:
        _print_json(res)
        return
    console.print(_listing_table(res["items"], title=f"top {len(res['items'])} of {res['candidates']} candidates (sort={res['sort_by']})", extra_cols=["deal_score", "confidence", "project_score"]))
    for it in res["items"][:10]:
        console.print(f"  #{it['id']} score={it['deal_score']} conf={it['confidence']}: " + "; ".join(it["reasons"][:3]) + (("  [red]risks: " + "; ".join(it["risks"][:2]) + "[/red]") if it.get("risks") else ""))


@app.command()
def score(listing_id: str = typer.Argument(...), profile: str = typer.Option("default"), json_out: bool = typer.Option(False, "--json")):
    """Project-car score for a listing under a scoring profile."""
    _init(quiet=True)
    from carsearch.scoring.engine import score_listing_by_id

    res = score_listing_by_id(listing_id, profile=profile)
    if res is None:
        console.print("[red]not found[/red]")
        raise typer.Exit(1)
    if json_out:
        _print_json(res)
        return
    console.print(f"[bold]Project Car Score: {res['total']}/100[/bold]  (profile={res['profile']}, confidence={res['confidence']})")
    for k, v in res["components"].items():
        console.print(f"  {k:24s} {v['score']:>4}/10  w={v['weight']:<4} {v['explanation']}")


@app.command()
def comps(listing_id: str = typer.Argument(...), json_out: bool = typer.Option(False, "--json")):
    """Comparable-price analysis for a listing."""
    _init(quiet=True)
    from carsearch.analysis.comps import comparables_for_listing

    res = comparables_for_listing(listing_id)
    if res is None:
        console.print("[red]not found[/red]")
        raise typer.Exit(1)
    if json_out:
        _print_json(res)
        return
    console.print(json.dumps({k: v for k, v in res.items() if k != "comparables"}, indent=2, default=str))


@app.command()
def status(json_out: bool = typer.Option(False, "--json"), check_providers: bool = typer.Option(False, help="Perform a live provider health request")):
    """Collector health: DB counts, recent runs, HTTP metrics, provider health."""
    _init(quiet=True)
    from carsearch.monitoring.status import system_status

    st = system_status(check_providers=check_providers)
    if json_out:
        _print_json(st)
        return
    console.print(f"[bold]database[/bold] {st['database']['url']}")
    for k, v in st["database"]["counts"].items():
        console.print(f"  {k:20s} {v}")
    console.print("[bold]recent runs[/bold]")
    for r in st["recent_runs"]:
        console.print(f"  #{r['id']} {r['provider']} {r['status']} pages={r['pages_completed']} seen={r['listings_seen']} added={r['listings_added']} updated={r['listings_updated']} errors={r['error_count']} started={r['started_at']}")
    console.print("[bold]providers[/bold]")
    for p in st["providers"]:
        console.print(f"  {p}")
    console.print("[bold]http[/bold] " + json.dumps(st["http"]))
    console.print("[bold]saved searches[/bold] " + json.dumps(st["saved_searches"]))


@app.command()
def analyze(listing_id: str = typer.Argument(...), images: bool = typer.Option(False, help="Also run image analysis hook"), json_out: bool = typer.Option(False, "--json")):
    """Full analysis: description flags, comps, project score, deal score (and optional image analysis)."""
    _init(quiet=True)
    from carsearch.analysis.listing_report import analyze_listing

    res = analyze_listing(listing_id, include_images=images)
    if res is None:
        console.print("[red]not found[/red]")
        raise typer.Exit(1)
    _print_json(res)


@app.command()
def market(
    make: Optional[str] = typer.Option(None), model: Optional[str] = typer.Option(None), generation: Optional[str] = typer.Option(None),
    min_year: Optional[int] = typer.Option(None), max_year: Optional[int] = typer.Option(None), province: Optional[str] = typer.Option(None),
    transmission: Optional[str] = typer.Option(None), group_by: Optional[str] = typer.Option(None, help="province|seller_type|transmission|month|year|generation|make|model|mileage_band"),
    metric: str = typer.Option("summary", help="summary|price_over_time|price_by_mileage|manual_premium|dealer_vs_private|turnover|cheapening|long_sitting|price_distribution"),
    days: int = typer.Option(90), status: str = typer.Option("any"), json_out: bool = typer.Option(False, "--json"),
):
    """Market analytics over the historical database."""
    _init(quiet=True)
    from carsearch.analysis.market import analyze_market

    res = analyze_market(metric=metric, make=make, model=model, generation=generation, year_min=min_year, year_max=max_year, provinces=[p.strip() for p in province.split(",")] if province else None, transmission=transmission, group_by=group_by, days=days, status=status)
    _print_json(res)


@app.command()
def dedupe(limit: int = typer.Option(5000), json_out: bool = typer.Option(False, "--json")):
    """Re-run vehicle matching over recent listings; list unresolved candidates."""
    _init(quiet=True)
    from carsearch.database.engine import session_scope
    from carsearch.dedupe.engine import rescan_candidates

    with session_scope() as s:
        st = rescan_candidates(s, limit=limit)
    _print_json(st) if json_out else console.print(st)


@app.command()
def images(listing_id: str = typer.Argument(...), analyze: bool = typer.Option(False), json_out: bool = typer.Option(False, "--json")):
    """Download/cache and hash a listing's photos; optionally run the vision hook."""
    _init(quiet=True)
    from carsearch.images.pipeline import analyze_listing_images, cache_listing_images

    res = cache_listing_images(listing_id)
    if analyze:
        res["analysis"] = analyze_listing_images(listing_id)
    _print_json(res)


@app.command()
def geocode(limit: int = typer.Option(50), json_out: bool = typer.Option(False, "--json")):
    """Backfill coordinates for listings without them (seed cities, learned centroids, marketplace resolver)."""
    _init(quiet=json_out)
    from carsearch.geo.backfill import backfill_coordinates

    res = backfill_coordinates(limit_provider_lookups=limit)
    _print_json(res) if json_out else console.print(res)


@app.command()
def alerts(since: str = typer.Option("7d"), limit: int = typer.Option(50), json_out: bool = typer.Option(False, "--json")):
    """List recent alerts."""
    _init(quiet=True)
    from carsearch.notifications.alerts import list_alerts

    res = list_alerts(since=since, limit=limit)
    if json_out:
        _print_json(res)
        return
    for a in res:
        console.print(f"[{a['severity']}] {a['created_at']} {a['rule']} #{a['listing_id']}: {a['title']}  — " + "; ".join(a["reasons"][:3]))


@app.command()
def runs(limit: int = typer.Option(20), json_out: bool = typer.Option(False, "--json")):
    """List recent provider runs."""
    _init(quiet=True)
    from carsearch.monitoring.status import recent_runs

    res = recent_runs(limit)
    if json_out:
        _print_json(res)
        return
    for r in res:
        console.print(f"#{r['id']} {r['provider']} {r['status']} pages={r['pages_completed']} seen={r['listings_seen']} added={r['listings_added']} updated={r['listings_updated']} details={(r['stats'] or {}).get('details_fetched')} errors={r['error_count']} started={r['started_at']} finished={r['finished_at']}")


# ----------------------------------------------------------------------------- saved searches / scheduler

@saved_app.command("list")
def saved_list(json_out: bool = typer.Option(False, "--json")):
    _init(quiet=True)
    from carsearch.monitoring.saved_searches import list_saved_searches

    res = list_saved_searches()
    if json_out:
        _print_json(res)
        return
    for s in res:
        console.print(f"#{s['id']} [bold]{s['name']}[/bold] every {s['interval_minutes']}m enabled={s['enabled']} last_run={s['last_run_at']} runs={s['run_count']} params={json.dumps(s['params'])} alerts={json.dumps(s['alert_rules'])}")


@saved_app.command("create")
def saved_create(name: str = typer.Argument(...), params_json: str = typer.Argument(..., help='JSON of SearchParams, e.g. \'{"make":"BMW","model":"3 Series","max_price":8000,"transmission":"manual"}\''), interval_minutes: int = typer.Option(360), alert_rules: Optional[str] = typer.Option(None, help='JSON e.g. {"price_drop_pct":10,"max_price":7000,"min_deal_score":65}'), profile: Optional[str] = typer.Option(None), provider: str = typer.Option("autotrader"), fetch_details: bool = typer.Option(True)):
    _init(quiet=True)
    from carsearch.monitoring.saved_searches import create_saved_search

    res = create_saved_search(name=name, params=json.loads(params_json), interval_minutes=interval_minutes, alert_rules=json.loads(alert_rules) if alert_rules else None, scoring_profile=profile, provider=provider, fetch_details=fetch_details)
    _print_json(res)


@saved_app.command("run")
def saved_run(name_or_id: str = typer.Argument(...), max_pages: Optional[int] = typer.Option(None), json_out: bool = typer.Option(False, "--json")):
    _init(quiet=json_out)
    from carsearch.monitoring.saved_searches import run_saved_search

    res = run_saved_search(name_or_id, max_pages=max_pages)
    if json_out:
        _print_json(res)
        return
    console.print(json.dumps({k: v for k, v in res.items() if k not in ("new_listings", "alerts")}, indent=1, default=str))
    if res.get("new_listings"):
        console.print(_listing_table(res["new_listings"], title=f"{len(res['new_listings'])} new listings"))
    for a in res.get("alerts", []):
        console.print(f"[yellow]ALERT[/yellow] {a['rule']} #{a['listing_id']}: {a['title']} — " + "; ".join(a["reasons"][:3]))


@saved_app.command("delete")
def saved_delete(name_or_id: str = typer.Argument(...)):
    _init(quiet=True)
    from carsearch.monitoring.saved_searches import delete_saved_search

    _print_json({"deleted": delete_saved_search(name_or_id)})


@saved_app.command("seed")
def saved_seed():
    """Create the example saved searches from the project brief (idempotent)."""
    _init(quiet=True)
    from carsearch.monitoring.saved_searches import seed_default_searches

    _print_json(seed_default_searches())


@app.command()
def schedule(once: bool = typer.Option(False, help="Run every due saved search once and exit"), poll_seconds: int = typer.Option(60)):
    """Run the scheduler: periodically executes enabled saved searches and emits alerts."""
    _init()
    from carsearch.monitoring.scheduler import run_scheduler

    run_scheduler(once=once, poll_seconds=poll_seconds)


@app.command(name="serve-mcp")
def serve_mcp(transport: str = typer.Option("stdio", help="stdio|sse|streamable-http"), port: int = typer.Option(8765)):
    """Start the MCP server (stdio by default) exposing the platform to Claude / other agents."""
    _init(quiet=True)
    from carsearch.mcp.server import serve

    serve(transport=transport, port=port)


@app.command()
def providers():
    """List providers and their capabilities."""
    _init(quiet=True)
    from carsearch.providers import get_provider, list_providers

    for n in list_providers():
        console.print(json.dumps(get_provider(n).capabilities.model_dump(), indent=1))


@app.command(name="db-init")
def db_init():
    """Create/upgrade the database schema."""
    _init(quiet=True)
    from carsearch.database.engine import get_engine

    e = get_engine()
    console.print(f"database ready: {e.url}")


if __name__ == "__main__":  # pragma: no cover
    app()
