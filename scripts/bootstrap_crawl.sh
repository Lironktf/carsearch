#!/usr/bin/env bash
# Initial data bootstrap: builds a useful historical base for comps/deals.
# Each command is a checkpointed provider run; re-running is safe (cache + incremental upserts).
# Adjust price bands/regions to taste. ~1.5-2s per request (polite defaults).
set -u
cd "$(dirname "$0")/.."
BIN=".venv/bin/carsearch"
LOG="logs/bootstrap_$(date +%Y%m%d_%H%M%S).log"
echo "logging to $LOG"
{
  echo "== $(date -Is) manual <= 8000 canada-wide, details for new"
  $BIN crawl autotrader --transmission manual --max-price 8000 --max-pages 200 --details new --sort newest
  echo "== $(date -Is) <= 4000 within 800km Toronto (ON/QC), no details"
  $BIN crawl autotrader --max-price 4000 --location Toronto --radius-km 800 --max-pages 200 --details none
  echo "== $(date -Is) 4000-7000 within 800km Toronto"
  $BIN crawl autotrader --min-price 4001 --max-price 7000 --location Toronto --radius-km 800 --max-pages 200 --details none
  echo "== $(date -Is) 7000-10000 within 800km Toronto"
  $BIN crawl autotrader --min-price 7001 --max-price 10000 --location Toronto --radius-km 800 --max-pages 200 --details none
  echo "== $(date -Is) geocode backfill"
  $BIN geocode --limit 60
  echo "== $(date -Is) done"
} >> "$LOG" 2>&1
