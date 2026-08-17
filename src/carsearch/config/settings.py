"""Central configuration. Environment variables (optionally via .env) override defaults.

All paths default to locations inside the project directory so the system works
out-of-the-box with `python -m carsearch` / `carsearch` and SQLite.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[3]
load_dotenv(PROJECT_ROOT / ".env")


def _env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))  # type: ignore[arg-type]
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))  # type: ignore[arg-type]
    except ValueError:
        return default


@dataclass
class ProviderHttpConfig:
    """Per-provider politeness settings."""

    min_interval_s: float = 1.0  # minimum seconds between requests
    jitter_s: float = 0.6  # random extra delay added to each request
    max_retries: int = 4
    backoff_base_s: float = 2.0
    backoff_max_s: float = 60.0
    timeout_s: float = 30.0
    cache_ttl_s: int = 900  # search-page cache TTL
    detail_cache_ttl_s: int = 6 * 3600
    user_agent: str = (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0 Safari/537.36"
    )


@dataclass
class Settings:
    project_root: Path = PROJECT_ROOT
    data_dir: Path = field(default_factory=lambda: Path(_env("CARSEARCH_DATA_DIR", str(PROJECT_ROOT / "data"))))
    log_dir: Path = field(default_factory=lambda: Path(_env("CARSEARCH_LOG_DIR", str(PROJECT_ROOT / "logs"))))
    database_url: str = field(
        default_factory=lambda: _env("CARSEARCH_DATABASE_URL", f"sqlite:///{PROJECT_ROOT / 'data' / 'carsearch.db'}")  # type: ignore[arg-type]
    )
    log_level: str = field(default_factory=lambda: _env("CARSEARCH_LOG_LEVEL", "INFO"))  # type: ignore[assignment]
    log_json: bool = field(default_factory=lambda: _env("CARSEARCH_LOG_JSON", "0") == "1")
    default_page_limit: int = field(default_factory=lambda: _env_int("CARSEARCH_DEFAULT_MAX_PAGES", 25))
    hard_page_cap: int = 200  # AutoTrader/AS24 caps at 200 pages per query
    webhook_url: str | None = field(default_factory=lambda: _env("CARSEARCH_WEBHOOK_URL"))
    image_cache_enabled: bool = field(default_factory=lambda: _env("CARSEARCH_IMAGE_CACHE", "1") == "1")
    image_max_per_listing: int = field(default_factory=lambda: _env_int("CARSEARCH_IMAGE_MAX_PER_LISTING", 6))
    vision_backend: str | None = field(default_factory=lambda: _env("CARSEARCH_VISION_BACKEND"))
    anthropic_api_key: str | None = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    autotrader: ProviderHttpConfig = field(
        default_factory=lambda: ProviderHttpConfig(
            min_interval_s=_env_float("CARSEARCH_AUTOTRADER_MIN_INTERVAL", 1.2),
            jitter_s=_env_float("CARSEARCH_AUTOTRADER_JITTER", 0.8),
            max_retries=_env_int("CARSEARCH_AUTOTRADER_MAX_RETRIES", 4),
        )
    )
    cargurus: ProviderHttpConfig = field(default_factory=lambda: ProviderHttpConfig(min_interval_s=2.0, jitter_s=1.0))
    kijiji: ProviderHttpConfig = field(default_factory=lambda: ProviderHttpConfig(min_interval_s=2.0, jitter_s=1.0))
    facebook: ProviderHttpConfig = field(default_factory=lambda: ProviderHttpConfig(min_interval_s=3.0, jitter_s=2.0))

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.data_dir / "cache", self.data_dir / "images", self.data_dir / "raw", self.log_dir):
            d.mkdir(parents=True, exist_ok=True)

    def provider_http(self, name: str) -> ProviderHttpConfig:
        return getattr(self, name, ProviderHttpConfig())


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
        _settings.ensure_dirs()
    return _settings


def reset_settings() -> None:
    """Used by tests to re-read the environment."""
    global _settings
    _settings = None
