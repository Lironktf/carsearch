"""AutoTrader.ca provider.

Collection method (see docs/providers.md): AutoTrader.ca runs on the AutoScout24
"search funnel" (Next.js). Search results and detail pages embed complete JSON in
`__NEXT_DATA__`, and the same JSON is served directly by
`/_next/data/<buildId>/legacyTrader/<slug-path>.json?...` (search) and
`/_next/data/<buildId>/details/<slug>.json` (detail). No cookies, tokens or
JavaScript execution are required; only a normal browser User-Agent.

The build id changes on every deploy; we cache it in the DB and refresh it
transparently when the data endpoint returns 404.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, Iterator, Optional
from urllib.parse import quote, urlencode

from carsearch.config.settings import get_settings
from carsearch.database.engine import session_scope
from carsearch.database.schema import KeyValue, utcnow
from carsearch.http.client import HttpError, PoliteClient, get_client
from carsearch.logging_setup import get_logger
from carsearch.models import (
    BodyStyle,
    Drivetrain,
    FuelType,
    ProviderCapabilities,
    SearchParams,
    SellerType,
    Transmission,
    VehicleListing,
)
from carsearch.providers.autotrader.parser import BASE_URL, SOURCE, extract_next_data, parse_detail, parse_search_listing
from carsearch.providers.base import BaseProvider, ParseIssue, ProviderError, SearchPage

log = get_logger(__name__)

KV_BUILD_ID = "autotrader.build_id"
KV_TAXONOMY = "autotrader.taxonomy"

BODY_CODES = {BodyStyle.HATCHBACK: 1, BodyStyle.CONVERTIBLE: 2, BodyStyle.COUPE: 3, BodyStyle.WAGON: 5, BodyStyle.SEDAN: 6, BodyStyle.MINIVAN: 12, BodyStyle.SUV: 14, BodyStyle.PICKUP: 15}
FUEL_CODES = {FuelType.GASOLINE: "B", FuelType.DIESEL: "D", FuelType.ELECTRIC: "E", FuelType.HYBRID: "2", FuelType.FLEX: "F", FuelType.LPG: "L", FuelType.CNG: "C"}
DRIVE_CODES = {Drivetrain.AWD: "A", Drivetrain.FWD: "F", Drivetrain.RWD: "R", Drivetrain.FOUR_WD: "X"}
SORTS = {
    "newest": ("age", "1"),
    "oldest": ("age", "0"),
    "price_asc": ("price", "0"),
    "price_desc": ("price", "1"),
    "mileage_asc": ("mileage", "0"),
    "year_desc": ("model_year", "1"),
    "distance": ("distance", "0"),
    "relevance": ("standard", "0"),
}
PAGE_SIZE = 20
HARD_PAGE_CAP = 200


def slugify(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r"[\s/]+", "-", s)
    s = re.sub(r"[^a-z0-9\-\.]", "", s)
    return re.sub(r"-{2,}", "-", s).strip("-")


class AutoTraderProvider(BaseProvider):
    name = SOURCE

    def __init__(self, client: PoliteClient | None = None):
        self.settings = get_settings()
        self.client = client or get_client(SOURCE)
        self._build_id: Optional[str] = None
        self._taxonomy: Optional[dict[str, Any]] = None
        self._last_health: dict[str, Any] = {"provider": SOURCE, "status": "unknown"}

    # ------------------------------------------------------------------ meta
    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            name=SOURCE,
            supports_search=True,
            supports_detail=True,
            supports_radius=True,
            supports_seller_type=True,
            supports_transmission=True,
            supports_keywords=False,
            supports_province=False,
            max_pages=HARD_PAGE_CAP,
            notes="Province filtering is done locally (server supports lat/lon radius only). Keyword filtering is local. Max 200 pages x 20 = 4000 listings per query; split by price/year to see more.",
        )

    # --------------------------------------------------------------- build id
    def _kv_get(self, key: str) -> Optional[dict[str, Any]]:
        with session_scope() as s:
            row = s.get(KeyValue, key)
            return dict(row.value) if row else None

    def _kv_set(self, key: str, value: dict[str, Any]) -> None:
        with session_scope() as s:
            row = s.get(KeyValue, key)
            if row is None:
                s.add(KeyValue(key=key, value=value))
            else:
                row.value = value
                row.updated_at = utcnow()

    def build_id(self, refresh: bool = False) -> str:
        if self._build_id and not refresh:
            return self._build_id
        if not refresh:
            cached = self._kv_get(KV_BUILD_ID)
            if cached and cached.get("build_id"):
                self._build_id = cached["build_id"]
                return self._build_id
        # Fetch a light HTML search page and read the Next.js build id (+ taxonomy while we're here)
        url = f"{BASE_URL}/cars/ot_used?atype=C&cy=CA&priceto=1000"
        resp = self.client.get(url, cache_ttl_s=0)
        data = extract_next_data(resp.text)
        if not data or not data.get("buildId"):
            raise ProviderError("Could not find __NEXT_DATA__/buildId on AutoTrader search page - site layout may have changed")
        self._build_id = data["buildId"]
        self._kv_set(KV_BUILD_ID, {"build_id": self._build_id, "fetched_at": utcnow().isoformat()})
        tx = (data.get("props", {}).get("pageProps", {}) or {}).get("taxonomy")
        if tx:
            self._store_taxonomy(tx)
        log.info("autotrader.build_id", build_id=self._build_id)
        return self._build_id

    # --------------------------------------------------------------- taxonomy
    def _store_taxonomy(self, tx: dict[str, Any]) -> None:
        makes = {m["label"]: m["value"] for m in tx.get("makesSorted", []) if "label" in m}
        model_groups: dict[str, list[dict[str, Any]]] = {}
        for make_id, models in (tx.get("modelGroups") or {}).items():
            model_groups[str(make_id)] = [{"label": m.get("label"), "value": m.get("value")} for m in models]
        slim = {"makes": makes, "model_groups": model_groups, "fetched_at": utcnow().isoformat()}
        self._taxonomy = slim
        self._kv_set(KV_TAXONOMY, slim)

    def taxonomy(self) -> dict[str, Any]:
        if self._taxonomy is None:
            self._taxonomy = self._kv_get(KV_TAXONOMY) or {}
        if not self._taxonomy:
            self.build_id(refresh=True)
            self._taxonomy = self._kv_get(KV_TAXONOMY) or {}
        return self._taxonomy

    def resolve_make_model(self, make: Optional[str], model: Optional[str]) -> tuple[Optional[str], Optional[str]]:
        """Return (make_slug, model_slug) using the site taxonomy where possible."""
        if not make:
            return None, None
        tx = self.taxonomy()
        makes: dict[str, int] = tx.get("makes", {})
        make_label = None
        for label in makes:
            if label.lower() == make.lower() or slugify(label) == slugify(make):
                make_label = label
                break
        if make_label is None:
            # loose alias match
            for label in makes:
                if make.lower().replace("-", " ") in label.lower().replace("-", " "):
                    make_label = label
                    break
        make_slug = slugify(make_label or make)
        if not model:
            return make_slug, None
        model_slug = None
        if make_label is not None:
            groups = tx.get("model_groups", {}).get(str(makes[make_label]), [])
            wanted = model.lower().replace("-", " ").replace("_", " ")
            for g in groups:
                lbl = (g.get("label") or "").lower().replace("-", " ")
                if lbl == wanted:
                    model_slug = slugify(g["label"])
                    break
            if model_slug is None:
                for g in groups:  # e.g. "328i" -> "3 Series" is not resolvable this way; "TT RS" -> "TT" is
                    lbl = (g.get("label") or "").lower().replace("-", " ")
                    if lbl and (wanted.startswith(lbl + " ") or lbl.startswith(wanted + " ")):
                        model_slug = slugify(g["label"])
                        break
        return make_slug, model_slug or slugify(model)

    # ------------------------------------------------------------- URL builder
    def build_query(self, params: SearchParams, page: int) -> dict[str, str]:
        q: dict[str, str] = {"atype": "C", "cy": "CA"}
        if params.min_price is not None:
            q["pricefrom"] = str(int(params.min_price))
        if params.max_price is not None:
            q["priceto"] = str(int(params.max_price))
        if params.min_year:
            q["myfrom"] = str(params.min_year)
        if params.max_year:
            q["myto"] = str(params.max_year)
        if params.min_mileage is not None:
            q["kmfrom"] = str(int(params.min_mileage))
        if params.max_mileage is not None:
            q["kmto"] = str(int(params.max_mileage))
        if params.transmission == Transmission.MANUAL:
            q["gear"] = "M"
        elif params.transmission in (Transmission.AUTOMATIC, Transmission.CVT, Transmission.DCT):
            q["gear"] = "A"
        if params.seller_type == SellerType.PRIVATE:
            q["custtype"] = "P"
        elif params.seller_type == SellerType.DEALER:
            q["custtype"] = "D"
        if params.fuel_type in FUEL_CODES:
            q["fuel"] = FUEL_CODES[params.fuel_type]
        if params.body_style in BODY_CODES:
            q["body"] = str(BODY_CODES[params.body_style])
        if params.drivetrain in DRIVE_CODES:
            q["drivetrain"] = DRIVE_CODES[params.drivetrain]
        if params.latitude is not None and params.longitude is not None:
            q["lat"] = f"{params.latitude:.5f}"
            q["lon"] = f"{params.longitude:.5f}"
            q["zipr"] = str(int(params.radius_km or 100))
        elif params.postal_code or params.city:
            q["zip"] = params.postal_code or params.city or ""
            q["zipr"] = str(int(params.radius_km or 100))
        q["damaged_listing"] = "include" if params.include_damaged else "exclude"
        sort_key = params.sort if params.sort in SORTS else ("newest" if params.newest_first else "relevance")
        if sort_key == "distance" and "lat" not in q and "zip" not in q:
            sort_key = "newest"
        s, d = SORTS[sort_key]
        q["sort"] = s
        q["desc"] = d
        if page > 1:
            q["page"] = str(page)
        return q

    def build_path(self, params: SearchParams) -> list[str]:
        make_slug, model_slug = self.resolve_make_model(params.make, params.model)
        parts = ["cars"]
        if make_slug:
            parts.append(make_slug)
            if model_slug:
                parts.append(model_slug)
        parts.append("ot_used")
        return parts

    def search_url(self, params: SearchParams, page: int, path: list[str] | None = None) -> str:
        path = path or self.build_path(params)
        q = self.build_query(params, page)
        qs = urlencode(q, quote_via=quote) + "&" + "&".join(f"slug={quote(p)}" for p in path)
        return f"{BASE_URL}/_next/data/{self.build_id()}/legacyTrader/{'/'.join(path)}.json?{qs}"

    def html_search_url(self, params: SearchParams, page: int = 1) -> str:
        path = self.build_path(params)
        return f"{BASE_URL}/{'/'.join(path)}?{urlencode(self.build_query(params, page), quote_via=quote)}"

    # ------------------------------------------------------------------ fetch
    def _fetch_next_json(self, url: str, *, cache_ttl_s: int, force_refresh: bool) -> tuple[dict[str, Any], bool]:
        """GET a Next.js data URL. On 404 (stale build id) refresh the build id once and retry."""
        try:
            resp = self.client.get(url, headers={"x-nextjs-data": "1", "Accept": "application/json"}, cache_ttl_s=cache_ttl_s, force_refresh=force_refresh, expect_json=True)
        except HttpError as e:
            if e.status_code == 404:
                old = self._build_id
                new = self.build_id(refresh=True)
                if new != old:
                    url = url.replace(f"/_next/data/{old}/", f"/_next/data/{new}/") if old else url
                    resp = self.client.get(url, headers={"x-nextjs-data": "1", "Accept": "application/json"}, cache_ttl_s=cache_ttl_s, force_refresh=True, expect_json=True)
                else:
                    raise
            else:
                raise
        try:
            return resp.json(), resp.from_cache
        except json.JSONDecodeError as e:
            raise ProviderError(f"Non-JSON response from {url}: {e}")

    def search_pages(self, params: SearchParams, *, start_page: int = 1, max_pages: Optional[int] = None, force_refresh: bool = False) -> Iterator[SearchPage]:
        limit = max_pages or self.settings.default_page_limit
        page = max(1, start_page)
        pages_yielded = 0
        path = self.build_path(params)
        total_pages: Optional[int] = None
        while pages_yielded < limit:
            url = self.search_url(params, page, path)
            try:
                data, from_cache = self._fetch_next_json(url, cache_ttl_s=self.client.config.cache_ttl_s, force_refresh=force_refresh)
            except HttpError as e:
                if e.status_code == 404 and len(path) == 4:
                    # model slug not recognised: fall back to make-only search (local filtering handles model)
                    log.warning("autotrader.model_slug_404", path=path)
                    path = path[:2] + ["ot_used"]
                    continue
                raise
            pp = data.get("pageProps") or {}
            if "listings" not in pp:
                raise ProviderError("AutoTrader search JSON missing 'listings' - site layout may have changed")
            items = pp.get("listings") or []
            total = pp.get("numberOfResults")
            total_pages = pp.get("numberOfPages")
            listings: list[VehicleListing] = []
            issues: list[ParseIssue] = []
            for item in items:
                try:
                    listings.append(parse_search_listing(item))
                except Exception as e:  # one bad listing must not kill the page
                    issues.append(ParseIssue(source_listing_id=str(item.get("id")) if isinstance(item, dict) else None, error=f"{type(e).__name__}: {e}", raw=item if isinstance(item, dict) else None))
            self._last_health = {"provider": SOURCE, "status": "ok", "checked_at": utcnow().isoformat(), "build_id": self._build_id}
            truncated = bool(total and total_pages and total > total_pages * PAGE_SIZE)
            yield SearchPage(provider=SOURCE, page=page, url=url, listings=listings, total_results=total, total_pages=total_pages, raw_page={"pageQuery": pp.get("pageQuery"), "listings": items, "numberOfResults": total, "numberOfPages": total_pages}, issues=issues, from_cache=from_cache, truncated=truncated)
            pages_yielded += 1
            if not items or (total_pages is not None and page >= total_pages) or page >= HARD_PAGE_CAP:
                break
            page += 1

    def fetch_detail(self, listing: VehicleListing | str, *, force_refresh: bool = False) -> VehicleListing:
        url = listing if isinstance(listing, str) else listing.canonical_url
        m = re.search(r"/offers/([^?#]+)", url)
        if not m:
            raise ProviderError(f"Not an AutoTrader offer URL: {url}")
        slug = m.group(1).strip("/")
        data_url = f"{BASE_URL}/_next/data/{self.build_id()}/details/{slug}.json"
        try:
            data, _ = self._fetch_next_json(data_url, cache_ttl_s=self.client.config.detail_cache_ttl_s, force_refresh=force_refresh)
            ld = (data.get("pageProps") or {}).get("listingDetails")
        except HttpError as e:
            if e.status_code == 404:
                # Listing might be gone, or the data route may not resolve; try the HTML page once.
                resp = self.client.get(url, cache_ttl_s=self.client.config.detail_cache_ttl_s, force_refresh=force_refresh)
                nd = extract_next_data(resp.text)
                ld = ((nd or {}).get("props") or {}).get("pageProps", {}).get("listingDetails")
                if not ld:
                    raise ProviderError(f"Listing not found or removed: {url}") from e
            else:
                raise
        if not ld:
            raise ProviderError(f"AutoTrader detail JSON missing 'listingDetails' for {url}")
        parsed = parse_detail(ld)
        if not parsed.canonical_url:
            parsed.canonical_url = url
        # SRP knows province; VDP sometimes only knows dealer region. Preserve what the caller had.
        if isinstance(listing, VehicleListing):
            parsed.province = parsed.province or listing.province
            parsed.city = parsed.city or listing.city
        return parsed

    def resolve_location(self, text: str) -> Optional[tuple[float, float, str]]:
        """Use AutoTrader's own zip/city resolver: the response echoes lat/lon in pageQuery."""
        q = {"atype": "C", "cy": "CA", "priceto": "500", "zip": text, "zipr": "10"}
        url = f"{BASE_URL}/_next/data/{self.build_id()}/legacyTrader/cars/ot_used.json?{urlencode(q, quote_via=quote)}&slug=cars&slug=ot_used"
        try:
            data, _ = self._fetch_next_json(url, cache_ttl_s=30 * 86400, force_refresh=False)
        except HttpError:
            return None
        pq = (data.get("pageProps") or {}).get("pageQuery") or {}
        try:
            lat, lon = float(pq["lat"]), float(pq["lon"])
        except (KeyError, TypeError, ValueError):
            return None
        return lat, lon, str(pq.get("zip") or text)

    def health(self) -> dict[str, Any]:
        t0 = time.monotonic()
        try:
            params = SearchParams(max_price=1000, max_pages=1)
            page = next(self.search_pages(params, max_pages=1, force_refresh=True))
            self._last_health = {"provider": SOURCE, "status": "ok", "checked_at": utcnow().isoformat(), "listings_on_page": len(page.listings), "total_results": page.total_results, "latency_ms": round((time.monotonic() - t0) * 1000), "build_id": self._build_id, "issues": len(page.issues)}
        except Exception as e:
            self._last_health = {"provider": SOURCE, "status": "error", "checked_at": utcnow().isoformat(), "error": f"{type(e).__name__}: {e}"}
        return self._last_health
