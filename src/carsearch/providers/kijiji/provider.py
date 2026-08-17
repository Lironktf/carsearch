"""Kijiji / Kijiji Autos provider.

Investigation (2026-08-17, see docs/providers.md):
  * kijijiautos.ca no longer resolves (the Kijiji Autos vertical was folded back
    into kijiji.ca; the AutoScout24 stack behind it is the same one that now
    powers AutoTrader.ca).
  * www.kijiji.ca answers 403 Forbidden at the edge for all HTML pages from this
    environment (bot management). The site itself talks to a GraphQL endpoint
    (`/anvil/api`), which would be the natural structured source, but using it
    while the site refuses ordinary page requests would amount to working around
    an access control, so it is not attempted.
`health()` probes the public cars category page and reports the current status.
"""
from __future__ import annotations

from carsearch.providers.stub import ProbingProvider


class KijijiProvider(ProbingProvider):
    name = "kijiji"
    limitation = "www.kijiji.ca returns 403 (bot management) for plain HTTP clients from this environment and kijijiautos.ca no longer resolves; no bypass is attempted. Provider interface is in place; see docs/providers.md."
    probe_url = "https://www.kijiji.ca/b-cars-trucks/ontario/c174l9004"
