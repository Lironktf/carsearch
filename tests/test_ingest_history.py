"""Ingest + price-history + change-detection + migration tests."""
from datetime import timedelta

from sqlalchemy import select

from carsearch.collectors.ingest import ingest_listing, mark_not_observed
from carsearch.database.engine import new_session, run_migrations
from carsearch.database.schema import Listing, ListingEvent, ListingSnapshot, RawPayload, SchemaMigration, utcnow
from carsearch.models import ListingStatus
from tests.conftest import make_listing


def test_migrations_recorded(db):
    s = new_session()
    versions = sorted(v.version for v in s.execute(select(SchemaMigration)).scalars())
    assert versions[0] == 1 and len(versions) >= 2
    # re-running is a no-op
    assert run_migrations(db) == []
    s.close()


def test_new_listing_creates_snapshot_event_raw_and_vehicle(db):
    s = new_session()
    res = ingest_listing(s, make_listing())
    s.commit()
    assert res.outcome == "added" and res.is_new
    row = s.get(Listing, res.listing_id)
    assert row.price_cad == 7500 and row.initial_price_cad == 7500 and row.min_price_cad == 7500
    assert row.vehicle_id is not None
    assert row.seller_id is not None
    assert row.photo_count == 2
    assert row.search_text and "328i" in row.search_text and "e90" in row.search_text
    snaps = s.execute(select(ListingSnapshot).where(ListingSnapshot.listing_id == row.id)).scalars().all()
    assert len(snaps) == 1 and snaps[0].changes == ["new"]
    events = s.execute(select(ListingEvent).where(ListingEvent.listing_id == row.id)).scalars().all()
    assert [e.event_type for e in events] == ["new_listing"]
    assert s.execute(select(RawPayload)).scalars().first() is not None
    s.close()


def test_price_drop_and_history(db):
    s = new_session()
    t0 = utcnow() - timedelta(days=10)
    r1 = ingest_listing(s, make_listing(), observed_at=t0)
    r2 = ingest_listing(s, make_listing(price_cad=6900.0), observed_at=t0 + timedelta(days=3))
    r3 = ingest_listing(s, make_listing(price_cad=6900.0), observed_at=t0 + timedelta(days=3, hours=1))  # unchanged, no snapshot (< 24h)
    r4 = ingest_listing(s, make_listing(price_cad=6500.0, mileage_km=181000), observed_at=t0 + timedelta(days=8))
    s.commit()
    assert r1.listing_id == r2.listing_id == r3.listing_id == r4.listing_id
    assert r2.outcome == "updated" and "price_drop" in r2.changes
    assert r3.outcome == "unchanged"
    assert "price_drop" in r4.changes and "mileage_changed" in r4.changes
    row = s.get(Listing, r1.listing_id)
    assert row.price_cad == 6500 and row.initial_price_cad == 7500 and row.min_price_cad == 6500 and row.max_price_cad == 7500
    assert row.price_drop_count == 2 and row.price_change_count == 2
    snaps = s.execute(select(ListingSnapshot).where(ListingSnapshot.listing_id == row.id).order_by(ListingSnapshot.observed_at)).scalars().all()
    assert [sn.price_cad for sn in snaps] == [7500, 6900, 6500]
    drops = s.execute(select(ListingEvent).where(ListingEvent.listing_id == row.id, ListingEvent.event_type == "price_drop")).scalars().all()
    assert len(drops) == 2
    assert drops[0].details["pct"] == -8.0
    assert round(drops[1].details["pct"], 1) == -5.8
    s.close()


def test_price_increase_description_change_relist(db):
    s = new_session()
    t0 = utcnow() - timedelta(days=5)
    r1 = ingest_listing(s, make_listing(), observed_at=t0)
    row = s.get(Listing, r1.listing_id)
    mark_not_observed(s, row, now=t0 + timedelta(days=1))
    assert row.status == ListingStatus.NOT_OBSERVED.value and row.removed_at is not None
    r2 = ingest_listing(s, make_listing(price_cad=7900.0, description="Totally new text about this car with more details."), observed_at=t0 + timedelta(days=3))
    s.commit()
    assert set(r2.changes) >= {"relisted", "price_increase", "description_changed"}
    row = s.get(Listing, r1.listing_id)
    assert row.status == "active" and row.reappeared_count == 1 and row.removed_at is None
    types = [e.event_type for e in s.execute(select(ListingEvent).where(ListingEvent.listing_id == row.id).order_by(ListingEvent.id)).scalars()]
    assert types == ["new_listing", "not_observed", "relisted", "price_increase", "description_changed"]
    s.close()


def test_detail_enriches_without_erasing(db):
    from carsearch.models import Drivetrain

    s = new_session()
    r1 = ingest_listing(s, make_listing())
    detail = make_listing(is_detail=True, drivetrain=Drivetrain.AWD, latitude=43.7, longitude=-79.4, vin="WBAWC33528PC87550", description=None, price_cad=None)
    r2 = ingest_listing(s, detail)
    s.commit()
    row = s.get(Listing, r1.listing_id)
    assert row.drivetrain == "awd" and row.latitude == 43.7 and row.vin == "WBAWC33528PC87550"
    assert row.description  # not erased by empty detail description
    assert row.price_cad == 7500  # not erased by missing detail price
    assert row.detail_fetched_at is not None
    assert r2.outcome == "updated"
    s.close()


def test_malformed_listing_does_not_break_others(db):
    """Simulates the collector's per-listing isolation using nested transactions."""
    from sqlalchemy.exc import IntegrityError

    s = new_session()
    ok = ingest_listing(s, make_listing(source_listing_id="ok-1"))
    s.commit()
    bad = make_listing(source_listing_id="bad-1")
    bad.canonical_url = None  # type: ignore[assignment]  # violates NOT NULL
    failed = False
    try:
        with s.begin_nested():
            ingest_listing(s, bad)
    except Exception:
        failed = True
    ok2 = ingest_listing(s, make_listing(source_listing_id="ok-2"))
    s.commit()
    assert failed and ok.listing_id and ok2.listing_id
    assert s.execute(select(Listing).where(Listing.source_listing_id == "bad-1")).scalar_one_or_none() is None
    s.close()
