from datetime import timedelta

from carsearch.collectors.ingest import ingest_listing
from carsearch.database.engine import new_session
from carsearch.database.schema import utcnow
from carsearch.geo.geo import Geocoder, bounding_box, haversine_km, parse_location_text
from carsearch.models import Seller, SellerType, Transmission
from carsearch.search.engine import LocalSearch, SearchQuery, parse_keywords, parse_since
from tests.conftest import make_listing


def test_haversine_known_distances():
    # Toronto -> Montreal ~ 504 km, Toronto -> Vaughan ~ 21 km, Toronto -> Vancouver ~ 3360 km
    assert abs(haversine_km(43.6532, -79.3832, 45.5019, -73.5674) - 504) < 8
    assert abs(haversine_km(43.6532, -79.3832, 43.8361, -79.4983) - 22.5) < 3
    assert abs(haversine_km(43.6532, -79.3832, 49.2827, -123.1207) - 3360) < 30
    assert haversine_km(43.6, -79.3, 43.6, -79.3) == 0


def test_bounding_box_contains_circle():
    min_lat, max_lat, min_lon, max_lon = bounding_box(43.65, -79.38, 100)
    assert min_lat < 43.65 - 0.85 and max_lat > 43.65 + 0.85
    assert min_lon < -79.38 - 1.1 and max_lon > -79.38 + 1.1


def test_parse_location_text():
    assert parse_location_text("Vaughan, ON") == ("Vaughan", "ON", None)
    assert parse_location_text("M5V 3L9") == (None, None, "M5V 3L9")
    assert parse_location_text("Ontario") == (None, "ON", None)
    assert parse_location_text("Toronto") == ("Toronto", None, None)
    assert parse_location_text("Quebec City QC") == ("Quebec City", "QC", None)


def test_geocoder_seed_and_learned(db):
    s = new_session()
    g = Geocoder(s)
    lat, lon, precision, name = g.geocode("Vaughan")
    assert precision == "city" and abs(lat - 43.836) < 0.01 and name.startswith("Vaughan")
    lat, lon, precision, name = g.geocode("Ontario")
    assert precision == "province"
    assert g.geocode("Nowhereville XYZ") is None
    # learned centroid from listings with exact coordinates
    ingest_listing(s, make_listing(source_listing_id="l1", city="Smallville", province="ON", postal_code="K0A 1A0", latitude=45.10, longitude=-75.50, is_detail=True))
    ingest_listing(s, make_listing(source_listing_id="l2", city="Smallville", province="ON", postal_code="K0A 1B0", latitude=45.12, longitude=-75.52, is_detail=True))
    s.commit()
    lat, lon, precision, name = g.geocode("Smallville, ON")
    assert precision == "city" and abs(lat - 45.11) < 0.02
    lat, lon, precision, name = g.geocode("K0A 1C0")
    assert precision == "postal"
    s.close()


def _seed(s):
    now = utcnow()
    ingest_listing(s, make_listing(source_listing_id="t1", city="Toronto", province="ON", latitude=43.6532, longitude=-79.3832, price_cad=6000, is_detail=True), observed_at=now - timedelta(days=1))
    ingest_listing(s, make_listing(source_listing_id="v1", city="Vaughan", province="ON", latitude=43.8361, longitude=-79.4983, price_cad=8000, transmission=Transmission.AUTOMATIC, is_detail=True), observed_at=now - timedelta(days=10))
    ingest_listing(s, make_listing(source_listing_id="m1", city="Montreal", province="QC", latitude=45.5019, longitude=-73.5674, price_cad=5000, description="Salvage title, rebuilt. Runs great.", is_detail=True), observed_at=now - timedelta(days=40))
    ingest_listing(s, make_listing(source_listing_id="c1", make="Audi", model="TT", trim="225 quattro", generation="8N (Mk1)", year=2002, title="2002 Audi TT 225 quattro", seller_type=SellerType.DEALER, city="Calgary", province="AB", latitude=51.0447, longitude=-114.0719, price_cad=6200, is_detail=True, seller=Seller(source="autotrader", source_seller_id="d1", seller_type=SellerType.DEALER)), observed_at=now - timedelta(hours=5))
    # price drop on m1
    ingest_listing(s, make_listing(source_listing_id="m1", city="Montreal", province="QC", latitude=45.5019, longitude=-73.5674, price_cad=4200, description="Salvage title, rebuilt. Runs great.", is_detail=True), observed_at=now - timedelta(days=2))
    s.commit()


def test_search_filters_and_distance(db):
    s = new_session()
    _seed(s)
    ls = LocalSearch(s)
    r = ls.search(SearchQuery(make="BMW"))
    assert r.total == 3
    r = ls.search(SearchQuery(make="BMW", transmission="manual"))
    assert r.total == 2
    r = ls.search(SearchQuery(provinces=["ON"]))
    assert r.total == 2
    r = ls.search(SearchQuery(provinces=["ON", "QC"]))
    assert r.total == 3
    r = ls.search(SearchQuery(location="Toronto", radius_km=50))
    assert {i["city"] for i in r.items} == {"Toronto", "Vaughan"}
    assert all(i["distance_km"] is not None for i in r.items)
    r = ls.search(SearchQuery(location="Toronto", radius_km=800))
    assert {i["city"] for i in r.items} == {"Toronto", "Vaughan", "Montreal"}
    r = ls.search(SearchQuery(latitude=45.5, longitude=-73.5, radius_km=30, sort="distance"))
    assert r.total == 1 and r.items[0]["city"] == "Montreal"
    r = ls.search(SearchQuery(keywords="salvage"))
    assert r.total == 1
    r = ls.search(SearchQuery(keywords="-salvage", make="BMW"))
    assert r.total == 2
    r = ls.search(SearchQuery(model="328i"))
    assert r.total == 3
    r = ls.search(SearchQuery(generation="E90"))
    assert r.total == 3
    r = ls.search(SearchQuery(generation="8N"))
    assert r.total == 1
    r = ls.search(SearchQuery(newly_listed_since="24h"))
    assert {i["source_listing_id"] for i in r.items} == {"c1"}
    r = ls.search(SearchQuery(price_drop_min_pct=10))
    assert r.total == 1 and r.items[0]["city"] == "Montreal" and r.items[0]["price_change_pct"] == -16.0
    r = ls.search(SearchQuery(min_days_on_market=30))
    assert r.total == 1
    r = ls.search(SearchQuery(max_days_on_market=2))
    assert r.total == 2
    r = ls.search(SearchQuery(seller_type="dealer"))
    assert r.total == 1
    r = ls.search(SearchQuery(sort="price_asc", limit=2))
    assert [i["price_cad"] for i in r.items] == [4200, 6000] and r.total == 4 and r.as_dict()["next_offset"] == 2
    r = ls.search(SearchQuery(sort="price_asc", limit=2, offset=2))
    assert [i["price_cad"] for i in r.items] == [6200, 8000]
    s.close()


def test_parse_helpers():
    inc, exc = parse_keywords('manual "one owner" -salvage')
    assert inc == ["manual", "one owner"] and exc == ["salvage"]
    assert (utcnow() - parse_since("24h")).total_seconds() > 86000
    assert parse_since("2026-01-01T00:00:00").year == 2026
