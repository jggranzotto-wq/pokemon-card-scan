"""Optional CLIP image embedding. The model downloads on first run."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import cv2
import numpy as np

from .config import data_dir
from .http_util import get_bytes

log = logging.getLogger("cardwatch.embed")

MODEL_URL = "https://huggingface.co/Xenova/clip-vit-base-patch32/resolve/main/onnx/vision_model.onnx"
_session = None
_lock = threading.Lock()
_download_started = False

_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
_STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)


def model_path() -> Path:
    folder = data_dir() / "models"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "clip_vit_b32_vision.onnx"


def ensure_model(progress=None) -> Path | None:
    path = model_path()
    if path.is_file() and path.stat().st_size > 1_000_000:
        return path
    try:
        if progress:
            progress("Downloading the image model…")
        data = get_bytes(MODEL_URL, headers={"Accept": "application/octet-stream"}, timeout=120, attempts=3)
        path.write_bytes(data)
        log.info("clip model saved %s bytes", len(data))
        return path
    except Exception:
        log.exception("clip model download failed")
        return None


_warm_started = False
_vectors: dict[str, np.ndarray] = {}


def warm_embeddings(index=None) -> None:
    """Build missing CLIP vectors off the scan path."""
    log.info("warmup start")
    try:
        if ensure_model() is None:
            log.info("warmup finish reason=no_model")
            return
        if index is None:
            log.info("warmup finish reason=no_index")
            return
        built = 0
        for card in index.cards:
            path = embedding_cache_path(card.id)
            if path.is_file():
                try:
                    _vectors[card.id] = np.load(path)
                except Exception:
                    pass
                continue
            from .artwork import load_art

            art = load_art(card.id, card.image_small or card.image_large, cache_only=True)
            if art is None:
                continue
            vector = embed_bgr(art)
            if vector is None:
                continue
            np.save(path, vector)
            _vectors[card.id] = vector
            built += 1
            time.sleep(0.01)
        log.info("warmup finish built=%s", built)
    except Exception:
        log.exception("warmup finish reason=error")


def start_warmup(index=None) -> None:
    global _warm_started
    if _warm_started:
        return
    _warm_started = True
    threading.Thread(target=warm_embeddings, args=(index,), name="cardwatch-warmup", daemon=True).start()


def start_model_download() -> None:
    global _download_started
    if _download_started:
        return
    _download_started = True
    threading.Thread(target=ensure_model, name="cardwatch-clip", daemon=True).start()


def _load():
    global _session
    with _lock:
        if _session is not None:
            return _session
        path = model_path()
        if not path.is_file():
            return None
        import onnxruntime as ort

        try:
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            _session = ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])
        except Exception:
            log.exception("clip model failed to load")
            return None
        return _session


def embed_bgr(bgr: np.ndarray) -> np.ndarray | None:
    session = _load()
    if session is None or bgr is None or bgr.size == 0:
        return None
    rgb = cv2.cvtColor(cv2.resize(bgr, (224, 224), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
    pixels = rgb.astype(np.float32) / 255.0
    pixels = (pixels - _MEAN) / _STD
    batch = pixels.transpose(2, 0, 1)[None, ...]
    vector = session.run(None, {"pixel_values": batch})[0][0].astype(np.float32)
    norm = float(np.linalg.norm(vector)) or 1.0
    return vector / norm


def embedding_cache_path(card_id: str) -> Path:
    folder = data_dir() / "embeddings"
    folder.mkdir(parents=True, exist_ok=True)
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in card_id)
    return folder / f"{safe}.npy"


def card_embedding(card_id: str, image_url: str, *, cache_only: bool = False) -> np.ndarray | None:
    cached = _vectors.get(card_id)
    if cached is not None:
        return cached
    path = embedding_cache_path(card_id)
    if path.is_file():
        vector = np.load(path)
        _vectors[card_id] = vector
        return vector
    if cache_only:
        # Scans only read embeddings that warm-up already wrote.
        return None
    if not image_url:
        return None
    try:
        raw = get_bytes(image_url, headers={"Accept": "image/*"}, timeout=20, attempts=2)
    except Exception:
        return None
    image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return None
    vector = embed_bgr(image)
    if vector is not None:
        np.save(path, vector)
    return vector
