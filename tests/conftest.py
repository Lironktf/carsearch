"""Shared fixtures: an isolated temp SQLite database per test module and fixture loaders."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sqlalchemy import create_engine

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session", autouse=True)
def _env(tmp_path_factory):
    d = tmp_path_factory.mktemp("carsearch")
    os.environ["CARSEARCH_DATA_DIR"] = str(d / "data")
    os.environ["CARSEARCH_LOG_DIR"] = str(d / "logs")
    os.environ["CARSEARCH_DATABASE_URL"] = f"sqlite:///{d / 'test.db'}"
    os.environ["CARSEARCH_IMAGE_CACHE"] = "0"
    from carsearch.config.settings import reset_settings

    reset_settings()
    yield


@pytest.fixture()
def db(tmp_path):
    """Fresh database for a test (function scope)."""
    from carsearch.database.engine import reset_engine, set_engine

    engine = create_engine(f"sqlite:///{tmp_path / 'db.sqlite'}", future=True)
    set_engine(engine)
    yield engine
    reset_engine()


@pytest.fixture()
def srp_fixture() -> dict:
    return json.loads((FIXTURES / "autotrader" / "srp_bmw_3series_manual.json").read_text())


@pytest.fixture()
def vdp_private_fixture() -> dict:
    return json.loads((FIXTURES / "autotrader" / "vdp_private_next.json").read_text())


@pytest.fixture()
def vdp_dealer_fixture() -> dict:
    return json.loads((FIXTURES / "autotrader" / "vdp_dealer_next_data.json").read_text())


def make_listing(**overrides):
    """Build a canonical VehicleListing quickly for ingest tests."""
    from carsearch.models import Photo, Seller, SellerType, Transmission, VehicleListing

    base = dict(
        source="autotrader",
        source_listing_id="abc-1",
        canonical_url="https://www.autotrader.ca/offers/test-abc-1",
        title="2009 BMW 3 Series 328i",
        year=2009,
        make="BMW",
        model="3 Series",
        trim="328i",
        generation="E90",
        price_cad=7500.0,
        mileage_km=180000,
        transmission=Transmission.MANUAL,
        seller_type=SellerType.PRIVATE,
        city="Toronto",
        province="ON",
        postal_code="M5V 3L9",
        description="Well maintained, service records, no rust. Needs brakes.",
        photos=[Photo(url="https://img/1.jpg", position=0), Photo(url="https://img/2.jpg", position=1)],
        seller=Seller(source="autotrader", source_seller_id="s1", seller_type=SellerType.PRIVATE, phone="4165551234"),
        raw={"id": "abc-1"},
    )
    base.update(overrides)
    return VehicleListing(**base)
