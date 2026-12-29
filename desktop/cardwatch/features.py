"""Card fingerprints: hashes plus a small color embedding.

Catalog scans and camera frames go through the same function, so glare
cleanup on a clean scan is a no-op and a photographed card stays comparable.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

CANON_W = 400
CANON_H = 560
ART_BOX = (0.07, 0.11, 0.86, 0.50)
BOTTOM_BOX = (0.06, 0.76, 0.88, 0.20)
FEATURE_VERSION = "1"

# Popcount for a byte. Hamming distance stays in numpy.
_POPCOUNT = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint16)


@dataclass
class Features:
    art_dhash: np.ndarray
    full_dhash: np.ndarray
    bottom_dhash: np.ndarray
    phash: np.ndarray
    blocks: np.ndarray
    hist: np.ndarray


def to_canonical(bgr: np.ndarray) -> np.ndarray:
    if bgr.ndim != 3 or bgr.shape[2] < 3:
        raise ValueError("Expected a color image.")
    return cv2.resize(bgr[:, :, :3], (CANON_W, CANON_H), interpolation=cv2.INTER_AREA)


def crop_frac(image: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray:
    height, width = image.shape[:2]
    x, y, w, h = box
    x0 = max(0, min(width - 2, int(round(width * x))))
    y0 = max(0, min(height - 2, int(round(height * y))))
    x1 = max(x0 + 2, min(width, int(round(width * (x + w)))))
    y1 = max(y0 + 2, min(height, int(round(height * (y + h)))))
    return image[y0:y1, x0:x1]


def suppress_glare(bgr: np.ndarray) -> np.ndarray:
    """Fill large white glare blobs. Tiny white text is left alone."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    mask = ((hsv[:, :, 1] < 35) & (hsv[:, :, 2] > 242)).astype(np.uint8) * 255
    count, labels, stats, _centroids = cv2.connectedComponentsWithStats(mask)
    keep = np.zeros_like(mask)
    minimum = 0.004 * mask.size
    for label in range(1, count):
        if stats[label, cv2.CC_STAT_AREA] >= minimum:
            keep[labels == label] = 255
    fraction = float(keep.mean()) / 255.0
    if fraction < 0.01 or fraction > 0.35:
        return bgr
    return cv2.inpaint(bgr, keep, 3, cv2.INPAINT_TELEA)


def _gray(bgr: np.ndarray) -> np.ndarray:
    return cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)


def dhash(gray: np.ndarray) -> np.ndarray:
    small = cv2.resize(gray, (17, 16), interpolation=cv2.INTER_AREA)
    diff = (small[:, 1:] > small[:, :-1]).astype(np.uint8).reshape(-1)
    return np.packbits(diff)


def phash(gray: np.ndarray) -> np.ndarray:
    image = cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    low = cv2.dct(image)[:8, :8]
    bits = (low > np.median(low)).astype(np.uint8).reshape(-1)
    return np.packbits(bits)


def block_embedding(bgr: np.ndarray) -> np.ndarray:
    art = crop_frac(bgr, ART_BOX)
    small = cv2.resize(art, (64, 64), interpolation=cv2.INTER_AREA)
    view = small.reshape(8, 8, 8, 8, 3)
    blocks = view.mean(axis=(1, 3)).astype(np.float32)
    vec = blocks.reshape(-1)
    vec -= float(vec.mean())
    norm = float(np.linalg.norm(vec))
    if norm < 1e-4:
        return np.zeros_like(vec)
    return vec / norm


def color_hist(bgr: np.ndarray) -> np.ndarray:
    art = cv2.resize(crop_frac(bgr, ART_BOX), (48, 48), interpolation=cv2.INTER_AREA)
    quantized = art.astype(np.int16) >> 6
    index = (quantized[:, :, 0] << 4) | (quantized[:, :, 1] << 2) | quantized[:, :, 2]
    hist = np.bincount(index.reshape(-1), minlength=64).astype(np.float32)
    hist /= float(hist.sum()) + 1e-6
    return hist


def compute_features(bgr: np.ndarray) -> Features:
    canonical = suppress_glare(to_canonical(bgr))
    gray = _gray(canonical)
    smooth = cv2.GaussianBlur(gray, (3, 3), 0)
    art = crop_frac(smooth, ART_BOX)
    bottom = crop_frac(smooth, BOTTOM_BOX)
    return Features(
        art_dhash=dhash(art),
        full_dhash=dhash(smooth),
        bottom_dhash=dhash(bottom),
        phash=phash(art),
        blocks=block_embedding(canonical),
        hist=color_hist(canonical),
    )


def hamming(index_bytes: np.ndarray, query: np.ndarray) -> np.ndarray:
    """Hamming distance from one hash to every row. index_bytes is (N, L)."""
    if index_bytes.size == 0:
        return np.zeros((0,), dtype=np.float32)
    xor = np.bitwise_xor(index_bytes, query.reshape(1, -1))
    return _POPCOUNT[xor].sum(axis=1).astype(np.float32)


def decode_image(blob: bytes) -> np.ndarray | None:
    if not blob:
        return None
    array = np.frombuffer(blob, dtype=np.uint8)
    image = cv2.imdecode(array, cv2.IMREAD_COLOR)
    if image is None or image.size == 0:
        return None
    return image
