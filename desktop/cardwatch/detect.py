"""Find a Pokémon-card rectangle in a camera or stream frame and straighten it."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from .features import CANON_H, CANON_W

CARD_ASPECT = 63 / 88  # width / height, about 0.716


@dataclass
class Detection:
    warp: np.ndarray
    polygon: np.ndarray
    score: float


def _order_quad(pts: np.ndarray) -> np.ndarray:
    pts = np.asarray(pts, dtype=np.float32).reshape(4, 2)
    sums = pts.sum(axis=1)
    diff = pts[:, 0] - pts[:, 1]
    ordered = np.array(
        [
            pts[np.argmin(sums)],
            pts[np.argmax(diff)],
            pts[np.argmax(sums)],
            pts[np.argmin(diff)],
        ],
        dtype=np.float32,
    )
    for _ in range(3):
        width = float(np.linalg.norm(ordered[1] - ordered[0]))
        height = float(np.linalg.norm(ordered[3] - ordered[0]))
        if height < 1:
            break
        if width <= height * 1.08:
            break
        ordered = np.array([ordered[3], ordered[0], ordered[1], ordered[2]], dtype=np.float32)
    return ordered


def warp_quad(image: np.ndarray, quad: np.ndarray) -> np.ndarray | None:
    src = _order_quad(quad)
    width = float(np.linalg.norm(src[1] - src[0]))
    height = float(np.linalg.norm(src[3] - src[0]))
    if width < 24 or height < 32:
        return None
    dst = np.array(
        [[0, 0], [CANON_W - 1, 0], [CANON_W - 1, CANON_H - 1], [0, CANON_H - 1]],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(image, matrix, (CANON_W, CANON_H))


def _aspect_score(width: float, height: float) -> float:
    if width < 1 or height < 1:
        return 0.0
    short = min(width, height)
    long = max(width, height)
    aspect = short / long
    error = abs(aspect - CARD_ASPECT)
    if error > 0.18:
        return 0.0
    return max(0.0, 1.0 - error / 0.18)


def _quads_from_mask(mask: np.ndarray, image_area: float) -> list[tuple[np.ndarray, float]]:
    contours, _hier = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    found: list[tuple[np.ndarray, float]] = []
    for contour in contours:
        area = float(cv2.contourArea(contour))
        if area < image_area * 0.04 or area > image_area * 0.96:
            continue
        rect = cv2.minAreaRect(contour)
        (width, height) = rect[1]
        aspect = _aspect_score(width, height)
        if aspect <= 0:
            continue
        rect_area = max(float(width * height), 1.0)
        rectangularity = min(1.0, area / rect_area)
        if rectangularity < 0.45:
            continue
        score = aspect * rectangularity * min(1.0, area / (image_area * 0.25))
        found.append((cv2.boxPoints(rect), score))
    found.sort(key=lambda item: item[1], reverse=True)
    return found


def _saturation_mask(bgr: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    mask = ((hsv[:, :, 1] > 28) & (hsv[:, :, 2] > 30)).astype(np.uint8) * 255
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (11, 11))
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=2)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5)))
    return mask


def _edge_mask(bgr: np.ndarray) -> np.ndarray:
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(gray, 40, 130)
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    return cv2.morphologyEx(edges, cv2.MORPH_CLOSE, kernel, iterations=2)


def _center_windows(width: int, height: int) -> list[tuple[np.ndarray, float]]:
    windows: list[tuple[np.ndarray, float]] = []
    for scale in (0.55, 0.72, 0.88):
        card_h = int(height * scale)
        card_w = int(card_h * CARD_ASPECT)
        if card_w < 40 or card_h < 56 or card_w >= width or card_h >= height:
            continue
        x = (width - card_w) // 2
        y = (height - card_h) // 2
        quad = np.array(
            [[x, y], [x + card_w, y], [x + card_w, y + card_h], [x, y + card_h]],
            dtype=np.float32,
        )
        windows.append((quad, 0.35 + 0.05 * scale))
    return windows


def _dedupe(quads: list[tuple[np.ndarray, float]]) -> list[tuple[np.ndarray, float]]:
    kept: list[tuple[np.ndarray, float]] = []
    for quad, score in quads:
        center = quad.reshape(4, 2).mean(axis=0)
        if any(np.linalg.norm(center - prev.reshape(4, 2).mean(axis=0)) < 30 for prev, _s in kept):
            continue
        kept.append((quad, score))
    return kept


def detect_candidates(frame: np.ndarray, limit: int = 4) -> list[Detection]:
    """Return straightened card guesses, best geometry first.

    Detection runs on a smaller copy. The warp is taken from the original
    frame so the fingerprint still sees the full resolution.
    """
    if frame is None or frame.size == 0:
        return []
    height, width = frame.shape[:2]
    scale = 1.0
    small = frame
    long_side = max(height, width)
    if long_side > 960:
        scale = 960.0 / long_side
        small = cv2.resize(frame, (int(width * scale), int(height * scale)), interpolation=cv2.INTER_AREA)

    area = float(small.shape[0] * small.shape[1])
    quads = _quads_from_mask(_saturation_mask(small), area)
    quads.extend(_quads_from_mask(_edge_mask(small), area))
    if min(small.shape[0], small.shape[1]) / max(small.shape[0], small.shape[1]) >= 0.62:
        h, w = small.shape[:2]
        full = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype=np.float32)
        quads.append((full, 0.55 if _aspect_score(w, h) else 0.2))
    quads.extend(_center_windows(small.shape[1], small.shape[0]))
    quads.sort(key=lambda item: item[1], reverse=True)
    quads = _dedupe(quads)

    detections: list[Detection] = []
    for quad, score in quads[: max(limit, 1)]:
        full_quad = quad.reshape(4, 2).astype(np.float32) / scale
        warp = warp_quad(frame, full_quad)
        if warp is None:
            continue
        detections.append(Detection(warp=warp, polygon=full_quad, score=float(score)))
        if len(detections) >= limit:
            break
    return detections


def draw_detection(frame: np.ndarray, detection: Detection | None, color: tuple[int, int, int] = (80, 220, 140)) -> np.ndarray:
    preview = frame.copy()
    if detection is None:
        return preview
    pts = detection.polygon.reshape(-1, 1, 2).astype(np.int32)
    cv2.polylines(preview, [pts], True, color, 3)
    return preview
