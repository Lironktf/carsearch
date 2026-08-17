"""SQLAlchemy ORM schema. Works on SQLite (default) and PostgreSQL (CARSEARCH_DATABASE_URL)."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


class Seller(Base):
    __tablename__ = "sellers"
    __table_args__ = (UniqueConstraint("source", "source_seller_id", name="uq_seller_source_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(32), index=True)
    source_seller_id: Mapped[Optional[str]] = mapped_column(String(128), index=True)
    name: Mapped[Optional[str]] = mapped_column(String(256))
    seller_type: Mapped[str] = mapped_column(String(16), default="unknown")
    phone: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    city: Mapped[Optional[str]] = mapped_column(String(128))
    province: Mapped[Optional[str]] = mapped_column(String(8))
    url: Mapped[Optional[str]] = mapped_column(Text)
    listing_count: Mapped[int] = mapped_column(Integer, default=0)
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    raw: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)


class Vehicle(Base):
    """A physical vehicle, potentially referenced by several listings across marketplaces."""

    __tablename__ = "vehicles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vin: Mapped[Optional[str]] = mapped_column(String(17), index=True, unique=True)
    year: Mapped[Optional[int]] = mapped_column(Integer)
    make: Mapped[Optional[str]] = mapped_column(String(64))
    model: Mapped[Optional[str]] = mapped_column(String(64))
    trim: Mapped[Optional[str]] = mapped_column(String(128))
    generation: Mapped[Optional[str]] = mapped_column(String(64))
    transmission: Mapped[Optional[str]] = mapped_column(String(16))
    drivetrain: Mapped[Optional[str]] = mapped_column(String(16))
    exterior_colour: Mapped[Optional[str]] = mapped_column(String(64))
    fingerprint: Mapped[Optional[str]] = mapped_column(String(128), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    listing_count: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)

    listings: Mapped[list["Listing"]] = relationship(back_populates="vehicle")


class Listing(Base):
    """Current representation of one marketplace listing (one row per source listing)."""

    __tablename__ = "listings"
    __table_args__ = (
        UniqueConstraint("source", "source_listing_id", name="uq_listing_source_id"),
        Index("ix_listings_make_model", "make", "model"),
        Index("ix_listings_price", "price_cad"),
        Index("ix_listings_status_last_seen", "status", "last_seen"),
        Index("ix_listings_first_seen", "first_seen"),
        Index("ix_listings_prov", "province"),
        Index("ix_listings_latlon", "latitude", "longitude"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    source_listing_id: Mapped[str] = mapped_column(String(128))
    canonical_url: Mapped[str] = mapped_column(Text)
    title: Mapped[Optional[str]] = mapped_column(String(512))
    vehicle_id: Mapped[Optional[int]] = mapped_column(ForeignKey("vehicles.id"), index=True)
    seller_id: Mapped[Optional[int]] = mapped_column(ForeignKey("sellers.id"), index=True)

    year: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    make: Mapped[Optional[str]] = mapped_column(String(64))
    model: Mapped[Optional[str]] = mapped_column(String(64))
    trim: Mapped[Optional[str]] = mapped_column(String(128))
    generation: Mapped[Optional[str]] = mapped_column(String(64), index=True)
    body_style: Mapped[str] = mapped_column(String(16), default="unknown")

    price_cad: Mapped[Optional[float]] = mapped_column(Float)
    original_price_cad: Mapped[Optional[float]] = mapped_column(Float)
    initial_price_cad: Mapped[Optional[float]] = mapped_column(Float)  # first price we observed
    min_price_cad: Mapped[Optional[float]] = mapped_column(Float)
    max_price_cad: Mapped[Optional[float]] = mapped_column(Float)
    price_change_count: Mapped[int] = mapped_column(Integer, default=0)
    price_drop_count: Mapped[int] = mapped_column(Integer, default=0)
    last_price_change_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    mileage_km: Mapped[Optional[int]] = mapped_column(Integer, index=True)

    transmission: Mapped[str] = mapped_column(String(16), default="unknown", index=True)
    transmission_raw: Mapped[Optional[str]] = mapped_column(String(64))
    drivetrain: Mapped[str] = mapped_column(String(16), default="unknown")
    drivetrain_raw: Mapped[Optional[str]] = mapped_column(String(64))
    engine: Mapped[Optional[str]] = mapped_column(String(128))
    displacement_l: Mapped[Optional[float]] = mapped_column(Float)
    cylinders: Mapped[Optional[int]] = mapped_column(Integer)
    horsepower: Mapped[Optional[int]] = mapped_column(Integer)
    fuel_type: Mapped[str] = mapped_column(String(16), default="unknown")
    exterior_colour: Mapped[Optional[str]] = mapped_column(String(64))
    interior_colour: Mapped[Optional[str]] = mapped_column(String(64))
    vin: Mapped[Optional[str]] = mapped_column(String(17), index=True)
    doors: Mapped[Optional[int]] = mapped_column(Integer)

    seller_type: Mapped[str] = mapped_column(String(16), default="unknown", index=True)
    dealer_name: Mapped[Optional[str]] = mapped_column(String(256))
    dealer_id: Mapped[Optional[str]] = mapped_column(String(128))

    city: Mapped[Optional[str]] = mapped_column(String(128))
    province: Mapped[Optional[str]] = mapped_column(String(8))
    postal_code: Mapped[Optional[str]] = mapped_column(String(16))
    latitude: Mapped[Optional[float]] = mapped_column(Float)
    longitude: Mapped[Optional[float]] = mapped_column(Float)
    geo_precision: Mapped[Optional[str]] = mapped_column(String(16))  # exact | postal | city | none

    description: Mapped[Optional[str]] = mapped_column(Text)
    description_hash: Mapped[Optional[str]] = mapped_column(String(64))
    features: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    photo_count: Mapped[int] = mapped_column(Integer, default=0)
    history_report_url: Mapped[Optional[str]] = mapped_column(Text)
    is_damaged: Mapped[Optional[bool]] = mapped_column(Boolean)
    listing_created_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    search_text: Mapped[Optional[str]] = mapped_column(Text)  # lowercase concatenation for keyword search

    status: Mapped[str] = mapped_column(String(16), default="active")
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_changed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    removed_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    reappeared_count: Mapped[int] = mapped_column(Integer, default=0)
    detail_fetched_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    snapshot_count: Mapped[int] = mapped_column(Integer, default=0)
    extra: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)

    vehicle: Mapped[Optional[Vehicle]] = relationship(back_populates="listings")
    seller: Mapped[Optional[Seller]] = relationship()
    snapshots: Mapped[list["ListingSnapshot"]] = relationship(back_populates="listing", cascade="all, delete-orphan")
    photos: Mapped[list["Photo"]] = relationship(back_populates="listing", cascade="all, delete-orphan")

    @property
    def days_on_market(self) -> Optional[float]:
        start = self.listing_created_at or self.first_seen
        end = self.last_seen if self.status != "active" else utcnow()
        if not start:
            return None
        return round((end - start).total_seconds() / 86400.0, 1)


class ListingSnapshot(Base):
    __tablename__ = "listing_snapshots"
    __table_args__ = (Index("ix_snapshots_listing_time", "listing_id", "observed_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    observed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    price_cad: Mapped[Optional[float]] = mapped_column(Float)
    mileage_km: Mapped[Optional[int]] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    description_hash: Mapped[Optional[str]] = mapped_column(String(64))
    photo_count: Mapped[int] = mapped_column(Integer, default=0)
    seller_id: Mapped[Optional[int]] = mapped_column(Integer)
    changes: Mapped[Optional[list[Any]]] = mapped_column(JSON)  # list of change types detected at this observation
    provider_run_id: Mapped[Optional[int]] = mapped_column(Integer)

    listing: Mapped[Listing] = relationship(back_populates="snapshots")


class ListingEvent(Base):
    """Discrete change events (new, price_drop, removed, relisted, description_changed...)."""

    __tablename__ = "listing_events"
    __table_args__ = (Index("ix_events_type_time", "event_type", "observed_at"), Index("ix_events_listing", "listing_id"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    event_type: Mapped[str] = mapped_column(String(32))
    observed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    old_value: Mapped[Optional[str]] = mapped_column(String(512))
    new_value: Mapped[Optional[str]] = mapped_column(String(512))
    details: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    provider_run_id: Mapped[Optional[int]] = mapped_column(Integer)


class VehicleCandidate(Base):
    """Uncertain same-vehicle matches that were NOT auto-merged."""

    __tablename__ = "vehicle_candidates"
    __table_args__ = (UniqueConstraint("listing_id_a", "listing_id_b", name="uq_candidate_pair"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id_a: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    listing_id_b: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    confidence: Mapped[float] = mapped_column(Float)
    signals: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    resolution: Mapped[Optional[str]] = mapped_column(String(16))  # same | different | None(unresolved)


class Photo(Base):
    __tablename__ = "photos"
    __table_args__ = (UniqueConstraint("listing_id", "url", name="uq_photo_listing_url"), Index("ix_photos_phash", "phash"))

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    url: Mapped[str] = mapped_column(Text)
    position: Mapped[int] = mapped_column(Integer, default=0)
    local_path: Mapped[Optional[str]] = mapped_column(Text)
    sha256: Mapped[Optional[str]] = mapped_column(String(64))
    phash: Mapped[Optional[str]] = mapped_column(String(32))
    width: Mapped[Optional[int]] = mapped_column(Integer)
    height: Mapped[Optional[int]] = mapped_column(Integer)
    downloaded_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    analysis: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)

    listing: Mapped[Listing] = relationship(back_populates="photos")


class RawPayload(Base):
    """Compressed raw source payloads, kept for parser debugging when a site changes."""

    __tablename__ = "raw_payloads"
    __table_args__ = (Index("ix_raw_source_listing", "source", "source_listing_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(32))
    source_listing_id: Mapped[Optional[str]] = mapped_column(String(128))
    kind: Mapped[str] = mapped_column(String(16))  # search | detail | page
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    payload_gz: Mapped[bytes] = mapped_column(LargeBinary)
    size_bytes: Mapped[int] = mapped_column(Integer)


class SavedSearch(Base):
    __tablename__ = "searches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    provider: Mapped[str] = mapped_column(String(32), default="autotrader")
    params: Mapped[dict[str, Any]] = mapped_column(JSON)
    interval_minutes: Mapped[int] = mapped_column(Integer, default=360)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    fetch_details: Mapped[bool] = mapped_column(Boolean, default=True)
    alert_rules: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)  # e.g. {"price_drop_pct":10, "max_price":7000, "min_deal_score":70}
    scoring_profile: Mapped[Optional[str]] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    last_success_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    last_run_id: Mapped[Optional[int]] = mapped_column(Integer)
    run_count: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[Optional[str]] = mapped_column(Text)


class ProviderRun(Base):
    __tablename__ = "provider_runs"
    __table_args__ = (Index("ix_runs_provider_started", "provider", "started_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(32))
    search_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    kind: Mapped[str] = mapped_column(String(16), default="search")  # search | details | refresh
    params: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running | completed | failed | interrupted | partial
    pages_attempted: Mapped[int] = mapped_column(Integer, default=0)
    pages_completed: Mapped[int] = mapped_column(Integer, default=0)
    listings_seen: Mapped[int] = mapped_column(Integer, default=0)
    listings_added: Mapped[int] = mapped_column(Integer, default=0)
    listings_updated: Mapped[int] = mapped_column(Integer, default=0)
    listings_unchanged: Mapped[int] = mapped_column(Integer, default=0)
    listings_failed: Mapped[int] = mapped_column(Integer, default=0)
    requests_made: Mapped[int] = mapped_column(Integer, default=0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    errors: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    last_checkpoint: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    stats: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    notes: Mapped[Optional[str]] = mapped_column(Text)


class Alert(Base):
    __tablename__ = "alerts"
    __table_args__ = (Index("ix_alerts_created", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    rule: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16), default="info")
    listing_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    search_id: Mapped[Optional[int]] = mapped_column(Integer, index=True)
    title: Mapped[str] = mapped_column(String(512))
    reasons: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    payload: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    delivered_to: Mapped[Optional[list[Any]]] = mapped_column(JSON)
    dedupe_key: Mapped[Optional[str]] = mapped_column(String(256), index=True)


class Score(Base):
    __tablename__ = "scores"
    __table_args__ = (Index("ix_scores_listing_profile", "listing_id", "profile"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    profile: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(16), default="project")  # project | deal
    scored_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    total: Mapped[float] = mapped_column(Float)
    confidence: Mapped[Optional[float]] = mapped_column(Float)
    components: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    explanations: Mapped[Optional[dict[str, Any]]] = mapped_column(JSON)
    version: Mapped[str] = mapped_column(String(16), default="1")


class ListingAnalysis(Base):
    """Cached analyses (description flags, image analysis, comps) per listing."""

    __tablename__ = "listing_analysis"
    __table_args__ = (UniqueConstraint("listing_id", "kind", name="uq_analysis_listing_kind"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    kind: Mapped[str] = mapped_column(String(32))
    analyzed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    input_hash: Mapped[Optional[str]] = mapped_column(String(64))
    result: Mapped[dict[str, Any]] = mapped_column(JSON)


class HttpCache(Base):
    __tablename__ = "http_cache"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    url: Mapped[str] = mapped_column(Text)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status_code: Mapped[int] = mapped_column(Integer)
    etag: Mapped[Optional[str]] = mapped_column(String(128))
    content_type: Mapped[Optional[str]] = mapped_column(String(128))
    body_gz: Mapped[bytes] = mapped_column(LargeBinary)
    ttl_s: Mapped[int] = mapped_column(Integer)


class GeocodeCache(Base):
    __tablename__ = "geocode_cache"

    query: Mapped[str] = mapped_column(String(256), primary_key=True)
    latitude: Mapped[Optional[float]] = mapped_column(Float)
    longitude: Mapped[Optional[float]] = mapped_column(Float)
    resolved_name: Mapped[Optional[str]] = mapped_column(String(256))
    province: Mapped[Optional[str]] = mapped_column(String(8))
    source: Mapped[str] = mapped_column(String(32))
    precision: Mapped[str] = mapped_column(String(16), default="city")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SchemaMigration(Base):
    __tablename__ = "schema_migrations"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(128))
    applied_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class KeyValue(Base):
    """Small durable state store (provider build ids, taxonomy caches, checkpoints)."""

    __tablename__ = "kv_store"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
