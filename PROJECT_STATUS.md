# PROJECT_STATUS

Last updated: 2026-08-17

## Completed

**Phase 1 — AutoTrader.ca investigation** (docs/providers.md)
- Site now runs on the AutoScout24 Next.js "search funnel"; full JSON in `__NEXT_DATA__` and `/_next/data/<buildId>/…json` routes for search + detail; query params, pagination cap (200 pages × 20), buildId rotation, `zip→lat/lon` geocoder echo, VIN via Carfax URL all verified live. Real payloads saved as fixtures.

**Phase 2 — end-to-end AutoTrader → normalize → DB → CLI**
- `providers/autotrader` (client w/ buildId cache+refresh, taxonomy cache, URL builder, SRP+VDP parsers, `resolve_location`).
- Canonical `VehicleListing`/`SearchParams` (`models.py`), normalization helpers, generation inference (`config/generations.json`, 60+ enthusiast models).
- SQLAlchemy schema (SQLite default / PostgreSQL) with versioned migrations; 17 tables incl. `listings`, `listing_snapshots`, `listing_events`, `vehicles`, `vehicle_candidates`, `sellers`, `photos`, `raw_payloads`, `searches`, `provider_runs`, `alerts`, `scores`, `listing_analysis`, `http_cache`, `geocode_cache`, `kv_store`.
- Ingest with change detection (price ↑/↓ with %, mileage, description, seller, photos, status), snapshots, events, gzip raw payloads, vehicle linking; detail data never nulls existing fields.
- Checkpointed, resumable crawler (`ProviderRun` per page, per-listing failure isolation, detail enrichment pass, `--resume`, `--stop-when-seen`, `--mark-missing`), stale refresh, geocode backfill.
- Polite HTTP client: rate limit + jitter, bounded retries/backoff, DB response cache, metrics (persisted).
- CLI (`carsearch …`): crawl, refresh, details, search, listing, history, new, price-drops, deals, score, comps, analyze, market, dedupe, images, geocode, alerts, runs, status, saved {list,create,run,delete,seed}, schedule, serve-mcp, providers, db-init.
- Verified with real Canadian listings (1,300+ manual cars ≤ $8k Canada-wide + BMW 3 Series runs); dealer VINs, exact coordinates, drivetrain, creation dates captured.

**Phase 3 — MCP, saved searches, scheduler, change detection**
- MCP server (`mcp` SDK 2.0, stdio/sse/streamable-http) with 23 typed tools returning structured JSON + pagination.
- Saved searches with alert rules (new_listing, price_drop ≥ %, below target price, rare manual, deal_score, project_score), incremental runs, DB-driven scheduler + maintenance, alert sinks (console, JSONL, webhook).

**Phase 4 — comparables, scoring, deals, market analytics**
- Comps: progressive relaxation (generation/trim/transmission → make/model), IQR outlier removal, median/mean/p25/p75, mileage regression + similar-mileage band, manual/AWD/dealer premiums, subject percentile, confidence + warnings + methodology.
- Scoring: 13 components with explanations, profiles (`default`, `project_car_enthusiast`, `reliable_daily`, `flip_or_resale`, or user dict with budget/likes/major_negative), caps for major negatives, editable model knowledge base (~90 model rules).
- Description flags: 50 regex rule groups with evidence snippets, negation handling, severity, cached per listing.
- Deals: compound signals → deal_score/confidence/reasons/risks; critical flags cap the score.
- Market analytics: summary by group, price over time, price by mileage, distribution, manual/AWD/dealer premiums, cheapening models, turnover, long-sitting, price drops.
- Dedupe: VIN + weighted soft signals (+ photo phash hook), auto-merge ≥ 0.85, candidates 0.5–0.85.
- Images: conservative cache + sha256/phash + pluggable vision backend (Anthropic backend included, off by default).

**Phase 5 — other providers**
- CarGurus, Kijiji, Facebook: interfaces + live health probes; not collectable without bypassing bot management / login (documented, not attempted). AutoTrader path untouched.

**Docs/tests**: README, docs/architecture.md, docs/providers.md, docs/schema.md, .env.example; 42 pytest tests (fixtures + fake provider, no network).

## Data currently in the database (bootstrap crawl completed 2026-08-17 ~02:35 UTC)
- 10,178 active listings (ON 7,168 · QC 2,602 · BC 166 · AB 163 · others), 6,724 sellers, 127k photo URLs, 10k raw payloads.
- 1,337 listings with detail data (VIN for 826 dealer cars, exact coordinates, marketplace creation dates); 9,910 with coordinates (exact or city-level).
- Runs: #3 manual ≤ $8k Canada-wide w/ details (1,341 seen, 68 pages, 37 min); #4 ≤ $4k / #5 $4–7k / #6 $7–10k within 800 km of Toronto (2,308 / 3,528 / 4,000 seen; #6 hit the 200-page cap → `truncated=True`, split the band to get the remaining ~750).
- ~1,900 polite requests total, all HTTP 200, no rate limiting observed.
- History accumulates from here: rerun crawls / `carsearch schedule` to get price drops, not_observed, days-on-market for listings without detail pages.

## Currently working / in progress
- Nothing running except an optional geocode backfill (`carsearch geocode --limit 300`, log in logs/geocode_backfill.log).

## Known issues / limitations
- Only AutoTrader.ca collects (see docs/providers.md for why the others are blocked from this environment).
- Server-side `myfrom/myto` (model year) is applied loosely by AutoTrader; local search filters exactly.
- "Appeared since" uses the marketplace creation date when a detail page was fetched, else our first observation → run crawls regularly (scheduler) for accurate recency; the first crawl of a region marks everything as first_seen=now.
- Coordinates are city-level for listings without detail pages (~80–85% of Canadian towns resolve via seed table/learned centroids/marketplace resolver); the rest are excluded from radius filters until geocoded.
- Regex description flags can misfire on unusual phrasing (evidence is always attached; rules in `config/description_flags.json`).
- Comps/scores are asking-price heuristics; small samples flagged.
- Photo perceptual hashes only exist for listings whose images were cached (`carsearch images <id>`), so photo-based dedupe is opportunistic.
- HTTP metrics in `carsearch status` combine in-process counters with totals persisted at run end.
- Vehicle dedupe is conservative: 3,007 uncertain pairs sit in `vehicle_candidates` (0.5–0.85) rather than being merged; photo phashes (via `carsearch images`) can firm them up.
- Fixed during validation: geocode backfill held a write transaction across network calls (SQLite "database is locked" for other writers) — now resolves outside transactions.

## Next steps
1. Keep the scheduler running (`carsearch schedule`) so history, price drops and not_observed detection accumulate.
2. Extend `config/model_knowledge.json`, `generations.json`, `description_flags.json` as real data reveals gaps.
3. Configure `CARSEARCH_VISION_BACKEND=anthropic` for photo checks (rust, rockers, paint mismatch, warning lights…).
4. Re-probe CarGurus/Kijiji from a residential network; implement parsers if plain requests are served.
5. Optional: Telegram/email sinks (subclass `AlertSink`), PostgreSQL deployment.

## Commands tested (real data)
- `carsearch db-init`
- `carsearch crawl autotrader --make BMW --model "3 Series" --transmission manual --max-price 9000 --min-year 2006 --max-year 2013 --max-pages 2 --details new`
- `carsearch crawl autotrader --transmission manual --max-price 8000 --max-pages 200 --details new`
- `carsearch search --make BMW --transmission manual --max-price 9000 --limit 30`
- `carsearch listing 4` / `carsearch score 4` / `carsearch comps 4` / `carsearch analyze 4`
- `carsearch deals --max-price 9000 --limit 5`
- `carsearch market --metric summary --group-by province --json`
- `carsearch status [--check-providers]`, `carsearch saved seed`, `carsearch saved list`
- MCP (in-process and over real stdio): `search_cars` (Toronto radius 100 km with real distances), `get_comparables` (E90 328i manual $6,200 → −16.5% vs mileage-adjusted median of 15 comps), `get_new_listings`, `find_deals` for the headline question (manual ≤ $7k within 500 km of Toronto, appeared in 7 d, project profile, salvage/frame-rust/non-runner excluded → ranked top 10 with comps position, risk flags, distances)
- `carsearch refresh autotrader --older-than-days 0 --limit 5`, `carsearch saved run 'manual E90 328i under $8k'` (incremental: 19 seen, 0 new), `carsearch images 4 --analyze`, `carsearch geocode --limit 40`, `scripts/bootstrap_crawl.sh`
- `pytest -q` → 42 passed
