# Providers

Every marketplace lives in `src/carsearch/providers/<name>/` and implements
`BaseProvider` (`providers/base.py`):

```python
class BaseProvider:
    name: str
    capabilities -> ProviderCapabilities
    search_pages(params: SearchParams, start_page=1, max_pages=None, force_refresh=False) -> Iterator[SearchPage]
    fetch_detail(listing_or_url, force_refresh=False) -> VehicleListing   # is_detail=True
    resolve_location(text) -> (lat, lon, name) | None                     # optional
    health() -> dict
```

`SearchPage` carries the parsed `VehicleListing`s, the raw page payload (stored
compressed by the collector), per-listing `ParseIssue`s (a malformed listing
never kills a page), `total_results/total_pages` and a `truncated` flag when the
site caps the result set. Nothing outside the provider package may reference
marketplace field names: the collector, DB, search, scoring and MCP layers only
see `VehicleListing`.

Providers are registered in `providers/__init__.py`; `get_provider(name)`
returns a singleton. Adding one = new package + `register(...)` + fixtures/tests
+ a section here.

---

## AutoTrader.ca (implemented, primary)

### Findings (Phase 1 investigation, 2026-08-17)

AutoTrader.ca no longer runs its legacy ASP.NET search. It is served by the
**AutoScout24 "search funnel"** (Next.js) — the same platform as Kijiji Autos
was — with autoscout24.net image CDN URLs and AutoScout24-style query
parameters. Consequences:

* **Search results page (SRP)** — `https://www.autotrader.ca/cars/<make-slug>/<model-slug>/ot_used?<query>`.
  The HTML embeds the complete result set as JSON in `<script id="__NEXT_DATA__">`
  (`props.pageProps.listings[]`, `numberOfResults`, `numberOfPages`, `pageQuery`,
  and a full `taxonomy` block with make/model ids and filter enums).
* **JSON data route (used by the collector)** —
  `https://www.autotrader.ca/_next/data/<buildId>/legacyTrader/<path>.json?<query>&slug=cars&slug=<make>&slug=<model>&slug=ot_used`
  returns the same `pageProps` (~100–130 KB/page instead of ~750 KB HTML). No
  cookies, tokens or JS execution required; a normal browser `User-Agent` and
  `Accept` header suffice. `x-nextjs-data: 1` is sent for parity with the site.
* **Detail page (VDP)** — `https://www.autotrader.ca/offers/<slug>-<uuid>`; JSON at
  `https://www.autotrader.ca/_next/data/<buildId>/details/<slug>-<uuid>.json`
  → `pageProps.listingDetails` (full vehicle spec, equipment, `location.latitude/longitude`,
  seller/phones, `createdTimestampWithOffset`, `vehicleReport.carfax.reportUrlEn`
  which contains the **VIN** as a query parameter for dealer listings, `status`).
* **buildId** changes on every deploy (`as24-search-funnel_main-<timestamp>`). We
  read it from any SRP HTML page, cache it in `kv_store`, and transparently
  refresh it when a data route returns 404.
* **Query parameters** (verified live): `atype=C&cy=CA`, `pricefrom/priceto`,
  `myfrom/myto` (model year; the server applies it loosely, so we also filter
  locally), `kmfrom/kmto`, `gear=M|A`, `custtype=P|D`, `fuel`, `body`,
  `drivetrain`, `cylinders`, `damaged_listing=include|exclude`,
  `sort=age|price|mileage|model_year|distance|standard` + `desc=0|1`,
  `page=N`, location by `zip=<city or postal code>&zipr=<km>` **or** directly
  `lat=&lon=&zipr=` (radius up to at least 1000 km works). When `zip` is used the
  response echoes resolved `lat/lon` in `pageQuery` — we use this as a free,
  cached geocoder (`resolve_location`). Province filtering and keyword search
  are **not** supported server-side; they are applied locally.
* **Pagination**: 20 listings/page, `numberOfPages` capped at **200** (max 4000
  listings per query). The collector reports `truncated=True` when the total
  exceeds that; split by price band / year / region for full coverage
  (`scripts/bootstrap_crawl.sh` shows the pattern).
* **Path slugs**: `/cars/<make>/<model-group>/ot_used`; slugs are lowercase with
  spaces→`-` (`3 Series`→`3-series`, `RAV 4`→`rav-4`, `Mercedes-Benz`→`mercedes-benz`).
  Motor-type sub-slugs like `mt_328i` also work. We resolve make/model against the
  cached taxonomy and fall back to make-only search + local filtering on 404.
* **Rate limiting**: none observed at ~1 request per 1.2–2 s (hundreds of
  sequential requests, all 200). Responses are `no-store`; we cache them locally
  (15 min search, 6 h detail) so repeated CLI/MCP calls do not re-hit the site.
* **Robots/ToS**: we only fetch pages a browser would fetch, at a slow sequential
  pace, with an identifiable UA, no login and no anti-bot circumvention.

### Field mapping (search listing → VehicleListing)

| AutoTrader field | canonical |
|---|---|
| `id` | `source_listing_id` |
| `url` | `canonical_url` |
| `vehicle.modelYear/make/model` | `year/make/model` (year inferred from text if missing → `extra.year_inferred`) |
| `vehicle.motorTypeName` else first segment of `modelVersionInput` | `trim` |
| `vehicle.transmission`, `fuel`, `mileageInKm`, `engineDisplacementInCCM` | `transmission`, `fuel_type`, `mileage_km`, `displacement_l` |
| `price.priceRaw`, `suggestedRetailPrice` | `price_cad`, `original_price_cad` |
| `location.city/provinceCode/zip` | `city/province/postal_code` |
| `seller.*` (id, type, companyName, phones) | `Seller`, `seller_type`, `dealer_name/id` |
| `images[]` (thumb → `/1280x960.webp`) | `photos` |
| `description` (HTML → text) | `description` |
| whole object | `raw` (stored gzip in `raw_payloads`) |

Detail adds: `drivetrain`, `engine/cylinders/horsepower`, colours, doors,
`features` (equipment), `latitude/longitude`, `vin` (from Carfax URL),
`history_report_url`, `listing_created_at`, `is_damaged`, `status`.

Fixtures: `tests/fixtures/autotrader/*.json` (real payloads captured 2026-08-17).

---

## CarGurus Canada (interface only)

`www.cargurus.ca` — HTML search pages and the JSON endpoints the site itself
uses (`Cars/searchResults.action`, `viewDetailsFilterViewInventoryListing.action`)
answer **403 with a DataDome JS/CAPTCHA challenge** to non-browser clients.
Bypassing bot management is out of scope, so `CarGurusProvider` is a probing
placeholder: `carsearch status --check-providers` reports whether the site
currently serves plain requests. If it does, the plan is the JSON search
endpoint (`zip`, `distance`, `entitySelectingHelper.selectedEntity=<model id>`,
`offset/maxResults`, 15/page) → parser → `VehicleListing`.

## Kijiji / Kijiji Autos (interface only)

* `kijijiautos.ca` no longer resolves (vertical folded back into kijiji.ca).
* `www.kijiji.ca` returns **403 Forbidden** at the edge for all pages from this
  environment (bot management). The site's own GraphQL endpoint (`/anvil/api`)
  exists, but using it while page requests are refused would be working around
  an access control, so it is not attempted. `KijijiProvider.health()` probes the
  cars category page; if Kijiji serves normal HTML from your network, the
  intended implementation is the SRP `__NEXT_DATA__`/GraphQL listing objects.

## Facebook Marketplace (interface only)

All Marketplace URLs redirect to `/login`; automated collection is against
Facebook's terms. Nothing authenticated or browser-automated is implemented.
The provider exists so cross-marketplace dedupe, `source` filters and MCP
schemas are ready for a legitimate import path (e.g. user-exported saved
listings) — an adapter only has to yield `VehicleListing`s.

---

## Adding a provider

1. `src/carsearch/providers/<name>/{provider.py,parser.py}` implementing
   `BaseProvider`; keep all site-specific parsing in `parser.py` and always set
   `VehicleListing.raw` to the untouched payload.
2. Use `carsearch.http.client.get_client(name)` (rate limit, cache, retries,
   metrics) — configure politeness in `config/settings.py`.
3. `register("<name>", Factory)` in `providers/__init__.py`.
4. Save 1–2 real payloads under `tests/fixtures/<name>/` and add parser tests.
5. Document endpoints, params, caps and limitations in this file.
