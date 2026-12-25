"""Optional Gemini vision read for a captured card.

The API key is never stored in the app. It comes from GEMINI_API_KEY or from
gemini_api_key in the user config file. A missing key, a timeout, or a quota
error leaves the local OCR and hash pipeline unchanged.
"""

from __future__ import annotations

import base64
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

import cv2
import numpy as np

from .config import load_config, setting
from .features import hamming, phash

log = logging.getLogger("cardwatch.gemini")

MODEL = "gemini-3.8-flash"
ENDPOINT = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"
TIMEOUT_SECONDS = 6.0
MAX_SIDE = 768
HOURLY_CAP = 40
SAME_CARD_DISTANCE = 6

PROMPT = (
    "You are reading one Pokemon trading card from a live stream. "
    "The first image is the straightened card. The second image is the wider capture. "
    "Ignore stream banners, auction text, and other cards in the background. "
    "Return JSON only with keys name, set_name, collector_number, language, edition_note. "
    "language must be en, ja, or zh. collector_number is the printed number such as 4/102 or SWSH236. "
    "edition_note is a short holo or edition note if visible, otherwise an empty string. "
    "If the card cannot be read, use empty strings."
)

_cache: dict[bytes, "VisionRead"] = {}
_call_times: list[float] = []
_last_hash: bytes | None = None


@dataclass
class VisionRead:
    name: str = ""
    set_name: str = ""
    collector_number: str = ""
    language: str = ""
    edition_note: str = ""
    available: bool = False


def gemini_key() -> str:
    """Return the configured key. The value is never logged."""
    import os

    env_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if env_key:
        return env_key
    return setting(load_config(), "gemini_api_key")


def ai_match_status() -> str:
    return "AI match on" if gemini_key() else "AI match off (no key)"


def reset_gemini_state() -> None:
    _cache.clear()
    _call_times.clear()
    global _last_hash
    _last_hash = None


def _image_hash(bgr: np.ndarray) -> bytes:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    return phash(gray).tobytes()


def _cached(digest: bytes) -> VisionRead | None:
    for key, value in _cache.items():
        if int(hamming(np.frombuffer(key, dtype=np.uint8), np.frombuffer(digest, dtype=np.uint8))[0]) <= SAME_CARD_DISTANCE:
            return value
    return None


def _resize_jpeg(bgr: np.ndarray) -> bytes:
    height, width = bgr.shape[:2]
    scale = MAX_SIDE / float(max(height, width, 1))
    if scale < 1.0:
        bgr = cv2.resize(bgr, (max(1, int(width * scale)), max(1, int(height * scale))), interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
    if not ok:
        return b""
    return encoded.tobytes()


def _within_hourly_cap(now: float) -> bool:
    cutoff = now - 3600.0
    while _call_times and _call_times[0] < cutoff:
        _call_times.pop(0)
    return len(_call_times) < HOURLY_CAP


def parse_vision_json(text: str) -> VisionRead:
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw.split("\n", 1)[-1]
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start < 0 or end <= start:
            return VisionRead()
        try:
            payload = json.loads(raw[start : end + 1])
        except json.JSONDecodeError:
            return VisionRead()
    if not isinstance(payload, dict):
        return VisionRead()
    language = str(payload.get("language") or "").strip().casefold()
    if language in {"english", "en-us"}:
        language = "en"
    elif language in {"japanese", "jp"}:
        language = "ja"
    elif language in {"chinese", "zh-cn", "zh-tw", "cn"}:
        language = "zh"
    elif language not in {"en", "ja", "zh"}:
        language = ""
    return VisionRead(
        name=str(payload.get("name") or "").strip(),
        set_name=str(payload.get("set_name") or "").strip(),
        collector_number=str(payload.get("collector_number") or "").strip(),
        language=language,
        edition_note=str(payload.get("edition_note") or "").strip(),
        available=True,
    )


def _response_text(payload: dict) -> str:
    candidates = payload.get("candidates") or []
    if not candidates:
        return ""
    parts = (((candidates[0] or {}).get("content") or {}).get("parts")) or []
    texts = [str(part.get("text") or "") for part in parts if isinstance(part, dict)]
    return "\n".join(texts).strip()


def _post(body: dict, key: str) -> dict | None:
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError):
        log.info("gemini vision unavailable")
        return None


def read_card_vision(card_bgr: np.ndarray, region_bgr: np.ndarray | None = None) -> VisionRead | None:
    """Ask Gemini once per changed card. None means fall back to the local pipeline."""
    key = gemini_key()
    if not key or card_bgr is None or card_bgr.size == 0:
        return None
    digest = _image_hash(card_bgr)
    cached = _cached(digest)
    if cached is not None:
        return cached
    now = time.monotonic()
    if not _within_hourly_cap(now):
        log.info("gemini hourly cap reached")
        return None
    card_jpeg = _resize_jpeg(card_bgr)
    region_jpeg = _resize_jpeg(region_bgr) if region_bgr is not None and region_bgr.size else card_jpeg
    if not card_jpeg:
        return None
    body = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": PROMPT},
                    {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(card_jpeg).decode("ascii")}},
                    {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(region_jpeg).decode("ascii")}},
                ],
            }
        ],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": {
                "type": "OBJECT",
                "properties": {
                    "name": {"type": "STRING"},
                    "set_name": {"type": "STRING"},
                    "collector_number": {"type": "STRING"},
                    "language": {"type": "STRING"},
                    "edition_note": {"type": "STRING"},
                },
                "required": ["name", "set_name", "collector_number", "language", "edition_note"],
            },
            "thinkingConfig": {"thinkingLevel": "LOW"},
        },
    }
    _call_times.append(now)
    payload = _post(body, key)
    if not payload:
        return None
    parsed = parse_vision_json(_response_text(payload))
    if not parsed.available or not parsed.name:
        return None
    _cache[digest] = parsed
    global _last_hash
    _last_hash = digest
    return parsed
