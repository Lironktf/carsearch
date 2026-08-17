# Architecture

```
                 ┌──────────────────────────────────────────────────────────┐
  marketplaces   │ providers/  (autotrader ✓, cargurus·kijiji·facebook stubs) │
  ─────────────▶ │  search_pages() / fetch_detail() → VehicleListing (canon.)  │
                 └───────────────┬──────────────────────────────────────────┘
                                 │ SearchPage (listings + raw + issues)
                 ┌───────────────▼──────────────────────────────────────────┐
                 │ collectors/crawler.py  ProviderRun (checkpoint per page)   │
                 │ collectors/ingest.py   upsert + snapshots + events + raw   │
                 │ dedupe/engine.py       VIN → soft signals → vehicles       │
                 │ geo/                   geocode city/postal, haversine      │
                 └───────────────┬──────────────────────────────────────────┘
                                 │ SQLAlchemy ORM (SQLite default / PostgreSQL)
                 ┌───────────────▼──────────────────────────────────────────┐
                 │ database/schema.py  listings, listing_snapshots, events,   │
                 │   vehicles, vehicle_candidates, sellers, photos, raw_payloads│
                 │   searches, provider_runs, alerts, scores, listing_analysis│
                 │   http_cache, geocode_cache, kv_store, schema_migrations   │
                 └───────────────┬──────────────────────────────────────────┘
                                 │
   ┌────────────────┬────────────┴────────────┬──────────────────┬───────────┐
   │ search/engine  │ analysis/ (description, │ scoring/engine   │ monitoring│
   │ LocalSearch    │  comps, deals, market)  │ profiles+knowledge│ saved     │
   │ + geo radius   │ images/ (cache, phash,  │ (config JSON)     │ searches, │
   │ + keywords     │  vision hook)           │                   │ scheduler,│
   └───────┬────────┴────────────┬────────────┴─────────┬─────────┴─ alerts ─┘
           │                     │                      │
      ┌────▼─────┐          ┌────▼─────┐          ┌─────▼──────┐
      │ cli/main │          │ mcp/server│          │notifications│
      │ carsearch│          │ 23 tools  │          │console/json/│
      └──────────┘          └───────────┘          │ webhook     │
                                                   └────────────┘
```

## Layers and rules

* **Providers** are the only marketplace-specific code. They emit
  `VehicleListing` (`models.py`) and preserve the raw payload. Everything else is
  provider-agnostic; a provider can be replaced without touching the rest.
* **Collector** (`collectors/crawler.py`) runs a provider search as a
  `ProviderRun`. After every page it commits the page's listings and updates the
  run's `last_checkpoint` (`next_page`, counts). Failures leave the run
  `failed/interrupted` with its checkpoint; `carsearch crawl --resume <run_id>`
  continues from `next_page`. Per-listing parse/ingest errors are recorded in
  `provider_runs.errors` (bounded) and never abort the run. Detail enrichment is
  a second pass with its own per-listing commit (`detail_fetched_at`).
* **Ingest** (`collectors/ingest.py`) is the single write path: upsert seller
  and listing, detect changes (price ↑/↓, mileage, description hash, seller,
  photos, status), write `listing_snapshots` (on change, or at most once per
  24 h otherwise) and `listing_events`, store gzip raw payloads (dedup by sha256),
  link the physical `vehicle` through the dedupe engine. Detail data never erases
  existing values with nulls.
* **History semantics**: `first_seen`, `last_seen`, `listing_created_at` (from the
  site when known), `initial/min/max price`, `price_change_count`,
  `price_drop_count`, `removed_at`, `reappeared_count`. Disappearance is recorded
  as `not_observed` (`mark_missing` after a *complete, non-truncated* crawl, or
  `carsearch refresh` which re-checks stale listings via their detail endpoint
  and marks `removed` on 404). We never claim "sold".
* **Dedupe** (`dedupe/engine.py`): VIN exact match first; otherwise a weighted
  score over year/make/model, trim, transmission, mileage proximity, seller
  phone, city/province, colour, description shingles and photo perceptual hashes.
  ≥ 0.85 auto-merges into one `vehicles` row; 0.5–0.85 is written to
  `vehicle_candidates` for review; never silently merged.
* **Geo** (`geo/`): haversine + bounding-box prefilter; geocoding via seed city
  table → learned centroids from listings with exact coordinates → the
  marketplace's own resolver, all cached in `geocode_cache`. Province filters are
  exact; radius searches need coordinates (detail pages provide exact ones;
  otherwise city-level).
* **Search** (`search/engine.py`): one `SearchQuery` object serves CLI, MCP and
  analytics. SQL for indexed filters, Python for exact distance/keywords.
* **Analysis**: `description.py` (regex rules with evidence + negation handling,
  `config/description_flags.json`), `comps.py` (progressive relaxation,
  IQR-trimmed stats, mileage regression, manual/AWD/dealer premiums, explicit
  methodology), `deals.py` (compound signals → deal_score/confidence/reasons/risks),
  `market.py` (reusable analytics), `scoring/engine.py` (component scores +
  weights from `config/scoring_profiles.json` + `config/model_knowledge.json`).
* **Images**: `images/pipeline.py` caches photos conservatively (sha256 + phash for
  dedupe) and exposes `analyze_listing_images(listing_id)` with a pluggable
  `VisionBackend` (no-op by default; Anthropic backend included).
* **Monitoring**: saved searches (`searches` table) run incrementally
  (`stop_when_seen`), detect changes since the last run, evaluate alert rules and
  dispatch through sinks (console, JSONL, webhook). `carsearch schedule` is a
  DB-driven loop (safe across restarts) that also runs maintenance
  (stale refresh, geocode backfill).
* **Observability**: structlog (console + `logs/carsearch.log` JSON lines),
  per-run counters, HTTP metrics (in-process + persisted in `kv_store`),
  `carsearch status`.
* **Config**: `.env`/environment (`config/settings.py`), provider politeness per
  provider, JSON rule files under `src/carsearch/config/`.

## Checkpoints & resumability

* `provider_runs.last_checkpoint = {"next_page", "last_page", "total_pages", "seen", ...}` after every committed page.
* `provider_runs.heartbeat_at` for liveness; `status` ∈ running/completed/partial/failed/interrupted.
* `listings.detail_fetched_at` makes detail enrichment resumable per listing.
* HTTP responses are cached in `http_cache` (gzip) so a resumed run re-reads
  already-fetched pages from the DB instead of the site.
* Saved-search state (`last_run_at`, `last_success_at`, `last_run_id`) is in the DB.

## Data flow of one crawl

1. `run_search()` resolves the search location (lat/lon) and creates a `ProviderRun`.
2. For each `SearchPage`: ingest each listing (nested transaction per listing),
   record parse issues, commit, update checkpoint, log `crawl.page`.
3. Optional detail enrichment for new listings (VIN, coordinates, drivetrain,
   features, creation date), committed per listing.
4. Optional `mark_missing` (only when all pages were fetched and not truncated).
5. Run finalised with stats; HTTP metrics persisted.
