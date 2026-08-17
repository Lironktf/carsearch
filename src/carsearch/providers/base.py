"""Provider interface. Every marketplace adapter implements `BaseProvider`.

The rest of the system only sees `SearchParams` in and `VehicleListing`/`SearchPage` out.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

from carsearch.models import ProviderCapabilities, SearchParams, VehicleListing


class ProviderError(Exception):
    """Non-retryable provider failure (site changed, blocked, parse failure of the whole page)."""


class ProviderUnavailable(ProviderError):
    """Provider cannot currently be used (e.g. requires login / anti-bot / not implemented)."""


@dataclass
class ParseIssue:
    source_listing_id: Optional[str]
    error: str
    raw: Optional[dict[str, Any]] = None


@dataclass
class SearchPage:
    provider: str
    page: int
    url: str
    listings: list[VehicleListing]
    total_results: Optional[int] = None
    total_pages: Optional[int] = None
    raw_page: Optional[dict[str, Any]] = None  # raw payload (stored compressed by the collector)
    issues: list[ParseIssue] = field(default_factory=list)
    from_cache: bool = False
    truncated: bool = False  # provider capped the result set (e.g. 200-page limit)


class BaseProvider(ABC):
    name: str = "base"

    @property
    @abstractmethod
    def capabilities(self) -> ProviderCapabilities: ...

    @abstractmethod
    def search_pages(self, params: SearchParams, *, start_page: int = 1, max_pages: Optional[int] = None, force_refresh: bool = False) -> Iterator[SearchPage]:
        """Yield successive result pages. Must be resumable via `start_page`."""

    @abstractmethod
    def fetch_detail(self, listing: VehicleListing | str, *, force_refresh: bool = False) -> VehicleListing:
        """Return an enriched listing (is_detail=True). Accepts a listing or a canonical URL."""

    def resolve_location(self, text: str) -> Optional[tuple[float, float, str]]:
        """Optional: use the marketplace's own location resolver. Returns (lat, lon, resolved_name)."""
        return None

    def health(self) -> dict[str, Any]:
        return {"provider": self.name, "status": "unknown"}
