"""Canonical, marketplace-independent data model.

Every provider converts its native payload into `VehicleListing`. Nothing outside
`carsearch.providers.<name>` may depend on marketplace-specific field names.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


class Transmission(str, Enum):
    MANUAL = "manual"
    AUTOMATIC = "automatic"
    CVT = "cvt"
    DCT = "dct"  # dual clutch / automated manual
    UNKNOWN = "unknown"


class Drivetrain(str, Enum):
    FWD = "fwd"
    RWD = "rwd"
    AWD = "awd"
    FOUR_WD = "4wd"
    UNKNOWN = "unknown"


class FuelType(str, Enum):
    GASOLINE = "gasoline"
    DIESEL = "diesel"
    HYBRID = "hybrid"
    PLUGIN_HYBRID = "plugin_hybrid"
    ELECTRIC = "electric"
    FLEX = "flex_fuel"
    LPG = "lpg"
    CNG = "cng"
    OTHER = "other"
    UNKNOWN = "unknown"


class BodyStyle(str, Enum):
    SEDAN = "sedan"
    COUPE = "coupe"
    HATCHBACK = "hatchback"
    WAGON = "wagon"
    CONVERTIBLE = "convertible"
    SUV = "suv"
    PICKUP = "pickup"
    VAN = "van"
    MINIVAN = "minivan"
    OTHER = "other"
    UNKNOWN = "unknown"


class SellerType(str, Enum):
    PRIVATE = "private"
    DEALER = "dealer"
    UNKNOWN = "unknown"


class ListingStatus(str, Enum):
    ACTIVE = "active"
    NOT_OBSERVED = "not_observed"  # disappeared from the marketplace; NOT necessarily sold
    REMOVED = "removed"  # marketplace explicitly says removed/expired
    SOLD = "sold"  # only when there is evidence


class Seller(BaseModel):
    source: str
    source_seller_id: Optional[str] = None
    name: Optional[str] = None
    seller_type: SellerType = SellerType.UNKNOWN
    phone: Optional[str] = None
    city: Optional[str] = None
    province: Optional[str] = None
    url: Optional[str] = None
    raw: dict[str, Any] = Field(default_factory=dict)


class Photo(BaseModel):
    url: str
    position: int = 0
    width: Optional[int] = None
    height: Optional[int] = None


class VehicleListing(BaseModel):
    """Canonical listing. Prices in CAD, distances in km."""

    source: str
    source_listing_id: str
    canonical_url: str
    title: Optional[str] = None

    year: Optional[int] = None
    make: Optional[str] = None
    model: Optional[str] = None
    trim: Optional[str] = None
    generation: Optional[str] = None  # normalized chassis code / generation label
    body_style: BodyStyle = BodyStyle.UNKNOWN

    price_cad: Optional[float] = None
    original_price_cad: Optional[float] = None  # MSRP / "was" price if exposed
    mileage_km: Optional[int] = None

    transmission: Transmission = Transmission.UNKNOWN
    transmission_raw: Optional[str] = None
    drivetrain: Drivetrain = Drivetrain.UNKNOWN
    drivetrain_raw: Optional[str] = None
    engine: Optional[str] = None
    displacement_l: Optional[float] = None
    cylinders: Optional[int] = None
    horsepower: Optional[int] = None
    fuel_type: FuelType = FuelType.UNKNOWN
    exterior_colour: Optional[str] = None
    interior_colour: Optional[str] = None
    vin: Optional[str] = None
    doors: Optional[int] = None

    seller: Optional[Seller] = None
    seller_type: SellerType = SellerType.UNKNOWN
    dealer_name: Optional[str] = None
    dealer_id: Optional[str] = None

    city: Optional[str] = None
    province: Optional[str] = None
    postal_code: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None

    description: Optional[str] = None
    features: list[str] = Field(default_factory=list)
    photos: list[Photo] = Field(default_factory=list)
    history_report_url: Optional[str] = None
    is_damaged: Optional[bool] = None  # marketplace-flagged damaged / salvage
    listing_created_at: Optional[datetime] = None
    status: ListingStatus = ListingStatus.ACTIVE
    is_detail: bool = False  # True when populated from a detail page (richer data)

    raw: dict[str, Any] = Field(default_factory=dict)  # complete raw source payload
    extra: dict[str, Any] = Field(default_factory=dict)  # normalized-but-uncategorized source fields

    @field_validator("vin")
    @classmethod
    def _clean_vin(cls, v: Optional[str]) -> Optional[str]:
        if not v:
            return None
        v = v.strip().upper()
        return v if 11 <= len(v) <= 17 else None

    @property
    def photo_urls(self) -> list[str]:
        return [p.url for p in self.photos]

    @property
    def key(self) -> str:
        return f"{self.source}:{self.source_listing_id}"


class SearchParams(BaseModel):
    """Marketplace search parameters (superset; providers ignore what they cannot map)."""

    make: Optional[str] = None
    model: Optional[str] = None
    trim: Optional[str] = None
    generation: Optional[str] = None
    min_year: Optional[int] = None
    max_year: Optional[int] = None
    min_price: Optional[float] = None
    max_price: Optional[float] = None
    min_mileage: Optional[int] = None
    max_mileage: Optional[int] = None
    transmission: Optional[Transmission] = None
    drivetrain: Optional[Drivetrain] = None
    fuel_type: Optional[FuelType] = None
    body_style: Optional[BodyStyle] = None
    province: Optional[str] = None
    city: Optional[str] = None
    postal_code: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    radius_km: Optional[int] = None
    seller_type: Optional[SellerType] = None
    keywords: Optional[str] = None
    include_damaged: bool = True
    sort: str = "newest"  # newest | price_asc | price_desc | mileage_asc | distance | relevance
    newest_first: bool = True
    max_pages: Optional[int] = None

    def describe(self) -> str:
        parts = []
        for k, v in self.model_dump(exclude_none=True).items():
            if k in ("sort", "newest_first", "include_damaged"):
                continue
            parts.append(f"{k}={v.value if isinstance(v, Enum) else v}")
        return " ".join(parts) or "(all)"


class ProviderCapabilities(BaseModel):
    name: str
    supports_search: bool = True
    supports_detail: bool = True
    supports_radius: bool = True
    supports_seller_type: bool = True
    supports_transmission: bool = True
    supports_keywords: bool = False
    supports_province: bool = False
    max_pages: Optional[int] = None
    notes: str = ""
