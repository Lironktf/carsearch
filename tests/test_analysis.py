"""Description flags, comps, scoring, deals, market analytics."""
from datetime import timedelta

from carsearch.analysis.comps import Subject, comparables
from carsearch.analysis.deals import deal_signals_for_listing
from carsearch.analysis.description import analyze_description, flag_names
from carsearch.analysis.market import analyze_market, find_price_drops
from carsearch.collectors.ingest import ingest_listing
from carsearch.database.engine import new_session
from carsearch.database.schema import Listing, utcnow
from carsearch.models import Transmission
from carsearch.scoring.engine import model_knowledge, resolve_profile, score_listing
from tests.conftest import make_listing


def test_description_flags_with_evidence_and_negation():
    text = "Selling my E90 328i. No rust at all, stored indoors every winter. Small oil leak from the valve cover. Needs brakes soon. Clutch replaced last year. Not a salvage car. OBO"
    res = analyze_description(text)
    names = {f["flag"]: f for f in res["flags"]}
    assert names["oil_leak"]["status"] == "present" and names["oil_leak"]["evidence"][0]["snippet"]
    assert names["rust"]["status"] == "negated"
    assert names["salvage_title"]["status"] == "negated"
    assert names["stored_indoors"]["status"] == "present"
    assert names["brakes"]["status"] == "present"
    assert names["negotiable_or_urgent"]["status"] == "present"
    assert "salvage_title" not in res["summary"]["critical"]
    assert "oil_leak" in flag_names(res)
    assert "rust" not in flag_names(res)
    assert res["summary"]["caveat"]


def test_description_flags_critical():
    res = analyze_description("Frame is rusted through at the rear, rockers are gone. Doesn't run, needs engine. Sold as is.")
    crit = set(res["summary"]["critical"])
    assert {"frame_rust", "doesnt_run"} <= crit
    assert res["summary"]["max_severity"] == "critical"
    empty = analyze_description(None)
    assert empty["flags"] == []


def _seed_market(s):
    now = utcnow()
    prices = [5000, 5500, 6000, 6500, 7000, 7500, 8000, 8500, 9000, 9500]
    for i, p in enumerate(prices):
        ingest_listing(s, make_listing(source_listing_id=f"m{i}", price_cad=p, mileage_km=150000 + i * 10000, transmission=Transmission.MANUAL if i % 2 == 0 else Transmission.AUTOMATIC, city="Toronto", province="ON", latitude=43.65, longitude=-79.38, is_detail=True), observed_at=now - timedelta(days=i * 3))
    s.commit()


def test_comparables_statistics_and_premiums(db):
    s = new_session()
    _seed_market(s)
    subj = Subject(make="BMW", model="3 Series", year=2009, generation="E90", trim="328i", mileage_km=200000, transmission="manual", price_cad=6200)
    res = comparables(s, subj)
    assert res["sample_size"] == 10
    st = res["stats_all"]
    assert st["median"] == 7250 and st["p25"] <= st["median"] <= st["p75"]
    assert res["mileage"]["price_per_1000km_slope"] > 0  # seeded: price rises with mileage (synthetic)
    assert "mileage_adjusted_median" in res["mileage"]
    assert res["subject_position"]["percentile_among_comparables"] == 30.0
    assert res["subject_position"]["diff_from_median_pct"] < 0
    assert res["manual_premium"]["measurable"] is True
    assert res["methodology"]["comparable_definition"].startswith("same generation")
    assert res["comparables"] and len(res["comparables"]) <= 15
    # tiny sample -> warning
    small = comparables(s, Subject(make="Audi", model="TT", year=2002))
    assert small["sample_size"] == 0
    s.close()


def test_scoring_profiles_and_caps(db):
    s = new_session()
    _seed_market(s)
    r = ingest_listing(s, make_listing(source_listing_id="subject", price_cad=5200, mileage_km=190000, description="Well maintained with service records. Garage kept. Small oil leak."))
    row = s.get(Listing, r.listing_id)
    res = score_listing(s, row, profile="project_car_enthusiast", persist=False)
    assert 0 <= res["total"] <= 100
    assert set(res["components"]) == {"price_value", "reliability", "diy_friendliness", "parts_availability", "aftermarket_support", "rust_risk", "powertrain_risk", "maintenance_risk", "mileage", "seller_quality", "modification_potential", "rarity_desirability", "listing_quality"}
    assert res["components"]["price_value"]["score"] > 6  # priced below comps
    assert res["knowledge"]["source"] == "model+generation"
    assert any("manual" in a for a in res["adjustments"])
    # frame rust caps the score
    r2 = ingest_listing(s, make_listing(source_listing_id="rusty", price_cad=3000, description="Frame rust, rockers rotted through, needs work"))
    row2 = s.get(Listing, r2.listing_id)
    res2 = score_listing(s, row2, profile="project_car_enthusiast", persist=False)
    assert res2["total"] <= 20 and any("frame_rust" in c for c in res2["caps_applied"])
    # over budget cap
    r3 = ingest_listing(s, make_listing(source_listing_id="pricey", price_cad=9500))
    res3 = score_listing(s, s.get(Listing, r3.listing_id), profile={"budget": 7000, "likes": ["enthusiast cars", "DIY repairability"], "major_negative": ["structural rust"]}, persist=False)
    assert res3["total"] <= 45 and res3["profile"] == "custom"
    s.close()


def test_resolve_profile_and_knowledge():
    p = resolve_profile("reliable_daily")
    assert p["weights"]["reliability"] == 3.0
    kb = model_knowledge("Mazda", "MX-5", "NA", 1995)
    assert kb["enthusiast"] and kb["rust_prone"] >= 7
    kb2 = model_knowledge("Toyota", "Corolla", None, 2010)
    assert kb2["reliability"] >= 8
    kb3 = model_knowledge("Zonda", "X", None, 2010)
    assert kb3["_source"] == "defaults"


def test_deals_and_price_drops(db):
    s = new_session()
    _seed_market(s)
    now = utcnow()
    ingest_listing(s, make_listing(source_listing_id="drop", price_cad=8000), observed_at=now - timedelta(days=20))
    r = ingest_listing(s, make_listing(source_listing_id="drop", price_cad=6400), observed_at=now - timedelta(days=1))
    ingest_listing(s, make_listing(source_listing_id="drop", price_cad=5900), observed_at=now - timedelta(hours=1))
    s.commit()
    row = s.get(Listing, r.listing_id)
    deal = deal_signals_for_listing(s, row, persist=False)
    assert deal["deal_score"] > 50
    assert any("price drop" in x or "price cuts" in x for x in deal["reasons"])
    assert deal["signals"]["price_drops"] == 2
    assert deal["caveat"]
    # a non-runner is capped
    r2 = ingest_listing(s, make_listing(source_listing_id="dead", price_cad=1500, description="Doesn't run, blown engine, sold as is"))
    d2 = deal_signals_for_listing(s, s.get(Listing, r2.listing_id), persist=False)
    assert d2["deal_score"] <= 55 and any("doesnt_run" in x for x in d2["risks"])
    s.close()
    fpd = find_price_drops(min_pct=10, since="7d")
    assert fpd["total"] == 1 and fpd["items"][0]["drop_pct"] == 26.2 and fpd["items"][0]["drops_in_window"] == 2
    fpd2 = find_price_drops(min_pct=30, since="7d")
    assert fpd2["total"] == 0


def test_market_analytics(db):
    s = new_session()
    _seed_market(s)
    s.close()
    res = analyze_market(metric="summary", make="BMW", group_by="transmission")
    assert res["listings_considered"] == 10 and set(res["result"]) == {"manual", "automatic"}
    res = analyze_market(metric="manual_premium", make="BMW", model="3 Series")
    assert res["result"]["groups"]["all"]["measurable"] is True
    res = analyze_market(metric="price_by_mileage", make="BMW")
    assert "150-200k" in res["result"]
    res = analyze_market(metric="price_distribution")
    assert res["result"]["summary"]["n"] == 10
    res = analyze_market(metric="price_over_time", make="BMW", days=90)
    assert res["result"]
    res = analyze_market(metric="cheapening", days=90)
    assert res["metric"] == "cheapening"
    res = analyze_market(metric="long_sitting")
    assert "items" in res
