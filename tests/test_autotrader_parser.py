"""Provider parser tests using saved fixtures (no network)."""
from carsearch.models import Drivetrain, SellerType, Transmission
from carsearch.providers.autotrader.parser import extract_next_data, full_size_image, parse_detail, parse_search_listing
from carsearch.providers.autotrader.provider import AutoTraderProvider, slugify
from carsearch.models import SearchParams, SellerType as ST, Transmission as TR


def test_parse_search_listings(srp_fixture):
    items = srp_fixture["pageProps"]["listings"]
    assert len(items) == 20
    parsed = [parse_search_listing(i) for i in items]
    private = [p for p in parsed if p.seller_type == SellerType.PRIVATE]
    assert private, "fixture should contain private sellers"
    p = private[0]
    assert p.source == "autotrader"
    assert p.source_listing_id
    assert p.canonical_url.startswith("https://www.autotrader.ca/offers/")
    assert p.make == "BMW"
    assert p.model == "3 Series"
    assert p.transmission == Transmission.MANUAL
    assert p.price_cad and p.price_cad > 0
    assert p.mileage_km and p.mileage_km > 1000
    assert p.province in {"ON", "QC", "BC", "AB", "NS", "NB", "MB", "SK", "PE", "NL"}
    assert p.postal_code
    assert p.photos and p.photos[0].url.endswith("1280x960.webp")
    assert p.raw["id"] == p.source_listing_id
    assert p.seller and p.seller.phone and len(p.seller.phone) == 10
    # every listing in the fixture parses without raising and keeps its raw payload
    assert all(x.raw for x in parsed)
    e90 = [x for x in parsed if x.year and 2007 <= x.year <= 2011]
    assert e90 and all(x.generation == "E90" for x in e90)


def test_parse_detail_private(vdp_private_fixture):
    ld = vdp_private_fixture["props"]["pageProps"]["listingDetails"]
    d = parse_detail(ld)
    assert d.is_detail
    assert d.year == 2006 and d.make == "BMW" and d.model == "3 Series"
    assert d.transmission == Transmission.MANUAL
    assert d.drivetrain == Drivetrain.AWD
    assert d.latitude and d.longitude
    assert d.city == "Markham" and d.postal_code == "L3S 3Y7"
    assert d.horsepower == 212 and d.cylinders == 6 and d.displacement_l == 3.0
    assert d.exterior_colour == "Black"
    assert d.listing_created_at is not None
    assert "Air conditioning" in d.features
    assert d.seller_type == SellerType.PRIVATE
    assert d.vin is None  # private listing without carfax


def test_parse_detail_dealer_vin_from_carfax(vdp_dealer_fixture):
    ld = vdp_dealer_fixture["pageProps"]["listingDetails"]
    d = parse_detail(ld)
    assert d.vin == "WBAWC33528PC87550"
    assert d.history_report_url and "carfax" in d.history_report_url
    assert d.seller_type == SellerType.DEALER
    assert d.dealer_name == "Regal Auctions Ltd"
    assert d.drivetrain == Drivetrain.FOUR_WD
    assert d.province == "AB"


def test_extract_next_data():
    html = '<html><script id="__NEXT_DATA__" type="application/json">{"buildId":"abc","props":{}}</script></html>'
    assert extract_next_data(html)["buildId"] == "abc"
    assert extract_next_data("<html></html>") is None


def test_full_size_image():
    assert full_size_image("https://x/y.jpg/250x188.webp") == "https://x/y.jpg/1280x960.webp"


def test_slugify_and_query_builder(db):
    assert slugify("3 Series") == "3-series"
    assert slugify("Mercedes-Benz") == "mercedes-benz"
    assert slugify("RAV 4") == "rav-4"
    prov = AutoTraderProvider.__new__(AutoTraderProvider)
    prov.settings = None
    q = AutoTraderProvider.build_query(prov, SearchParams(min_price=2000, max_price=8000, min_year=2006, max_year=2013, transmission=TR.MANUAL, seller_type=ST.PRIVATE, latitude=43.7, longitude=-79.4, radius_km=200, sort="newest"), page=3)
    assert q["pricefrom"] == "2000" and q["priceto"] == "8000"
    assert q["myfrom"] == "2006" and q["myto"] == "2013"
    assert q["gear"] == "M" and q["custtype"] == "P"
    assert q["lat"] == "43.70000" and q["lon"] == "-79.40000" and q["zipr"] == "200"
    assert q["sort"] == "age" and q["desc"] == "1" and q["page"] == "3"
    assert q["cy"] == "CA" and q["atype"] == "C"
