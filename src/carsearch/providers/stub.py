"""Base for providers whose marketplaces are currently not collectable from this environment.

They implement the full interface, document the limitation via `capabilities`,
raise `ProviderUnavailable` if a crawl is attempted, and perform a *single*
lightweight `health()` probe of the public landing page to report the current
access status (so `carsearch status --check-providers` tells you when a
marketplace becomes reachable). No CAPTCHA/anti-bot/login circumvention is
attempted anywhere.
"""
from __future__ import annotations

from typing import Any, Iterator, Optional

from carsearch.database.schema import utcnow
from carsearch.http.client import HttpError, get_client
from carsearch.models import ProviderCapabilities, SearchParams, VehicleListing
from carsearch.providers.base import BaseProvider, ProviderUnavailable, SearchPage


class ProbingProvider(BaseProvider):
    name = "stub"
    limitation = "not implemented"
    probe_url: Optional[str] = None
    block_markers: tuple[str, ...] = ("captcha", "enable JS", "datadome", "Access Denied", "403 Forbidden", "login")

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(name=self.name, supports_search=False, supports_detail=False, notes=self.limitation)

    def search_pages(self, params: SearchParams, *, start_page: int = 1, max_pages: Optional[int] = None, force_refresh: bool = False) -> Iterator[SearchPage]:
        raise ProviderUnavailable(f"{self.name}: {self.limitation}")
        yield  # pragma: no cover

    def fetch_detail(self, listing: VehicleListing | str, *, force_refresh: bool = False) -> VehicleListing:
        raise ProviderUnavailable(f"{self.name}: {self.limitation}")

    def health(self) -> dict[str, Any]:
        out: dict[str, Any] = {"provider": self.name, "status": "unavailable", "reason": self.limitation, "checked_at": utcnow().isoformat()}
        if not self.probe_url:
            return out
        try:
            resp = get_client(self.name).get(self.probe_url, cache_ttl_s=3600)
            body = resp.text[:4000]
            blocked = [m for m in self.block_markers if m.lower() in body.lower()]
            out.update({"probe_status_code": resp.status_code, "probe_url": str(resp.url), "block_markers": blocked, "probe": "blocked" if blocked else "reachable"})
        except HttpError as e:
            out.update({"probe_status_code": e.status_code, "probe_url": self.probe_url, "probe": "blocked" if e.status_code in (401, 403, 429) else "error", "error": str(e)})
        except Exception as e:  # noqa: BLE001
            out.update({"probe": "error", "error": f"{type(e).__name__}: {e}"})
        return out


# Backwards-compatible alias
StubProvider = ProbingProvider
