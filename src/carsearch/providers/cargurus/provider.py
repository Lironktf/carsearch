"""CarGurus Canada provider.

Investigation (2026-08-17, see docs/providers.md): every request to
www.cargurus.ca - HTML search pages and the JSON search endpoints used by the
site itself (searchResults.action, viewDetailsFilterViewInventoryListing.action)
- is answered by DataDome bot management (HTTP 403 + JS/CAPTCHA challenge) from a
plain HTTP client. Circumventing that protection is out of scope by design, so
this provider is a probing placeholder: `health()` reports whether the site
currently serves plain requests. If CarGurus becomes reachable, the intended
implementation is the JSON search endpoint (`Cars/searchResults.action` with
zip/distance/entity parameters, 15 results/page) mapped through
`carsearch.providers.autotrader.parser`-style functions.
"""
from __future__ import annotations

from carsearch.providers.stub import ProbingProvider


class CarGurusProvider(ProbingProvider):
    name = "cargurus"
    limitation = "www.cargurus.ca is protected by DataDome bot management (403 + JS challenge) for non-browser clients; no bypass is attempted. Provider interface is in place; see docs/providers.md."
    probe_url = "https://www.cargurus.ca/Cars/l-Used-BMW-3-Series-d2183"
