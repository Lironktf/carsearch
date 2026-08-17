from sqlalchemy import select

from carsearch.collectors.ingest import ingest_listing
from carsearch.database.engine import new_session
from carsearch.database.schema import Listing, Vehicle, VehicleCandidate
from carsearch.dedupe.engine import AUTO_MERGE_THRESHOLD, description_similarity, score_pair
from carsearch.models import Seller, SellerType
from tests.conftest import make_listing


def test_vin_exact_match_merges_across_sources(db):
    s = new_session()
    a = ingest_listing(s, make_listing(source="autotrader", source_listing_id="a1", vin="WBAWC33528PC87550", price_cad=3800))
    b = ingest_listing(s, make_listing(source="kijiji", source_listing_id="k1", vin="WBAWC33528PC87550", price_cad=6995, seller=Seller(source="kijiji", source_seller_id="d9", seller_type=SellerType.DEALER)))
    s.commit()
    ra, rb = s.get(Listing, a.listing_id), s.get(Listing, b.listing_id)
    assert ra.vehicle_id == rb.vehicle_id
    v = s.get(Vehicle, ra.vehicle_id)
    assert v.vin == "WBAWC33528PC87550" and v.listing_count == 2
    s.close()


def test_soft_match_same_phone_and_mileage_merges(db):
    s = new_session()
    a = ingest_listing(s, make_listing(source="autotrader", source_listing_id="a1", vin=None))
    b = ingest_listing(s, make_listing(source="facebook", source_listing_id="f1", vin=None, mileage_km=180500, seller=Seller(source="facebook", source_seller_id="fb9", seller_type=SellerType.PRIVATE, phone="4165551234")))
    s.commit()
    ra, rb = s.get(Listing, a.listing_id), s.get(Listing, b.listing_id)
    m = score_pair(ra, rb)
    assert m.confidence >= AUTO_MERGE_THRESHOLD, m
    assert ra.vehicle_id == rb.vehicle_id
    s.close()


def test_uncertain_match_recorded_not_merged(db):
    s = new_session()
    a = ingest_listing(s, make_listing(source="autotrader", source_listing_id="a1", vin=None, seller=Seller(source="autotrader", source_seller_id="s1", seller_type=SellerType.PRIVATE, phone="4165551234")))
    # same year/make/model/trim/transmission/city, mileage 4% off, different phone, description differs
    b = ingest_listing(s, make_listing(source="autotrader", source_listing_id="a2", vin=None, mileage_km=187000, description="Different words entirely about the same kind of car for sale today.", seller=Seller(source="autotrader", source_seller_id="s2", seller_type=SellerType.PRIVATE, phone="6475550000")))
    s.commit()
    ra, rb = s.get(Listing, a.listing_id), s.get(Listing, b.listing_id)
    m = score_pair(ra, rb)
    assert 0.5 <= m.confidence < AUTO_MERGE_THRESHOLD, m
    assert ra.vehicle_id != rb.vehicle_id
    cands = s.execute(select(VehicleCandidate)).scalars().all()
    assert len(cands) == 1 and cands[0].confidence == m.confidence
    s.close()


def test_different_transmission_or_province_not_matched(db):
    from carsearch.models import Transmission

    s = new_session()
    a = ingest_listing(s, make_listing(source="autotrader", source_listing_id="a1", vin=None))
    b = ingest_listing(s, make_listing(source="autotrader", source_listing_id="a2", vin=None, transmission=Transmission.AUTOMATIC, province="BC", city="Vancouver", seller=Seller(source="autotrader", source_seller_id="s3", seller_type=SellerType.PRIVATE, phone="6045550000")))
    s.commit()
    ra, rb = s.get(Listing, a.listing_id), s.get(Listing, b.listing_id)
    assert score_pair(ra, rb).confidence < 0.5
    assert ra.vehicle_id != rb.vehicle_id
    s.close()


def test_description_similarity():
    a = "selling my 2009 bmw 328i manual, well maintained, new brakes and tires, no rust"
    b = "Selling my 2009 BMW 328i manual. Well maintained; new brakes and tires. No rust!"
    assert description_similarity(a, b) > 0.6
    assert description_similarity(a, "totally different text about a big red truck with a plow and a trailer hitch") < 0.1
    assert description_similarity(a, None) is None
