"""Parse AutoTrader.ca (AutoScout24-platform) JSON payloads into `VehicleListing`.

Two payload shapes are handled:
  * search-result listing objects (from `pageProps.listings[]` of the SRP Next.js data)
  * detail objects (`pageProps.listingDetails` of the VDP Next.js data)

Field mapping is documented in docs/providers.md.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from carsearch.models import Photo, Seller, SellerType, VehicleListing
from carsearch.normalization.normalize import (
    clean_text,
    infer_generation,
    norm_body,
    norm_drivetrain,
    norm_fuel,
    norm_make,
    norm_model,
    norm_phone,
    norm_postal,
    norm_province,
    norm_seller_type,
    norm_str,
    norm_transmission,
    parse_int,
)

SOURCE = "autotrader"
BASE_URL = "https://www.autotrader.ca"

_IMG_SIZE_RE = re.compile(r"/(\d+x\d+)\.webp$")


def full_size_image(url: str) -> str:
    """SRP thumbnails end in /250x188.webp; the VDP uses /1280x960.webp for the same asset."""
    return _IMG_SIZE_RE.sub("/1280x960.webp", url)


def _split_trim(model_version_input: Optional[str], motor_type: Optional[str]) -> Optional[str]:
    if motor_type:
        return norm_str(motor_type)
    mvi = norm_str(model_version_input)
    if not mvi:
        return None
    # dealer free text: keep it short and drop marketing separators
    first = re.split(r"[|!]|\s-\s|,", mvi)[0].strip()
    return first[:60] if first else None


def _vin_from_carfax(url: Optional[str]) -> Optional[str]:
    if not url:
        return None
    try:
        q = parse_qs(urlparse(url).query)
        v = q.get("vin", [None])[0]
        return v.upper() if v else None
    except Exception:
        return None


def _seller_from(obj: dict[str, Any], location: dict[str, Any]) -> Seller:
    stype = norm_seller_type(obj.get("type"))
    phones = obj.get("phones") or []
    phone = None
    for p in phones:
        phone = norm_phone(p.get("callTo") or p.get("formattedNumber"))
        if phone:
            break
    dealer = obj.get("dealer") or {}
    return Seller(
        source=SOURCE,
        source_seller_id=str(obj.get("id")) if obj.get("id") is not None else None,
        name=norm_str(obj.get("companyName")),
        seller_type=stype,
        phone=phone,
        city=norm_str(location.get("city")),
        province=norm_province(location.get("provinceCode") or dealer.get("region")),
        url=(obj.get("links") or {}).get("infoPage"),
        raw={k: v for k, v in obj.items() if k not in ("logo",)},
    )


def parse_search_listing(item: dict[str, Any]) -> VehicleListing:
    v = item.get("vehicle") or {}
    loc = item.get("location") or {}
    price = item.get("price") or {}
    seller_obj = item.get("seller") or {}
    seller = _seller_from(seller_obj, loc)

    year = parse_int(v.get("modelYear"))
    year_inferred = False
    if not year:
        year = infer_year_from_text(v.get("modelVersionInput"), clean_text(item.get("description") or "")[:200] if item.get("description") else None)
        year_inferred = year is not None
    make = norm_make(v.get("make"))
    model = norm_model(v.get("model") or v.get("modelGroup"))
    trim = _split_trim(v.get("modelVersionInput"), v.get("motorTypeName"))
    disp_cc = parse_int(v.get("engineDisplacementInCCM"))
    photos = [Photo(url=full_size_image(u), position=i) for i, u in enumerate(item.get("images") or [])]
    url = item.get("url") or ""
    if url.startswith("/"):
        url = BASE_URL + url

    listing = VehicleListing(
        source=SOURCE,
        source_listing_id=str(item["id"]),
        canonical_url=url,
        title=norm_str(" ".join(str(x) for x in [year, make, model, v.get("modelVersionInput") or trim or ""] if x)),
        year=year,
        make=make,
        model=model,
        trim=trim,
        generation=infer_generation(make, model, year, trim),
        body_style=norm_body(v.get("bodyType")),
        price_cad=float(price["priceRaw"]) if price.get("priceRaw") else None,
        original_price_cad=_price_from_text(price.get("suggestedRetailPrice")) or _price_from_text((item.get("superDeal") or {}).get("oldPriceFormatted")),
        mileage_km=parse_int(v.get("mileageInKm")),
        transmission=norm_transmission(v.get("transmission")),
        transmission_raw=norm_str(v.get("transmission")),
        displacement_l=round(disp_cc / 1000.0, 1) if disp_cc else None,
        fuel_type=norm_fuel(v.get("fuel")),
        seller=seller,
        seller_type=seller.seller_type,
        dealer_name=seller.name if seller.seller_type == SellerType.DEALER else None,
        dealer_id=seller.source_seller_id if seller.seller_type == SellerType.DEALER else None,
        city=norm_str(loc.get("city")),
        province=norm_province(loc.get("provinceCode")),
        postal_code=norm_postal(loc.get("zip")),
        description=clean_text(item.get("description")),
        photos=photos,
        is_damaged=bool(v.get("isCurrentlyDamaged")) if v.get("isCurrentlyDamaged") is not None else None,
        is_detail=False,
        raw=item,
        extra={
            "cross_reference_id": item.get("crossReferenceId"),
            "model_version_input": v.get("modelVersionInput"),
            "motor_type": v.get("motorTypeName"),
            "model_id": v.get("modelId"),
            "offer_type": v.get("offerType"),
            "ad_tier": item.get("adTier"),
            "price_evaluation": price.get("priceEvaluation"),
            "search_result_type": item.get("searchResultType"),
            "model_taxonomy": (item.get("tracking") or {}).get("modelTaxonomy"),
            "deal_builder_url": item.get("dealBuilderUrlEN"),
            "street": loc.get("street"),
            "year_inferred": year_inferred or None,
        },
    )
    return listing


_YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-4]\d)\b")


def infer_year_from_text(*texts: Optional[str]) -> Optional[int]:
    """Fallback when the structured modelYear is missing: first plausible year in title/description."""
    for t in texts:
        if not t:
            continue
        m = _YEAR_RE.search(t)
        if m:
            return int(m.group(1))
    return None


def _price_from_text(s: Optional[str]) -> Optional[float]:
    if not s:
        return None
    digits = re.sub(r"[^\d.]", "", s)
    try:
        val = float(digits) if digits else None
    except ValueError:
        return None
    return val if val and val > 0 else None


def _parse_ts(s: Optional[str]) -> Optional[datetime]:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def parse_detail(ld: dict[str, Any]) -> VehicleListing:
    v = ld.get("vehicle") or {}
    loc = ld.get("location") or {}
    seller_obj = ld.get("seller") or {}
    dealer = seller_obj.get("dealer") or {}
    prov = norm_province(loc.get("provinceCode") or dealer.get("region"))
    seller = _seller_from(seller_obj, {**loc, "provinceCode": prov})
    prices = ld.get("prices") or {}
    pub = prices.get("public") or {}
    price_raw = pub.get("priceRaw") or (prices.get("dealer") or {}).get("priceRaw")

    year = parse_int(v.get("modelYear"))
    year_inferred = False
    if not year:
        year = infer_year_from_text(v.get("modelVersionInput"), clean_text(ld.get("description") or "")[:200] if ld.get("description") else None)
        year_inferred = year is not None
    make = norm_make(v.get("make"))
    model = norm_model(v.get("model") or v.get("modelGroup"))
    trim = _split_trim(v.get("modelVersionInput"), v.get("motorTypeName"))
    features: list[str] = []
    for cat, items in (v.get("equipment") or {}).items():
        for it in items or []:
            if isinstance(it, dict) and it.get("id"):
                features.append(str(it["id"]))
    carfax = (ld.get("vehicleReport") or {}).get("carfax") or {}
    history_url = carfax.get("reportUrlEn")
    vin = _vin_from_carfax(history_url)
    photos = [Photo(url=u, position=i) for i, u in enumerate(ld.get("images") or [])]
    url = ld.get("webPage") or ""
    disp_cc = v.get("rawDisplacementInCCM") or parse_int(v.get("displacementInCCM"))
    hp = v.get("rawPowerInHp") or parse_int(v.get("powerInHp"))
    engine_bits = []
    if disp_cc:
        engine_bits.append(f"{disp_cc/1000:.1f}L")
    if v.get("cylinders"):
        engine_bits.append(f"{v['cylinders']}-cyl")
    if hp:
        engine_bits.append(f"{hp}hp")
    status = "active" if (ld.get("status") or "Active").lower() == "active" else "removed"
    damage = ((v.get("rawData") or {}).get("condition") or {}).get("damage") or {}

    listing = VehicleListing(
        source=SOURCE,
        source_listing_id=str(ld["id"]),
        canonical_url=url,
        title=norm_str(" ".join(str(x) for x in [year, make, model, v.get("modelVersionInput") or trim or ""] if x)),
        year=year,
        make=make,
        model=model,
        trim=trim,
        generation=infer_generation(make, model, year, trim),
        body_style=norm_body(v.get("bodyType")),
        price_cad=float(price_raw) if price_raw else None,
        original_price_cad=_price_from_text(prices.get("suggestedRetail")) if isinstance(prices.get("suggestedRetail"), str) else None,
        mileage_km=v.get("mileageInKmRaw") or parse_int(v.get("mileageInKm")),
        transmission=norm_transmission(v.get("transmissionType")),
        transmission_raw=norm_str(v.get("transmissionType")),
        drivetrain=norm_drivetrain(v.get("driveTrain")),
        drivetrain_raw=norm_str(v.get("driveTrain")),
        engine=" ".join(engine_bits) or None,
        displacement_l=round(disp_cc / 1000.0, 1) if disp_cc else None,
        cylinders=parse_int(v.get("cylinders")),
        horsepower=parse_int(hp),
        fuel_type=norm_fuel((v.get("fuelCategory") or {}).get("formatted") or (v.get("fuelCategory") or {}).get("raw")),
        exterior_colour=norm_str(v.get("bodyColor")),
        interior_colour=norm_str(v.get("upholsteryColor")),
        vin=vin,
        doors=parse_int(v.get("numberOfDoors")),
        seller=seller,
        seller_type=seller.seller_type,
        dealer_name=seller.name if seller.seller_type == SellerType.DEALER else None,
        dealer_id=seller.source_seller_id if seller.seller_type == SellerType.DEALER else None,
        city=norm_str(loc.get("city")),
        province=prov,
        postal_code=norm_postal(loc.get("zip")),
        latitude=loc.get("latitude"),
        longitude=loc.get("longitude"),
        description=clean_text(ld.get("description")),
        features=features,
        photos=photos,
        history_report_url=history_url,
        is_damaged=(True if damage.get("isCurrentlyDamaged") or v.get("hadAccident") else (False if damage.get("accidentFree") else None)),
        listing_created_at=_parse_ts(ld.get("createdTimestampWithOffset")),
        status=status,  # type: ignore[arg-type]
        is_detail=True,
        raw=ld,
        extra={
            "cross_reference_id": (ld.get("identifier") or {}).get("crossReferenceId"),
            "offer_reference": (ld.get("identifier") or {}).get("offerReference"),
            "model_version_input": v.get("modelVersionInput"),
            "motor_type": v.get("motorTypeName"),
            "gears": v.get("gears"),
            "seats": v.get("numberOfSeats"),
            "upholstery": v.get("upholstery"),
            "paint_type": v.get("paintType"),
            "previous_owners": v.get("noOfPreviousOwners"),
            "has_full_service_history": v.get("hasFullServiceHistory"),
            "carfax_mode": carfax.get("carfaxMode"),
            "leads_range": (ld.get("statistics") or {}).get("leadsRange"),
            "price_negotiable": pub.get("negotiable"),
            "warranty": ld.get("warrantyExists"),
            "street": loc.get("street"),
            "youtube": ld.get("youtubeLink"),
            "year_inferred": year_inferred or None,
        },
    )
    return listing


def extract_next_data(html: str) -> Optional[dict[str, Any]]:
    """Pull the Next.js `__NEXT_DATA__` JSON out of a server-rendered page."""
    import json

    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None
