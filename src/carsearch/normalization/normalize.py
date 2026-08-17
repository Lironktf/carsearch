"""Marketplace-independent normalization helpers.

Providers call these to map free-form source values into canonical enums and
tidy strings. Everything here is pure and unit-testable.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Optional

from carsearch.models import BodyStyle, Drivetrain, FuelType, SellerType, Transmission

_WS = re.compile(r"\s+")
_TAG = re.compile(r"<[^>]+>")
_BR = re.compile(r"<\s*br\s*/?>|</p>|</li>|</div>", re.I)

PROVINCES = {
    "ON": "ON", "ONTARIO": "ON",
    "QC": "QC", "QUEBEC": "QC", "QUÉBEC": "QC", "PQ": "QC",
    "BC": "BC", "BRITISH COLUMBIA": "BC",
    "AB": "AB", "ALBERTA": "AB",
    "MB": "MB", "MANITOBA": "MB",
    "SK": "SK", "SASKATCHEWAN": "SK",
    "NS": "NS", "NOVA SCOTIA": "NS",
    "NB": "NB", "NEW BRUNSWICK": "NB",
    "NL": "NL", "NEWFOUNDLAND": "NL", "NEWFOUNDLAND AND LABRADOR": "NL",
    "PE": "PE", "PEI": "PE", "PRINCE EDWARD ISLAND": "PE",
    "YT": "YT", "YUKON": "YT",
    "NT": "NT", "NORTHWEST TERRITORIES": "NT",
    "NU": "NU", "NUNAVUT": "NU",
}

MAKE_ALIASES = {
    "mercedes": "Mercedes-Benz", "mercedes benz": "Mercedes-Benz", "mercedes-benz": "Mercedes-Benz",
    "vw": "Volkswagen", "volkswagen": "Volkswagen", "chevy": "Chevrolet", "chevrolet": "Chevrolet",
    "bmw": "BMW", "gmc": "GMC", "mini": "MINI", "ram": "RAM", "kia": "Kia", "mg": "MG", "am general": "AM General",
    "land rover": "Land Rover", "alfa romeo": "Alfa Romeo", "aston martin": "Aston Martin", "rolls-royce": "Rolls-Royce",
}


def clean_text(s: Optional[str]) -> Optional[str]:
    """Strip HTML tags/entities and normalize whitespace while preserving line breaks."""
    if s is None:
        return None
    s = html.unescape(s)
    s = _BR.sub("\n", s)
    s = _TAG.sub(" ", s)
    lines = [_WS.sub(" ", line).strip() for line in s.split("\n")]
    out = "\n".join(l for l in lines if l)
    return out or None


def norm_str(s: Optional[str]) -> Optional[str]:
    if s is None:
        return None
    s = _WS.sub(" ", str(s)).strip()
    return s or None


def norm_make(s: Optional[str]) -> Optional[str]:
    s = norm_str(s)
    if not s:
        return None
    key = s.lower()
    if key in MAKE_ALIASES:
        return MAKE_ALIASES[key]
    return s if s.isupper() and len(s) <= 4 else s.title() if s.islower() else s


def norm_model(s: Optional[str]) -> Optional[str]:
    return norm_str(s)


def norm_province(s: Optional[str]) -> Optional[str]:
    s = norm_str(s)
    if not s:
        return None
    return PROVINCES.get(s.upper())


def norm_postal(s: Optional[str]) -> Optional[str]:
    s = norm_str(s)
    if not s:
        return None
    s = s.upper().replace(" ", "")
    if re.fullmatch(r"[A-Z]\d[A-Z]\d[A-Z]\d", s):
        return f"{s[:3]} {s[3:]}"
    if re.fullmatch(r"[A-Z]\d[A-Z]", s):
        return s
    return s[:16]


def parse_int(s) -> Optional[int]:
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return int(s)
    m = re.sub(r"[^\d]", "", str(s))
    return int(m) if m else None


def parse_float(s) -> Optional[float]:
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(s).replace(",", ""))
    return float(m.group(0)) if m else None


def parse_price(s) -> Optional[float]:
    v = parse_float(s) if not isinstance(s, str) else parse_float(re.sub(r"[^\d.]", "", s))
    if v is None or v <= 0:
        return None
    return v


def norm_transmission(s: Optional[str]) -> Transmission:
    if not s:
        return Transmission.UNKNOWN
    t = s.lower()
    if "cvt" in t or "continuously" in t:
        return Transmission.CVT
    if "dct" in t or "dual" in t or "dsg" in t or "pdk" in t or "smg" in t or "automated manual" in t or "sequential" in t:
        return Transmission.DCT
    if "manual" in t or re.search(r"\b(std|stick|m/t|mt|\d\s*-?\s*speed manual)\b", t) or t in ("m", "manuelle"):
        return Transmission.MANUAL
    if "auto" in t or t in ("a", "a/t", "at", "automatique", "tiptronic", "steptronic"):
        return Transmission.AUTOMATIC
    return Transmission.UNKNOWN


def norm_drivetrain(s: Optional[str]) -> Drivetrain:
    if not s:
        return Drivetrain.UNKNOWN
    t = s.lower().replace("-", "").replace(" ", "")
    if "awd" in t or "allwheel" in t or "quattro" in t or "xdrive" in t or "4matic" in t or t == "a":
        return Drivetrain.AWD
    if "4x4" in t or "4wd" in t or "fourwheel" in t or t == "x":
        return Drivetrain.FOUR_WD
    if "rwd" in t or "rearwheel" in t or t == "r":
        return Drivetrain.RWD
    if "fwd" in t or "frontwheel" in t or t == "f":
        return Drivetrain.FWD
    return Drivetrain.UNKNOWN


def norm_fuel(s: Optional[str]) -> FuelType:
    if not s:
        return FuelType.UNKNOWN
    t = s.lower()
    if "plug" in t or "phev" in t:
        return FuelType.PLUGIN_HYBRID
    if "hybrid" in t:
        return FuelType.HYBRID
    if "electric" in t or t in ("ev", "e", "bev"):
        return FuelType.ELECTRIC
    if "diesel" in t or t == "d":
        return FuelType.DIESEL
    if "flex" in t or "e85" in t or t == "f":
        return FuelType.FLEX
    if "propane" in t or "lpg" in t or t == "l":
        return FuelType.LPG
    if "natural" in t or "cng" in t or t == "c":
        return FuelType.CNG
    if "gas" in t or "petrol" in t or "unleaded" in t or t in ("b", "essence"):
        return FuelType.GASOLINE
    if "other" in t:
        return FuelType.OTHER
    return FuelType.UNKNOWN


def norm_body(s: Optional[str]) -> BodyStyle:
    if not s:
        return BodyStyle.UNKNOWN
    t = s.lower()
    if "convertible" in t or "cabrio" in t or "roadster" in t or "spyder" in t or "spider" in t:
        return BodyStyle.CONVERTIBLE
    if "coupe" in t or "coupé" in t:
        return BodyStyle.COUPE
    if "hatch" in t or "compact" in t or "liftback" in t:
        return BodyStyle.HATCHBACK
    if "wagon" in t or "estate" in t or "touring" in t or "avant" in t or "sportwagen" in t:
        return BodyStyle.WAGON
    if "minivan" in t:
        return BodyStyle.MINIVAN
    if "van" in t or "cargo" in t or "bus" in t:
        return BodyStyle.VAN
    if "pick" in t or "truck" in t or "cab" in t:
        return BodyStyle.PICKUP
    if "suv" in t or "crossover" in t or "off-road" in t or "sport utility" in t:
        return BodyStyle.SUV
    if "sedan" in t or "saloon" in t or "berline" in t:
        return BodyStyle.SEDAN
    if "other" in t:
        return BodyStyle.OTHER
    return BodyStyle.UNKNOWN


def norm_seller_type(s: Optional[str]) -> SellerType:
    if not s:
        return SellerType.UNKNOWN
    t = s.lower()
    if "private" in t or t in ("p", "owner", "particulier"):
        return SellerType.PRIVATE
    if "dealer" in t or t in ("d", "commercial", "business"):
        return SellerType.DEALER
    return SellerType.UNKNOWN


def description_hash(desc: Optional[str]) -> Optional[str]:
    if not desc:
        return None
    norm = re.sub(r"\W+", " ", desc.lower()).strip()
    return hashlib.sha1(norm.encode()).hexdigest()


def norm_phone(s: Optional[str]) -> Optional[str]:
    if not s:
        return None
    digits = re.sub(r"\D", "", s)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits if len(digits) == 10 else (digits or None)


# ---- generation inference ----------------------------------------------------

@lru_cache(maxsize=1)
def _generation_rules() -> list[dict]:
    path = Path(__file__).resolve().parents[1] / "config" / "generations.json"
    data = json.loads(path.read_text())
    rules = []
    for r in data["rules"]:
        rules.append({"make": r["make"].lower(), "model_re": re.compile(r["model"], re.I), "ranges": r["ranges"]})
    return rules


def infer_generation(make: Optional[str], model: Optional[str], year: Optional[int], trim: Optional[str] = None) -> Optional[str]:
    """Return a chassis/generation label (e.g. 'E90') if a rule matches; else None."""
    if not make or not model or not year:
        return None
    mk = make.lower().strip()
    candidates = [model.strip()]
    if trim:
        candidates.append(trim.strip())
    for rule in _generation_rules():
        if rule["make"] != mk:
            continue
        if any(rule["model_re"].search(c) for c in candidates):
            for lo, hi, label in rule["ranges"]:
                if lo <= year <= hi:
                    return label
    return None


def build_search_text(*parts: Optional[str]) -> str:
    return _WS.sub(" ", " ".join(p for p in parts if p)).lower().strip()
