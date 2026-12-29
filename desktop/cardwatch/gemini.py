"""Optional Gemini vision read for a captured card.

The API key is never stored in the app and never written to the log. It comes
from GEMINI_API_KEY or from gemini_api_key in the user config file. A missing
key, a timeout, or a quota error leaves the local OCR and hash pipeline in place
for that scan, and the next scan tries Gemini again.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

import cv2
import numpy as np

from .config import load_config, setting
from .features import hamming, phash

log = logging.getLogger("cardwatch.gemini")

API_ROOT = "https://generativelanguage.googleapis.com/v1beta"
TIMEOUT_SECONDS = 6.0
MAX_SIDE = 768
MIN_SIDE = 768
JPEG_QUALITY = 90
HOURLY_CAP = 40
SAME_CARD_DISTANCE = 6
BACKOFF_SECONDS = 8.0

PROMPT = (
    "You are reading one Pokemon trading card from a live stream. "
    "The first image is the straightened card. The second image is the wider capture. "
    "Ignore stream banners, auction text, and other cards in the background. "
    "Return JSON only with keys name, set_name, collector_number, language, edition_note, confidence. "
    "language must be en, ja, or zh. "
    "Read the literal collector number and the set code printed at the bottom of the card, including any letter prefix such as SV44, TG12, GG44, SM210, SWSH087, or RC24. "
    "Do not drop that prefix and do not guess a set or number from the artwork. "
    "If the bottom text is unreadable, set collector_number and set_name to unknown. "
    "collector_number is the printed number such as 4/102, 016/108, SV44/SV94, RC26, TG26, SM210, or SWSH087. "
    "edition_note is a short holo or edition note if visible, otherwise an empty string. "
    "confidence is a number from 0 to 1. If the card cannot be read, use empty strings and confidence 0."
)

_cache: dict[bytes, "VisionRead"] = {}
_call_times: list[float] = []
_models: list[str] = []
_model_index = 0
_backoff_until = 0.0
_started = False
_status = "AI: off – not checked"
_last_scan = "gemini skipped reason=no_key"


@dataclass
class VisionRead:
    name: str = ""
    set_name: str = ""
    collector_number: str = ""
    language: str = ""
    edition_note: str = ""
    confidence: float = 0.0
    available: bool = False


_cached_key = ""


def gemini_key() -> str:
    """Return the configured key. The value is never logged."""
    global _cached_key
    import os

    env_key = os.environ.get("GEMINI_API_KEY", "").strip().strip('"').strip("'")
    if env_key:
        _cached_key = env_key
        return env_key
    key = setting(load_config(), "gemini_api_key").strip().strip('"').strip("'")
    if key:
        _cached_key = key
        return key
    return _cached_key


def ai_match_status() -> str:
    if not _started:
        ensure_gemini()
    return _status


def last_scan_log() -> str:
    return _last_scan


def reset_gemini_state() -> None:
    global _model_index, _backoff_until, _started, _status, _last_scan, _cached_key
    _cached_key = ""
    _cache.clear()
    _call_times.clear()
    _models.clear()
    _model_index = 0
    _backoff_until = 0.0
    _started = False
    _status = "AI: off – not checked"
    _last_scan = "gemini skipped reason=no_key"


def _set_scan(line: str) -> None:
    global _last_scan
    _last_scan = line
    log.info(line)


def _image_hash(bgr: np.ndarray) -> bytes:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    return phash(gray).tobytes()


def _cached(digest: bytes) -> VisionRead | None:
    for key, value in _cache.items():
        distance = int(hamming(np.frombuffer(key, dtype=np.uint8), np.frombuffer(digest, dtype=np.uint8))[0])
        if distance <= SAME_CARD_DISTANCE:
            return value
    return None


def prepare_vision_image(bgr: np.ndarray) -> np.ndarray:
    """Rotate a landscape capture and scale the long side to at least 768 px."""
    if bgr is None or bgr.size == 0:
        return bgr
    height, width = bgr.shape[:2]
    if width > height:
        bgr = cv2.rotate(bgr, cv2.ROTATE_90_CLOCKWISE)
        height, width = bgr.shape[:2]
    long_side = max(height, width, 1)
    if long_side < MIN_SIDE:
        scale = MIN_SIDE / float(long_side)
        bgr = cv2.resize(bgr, (max(1, int(round(width * scale))), max(1, int(round(height * scale)))), interpolation=cv2.INTER_CUBIC)
    elif long_side > 1280:
        scale = 1280 / float(long_side)
        bgr = cv2.resize(bgr, (max(1, int(round(width * scale))), max(1, int(round(height * scale)))), interpolation=cv2.INTER_AREA)
    return bgr


def _resize_jpeg(bgr: np.ndarray) -> bytes:
    bgr = prepare_vision_image(bgr)
    ok, encoded = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), JPEG_QUALITY])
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
    try:
        confidence = float(payload.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    return VisionRead(
        name=str(payload.get("name") or "").strip(),
        set_name=str(payload.get("set_name") or "").strip(),
        collector_number=str(payload.get("collector_number") or "").strip(),
        language=language,
        edition_note=str(payload.get("edition_note") or "").strip(),
        confidence=max(0.0, min(1.0, confidence)),
        available=True,
    )


def _response_text(payload: dict) -> str:
    candidates = payload.get("candidates") or []
    if not candidates:
        return ""
    parts = (((candidates[0] or {}).get("content") or {}).get("parts")) or []
    texts = [str(part.get("text") or "") for part in parts if isinstance(part, dict)]
    return "\n".join(part for part in texts if part).strip()


def _version_key(model_id: str) -> tuple:
    match = re.search(r"gemini-(\d+)(?:\.(\d+))?", model_id)
    if not match:
        return (0, 0)
    return (int(match.group(1)), int(match.group(2) or 0))


def rank_models(model_ids: list[str]) -> list[str]:
    """Newest flash-lite first, then flash, then the *-latest aliases."""
    usable = []
    for raw in model_ids:
        model_id = raw.split("/", 1)[-1].strip()
        lowered = model_id.casefold()
        if "flash" not in lowered:
            continue
        if any(skip in lowered for skip in ("embed", "tts", "image", "robotics", "live", "native-audio")):
            continue
        usable.append(model_id)
    lite = [item for item in usable if "flash-lite" in item and not item.endswith("-latest")]
    flash = [item for item in usable if "flash-lite" not in item and not item.endswith("-latest")]
    latest = [item for item in usable if item.endswith("-latest")]
    lite.sort(key=_version_key, reverse=True)
    flash.sort(key=_version_key, reverse=True)
    latest.sort(key=lambda item: (0 if "flash-lite" in item else 1, item))
    ordered = []
    for item in lite + flash + latest:
        if item not in ordered:
            ordered.append(item)
    return ordered


def _request(url: str, key: str, *, data: bytes | None, auth: str) -> tuple[int, dict | None, str]:
    headers = {"Content-Type": "application/json"}
    target = url
    if auth == "header":
        headers["x-goog-api-key"] = key
    else:
        joiner = "&" if "?" in url else "?"
        target = f"{url}{joiner}key={urllib.parse.quote(key)}"
    request = urllib.request.Request(target, data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read().decode("utf-8")
            payload = json.loads(body) if body else {}
            return int(response.status), payload if isinstance(payload, dict) else {}, ""
    except urllib.error.HTTPError as error:
        detail = ""
        try:
            detail = error.read().decode("utf-8", "replace")[:180]
        except Exception:
            detail = ""
        return int(error.code), None, detail
    except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError, ValueError) as error:
        return 0, None, type(error).__name__


def _call(url: str, key: str, *, data: bytes | None = None) -> tuple[int, dict | None, str]:
    """Try the header key first, then the query key. Never include the key in the result."""
    status, payload, detail = _request(url, key, data=data, auth="header")
    if status in {401, 403, 404} or status == 0:
        query_status, query_payload, query_detail = _request(url, key, data=data, auth="query")
        if query_status == 200:
            return query_status, query_payload, query_detail
        if status == 0:
            return query_status, query_payload, query_detail
    return status, payload, detail


def list_model_ids(key: str) -> tuple[int, list[str]]:
    status, payload, _detail = _call(f"{API_ROOT}/models", key)
    if status != 200 or not payload:
        return status, []
    ids = []
    for item in payload.get("models") or []:
        if not isinstance(item, dict):
            continue
        methods = item.get("supportedGenerationMethods") or []
        if methods and "generateContent" not in methods:
            continue
        name = str(item.get("name") or "")
        if name:
            ids.append(name)
    token = payload.get("nextPageToken")
    # One extra page is enough for the flash models this app uses.
    if token:
        page_status, page, _detail = _call(f"{API_ROOT}/models?pageToken={urllib.parse.quote(str(token))}", key)
        if page_status == 200 and page:
            for item in page.get("models") or []:
                if isinstance(item, dict) and item.get("name"):
                    ids.append(str(item.get("name")))
    return status, ids


def ensure_gemini() -> str:
    """Choose a model once at startup. A later 404 or 429 can choose again."""
    global _started, _status, _model_index
    key = gemini_key()
    if not key:
        _started = True
        _status = "AI: off – no key"
        log.info("gemini disabled reason=no_key")
        return _status
    override = str(setting(load_config(), "gemini_model") or "").strip()
    status, ids = list_model_ids(key)
    ranked = rank_models(ids)
    if override:
        ranked = [override] + [item for item in ranked if item != override]
    if not ranked:
        _started = True
        reason = "offline" if status == 0 else f"error:list_models_http_{status}"
        _status = f"AI: off – {reason}"
        log.info("gemini disabled reason=%s", reason)
        return _status
    _models[:] = ranked
    _model_index = 0
    _started = True
    _status = f"AI: on ({_models[0]})"
    log.info("gemini enabled model=%s", _models[0])
    return _status


def _current_model() -> str:
    if not _models:
        return ""
    return _models[_model_index % len(_models)]


def _rotate_model() -> str:
    global _model_index
    if not _models:
        return ""
    _model_index = (_model_index + 1) % len(_models)
    model = _current_model()
    global _status
    _status = f"AI: on ({model})"
    return model


def _generation_body(card_jpeg: bytes, region_jpeg: bytes, *, thinking: bool, schema: bool) -> dict:
    config: dict = {"responseMimeType": "application/json"}
    if schema:
        config["responseSchema"] = {
            "type": "OBJECT",
            "properties": {
                "name": {"type": "STRING"},
                "set_name": {"type": "STRING"},
                "collector_number": {"type": "STRING"},
                "language": {"type": "STRING"},
                "edition_note": {"type": "STRING"},
                "confidence": {"type": "NUMBER"},
            },
            "required": ["name", "set_name", "collector_number", "language", "edition_note", "confidence"],
        }
    if thinking:
        config["thinkingConfig"] = {"thinkingLevel": "LOW"}
    return {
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
        "generationConfig": config,
    }


def _generate(model: str, key: str, card_jpeg: bytes, region_jpeg: bytes) -> tuple[int, dict | None, int]:
    started = time.perf_counter()
    url = f"{API_ROOT}/models/{urllib.parse.quote(model)}:generateContent"
    body = _generation_body(card_jpeg, region_jpeg, thinking=True, schema=True)
    status, payload, detail = _call(url, key, data=json.dumps(body).encode("utf-8"))
    if status == 400 and "thinking" in detail.casefold():
        body = _generation_body(card_jpeg, region_jpeg, thinking=False, schema=True)
        status, payload, detail = _call(url, key, data=json.dumps(body).encode("utf-8"))
    latency = int((time.perf_counter() - started) * 1000)
    return status, payload, latency


def choose_printing(card_bgr: np.ndarray, candidates: list[dict]) -> str:
    """Ask flash-lite which same-name printing is in the picture. Empty means no choice."""
    key = gemini_key()
    model = _current_model()
    if not key or not model or card_bgr is None or not candidates:
        return ""
    jpeg = _resize_jpeg(card_bgr)
    if not jpeg:
        return ""
    lines = [
        f"{row.get('id')} | {row.get('set_name')} | {row.get('number')} | {row.get('rarity')} | {row.get('set_id')}"
        for row in candidates
    ]
    prompt = (
        "Choose the catalog id of the Pokemon card in the image. "
        "Use the set name, collector number, and set code printed on the card. "
        "Reply with JSON only: {\"id\":\"...\"}. Candidates:\n" + "\n".join(lines)
    )
    body = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": prompt},
                    {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jpeg).decode("ascii")}},
                ],
            }
        ],
        "generationConfig": {"responseMimeType": "application/json"},
    }
    url = f"{API_ROOT}/models/{urllib.parse.quote(model)}:generateContent"
    status, payload, _detail = _call(url, key, data=json.dumps(body).encode("utf-8"))
    log.info("gemini choose http=%s candidates=%s", status, len(candidates))
    if status != 200 or not isinstance(payload, dict):
        return ""
    text = _response_text(payload)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return ""
    picked = str(parsed.get("id") or "")
    allowed = {str(row.get("id")) for row in candidates}
    return picked if picked in allowed else ""


def stronger_flash_model() -> str:
    for model in _models:
        if "flash" in model and "flash-lite" not in model and not model.endswith("-latest"):
            return model
    for model in _models:
        if model.endswith("flash-latest") or model == "gemini-flash-latest":
            return model
    return ""


def read_card_vision(card_bgr: np.ndarray, region_bgr: np.ndarray | None = None, *, strong: bool = False) -> VisionRead | None:
    """Ask Gemini once per changed card. None means this scan uses the local pipeline."""
    global _backoff_until
    key = gemini_key()
    if not key:
        _set_scan("gemini skipped reason=no_key")
        return None
    if card_bgr is None or card_bgr.size == 0:
        _set_scan("gemini skipped reason=error:no_crop")
        return None
    if not _started or not _models:
        ensure_gemini()
    if not _models:
        _set_scan("gemini skipped reason=error:no_model")
        return None
    digest = _image_hash(prepare_vision_image(card_bgr))
    cached = None if strong else _cached(digest)
    if cached is not None and (cached.confidence == 0.0 or cached.confidence >= 0.55) and cached.name:
        _set_scan(
            f"gemini model={_current_model() or 'cache'} http=cache latency=0 "
            f"name={cached.name!r} number={cached.collector_number!r} set={cached.set_name!r} "
            f"language={cached.language!r} confidence={cached.confidence:.2f} pick=pending agree=pending"
        )
        return cached
    now = time.monotonic()
    if now < _backoff_until:
        _set_scan("gemini skipped reason=quota")
        return None
    if not _within_hourly_cap(now):
        _set_scan("gemini skipped reason=quota")
        return None
    card_jpeg = _resize_jpeg(card_bgr)
    region_jpeg = _resize_jpeg(region_bgr) if region_bgr is not None and region_bgr.size else card_jpeg
    if not card_jpeg:
        _set_scan("gemini skipped reason=error:jpeg")
        return None

    preferred = stronger_flash_model() if strong else _current_model()
    attempts = 1 if strong and preferred else max(1, len(_models))
    last_status = 0
    last_latency = 0
    model = preferred or _current_model()
    for _attempt in range(attempts):
        if not (strong and preferred):
            model = _current_model()
        _call_times.append(time.monotonic())
        status, payload, latency = _generate(model, key, card_jpeg, region_jpeg)
        last_status, last_latency = status, latency
        if status == 200 and payload:
            parsed = parse_vision_json(_response_text(payload))
            raw = (
                f"name={parsed.name!r} number={parsed.collector_number!r} set={parsed.set_name!r} "
                f"language={parsed.language!r} confidence={parsed.confidence:.2f}"
            )
            weak = (not parsed.name) or (parsed.confidence > 0 and parsed.confidence < 0.55)
            if parsed.available and parsed.name and not weak:
                _cache[digest] = parsed
                _set_scan(f"gemini model={model} http=200 latency={latency} {raw} pick=pending agree=pending")
                return parsed
            _set_scan(f"gemini model={model} http=200 latency={latency} {raw} pick=none agree=false")
            if not strong and stronger_flash_model() and stronger_flash_model() != model:
                retry = read_card_vision(card_bgr, region_bgr, strong=True)
                if retry is not None:
                    return retry
            return parsed if parsed.name else None
        if status == 404:
            ensure_gemini()
            if model in _models:
                _rotate_model()
            continue
        if status == 429:
            _backoff_until = time.monotonic() + BACKOFF_SECONDS
            _set_scan("gemini skipped reason=quota")
            log.info("gemini attempt model=%s http=429 latency=%s", model, latency)
            return None
        if status in {503, 0}:
            log.info("gemini attempt model=%s http=%s latency=%s", model, status, latency)
            time.sleep(1.5)
            _call_times.append(time.monotonic())
            status, payload, latency = _generate(model, key, card_jpeg, region_jpeg)
            log.info("gemini attempt model=%s http=%s latency=%s retry=1", model, status, latency)
            if status == 200 and payload:
                parsed = parse_vision_json(_response_text(payload))
                raw = (
                    f"name={parsed.name!r} number={parsed.collector_number!r} set={parsed.set_name!r} "
                    f"language={parsed.language!r} confidence={parsed.confidence:.2f}"
                )
                if parsed.available and parsed.name:
                    _cache[digest] = parsed
                    _set_scan(f"gemini model={model} http=200 latency={latency} {raw} pick=pending agree=pending")
                    return parsed
            fallback = stronger_flash_model()
            if fallback and fallback != model:
                log.info("gemini attempt model=%s http=fallback latency=0", fallback)
                status, payload, latency = _generate(fallback, key, card_jpeg, region_jpeg)
                log.info("gemini attempt model=%s http=%s latency=%s", fallback, status, latency)
                if status == 200 and payload:
                    parsed = parse_vision_json(_response_text(payload))
                    raw = (
                        f"name={parsed.name!r} number={parsed.collector_number!r} set={parsed.set_name!r} "
                        f"language={parsed.language!r} confidence={parsed.confidence:.2f}"
                    )
                    if parsed.available and parsed.name:
                        _cache[digest] = parsed
                        _set_scan(f"gemini model={fallback} http=200 latency={latency} {raw} pick=pending agree=pending")
                        return parsed
            if status == 429:
                _backoff_until = time.monotonic() + BACKOFF_SECONDS
                _set_scan("gemini skipped reason=quota")
            elif status == 0:
                _set_scan("gemini skipped reason=offline")
            else:
                _set_scan(f"gemini skipped reason=error:http_{status}")
            return None
        _set_scan(f"gemini skipped reason=error:http_{status}")
        return None
    if last_status == 429:
        _set_scan(f"gemini model={model} http=429 latency={last_latency} pick=none agree=false")
        _set_scan("gemini skipped reason=quota")
        return None
    _set_scan(f"gemini skipped reason=error:http_{last_status}")
    return None


def note_catalog_result(pick: str, agree: bool) -> None:
    """Replace the pending pick on the last successful Gemini line."""
    global _last_scan
    if "pick=pending" not in _last_scan:
        return
    _last_scan = _last_scan.replace("pick=pending", f"pick={pick or 'none'}").replace(
        "agree=pending", f"agree={'true' if agree else 'false'}"
    )
    log.info(_last_scan)
