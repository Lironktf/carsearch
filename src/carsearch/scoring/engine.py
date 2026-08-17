"""Extensible project-car scoring engine.

Component scores (0-10) + explanations, weighted by a profile into a 0-100
total. All rules/weights/knowledge live in config JSON files; the engine only
knows how to combine them. Scores are opinions with stated evidence, not facts.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from sqlalchemy.orm import Session

from carsearch.database.engine import session_scope
from carsearch.database.schema import Listing, Score, utcnow

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"
SCORING_VERSION = "1"
SALT_PROVINCES = {"ON", "QC", "NS", "NB", "PE", "NL", "MB"}
COMPONENTS = ["price_value", "reliability", "diy_friendliness", "parts_availability", "aftermarket_support", "rust_risk", "powertrain_risk", "maintenance_risk", "mileage", "seller_quality", "modification_potential", "rarity_desirability", "listing_quality"]


@lru_cache(maxsize=1)
def _knowledge() -> dict[str, Any]:
    kb = json.loads((CONFIG_DIR / "model_knowledge.json").read_text())
    for m in kb["models"]:
        m["_model_re"] = re.compile(m["model"], re.I) if m.get("model") else None
        m["_gen_re"] = re.compile(m["generation"], re.I) if m.get("generation") else None
    return kb


@lru_cache(maxsize=1)
def _profiles() -> dict[str, Any]:
    return json.loads((CONFIG_DIR / "scoring_profiles.json").read_text())["profiles"]


def list_profiles() -> dict[str, str]:
    return {k: v.get("description", "") for k, v in _profiles().items()}


def resolve_profile(profile: str | dict[str, Any] | None) -> dict[str, Any]:
    base = json.loads(json.dumps(_profiles()["default"]))
    if profile is None:
        base["name"] = "default"
        return base
    if isinstance(profile, str):
        p = _profiles().get(profile)
        if p is None:
            raise KeyError(f"Unknown scoring profile '{profile}'. Known: {sorted(_profiles())}")
        merged = {**base, **json.loads(json.dumps(p))}
        merged["weights"] = {**base["weights"], **p.get("weights", {})}
        merged["name"] = profile
        return merged
    # user-supplied dict; accepts the same shape, or the brief's YAML-ish shape (budget/likes/major_negative)
    merged = {**base, **{k: v for k, v in profile.items() if k in ("weights", "caps", "bonuses", "penalties", "budget_cad", "description")}}
    merged["weights"] = {**base["weights"], **(profile.get("weights") or {})}
    merged["caps"] = {**base["caps"], **(profile.get("caps") or {})}
    if "budget" in profile and profile["budget"] is not None:
        merged["budget_cad"] = float(profile["budget"])
    likes = [str(x).lower() for x in profile.get("likes", [])]
    for like in likes:
        if "aftermarket" in like:
            merged["weights"]["aftermarket_support"] = max(merged["weights"]["aftermarket_support"], 2.0)
        if "diy" in like or "repair" in like:
            merged["weights"]["diy_friendliness"] = max(merged["weights"]["diy_friendliness"], 2.0)
        if "interesting" in like or "enthusiast" in like or "fun" in like:
            merged["weights"]["rarity_desirability"] = max(merged["weights"]["rarity_desirability"], 1.5)
            merged["weights"]["modification_potential"] = max(merged["weights"]["modification_potential"], 1.25)
        if "reliab" in like:
            merged["weights"]["reliability"] = max(merged["weights"]["reliability"], 2.5)
        if "manual" in like:
            merged.setdefault("bonuses", {})["manual"] = 1.0
        if "cheap" in like or "value" in like:
            merged["weights"]["price_value"] = max(merged["weights"]["price_value"], 2.5)
    for neg in [str(x).lower() for x in profile.get("major_negative", profile.get("major_negatives", []))]:
        if "rust" in neg:
            merged["caps"]["frame_rust"] = min(merged["caps"].get("frame_rust", 30), 20)
            merged["weights"]["rust_risk"] = max(merged["weights"]["rust_risk"], 2.0)
        if "parts" in neg:
            merged["caps"]["parts_unobtainable"] = 35
            merged["weights"]["parts_availability"] = max(merged["weights"]["parts_availability"], 2.0)
        if "frame" in neg or "structural" in neg:
            merged["caps"]["frame_rust"] = min(merged["caps"].get("frame_rust", 30), 20)
        if "salvage" in neg or "title" in neg:
            merged["caps"]["salvage_title"] = 25
    for dnp in [str(x).lower() for x in profile.get("does_not_prioritize", [])]:
        if "cosmetic" in dnp:
            merged.setdefault("penalties", {})["needs_bodywork"] = 0.0
        if "fuel" in dnp:
            pass  # no fuel-economy component exists; nothing to relax
    merged["name"] = profile.get("name", "custom")
    return merged


def model_knowledge(make: Optional[str], model: Optional[str], generation: Optional[str], year: Optional[int], trim: Optional[str] = None) -> dict[str, Any]:
    kb = _knowledge()
    out = dict(kb["defaults"])
    out["_source"] = "defaults"
    if not make:
        return out
    mk = make.lower()
    if mk in kb["makes"]:
        out.update(kb["makes"][mk])
        out["_source"] = "make"
    best = None
    best_specificity = -1
    for m in kb["models"]:
        if m["make"] != mk:
            continue
        cands = [c for c in [model, trim] if c]
        if m["_model_re"] and not any(m["_model_re"].search(c) for c in cands):
            continue
        spec = 1
        if m["_gen_re"]:
            if not generation or not m["_gen_re"].search(generation):
                continue
            spec = 2
        if spec > best_specificity:
            best, best_specificity = m, spec
    if best:
        out.update({k: v for k, v in best.items() if not k.startswith("_") and k not in ("make", "model", "generation")})
        out["_source"] = "model" if best_specificity == 1 else "model+generation"
    return out


def _clamp(v: float, lo: float = 0.0, hi: float = 10.0) -> float:
    return max(lo, min(hi, v))


def compute_components(row: Listing, *, flags: set[str], comps: Optional[dict[str, Any]], kb: dict[str, Any], profile: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return {component: {score, explanation, evidence}}."""
    c: dict[str, dict[str, Any]] = {}
    year = row.year or 0
    age = max(0, utcnow().year - year) if year else None
    km = row.mileage_km

    # price_value ---------------------------------------------------------
    if comps and comps.get("sample_size", 0) >= 4 and comps.get("subject_position"):
        pos = comps["subject_position"]
        diff = pos.get("diff_from_mileage_adjusted_median_pct", pos.get("diff_from_median_pct", 0)) or 0
        # -30% -> 10, 0% -> 6, +30% -> 2
        score = _clamp(6 - diff / 7.5)
        conf_note = "" if comps.get("confidence", 0) >= 0.5 else " (low-confidence comps)"
        c["price_value"] = {"score": round(score, 1), "explanation": f"{diff:+.1f}% vs {pos.get('reference_used','median')} of {comps['sample_size']} comparables{conf_note}", "evidence": {"comparables": comps["sample_size"], "diff_pct": diff, "median": comps.get("stats_all", {}).get("median")}}
    else:
        n = comps.get("sample_size", 0) if comps else 0
        c["price_value"] = {"score": 5.0, "explanation": f"insufficient comparables ({n}) - neutral", "evidence": {"comparables": n}}
    if profile.get("budget_cad") and row.price_cad:
        b = float(profile["budget_cad"])
        if row.price_cad <= b * 0.7:
            c["price_value"]["score"] = _clamp(c["price_value"]["score"] + 1)
            c["price_value"]["explanation"] += "; well under budget"
        elif row.price_cad > b:
            c["price_value"]["explanation"] += f"; OVER budget ${b:,.0f}"

    # knowledge-based components -------------------------------------------
    src = kb.get("_source")
    kb_note = {"defaults": "no model-specific knowledge (generic defaults)", "make": "make-level knowledge only", "model": "model-level knowledge", "model+generation": "generation-specific knowledge"}[src]
    notes = kb.get("notes")

    rel = kb["reliability"]
    rel_adj = []
    for f, d in (("head_gasket", -2), ("transmission_issue", -2), ("doesnt_run", -3), ("overheating", -2), ("misfire", -1), ("check_engine_light", -1), ("timing_chain", -1), ("electrical_issue", -1), ("service_records", +0.5), ("recent_major_service", +0.5)):
        if f in flags:
            rel += d
            rel_adj.append(f"{f}{d:+}")
    c["reliability"] = {"score": round(_clamp(rel), 1), "explanation": f"{kb_note}: base {kb['reliability']}/10" + (f"; description: {', '.join(rel_adj)}" if rel_adj else "") + (f". {notes}" if notes else ""), "evidence": {"knowledge_source": src}}

    c["diy_friendliness"] = {"score": float(kb["diy"]), "explanation": f"{kb_note}: {kb['diy']}/10 DIY-ability", "evidence": {}}

    parts = kb["parts"]
    parts_note = ""
    if age and age > 25:
        parts -= 1
        parts_note = "; >25 years old (-1)"
    elif age and age > 20:
        parts -= 0.5
    c["parts_availability"] = {"score": round(_clamp(parts), 1), "explanation": f"{kb_note}: {kb['parts']}/10{parts_note}", "evidence": {}}
    c["aftermarket_support"] = {"score": float(kb["aftermarket"]), "explanation": f"{kb_note}: {kb['aftermarket']}/10", "evidence": {}}

    rust = 10 - kb["rust_prone"]
    rust_adj = []
    if row.province in SALT_PROVINCES:
        rust -= 1
        rust_adj.append(f"salt province {row.province} (-1)")
    if age and age >= 15:
        rust -= 1
        rust_adj.append(f"{age} years old (-1)")
    if "frame_rust" in flags:
        rust = min(rust, 1.5)
        rust_adj.append("FRAME/ROCKER RUST mentioned")
    elif "rocker_rust" in flags:
        rust -= 3
        rust_adj.append("rocker rust mentioned (-3)")
    elif "rust" in flags or "quarter_panel_rust" in flags:
        rust -= 2
        rust_adj.append("rust mentioned (-2)")
    if "stored_indoors" in flags:
        rust += 1.5
        rust_adj.append("stored indoors/summer car (+1.5)")
    if "winter_driven" in flags:
        rust -= 0.5
    if row.is_damaged:
        rust -= 0.5
    c["rust_risk"] = {"score": round(_clamp(rust), 1), "explanation": f"model rust-proneness {kb['rust_prone']}/10" + ("; " + "; ".join(rust_adj) if rust_adj else "") + " - photos needed to confirm", "evidence": {"flags": [f for f in flags if "rust" in f or f in ("stored_indoors", "winter_driven")]}}

    pt = 10 - kb["powertrain_risk"]
    pt_adj = []
    for f, d in (("head_gasket", -4), ("transmission_issue", -3), ("transfer_case", -2), ("doesnt_run", -4), ("overheating", -3), ("misfire", -2), ("timing_chain", -2), ("turbo", -1), ("check_engine_light", -1.5), ("engine_swap", -1), ("tuned", -1), ("track_or_racing_use", -1), ("recent_major_service", +1), ("timing_belt", -0.5)):
        if f in flags:
            pt += d
            pt_adj.append(f"{f}{d:+g}")
    if km and km > 250000:
        pt -= 1
        pt_adj.append("mileage >250k (-1)")
    c["powertrain_risk"] = {"score": round(_clamp(pt), 1), "explanation": f"model powertrain risk {kb['powertrain_risk']}/10" + ("; " + ", ".join(pt_adj) if pt_adj else ""), "evidence": {"flags": pt_adj}}

    mt = 10 - kb["maintenance_cost"]
    if "service_records" in flags:
        mt += 1
    if "one_owner" in flags:
        mt += 0.5
    c["maintenance_risk"] = {"score": round(_clamp(mt), 1), "explanation": f"model maintenance cost {kb['maintenance_cost']}/10" + ("; service records (+1)" if "service_records" in flags else ""), "evidence": {}}

    # mileage --------------------------------------------------------------
    if km is None:
        ms, mexp = 4.0, "mileage unknown"
    else:
        table = [(60000, 10), (100000, 9), (150000, 8), (200000, 6.5), (250000, 5), (300000, 3.5), (400000, 2), (10**9, 1)]
        ms = next(s for lim, s in table if km <= lim)
        mexp = f"{km:,} km"
        if age and age > 0:
            per_year = km / age
            if per_year < 12000:
                ms = _clamp(ms + 0.5)
                mexp += f" (~{per_year:,.0f} km/yr, low for age)"
            elif per_year > 30000:
                ms = _clamp(ms - 0.5)
                mexp += f" (~{per_year:,.0f} km/yr, high)"
        if "mileage_uncertain" in flags:
            ms = min(ms, 3)
            mexp += "; ODOMETER UNCERTAIN"
    c["mileage"] = {"score": round(ms, 1), "explanation": mexp, "evidence": {"mileage_km": km}}

    # seller quality -------------------------------------------------------
    sq = 5.0
    sq_notes = []
    if row.seller_type == "private":
        sq += 1
        sq_notes.append("private seller")
    if "service_records" in flags:
        sq += 1.5
        sq_notes.append("service records")
    if "one_owner" in flags:
        sq += 1
        sq_notes.append("one owner")
    if "safety_certified" in flags:
        sq += 0.5
        sq_notes.append("safety/inspection")
    if row.seller_type == "dealer" and "doesnt_run" in flags:
        sq -= 1
        sq_notes.append("dealer as-is")
    if (row.description or "") and len(row.description or "") > 400:
        sq += 0.5
        sq_notes.append("detailed description")
    elif len(row.description or "") < 60:
        sq -= 1
        sq_notes.append("minimal description")
    if row.seller and (row.seller.listing_count or 0) > 5 and row.seller_type == "private":
        sq -= 1.5
        sq_notes.append(f"'private' seller with {row.seller.listing_count} listings (curber?)")
    c["seller_quality"] = {"score": round(_clamp(sq), 1), "explanation": ", ".join(sq_notes) or "no seller signals", "evidence": {}}

    # modification potential -----------------------------------------------
    mp = 0.6 * kb["aftermarket"] + 0.4 * (8 if kb.get("enthusiast") else 4)
    if row.transmission == "manual":
        mp += 1
    if row.drivetrain in ("rwd", "awd"):
        mp += 0.5
    if "modified" in flags or "tuned" in flags:
        mp -= 0.5  # already modified: less canvas, more unknowns
    c["modification_potential"] = {"score": round(_clamp(mp), 1), "explanation": f"aftermarket {kb['aftermarket']}/10, {'enthusiast platform' if kb.get('enthusiast') else 'non-enthusiast platform'}" + (", manual" if row.transmission == "manual" else "") + (", already modified" if ("modified" in flags or "tuned" in flags) else ""), "evidence": {}}

    # rarity/desirability -------------------------------------------------
    rd = float(kb["desirability"])
    rd_notes = [f"desirability {kb['desirability']}/10"]
    if row.transmission == "manual" and kb.get("enthusiast"):
        rd += 1
        rd_notes.append("manual (+1)")
    if "rare_or_desirable_claim" in flags:
        rd += 0.5
        rd_notes.append("seller claims rarity (+0.5, unverified)")
    if row.body_style in ("coupe", "convertible", "wagon") and kb.get("enthusiast"):
        rd += 0.5
        rd_notes.append(f"{row.body_style} (+0.5)")
    c["rarity_desirability"] = {"score": round(_clamp(rd), 1), "explanation": ", ".join(rd_notes), "evidence": {}}

    # listing quality --------------------------------------------------------
    lq = 3.0
    lq_notes = []
    pc = row.photo_count or 0
    if pc >= 12:
        lq += 3
    elif pc >= 6:
        lq += 2
    elif pc >= 3:
        lq += 1
    lq_notes.append(f"{pc} photos")
    dl = len(row.description or "")
    if dl > 600:
        lq += 2
    elif dl > 250:
        lq += 1.5
    elif dl > 100:
        lq += 0.5
    lq_notes.append(f"{dl} chars description")
    if row.vin:
        lq += 1
        lq_notes.append("VIN")
    if row.history_report_url:
        lq += 0.5
        lq_notes.append("history report link")
    if row.transmission == "unknown" or row.mileage_km is None or not row.year:
        lq -= 1
        lq_notes.append("missing basics")
    c["listing_quality"] = {"score": round(_clamp(lq), 1), "explanation": ", ".join(lq_notes), "evidence": {}}
    return c


def score_listing(session: Session, row: Listing, *, profile: str | dict[str, Any] | None = "default", flags_result: Optional[dict[str, Any]] = None, comps: Optional[dict[str, Any]] = None, persist: bool = True) -> dict[str, Any]:
    from carsearch.analysis.comps import Subject, comparables
    from carsearch.analysis.description import analyze_description, flag_names

    prof = resolve_profile(profile)
    flags_result = flags_result or analyze_description(row.description, row.title)
    flags = flag_names(flags_result)
    if comps is None and row.make and row.model:
        comps = comparables(session, Subject.from_listing(row), include_list=False)
    kb = model_knowledge(row.make, row.model, row.generation, row.year, row.trim)
    comps_components = compute_components(row, flags=flags, comps=comps, kb=kb, profile=prof)

    weights = prof["weights"]
    total_w = sum(max(0.0, float(w)) for w in weights.values())
    weighted = 0.0
    components_out: dict[str, Any] = {}
    for name in COMPONENTS:
        w = float(weights.get(name, 0.0))
        comp = comps_components[name]
        weighted += comp["score"] * w
        components_out[name] = {"score": comp["score"], "weight": w, "explanation": comp["explanation"], "evidence": comp.get("evidence", {})}
    base = 10.0 * weighted / total_w if total_w > 0 else 0.0

    adjustments: list[str] = []
    bonuses = prof.get("bonuses", {})
    penalties = prof.get("penalties", {})
    bonus_pts = 0.0
    if row.transmission == "manual" and bonuses.get("manual"):
        bonus_pts += bonuses["manual"] * 5
        adjustments.append(f"manual +{bonuses['manual']*5:g}")
    if kb.get("enthusiast") and bonuses.get("enthusiast_model"):
        bonus_pts += bonuses["enthusiast_model"] * 5
        adjustments.append(f"enthusiast model +{bonuses['enthusiast_model']*5:g}")
    if row.seller_type == "private" and bonuses.get("private_seller"):
        bonus_pts += bonuses["private_seller"] * 5
        adjustments.append(f"private seller +{bonuses['private_seller']*5:g}")
    for f in ("stored_indoors", "service_records", "one_owner", "safety_certified"):
        if f in flags and bonuses.get(f):
            bonus_pts += bonuses[f] * 5
            adjustments.append(f"{f} +{bonuses[f]*5:g}")
    if row.transmission == "cvt" and penalties.get("cvt"):
        bonus_pts -= penalties["cvt"] * 5
        adjustments.append(f"CVT -{penalties['cvt']*5:g}")
    if (row.mileage_km or 0) > 300000 and penalties.get("high_mileage_over_300k"):
        bonus_pts -= penalties["high_mileage_over_300k"] * 5
        adjustments.append(f">300k km -{penalties['high_mileage_over_300k']*5:g}")
    for f in ("modified", "tuned", "track_or_racing_use", "needs_bodywork"):
        if f in flags and penalties.get(f):
            bonus_pts -= penalties[f] * 5
            adjustments.append(f"{f} -{penalties[f]*5:g}")
    total = base + bonus_pts

    caps = prof.get("caps", {})
    applied_caps: list[str] = []
    for f, cap in caps.items():
        if f == "over_budget":
            if prof.get("budget_cad") and row.price_cad and row.price_cad > float(prof["budget_cad"]):
                total = min(total, float(cap))
                applied_caps.append(f"over budget -> cap {cap}")
        elif f == "parts_unobtainable":
            if kb["parts"] <= 3:
                total = min(total, float(cap))
                applied_caps.append(f"parts availability {kb['parts']}/10 -> cap {cap}")
        elif f in flags:
            total = min(total, float(cap))
            applied_caps.append(f"{f} -> cap {cap}")
    total = round(max(0.0, min(100.0, total)), 1)

    # confidence: how much real evidence backs the score
    conf = 0.35
    if comps and comps.get("sample_size", 0) >= 8:
        conf += 0.25
    elif comps and comps.get("sample_size", 0) >= 4:
        conf += 0.12
    if kb.get("_source") in ("model", "model+generation"):
        conf += 0.15
    if len(row.description or "") > 200:
        conf += 0.1
    if row.detail_fetched_at:
        conf += 0.1
    if (row.photo_count or 0) >= 6:
        conf += 0.05
    conf = round(min(1.0, conf), 2)

    result = {
        "listing_id": row.id,
        "profile": prof.get("name", "custom"),
        "profile_description": prof.get("description"),
        "total": total,
        "base_weighted": round(base, 1),
        "adjustments": adjustments,
        "caps_applied": applied_caps,
        "confidence": conf,
        "components": components_out,
        "knowledge": {"source": kb.get("_source"), "enthusiast": kb.get("enthusiast", False), "notes": kb.get("notes")},
        "description_flags": sorted(flags),
        "comparables_sample": comps.get("sample_size", 0) if comps else 0,
        "version": SCORING_VERSION,
        "caveat": "Component scores are configurable heuristics with stated evidence (config/model_knowledge.json, config/scoring_profiles.json), not objective facts. Inspect the car.",
    }
    if persist:
        sc = Score(listing_id=row.id, profile=result["profile"], kind="project", scored_at=utcnow(), total=total, confidence=conf, components={k: v["score"] for k, v in components_out.items()}, explanations={"adjustments": adjustments, "caps": applied_caps, "flags": sorted(flags)}, version=SCORING_VERSION)
        session.add(sc)
    return result


def score_listing_by_id(listing_ref: str | int, profile: str | dict[str, Any] | None = "default") -> Optional[dict[str, Any]]:
    from carsearch.analysis.listing_report import resolve_listing_id

    with session_scope() as s:
        lid = resolve_listing_id(s, listing_ref)
        if lid is None:
            return None
        row = s.get(Listing, lid)
        return score_listing(s, row, profile=profile)
