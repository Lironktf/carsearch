"""Facebook Marketplace provider.

Investigation (2026-08-17): every Marketplace URL redirects to /login for
unauthenticated clients, and Facebook's terms prohibit automated collection.
No authenticated or browser-automation approach is implemented (out of scope by
design). The provider exists so that the rest of the platform (dedupe across
marketplaces, `source` filters, MCP schemas) is ready if a legitimate data
source (e.g. user-exported saved listings) is added later; a future adapter only
needs to produce `VehicleListing` objects and call `ingest_listing`.
"""
from __future__ import annotations

from carsearch.providers.stub import ProbingProvider


class FacebookProvider(ProbingProvider):
    name = "facebook"
    limitation = "Facebook Marketplace requires an authenticated session (redirects to /login) and prohibits automated access; not collected. Interface present for future legitimate imports."
    probe_url = "https://www.facebook.com/marketplace/toronto/vehicles/"
    block_markers = ("login", "log in", "checkpoint")
