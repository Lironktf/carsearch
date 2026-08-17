"""Image caching, hashing and the pluggable vision-analysis interface.

`analyze_listing_images(listing_id)` returns a structured result. The default
backend (`NoopVisionBackend`) records that no model is configured but still
provides the cached files/hashes so a multimodal model can be plugged in via
`CARSEARCH_VISION_BACKEND` (see `VisionBackend`). An Anthropic backend is
included and activates when `CARSEARCH_VISION_BACKEND=anthropic` and
`ANTHROPIC_API_KEY` are set.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Optional, Protocol

from sqlalchemy import select

from carsearch.config.settings import get_settings
from carsearch.database.engine import session_scope
from carsearch.database.schema import Listing, ListingAnalysis, Photo, utcnow
from carsearch.http.client import PoliteClient
from carsearch.images.hashing import perceptual_hash, sha256_bytes
from carsearch.logging_setup import get_logger

log = get_logger(__name__)

VISION_CHECKLIST = [
    "visible_rust",
    "rocker_panel_damage",
    "quarter_panel_rust",
    "paint_mismatch",
    "body_damage",
    "panel_gaps",
    "interior_condition",
    "warning_lights",
    "aftermarket_modifications",
    "tire_condition",
    "suspension_stance",
    "engine_bay_condition",
]

_img_client: Optional[PoliteClient] = None


def _client() -> PoliteClient:
    global _img_client
    if _img_client is None:
        from carsearch.config.settings import ProviderHttpConfig

        _img_client = PoliteClient("images", ProviderHttpConfig(min_interval_s=0.4, jitter_s=0.3, cache_ttl_s=0), use_cache=False)
    return _img_client


def cache_listing_images(listing_ref: str | int, max_images: Optional[int] = None, force: bool = False) -> dict[str, Any]:
    """Download (conservatively) a listing's photos into data/images/<listing_id>/, computing sha256 + phash."""
    from carsearch.analysis.listing_report import resolve_listing_id

    settings = get_settings()
    max_images = max_images or settings.image_max_per_listing
    with session_scope() as s:
        lid = resolve_listing_id(s, listing_ref)
        if lid is None:
            return {"error": "listing not found"}
        photos = s.execute(select(Photo).where(Photo.listing_id == lid).order_by(Photo.position)).scalars().all()
        already = [p.id for p in photos if p.local_path]
        budget = max_images if force else max(0, max_images - len(already))
        todo = [p.id for p in photos if (force or not p.local_path)][:budget]
    if not settings.image_cache_enabled:
        return {"listing_id": lid, "cached": 0, "skipped": len(todo), "note": "image cache disabled (CARSEARCH_IMAGE_CACHE=0)"}
    out_dir = settings.data_dir / "images" / str(lid)
    out_dir.mkdir(parents=True, exist_ok=True)
    cached = 0
    errors = 0
    for pid in todo:
        with session_scope() as s:
            p = s.get(Photo, pid)
            url = p.url
        try:
            resp = _client().get(url, cache_ttl_s=0)
            data = resp.content
        except Exception as e:  # noqa: BLE001
            errors += 1
            log.warning("images.download_failed", url=url, error=str(e))
            continue
        sha = sha256_bytes(data)
        ph, w, h = perceptual_hash(data)
        ext = ".webp" if url.endswith(".webp") else ".jpg"
        path = out_dir / f"{p.position:02d}_{sha[:12]}{ext}"
        path.write_bytes(data)
        with session_scope() as s:
            p = s.get(Photo, pid)
            p.local_path = str(path.relative_to(settings.data_dir))
            p.sha256 = sha
            p.phash = ph
            p.width, p.height = w, h
            p.downloaded_at = utcnow()
        cached += 1
    return {"listing_id": lid, "cached": cached, "already_cached": len(already), "errors": errors, "directory": str(out_dir)}


class VisionBackend(Protocol):
    name: str

    def analyze(self, listing: dict[str, Any], images: list[tuple[str, bytes]]) -> dict[str, Any]: ...


class NoopVisionBackend:
    name = "none"

    def analyze(self, listing: dict[str, Any], images: list[tuple[str, bytes]]) -> dict[str, Any]:
        return {"available": False, "backend": "none", "checklist": VISION_CHECKLIST, "findings": {}, "note": "No vision model configured. Set CARSEARCH_VISION_BACKEND=anthropic and ANTHROPIC_API_KEY to enable, or implement VisionBackend.analyze()."}


class AnthropicVisionBackend:
    """Sends up to N cached photos to a Claude model with a strict JSON checklist prompt."""

    name = "anthropic"

    def __init__(self, model: str = "claude-sonnet-5", max_images: int = 6):
        self.model = model
        self.max_images = max_images

    def analyze(self, listing: dict[str, Any], images: list[tuple[str, bytes]]) -> dict[str, Any]:
        import httpx

        key = get_settings().anthropic_api_key
        if not key:
            return {"available": False, "backend": self.name, "note": "ANTHROPIC_API_KEY not set"}
        content: list[dict[str, Any]] = []
        for path, data in images[: self.max_images]:
            media = "image/webp" if path.endswith(".webp") else "image/jpeg"
            content.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": base64.b64encode(data).decode()}})
        prompt = (
            "You are inspecting used-car listing photos for a buyer. For each item in the checklist, return a JSON object with keys "
            + ", ".join(VISION_CHECKLIST)
            + '. Each value must be {"assessment": "none|minor|moderate|severe|unknown", "confidence": 0-1, "evidence": "short description of what you see", "photo_indexes": [..]}. '
            "Also add \"overall_notes\" (string) and \"red_flags\" (list of strings). Do not guess beyond what is visible; use 'unknown' when not visible. "
            f"Vehicle: {listing.get('year')} {listing.get('make')} {listing.get('model')} {listing.get('trim') or ''}. Respond with JSON only."
        )
        content.append({"type": "text", "text": prompt})
        try:
            r = httpx.post("https://api.anthropic.com/v1/messages", headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"}, json={"model": self.model, "max_tokens": 1500, "messages": [{"role": "user", "content": content}]}, timeout=120)
            r.raise_for_status()
            text = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
            start, end = text.find("{"), text.rfind("}")
            findings = json.loads(text[start : end + 1]) if start >= 0 else {"raw": text}
            return {"available": True, "backend": self.name, "model": self.model, "images_analyzed": min(len(images), self.max_images), "checklist": VISION_CHECKLIST, "findings": findings}
        except Exception as e:  # noqa: BLE001
            return {"available": False, "backend": self.name, "error": str(e)}


def get_vision_backend() -> VisionBackend:
    name = (get_settings().vision_backend or "none").lower()
    if name == "anthropic":
        return AnthropicVisionBackend()
    return NoopVisionBackend()


def analyze_listing_images(listing_ref: str | int, force: bool = False, backend: Optional[VisionBackend] = None) -> dict[str, Any]:
    """Public hook: cache photos, compute hashes, and run the configured vision backend. Results are cached per listing."""
    from carsearch.analysis.listing_report import resolve_listing_id
    from carsearch.search.serialize import listing_summary

    backend = backend or get_vision_backend()
    settings = get_settings()
    cache_res = cache_listing_images(listing_ref)
    with session_scope() as s:
        lid = resolve_listing_id(s, listing_ref)
        if lid is None:
            return {"error": "listing not found"}
        row = s.get(Listing, lid)
        existing = s.execute(select(ListingAnalysis).where(ListingAnalysis.listing_id == lid, ListingAnalysis.kind == "images")).scalar_one_or_none()
        photos = s.execute(select(Photo).where(Photo.listing_id == lid, Photo.local_path.isnot(None)).order_by(Photo.position)).scalars().all()
        photo_info = [{"position": p.position, "url": p.url, "local_path": p.local_path, "sha256": p.sha256, "phash": p.phash, "width": p.width, "height": p.height} for p in photos]
        input_hash = ",".join(p.sha256 or "" for p in photos) + "|" + backend.name
        if existing and not force and existing.input_hash == input_hash:
            return existing.result
        images: list[tuple[str, bytes]] = []
        for p in photos:
            path = settings.data_dir / p.local_path
            if path.exists():
                images.append((str(path), path.read_bytes()))
        summary = listing_summary(row)
    result = backend.analyze(summary, images) if images else {"available": False, "backend": backend.name, "note": "no cached images"}
    out = {"listing_id": lid, "photos": photo_info, "cache": cache_res, "vision": result, "analyzed_at": utcnow().isoformat()}
    with session_scope() as s:
        existing = s.execute(select(ListingAnalysis).where(ListingAnalysis.listing_id == lid, ListingAnalysis.kind == "images")).scalar_one_or_none()
        if existing:
            existing.result, existing.input_hash, existing.analyzed_at = out, input_hash, utcnow()
        else:
            s.add(ListingAnalysis(listing_id=lid, kind="images", input_hash=input_hash, result=out))
    return out
