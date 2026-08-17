"""Description signal extraction.

Applies the configurable regex rules in config/description_flags.json and returns
evidence (matched snippet, position, negation) for every classification. Keyword
matching is explicitly *not* treated as definitive: each flag carries a
`confidence` and the raw `evidence` so an agent (or human) can judge.
"""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

SEVERITY_ORDER = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}


_RULES_PATH = Path(__file__).resolve().parents[1] / "config" / "description_flags.json"


@lru_cache(maxsize=1)
def rules_version() -> str:
    """Hash of the rules file; part of the analysis cache key so rule edits invalidate cached results."""
    return hashlib.sha1(_RULES_PATH.read_bytes()).hexdigest()[:10]


@lru_cache(maxsize=1)
def _rules() -> tuple[list[dict[str, Any]], list[re.Pattern[str]], int]:
    data = json.loads(_RULES_PATH.read_text())
    rules = []
    for r in data["rules"]:
        rules.append({**r, "compiled": [re.compile(p, re.I | re.M) for p in r["patterns"]]})
    negs = [re.compile(p, re.I) for p in data.get("generic_negations", [])]
    return rules, negs, int(data.get("negation_window", 45))


def _is_negated(text: str, start: int, negs: list[re.Pattern[str]], window: int) -> Optional[str]:
    """Return the negation phrase found just before the match, if any."""
    ctx = text[max(0, start - window) : start]
    # only consider the same sentence/line
    ctx = re.split(r"[.!?\n;,]", ctx)[-1]
    best = None
    for n in negs:
        m = None
        for m in n.finditer(ctx):
            pass
        if m is not None:
            best = m.group(0)
    return best


def _snippet(text: str, start: int, end: int, radius: int = 60) -> str:
    a, b = max(0, start - radius), min(len(text), end + radius)
    s = text[a:b].replace("\n", " ")
    return ("…" if a > 0 else "") + s.strip() + ("…" if b < len(text) else "")


def analyze_description(text: Optional[str], title: Optional[str] = None) -> dict[str, Any]:
    """Return {'flags': [...], 'summary': {...}, 'input_hash': str}."""
    if not text and not title:
        return {"flags": [], "summary": {"max_severity": None, "risk_flags": 0, "positive_flags": 0, "text_length": 0}, "input_hash": None}
    full = ((title or "") + "\n" + (text or "")).strip()
    rules, negs, window = _rules()
    flags: list[dict[str, Any]] = []
    for rule in rules:
        hits: list[dict[str, Any]] = []
        for pat in rule["compiled"]:
            for m in pat.finditer(full):
                neg = _is_negated(full, m.start(), negs, window)
                hits.append({"match": m.group(0), "snippet": _snippet(full, m.start(), m.end()), "negated_by": neg, "position": m.start()})
                if len(hits) >= 6:
                    break
            if len(hits) >= 6:
                break
        if not hits:
            continue
        positive_hits = [h for h in hits if not h["negated_by"]]
        negated_hits = [h for h in hits if h["negated_by"]]
        # heuristics for confidence: multiple non-negated hits raise it; only-negated hits mean "mentioned as absent/fixed"
        if positive_hits:
            conf = min(0.95, 0.5 + 0.15 * (len(positive_hits) - 1))
            status = "present"
        else:
            conf = 0.35
            status = "negated"  # e.g. "no rust", "clutch replaced"
        flags.append(
            {
                "flag": rule["flag"],
                "category": rule["category"],
                "severity": rule["severity"] if status == "present" else "info",
                "status": status,
                "confidence": round(conf, 2),
                "hits": len(hits),
                "evidence": [{k: v for k, v in h.items() if k != "position"} for h in (positive_hits or negated_hits)[:3]],
                "note": None if status == "present" else "All mentions appear negated/resolved (e.g. 'no rust', 'clutch replaced'); treat as informational.",
            }
        )
    flags.sort(key=lambda f: (-SEVERITY_ORDER.get(f["severity"], 0), -f["confidence"]))
    risk = [f for f in flags if f["status"] == "present" and f["category"] in ("mechanical", "body", "title", "history") and SEVERITY_ORDER[f["severity"]] >= 2]
    positive = [f for f in flags if f["category"] == "positive" and f["status"] == "present"]
    summary = {
        "max_severity": flags[0]["severity"] if flags else None,
        "risk_flags": len(risk),
        "risk_flag_names": [f["flag"] for f in risk],
        "positive_flags": len(positive),
        "positive_flag_names": [f["flag"] for f in positive],
        "critical": [f["flag"] for f in flags if f["severity"] == "critical" and f["status"] == "present"],
        "text_length": len(text or ""),
        "language_hint": "fr" if re.search(r"\b(le|la|les|des|une|est|avec|pour|tr[eè]s|pneus|freins)\b", (text or "").lower()) and not re.search(r"\b(the|and|with|for)\b", (text or "").lower()) else "en",
        "caveat": "Flags are regex-based keyword signals with evidence; verify against the full description and photos before drawing conclusions.",
    }
    h = hashlib.sha1(full.encode()).hexdigest()[:30] + ":" + rules_version()
    return {"flags": flags, "summary": summary, "input_hash": h}


def flag_names(result: dict[str, Any], present_only: bool = True) -> set[str]:
    return {f["flag"] for f in result.get("flags", []) if (f["status"] == "present" or not present_only)}
