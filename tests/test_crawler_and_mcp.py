"""Crawler checkpointing with a fake provider + MCP tool tests + saved searches/alerts."""
from __future__ import annotations

import asyncio
import json
from typing import Iterator, Optional

import pytest
from sqlalchemy import select

from carsearch.database.engine import new_session
from carsearch.database.schema import Listing, ProviderRun
from carsearch.models import ProviderCapabilities, SearchParams, VehicleListing
from carsearch.providers import register, _INSTANCES
from carsearch.providers.base import BaseProvider, ParseIssue, ProviderError, SearchPage
from carsearch.models import Seller, SellerType
from tests.conftest import make_listing


def _seller(sid: str) -> Seller:
    n = abs(hash(sid)) % 10_000_000
    return Seller(source="fake", source_seller_id=f"s-{sid}", seller_type=SellerType.PRIVATE, phone=f"416{n:07d}")


class FakeProvider(BaseProvider):
    """Deterministic provider: 3 pages of 2 listings; can be told to blow up on a page."""

    name = "fake"

    def __init__(self):
        self.fail_on_page: Optional[int] = None
        self.detail_calls = 0
        self.prices = {}

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(name="fake")

    def search_pages(self, params: SearchParams, *, start_page: int = 1, max_pages: Optional[int] = None, force_refresh: bool = False) -> Iterator[SearchPage]:
        for page in range(start_page, 4):
            if self.fail_on_page == page:
                raise ProviderError("boom")
            listings = []
            for j in range(2):
                sid = f"p{page}-{j}"
                listings.append(make_listing(source="fake", source_listing_id=sid, canonical_url=f"https://fake/offers/{sid}", price_cad=self._price(sid), mileage_km=100000 + page * 20000 + j * 7000, description=f"Listing {sid}: well maintained, service records, no rust.", seller=_seller(sid), raw={"id": sid}))
            issues = [ParseIssue(source_listing_id="broken", error="ValueError: bad", raw={"id": "broken"})] if page == 2 else []
            yield SearchPage(provider="fake", page=page, url=f"https://fake/p{page}", listings=listings, total_results=6, total_pages=3, issues=issues)
            if max_pages and page - start_page + 1 >= max_pages:
                return

    def _price(self, sid: str) -> float:
        page, j = (int(x) for x in sid[1:].split("-"))
        return self.prices.get(sid, 5000 + page * 100 + j)

    def fetch_detail(self, listing, *, force_refresh: bool = False) -> VehicleListing:
        self.detail_calls += 1
        url = listing if isinstance(listing, str) else listing.canonical_url
        sid = url.rsplit("/", 1)[1]
        page, j = (int(x) for x in sid[1:].split("-"))
        return make_listing(source="fake", source_listing_id=sid, canonical_url=url, is_detail=True, price_cad=self._price(sid), mileage_km=100000 + page * 20000 + j * 7000, description=f"Listing {sid}: well maintained, service records, no rust.", seller=_seller(sid), latitude=43.7, longitude=-79.4, vin=None, raw={"id": sid, "detail": True})


@pytest.fixture()
def fake_provider(db):
    p = FakeProvider()
    register("fake", lambda: p)
    _INSTANCES["fake"] = p
    yield p
    _INSTANCES.pop("fake", None)


def test_crawl_checkpoints_and_resume(fake_provider):
    from carsearch.collectors.crawler import resume_run, run_search

    fake_provider.fail_on_page = 3
    summary = run_search("fake", SearchParams(make="BMW"), detail_policy="none")
    assert summary.status == "failed"
    assert summary.pages_completed == 2 and summary.listings_added == 4 and summary.listings_failed == 1
    s = new_session()
    run = s.get(ProviderRun, summary.run_id)
    assert run.status == "failed" and run.last_checkpoint["next_page"] == 3 and run.error_count == 2  # 1 parse issue + fatal
    assert s.execute(select(Listing).where(Listing.source == "fake")).scalars().all().__len__() == 4
    s.close()
    # resume from checkpoint: only page 3 is fetched
    fake_provider.fail_on_page = None
    summary2 = resume_run(summary.run_id)
    assert summary2.status == "completed" and summary2.pages_completed == 1 and summary2.listings_added == 2
    s = new_session()
    run = s.get(ProviderRun, summary.run_id)
    assert run.status == "completed" and run.pages_completed == 3 and run.listings_added == 6
    s.close()


def test_crawl_details_and_change_detection(fake_provider):
    from carsearch.collectors.crawler import run_search

    s1 = run_search("fake", SearchParams(), detail_policy="new")
    assert s1.listings_added == 6 and s1.details_fetched == 6 and fake_provider.detail_calls == 6
    s = new_session()
    row = s.execute(select(Listing).where(Listing.source_listing_id == "p1-0")).scalar_one()
    assert row.latitude == 43.7 and row.detail_fetched_at is not None
    s.close()
    fake_provider.prices["p1-0"] = 4000  # price drop
    s2 = run_search("fake", SearchParams(), detail_policy="new")
    assert s2.listings_added == 0 and s2.listings_updated == 1 and s2.listings_unchanged == 5
    drops = [e for e in s2.events if e["type"] == "price_drop"]
    assert len(drops) == 1 and drops[0]["old"] == 5100 and drops[0]["new"] == 4000
    assert fake_provider.detail_calls == 6  # no new listings -> no more detail fetches


def test_stop_when_seen(fake_provider):
    from carsearch.collectors.crawler import run_search

    run_search("fake", SearchParams(), detail_policy="none")
    s2 = run_search("fake", SearchParams(), detail_policy="none", stop_when_seen=1)
    assert s2.pages_completed == 1  # first quiet page stops the incremental crawl


def test_saved_search_run_and_alerts(fake_provider):
    from carsearch.monitoring.saved_searches import create_saved_search, list_saved_searches, run_saved_search
    from carsearch.notifications.alerts import list_alerts

    ss = create_saved_search(name="fake search", params={"make": "BMW", "max_price": 9000}, provider="fake", alert_rules={"target_price": 6000, "price_drop_pct": 10, "min_deal_score": 0}, fetch_details=False)
    assert ss["id"] and list_saved_searches()[0]["name"] == "fake search"
    res = run_saved_search("fake search", dispatch_alerts=True)
    assert res["new_count"] == 6 and len(res["new_listings"]) == 6
    rules = {a["rule"] for a in res["alerts"]}
    assert "new_listing" in rules and "below_target_price" in rules
    fake_provider.prices["p1-0"] = 4000
    res2 = run_saved_search("fake search")
    assert res2["new_count"] == 0 and res2["changed_count"] == 1
    assert any(a["rule"] == "price_drop" for a in res2["alerts"])
    alerts = list_alerts(since="1d", limit=100)
    assert any(a["rule"] == "price_drop" and a["reasons"] for a in alerts)
    s = new_session()
    from carsearch.database.schema import SavedSearch

    row = s.execute(select(SavedSearch)).scalar_one()
    assert row.run_count == 2 and row.last_success_at is not None and row.last_run_id
    s.close()


def _call(name: str, args: dict):
    from carsearch.mcp.server import app

    r = asyncio.run(app.call_tool(name, args))
    assert not getattr(r, "is_error", False), r
    sc = getattr(r, "structured_content", None)
    return sc if sc else json.loads(r.content[0].text)


def test_mcp_tools_end_to_end(fake_provider):
    from carsearch.collectors.crawler import run_search
    from carsearch.mcp.server import app

    tools = {t.name for t in asyncio.run(app.list_tools())}
    for required in ["search_cars", "search_live_marketplace", "get_listing", "get_vehicle", "get_new_listings", "get_price_history", "get_listing_changes", "get_comparables", "compare_cars", "find_deals", "find_price_drops", "find_long_sitting_listings", "analyze_listing", "analyze_market", "list_saved_searches", "run_saved_search", "create_saved_search"]:
        assert required in tools, required
    run_search("fake", SearchParams(), detail_policy="new")
    fake_provider.prices["p2-1"] = 4500
    run_search("fake", SearchParams(), detail_policy="none")

    res = _call("search_cars", {"make": "BMW", "price_max": 6000, "limit": 3})
    assert res["total"] >= 3 and len(res["items"]) == 3 and res["next_offset"] == 3
    lid = res["items"][0]["id"]
    det = _call("get_listing", {"listing_id": str(lid)})
    assert det["listing"]["id"] == lid and "price_history" in det and "description_flags" in det
    hist = _call("get_price_history", {"listing_id": str(lid)})
    assert hist["snapshots"]
    changes = _call("get_listing_changes", {"since": "1d", "event_types": ["price_drop"]})
    assert changes["count"] == 1 and changes["items"][0]["details"]["pct"] < 0
    comps = _call("get_comparables", {"listing_id": str(lid)})
    assert comps["sample_size"] >= 4 and "methodology" in comps
    an = _call("analyze_listing", {"listing_id": str(lid), "profile": "project_car_enthusiast"})
    assert an["project_score"]["total"] >= 0 and an["deal"]["deal_score"] >= 0
    cmp_ = _call("compare_cars", {"listing_ids": [str(lid), str(res["items"][1]["id"])]})
    assert len(cmp_["items"]) == 2 and cmp_["ranking_by_project_score"]
    deals = _call("find_deals", {"price_max": 9000, "limit": 3})
    assert deals["items"] and "reasons" in deals["items"][0]
    drops = _call("find_price_drops", {"min_pct": 5, "since": "1d"})
    assert drops["total"] == 1
    veh = _call("get_vehicle", {"vehicle_id": det["listing"]["vehicle_id"]})
    assert veh["listings"]
    mk = _call("analyze_market", {"metric": "summary", "group_by": "province"})
    assert mk["listings_considered"] >= 6
    new = _call("get_new_listings", {"since": "1h"})
    assert new["total"] >= 6
    ss = _call("create_saved_search", {"name": "mcp fake", "params": {"make": "BMW"}, "provider": "fake"})
    assert ss["name"] == "mcp fake"
    out = _call("run_saved_search", {"name_or_id": "mcp fake"})
    assert out["run"]["status"] == "completed"
    st = _call("get_status", {})
    assert st["database"]["counts"]["listings"] >= 6
    gens = _call("get_generation_codes", {})
    assert gens["generations"] and gens["scoring_profiles"]
    live = _call("search_live_marketplace", {"provider": "fake", "make": "BMW", "max_pages": 1, "fetch_details": False, "limit": 5})
    assert live["crawl"]["status"] in ("completed", "partial") and live["items"]
