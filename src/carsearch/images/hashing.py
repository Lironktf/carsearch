"""Image hashing helpers (sha256 + perceptual hash)."""
from __future__ import annotations

import hashlib
import io
from typing import Optional


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def perceptual_hash(data: bytes) -> tuple[Optional[str], Optional[int], Optional[int]]:
    """Return (phash hex, width, height). None if the image cannot be decoded."""
    try:
        import imagehash
        from PIL import Image

        im = Image.open(io.BytesIO(data))
        im.load()
        w, h = im.size
        return str(imagehash.phash(im)), w, h
    except Exception:
        return None, None, None


def hamming(a: str, b: str) -> int:
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except ValueError:
        return 64
