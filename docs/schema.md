# Database schema

Defined in `src/carsearch/database/schema.py` (SQLAlchemy 2 ORM). Works on
SQLite (default, WAL mode) and PostgreSQL (`CARSEARCH_DATABASE_URL=postgresql+psycopg://...`).
Migrations: `database/engine.py::MIGRATIONS` — versioned functions recorded in
`schema_migrations`; v1 = `create_all`, later versions add columns/indexes in
place. `carsearch db-init` applies pending migrations.

## Core tables

### `listings` — current state of each marketplace listing (unique `source` + `source_listing_id`)
Identity: `id`, `source`, `source_listing_id`, `canonical_url`, `title`, `vehicle_id` → vehicles, `seller_id` → sellers.
Vehicle: `year`, `make`, `model`, `trim`, `generation`, `body_style`, `transmission(_raw)`, `drivetrain(_raw)`, `engine`, `displacement_l`, `cylinders`, `horsepower`, `fuel_type`, `exterior_colour`, `interior_colour`, `vin`, `doors`.
Price/history: `price_cad`, `original_price_cad`, `initial_price_cad`, `min_price_cad`, `max_price_cad`, `price_change_count`, `price_drop_count`, `last_price_change_at`, `mileage_km`.
Seller/location: `seller_type`, `dealer_name`, `dealer_id`, `city`, `province`, `postal_code`, `latitude`, `longitude`, `geo_precision` (exact|postal|city|province).
Content: `description`, `description_hash`, `features` (JSON list), `photo_count`, `history_report_url`, `is_damaged`, `search_text` (lower-cased concat for keyword search), `extra` (JSON, normalized-but-uncategorized source fields).
Lifecycle: `status` (active | not_observed | removed | sold), `first_seen`, `last_seen`, `last_changed_at`, `removed_at`, `reappeared_count`, `listing_created_at` (from marketplace when known), `detail_fetched_at`, `snapshot_count`.
Derived: `days_on_market` (property: from `listing_created_at` or `first_seen` to now/last_seen).

### `listing_snapshots` — observations over time
`listing_id`, `observed_at`, `price_cad`, `mileage_km`, `status`, `description_hash`, `photo_count`, `seller_id`, `changes` (JSON list, e.g. `["price_drop"]`, `["observed"]`, `["new"]`), `provider_run_id`. Written when something changed, or at most every 24 h otherwise.

### `listing_events` — discrete change events
`listing_id`, `event_type` (new_listing, price_drop, price_increase, mileage_changed, description_changed, seller_changed, not_observed, removed, relisted), `observed_at`, `old_value`, `new_value`, `details` (JSON e.g. `{"pct": -12.5, "delta": -900}`), `provider_run_id`.

### `vehicles` — physical vehicles (dedupe clusters)
`vin` (unique), `year`, `make`, `model`, `trim`, `generation`, `transmission`, `drivetrain`, `exterior_colour`, `fingerprint`, `listing_count`, timestamps.

### `vehicle_candidates` — uncertain same-vehicle pairs (never auto-merged)
`listing_id_a`, `listing_id_b` (a<b, unique), `confidence` 0–1, `signals` (JSON), `resolution` (same|different|null).

### `sellers`
`source`, `source_seller_id` (unique per source), `name`, `seller_type`, `phone` (digits), `city`, `province`, `url`, `listing_count`, `first_seen`, `last_seen`, `raw`.

### `photos`
`listing_id`, `url` (unique per listing), `position`, `local_path`, `sha256`, `phash` (perceptual hash), `width`, `height`, `downloaded_at`, `analysis` (JSON).

### `raw_payloads` — compressed source data for parser debugging
`source`, `source_listing_id`, `kind` (search | detail | parse_error), `captured_at`, `sha256` (dedup), `payload_gz` (BLOB), `size_bytes`.

### `searches` — saved searches
`name` (unique), `provider`, `params` (SearchParams JSON), `interval_minutes`, `enabled`, `fetch_details`, `alert_rules` (JSON), `scoring_profile`, `last_run_at`, `last_success_at`, `last_run_id`, `run_count`, `notes`.

### `provider_runs`
`provider`, `search_id`, `kind`, `params`, `started_at`, `finished_at`, `heartbeat_at`, `status` (running | completed | partial | failed | interrupted), `pages_attempted`, `pages_completed`, `listings_seen/added/updated/unchanged/failed`, `requests_made`, `error_count`, `errors` (JSON, last 100), `last_checkpoint` (JSON: next_page…), `stats`, `notes`.

### `alerts`
`created_at`, `rule`, `severity`, `listing_id`, `search_id`, `title`, `reasons` (JSON), `payload` (JSON incl. listing summary/risks), `delivered_to`, `dedupe_key`.

### `scores`
`listing_id`, `profile`, `kind` (project | deal), `scored_at`, `total`, `confidence`, `components` (JSON), `explanations` (JSON), `version`.

### `listing_analysis` — cached analyses per listing
`listing_id` + `kind` (description | images) unique, `analyzed_at`, `input_hash`, `result` (JSON).

## Support tables
`http_cache` (key, url, fetched_at, status_code, etag, body_gz, ttl_s), `geocode_cache` (query, latitude, longitude, resolved_name, province, source, precision), `kv_store` (provider build ids, taxonomy, persisted HTTP metrics), `schema_migrations`.

## Useful queries

```sql
-- price history of one listing
SELECT observed_at, price_cad, status, changes FROM listing_snapshots WHERE listing_id = 42 ORDER BY observed_at;
-- biggest drops this week
SELECT l.id, l.title, e.old_value, e.new_value, json_extract(e.details,'$.pct') pct
FROM listing_events e JOIN listings l ON l.id = e.listing_id
WHERE e.event_type='price_drop' AND e.observed_at > datetime('now','-7 days') ORDER BY pct;
-- vehicles seen on more than one listing
SELECT v.id, v.vin, v.listing_count FROM vehicles v WHERE v.listing_count > 1;
```
