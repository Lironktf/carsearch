"""Polite HTTP client shared by all providers.

Features: per-provider rate limit with jitter, bounded retries with exponential
backoff, DB-backed response cache (gzip), connection reuse, structured request
logging and simple in-process metrics for `carsearch status`.
"""
from __future__ import annotations

import gzip
import hashlib
import random
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Optional

import httpx

from carsearch.config.settings import ProviderHttpConfig, get_settings
from carsearch.database.engine import session_scope
from carsearch.database.schema import HttpCache, utcnow
from carsearch.logging_setup import get_logger

log = get_logger(__name__)


class HttpError(Exception):
    def __init__(self, message: str, status_code: int | None = None, url: str | None = None, retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.url = url
        self.retryable = retryable


class RateLimited(HttpError):
    pass


@dataclass
class HttpMetrics:
    requests: int = 0
    cache_hits: int = 0
    retries: int = 0
    failures: int = 0
    rate_limited: int = 0
    bytes_downloaded: int = 0
    status_codes: dict[int, int] = field(default_factory=dict)
    total_latency_s: float = 0.0
    last_request_at: Optional[datetime] = None
    last_error: Optional[str] = None

    def snapshot(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "cache_hits": self.cache_hits,
            "retries": self.retries,
            "failures": self.failures,
            "rate_limited": self.rate_limited,
            "bytes_downloaded": self.bytes_downloaded,
            "status_codes": dict(self.status_codes),
            "avg_latency_ms": round(1000 * self.total_latency_s / self.requests, 1) if self.requests else None,
            "last_request_at": self.last_request_at.isoformat() if self.last_request_at else None,
            "last_error": self.last_error,
        }


@dataclass
class Response:
    url: str
    status_code: int
    content: bytes
    headers: dict[str, str]
    from_cache: bool = False
    elapsed_ms: float = 0.0

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        import json

        return json.loads(self.content)


class PoliteClient:
    """Synchronous client (crawls are I/O light and sequential by design)."""

    def __init__(self, name: str, config: ProviderHttpConfig | None = None, base_headers: dict[str, str] | None = None, use_cache: bool = True):
        self.name = name
        self.config = config or get_settings().provider_http(name)
        self.metrics = HttpMetrics()
        self.use_cache = use_cache
        self._lock = threading.Lock()
        self._last_request_ts = 0.0
        self._persisted: dict[str, Any] = {}
        headers = {
            "User-Agent": self.config.user_agent,
            "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-CA,en;q=0.9",
        }
        if base_headers:
            headers.update(base_headers)
        self._client = httpx.Client(headers=headers, follow_redirects=True, timeout=self.config.timeout_s, http2=False)

    # -- cache helpers ------------------------------------------------------
    @staticmethod
    def _cache_key(url: str, headers: dict[str, str] | None) -> str:
        h = hashlib.sha256(url.encode())
        if headers:
            for k in sorted(headers):
                if k.lower() in ("accept", "x-nextjs-data"):
                    h.update(f"{k}={headers[k]}".encode())
        return h.hexdigest()

    def _cache_get(self, key: str) -> Optional[Response]:
        try:
            with session_scope() as s:
                row = s.get(HttpCache, key)
                if not row:
                    return None
                if row.fetched_at + timedelta(seconds=row.ttl_s) < utcnow():
                    return None
                return Response(url=row.url, status_code=row.status_code, content=gzip.decompress(row.body_gz), headers={"content-type": row.content_type or ""}, from_cache=True)
        except Exception as e:  # cache must never break a crawl
            log.warning("http.cache_get_failed", error=str(e))
            return None

    def _cache_put(self, key: str, resp: Response, ttl_s: int) -> None:
        try:
            with session_scope() as s:
                row = s.get(HttpCache, key)
                body = gzip.compress(resp.content, compresslevel=6)
                if row is None:
                    row = HttpCache(key=key, url=resp.url, status_code=resp.status_code, body_gz=body, ttl_s=ttl_s, content_type=resp.headers.get("content-type"), etag=resp.headers.get("etag"))
                    s.add(row)
                else:
                    row.fetched_at = utcnow()
                    row.status_code = resp.status_code
                    row.body_gz = body
                    row.ttl_s = ttl_s
                    row.content_type = resp.headers.get("content-type")
                    row.etag = resp.headers.get("etag")
        except Exception as e:
            log.warning("http.cache_put_failed", error=str(e))

    # -- politeness -----------------------------------------------------------
    def _wait_turn(self) -> None:
        with self._lock:
            now = time.monotonic()
            delay = self.config.min_interval_s + random.uniform(0, self.config.jitter_s)
            wait = self._last_request_ts + delay - now
            if wait > 0:
                time.sleep(wait)
            self._last_request_ts = time.monotonic()

    # -- main entry -----------------------------------------------------------
    def get(self, url: str, *, headers: dict[str, str] | None = None, cache_ttl_s: int | None = None, force_refresh: bool = False, expect_json: bool = False) -> Response:
        ttl = self.config.cache_ttl_s if cache_ttl_s is None else cache_ttl_s
        key = self._cache_key(url, headers)
        if self.use_cache and ttl > 0 and not force_refresh:
            cached = self._cache_get(key)
            if cached is not None:
                self.metrics.cache_hits += 1
                log.debug("http.cache_hit", provider=self.name, url=url)
                return cached

        attempt = 0
        last_exc: Exception | None = None
        while attempt <= self.config.max_retries:
            attempt += 1
            self._wait_turn()
            t0 = time.monotonic()
            try:
                r = self._client.get(url, headers=headers)
                elapsed = time.monotonic() - t0
                self.metrics.requests += 1
                self.metrics.total_latency_s += elapsed
                self.metrics.last_request_at = utcnow()
                self.metrics.status_codes[r.status_code] = self.metrics.status_codes.get(r.status_code, 0) + 1
                self.metrics.bytes_downloaded += len(r.content)
                if self.metrics.requests % 25 == 0:
                    self.persist_metrics()
                log.info("http.request", provider=self.name, url=url, status=r.status_code, ms=round(elapsed * 1000), attempt=attempt, bytes=len(r.content))
                if r.status_code in (429, 503):
                    self.metrics.rate_limited += 1
                    retry_after = r.headers.get("retry-after")
                    sleep_s = float(retry_after) if retry_after and retry_after.isdigit() else self._backoff(attempt) * 2
                    last_exc = RateLimited(f"rate limited ({r.status_code})", r.status_code, url, retryable=True)
                    log.warning("http.rate_limited", provider=self.name, url=url, sleep_s=sleep_s)
                    time.sleep(min(sleep_s, 180))
                    self.metrics.retries += 1
                    continue
                if r.status_code >= 500:
                    last_exc = HttpError(f"server error {r.status_code}", r.status_code, url, retryable=True)
                    time.sleep(self._backoff(attempt))
                    self.metrics.retries += 1
                    continue
                if r.status_code >= 400:
                    self.metrics.failures += 1
                    self.metrics.last_error = f"{r.status_code} {url}"
                    raise HttpError(f"client error {r.status_code}", r.status_code, url, retryable=False)
                if expect_json and "json" not in r.headers.get("content-type", ""):
                    # e.g. anti-bot HTML interstitial; treat as retryable once, then surface
                    last_exc = HttpError("expected JSON, got " + r.headers.get("content-type", "?"), r.status_code, url, retryable=True)
                    if attempt <= 1:
                        time.sleep(self._backoff(attempt))
                        self.metrics.retries += 1
                        continue
                    raise last_exc
                resp = Response(url=str(r.url), status_code=r.status_code, content=r.content, headers=dict(r.headers), elapsed_ms=elapsed * 1000)
                if self.use_cache and ttl > 0:
                    self._cache_put(key, resp, ttl)
                return resp
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as e:
                self.metrics.retries += 1
                self.metrics.last_error = f"{type(e).__name__}: {e}"
                last_exc = HttpError(f"network error: {e}", None, url, retryable=True)
                log.warning("http.network_error", provider=self.name, url=url, error=str(e), attempt=attempt)
                time.sleep(self._backoff(attempt))
        self.metrics.failures += 1
        self.metrics.last_error = str(last_exc)
        raise last_exc or HttpError("unknown failure", None, url)

    def _backoff(self, attempt: int) -> float:
        base = self.config.backoff_base_s * (2 ** (attempt - 1))
        return min(self.config.backoff_max_s, base) + random.uniform(0, 1)

    def persist_metrics(self) -> None:
        """Accumulate this process's metrics into kv_store so `carsearch status` sees cross-process totals."""
        try:
            from carsearch.database.schema import KeyValue

            snap = self.metrics.snapshot()
            with session_scope() as s:
                row = s.get(KeyValue, f"http_metrics.{self.name}")
                prev = dict(row.value) if row else {}
                merged = {
                    "requests": prev.get("requests", 0) + snap["requests"] - self._persisted.get("requests", 0),
                    "cache_hits": prev.get("cache_hits", 0) + snap["cache_hits"] - self._persisted.get("cache_hits", 0),
                    "retries": prev.get("retries", 0) + snap["retries"] - self._persisted.get("retries", 0),
                    "failures": prev.get("failures", 0) + snap["failures"] - self._persisted.get("failures", 0),
                    "rate_limited": prev.get("rate_limited", 0) + snap["rate_limited"] - self._persisted.get("rate_limited", 0),
                    "bytes_downloaded": prev.get("bytes_downloaded", 0) + snap["bytes_downloaded"] - self._persisted.get("bytes_downloaded", 0),
                    "status_codes": {**prev.get("status_codes", {})},
                    "last_request_at": snap["last_request_at"] or prev.get("last_request_at"),
                    "last_error": snap["last_error"] or prev.get("last_error"),
                    "avg_latency_ms_last_process": snap["avg_latency_ms"],
                }
                for code, n in snap["status_codes"].items():
                    merged["status_codes"][str(code)] = merged["status_codes"].get(str(code), 0) + n - self._persisted.get("status_codes", {}).get(code, 0)
                if row is None:
                    s.add(KeyValue(key=f"http_metrics.{self.name}", value=merged))
                else:
                    row.value = merged
            self._persisted = {"requests": snap["requests"], "cache_hits": snap["cache_hits"], "retries": snap["retries"], "failures": snap["failures"], "rate_limited": snap["rate_limited"], "bytes_downloaded": snap["bytes_downloaded"], "status_codes": dict(self.metrics.status_codes)}
        except Exception as e:  # noqa: BLE001
            log.debug("http.persist_metrics_failed", error=str(e))

    def close(self) -> None:
        self.persist_metrics()
        self._client.close()


_clients: dict[str, PoliteClient] = {}


def get_client(name: str) -> PoliteClient:
    if name not in _clients:
        _clients[name] = PoliteClient(name)
    return _clients[name]


def all_metrics() -> dict[str, dict[str, Any]]:
    """In-process metrics plus persisted cross-process totals."""
    out: dict[str, dict[str, Any]] = {n: {"this_process": c.metrics.snapshot()} for n, c in _clients.items()}
    try:
        from sqlalchemy import select

        from carsearch.database.schema import KeyValue

        with session_scope() as s:
            for row in s.execute(select(KeyValue).where(KeyValue.key.like("http_metrics.%"))).scalars():
                name = row.key.split(".", 1)[1]
                out.setdefault(name, {})["all_time"] = dict(row.value)
    except Exception:  # noqa: BLE001
        pass
    return out


def persist_all_metrics() -> None:
    for c in _clients.values():
        c.persist_metrics()
