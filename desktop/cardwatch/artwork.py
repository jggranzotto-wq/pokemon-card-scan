"""Re-rank candidate printings by the artwork box."""

from __future__ import annotations

import cv2
import numpy as np

from .config import data_dir
from .features import ART_BOX, crop_frac, decode_image, hamming, phash
from .http_util import get_bytes


def art_cache_path(card_id: str):
    folder = data_dir() / "art"
    folder.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in card_id)
    return folder / f"{safe}.jpg"


def load_art(card_id: str, url: str, *, cache_only: bool = False) -> np.ndarray | None:
    path = art_cache_path(card_id)
    if path.is_file():
        image = cv2.imread(str(path))
        if image is not None:
            return image
    from .features import decode_image as decode_thumb
    from .thumbs import recall

    cached = recall(card_id)
    if cached:
        image = decode_thumb(cached)
        if image is not None:
            return image
    if cache_only or not url:
        return None
    try:
        raw = get_bytes(url, headers={"Accept": "image/*"}, timeout=20, attempts=2)
    except Exception:
        return None
    image = decode_image(raw)
    if image is not None:
        cv2.imwrite(str(path), image)
    return image


def _art_gray(bgr: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(cv2.resize(crop_frac(bgr, ART_BOX), (220, 160)), cv2.COLOR_BGR2GRAY)


def artwork_score(query_bgr: np.ndarray, reference_bgr: np.ndarray) -> float:
    """Higher is a closer artwork match. ORB inliers dominate, hash breaks ties."""
    query = _art_gray(query_bgr)
    reference = _art_gray(reference_bgr)
    orb = cv2.ORB_create(800)
    key_q, desc_q = orb.detectAndCompute(query, None)
    key_r, desc_r = orb.detectAndCompute(reference, None)
    good = 0
    if desc_q is not None and desc_r is not None and len(desc_q) and len(desc_r):
        matcher = cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True)
        good = sum(1 for match in matcher.match(desc_q, desc_r) if match.distance < 60)
    hash_gap = float(hamming(phash(query).reshape(1, -1), phash(reference))[0]) / 64.0
    return float(good) + (1.0 - hash_gap)


def rerank_by_artwork(warp: np.ndarray, candidates: list, *, cache_only: bool = False) -> list:
    """Return candidates sorted by artwork score when at least one image is available."""
    scored = []
    any_art = False
    for candidate in candidates:
        card = candidate.card
        art = load_art(card.id, card.image_large or card.image_small, cache_only=cache_only)
        if art is None:
            scored.append((candidate, -1.0))
            continue
        any_art = True
        scored.append((candidate, artwork_score(warp, art)))
    if not any_art:
        return candidates
    scored.sort(key=lambda item: item[1], reverse=True)
    reranked = []
    for candidate, score in scored:
        # Keep the candidate object, but store the artwork score as a distance-like rank.
        distance = candidate.distance if score < 0 else max(0.0, 1.0 - min(score, 120.0) / 120.0)
        reranked.append(type(candidate)(candidate.card, distance))
    return reranked
