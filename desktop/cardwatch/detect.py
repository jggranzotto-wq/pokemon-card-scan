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


def inset_polygon(polygon: np.ndarray, fraction: float) -> np.ndarray:
    """Pull corners toward the center so a sleeve border is less of the warp."""
    pts = np.asarray(polygon, dtype=np.float32).reshape(-1, 2)
    center = pts.mean(axis=0)
    return center + (pts - center) * (1.0 - fraction)


OCR_MIN_HEIGHT = 600


def warp_quad(image: np.ndarray, quad: np.ndarray, out_h: int | None = None) -> np.ndarray | None:
    src = _order_quad(quad)
    width = float(np.linalg.norm(src[1] - src[0]))
    height = float(np.linalg.norm(src[3] - src[0]))
    if width < 24 or height < 32:
        return None
    if out_h is None:
        out_w, out_h = CANON_W, CANON_H
    else:
        out_h = max(int(out_h), 32)
        out_w = max(24, int(round(out_h * (CANON_W / CANON_H))))
    dst = np.array(
        [[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]],
        dtype=np.float32,
    )
    matrix = cv2.getPerspectiveTransform(src, dst)
    interp = cv2.INTER_CUBIC if height < out_h else cv2.INTER_AREA
    return cv2.warpPerspective(image, matrix, (out_w, out_h), flags=interp)


def warp_quad_for_ocr(image: np.ndarray, quad: np.ndarray) -> np.ndarray | None:
    """Straighten a card at least 600 px tall so a small stream quad can be read."""
    src = _order_quad(quad)
    height = float(np.linalg.norm(src[3] - src[0]))
    return warp_quad(image, quad, out_h=max(OCR_MIN_HEIGHT, int(round(height))))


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


def _rect_sum(integral: np.ndarray, x: int, y: int, width: int, height: int) -> float:
    x2 = x + width
    y2 = y + height
    return float(integral[y2, x2] - integral[y, x2] - integral[y2, x] + integral[y, x])


def _search_windows(bgr: np.ndarray) -> list[tuple[np.ndarray, float]]:
    """Card-shaped windows anywhere in the frame, not only the center."""
    height, width = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 40, 120).astype(np.float32)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    saturated = (hsv[:, :, 1] > 36).astype(np.float32)
    edge_integral = cv2.integral(edges)
    sat_integral = cv2.integral(saturated)
    found: list[tuple[float, np.ndarray]] = []
    for scale in (0.40, 0.55, 0.70, 0.84):
        card_h = int(height * scale)
        card_w = int(card_h * CARD_ASPECT)
        if card_w < 48 or card_h < 64 or card_w >= width or card_h >= height:
            continue
        step_x = max(16, card_w // 5)
        step_y = max(16, card_h // 5)
        margin = max(4, int(min(card_w, card_h) * 0.07))
        best_here = 0.0
        best_quad = None
        for y in range(0, height - card_h + 1, step_y):
            for x in range(0, width - card_w + 1, step_x):
                inner_w = card_w - 2 * margin
                inner_h = card_h - 2 * margin
                if inner_w < 8 or inner_h < 8:
                    continue
                outer_edge = _rect_sum(edge_integral, x, y, card_w, card_h)
                inner_edge = _rect_sum(edge_integral, x + margin, y + margin, inner_w, inner_h)
                border_area = card_w * card_h - inner_w * inner_h
                border_density = (outer_edge - inner_edge) / border_area
                sat_mean = _rect_sum(sat_integral, x + margin, y + margin, inner_w, inner_h) / (inner_w * inner_h)
                if sat_mean < 0.22 or border_density < 8:
                    continue
                score = border_density * (0.35 + sat_mean)
                if score > best_here:
                    best_here = score
                    best_quad = np.array(
                        [[x, y], [x + card_w, y], [x + card_w, y + card_h], [x, y + card_h]],
                        dtype=np.float32,
                    )
        if best_quad is not None:
            found.append((best_here, best_quad))
    if not found:
        return []
    found.sort(key=lambda item: item[0], reverse=True)
    top = found[0][0] or 1.0
    return [(quad, 0.45 + 0.5 * (score / top)) for score, quad in found[:4]]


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
    contours = _quads_from_mask(_saturation_mask(small), area)
    contours.extend(_quads_from_mask(_edge_mask(small), area))
    if min(small.shape[0], small.shape[1]) / max(small.shape[0], small.shape[1]) >= 0.62:
        h, w = small.shape[:2]
        full = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype=np.float32)
        contours.append((full, 0.55 if _aspect_score(w, h) else 0.2))
    searched = _search_windows(small)
    # Keep both kinds. A high window score must not hide a real card outline.
    quads = _dedupe(contours + searched)
    border = outer_border_quad(small)
    if border is not None:
        quads.append((border, 1.0))

    detections: list[Detection] = []
    for quad, score in quads:
        full_quad = quad.reshape(4, 2).astype(np.float32) / scale
        outer = border is not None and np.allclose(quad, border)
        if not quad_fits_card(full_quad, frame.shape[1], frame.shape[0], loose=outer):
            continue
        warp = warp_quad(frame, full_quad)
        if warp is None or not looks_like_card(warp):
            continue
        detections.append(Detection(warp=warp, polygon=full_quad, score=float(score)))
    border_full = None if border is None else border.reshape(4, 2).astype(np.float32) / scale

    def _rank(item: Detection) -> tuple:
        is_border = border_full is not None and np.allclose(item.polygon, border_full, atol=1.5)
        return (1 if is_border else 0, _quad_area(item.polygon))

    detections.sort(key=_rank, reverse=True)
    frame_area = float(frame.shape[0] * frame.shape[1])
    if detections and _quad_area(detections[0].polygon) >= 0.55 * frame_area:
        # A region full of sleeved cards can look like one big card. Keep the
        # smaller card-sized quads too, and try those before the collage.
        singles = [item for item in detections if 0.04 * frame_area <= _quad_area(item.polygon) <= 0.45 * frame_area]
        if singles:
            singles.sort(key=lambda item: _quad_area(item.polygon), reverse=True)
            single_ids = {id(item) for item in singles}
            detections = [item for item in detections if id(item) not in single_ids] + singles
    elif detections and _quad_area(detections[0].polygon) >= 0.30 * frame_area:
        detections = [
            item
            for item in detections
            if _quad_area(item.polygon) >= 0.30 * frame_area
        ]
    return detections[: max(limit, 1)]


def _quad_area(polygon: np.ndarray) -> float:
    pts = np.asarray(polygon, dtype=np.float32).reshape(4, 2)
    width, height = cv2.minAreaRect(pts)[1]
    return float(width * height)


def outer_border_quad(bgr: np.ndarray) -> np.ndarray | None:
    """The outer yellow or silver frame, which is larger than the art window."""
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    yellow = (hsv[:, :, 0] >= 14) & (hsv[:, :, 0] <= 40) & (hsv[:, :, 1] > 70) & (hsv[:, :, 2] > 80)
    silver = (hsv[:, :, 1] < 45) & (hsv[:, :, 2] > 150)
    # A pale stream background is not a silver card border. Prefer yellow when
    # the yellow frame is actually present.
    mask = yellow if int(yellow.sum()) > bgr.shape[0] * 2 else silver
    rows = np.where(mask.sum(axis=1) > max(24, bgr.shape[1] * 0.18))[0]
    cols = np.where(mask.sum(axis=0) > max(24, bgr.shape[0] * 0.18))[0]
    if len(rows) < 2 or len(cols) < 2:
        return None
    top, bottom = int(rows[0]), int(rows[-1])
    left, right = int(cols[0]), int(cols[-1])
    if right - left < 40 or bottom - top < 56:
        return None
    return np.array([[left, top], [right, top], [right, bottom], [left, bottom]], dtype=np.float32)


def quad_fits_card(polygon: np.ndarray, frame_width: int, frame_height: int, loose: bool = False) -> bool:
    """A card is about 0.716 wide. The whole selected region is not a card."""
    pts = np.asarray(polygon, dtype=np.float32).reshape(4, 2)
    rect = cv2.minAreaRect(pts)
    width, height = rect[1]
    if width < 8 or height < 8:
        return False
    aspect = width / height
    if loose:
        portrait = 0.62 <= aspect <= 0.88
        landscape = 1.20 <= aspect <= 1.60
    else:
        portrait = 0.68 <= aspect <= 0.76
        landscape = 1.32 <= aspect <= 1.47
    if not portrait and not landscape:
        return False
    area = float(width * height) / max(1.0, float(frame_width * frame_height))
    return area <= 0.90


def looks_like_card(warp: np.ndarray) -> bool:
    """Reject a hand or a playmat patch that only happened to be rectangular."""
    if warp is None or warp.size == 0:
        return False
    height, width = warp.shape[:2]
    aspect = width / max(height, 1)
    if aspect < 0.64 or aspect > 0.80:
        return False
    hsv = cv2.cvtColor(warp, cv2.COLOR_BGR2HSV)
    margin = max(4, int(min(height, width) * 0.07))
    rim = np.zeros((height, width), dtype=bool)
    rim[:margin, :] = True
    rim[-margin:, :] = True
    rim[:, :margin] = True
    rim[:, -margin:] = True
    yellow = (hsv[:, :, 0] >= 14) & (hsv[:, :, 0] <= 42) & (hsv[:, :, 1] > 50) & (hsv[:, :, 2] > 70)
    silver = (hsv[:, :, 1] < 55) & (hsv[:, :, 2] > 130)
    border = float(((yellow | silver) & rim).sum()) / max(1, int(rim.sum()))
    ycrcb = cv2.cvtColor(warp, cv2.COLOR_BGR2YCrCb)
    skin = (ycrcb[:, :, 1] > 133) & (ycrcb[:, :, 1] < 180) & (ycrcb[:, :, 2] > 80) & (ycrcb[:, :, 2] < 135)
    skin_fraction = float(skin.mean())
    if skin_fraction > 0.55 and border < 0.16:
        return False
    return border >= 0.12


def quad_stats(detection: Detection | None, frame: np.ndarray | None) -> str:
    if detection is None or frame is None:
        return "quad=False"
    pts = detection.polygon.reshape(4, 2)
    width = float(np.linalg.norm(pts[1] - pts[0]))
    height = float(np.linalg.norm(pts[3] - pts[0]))
    aspect = width / max(height, 1.0)
    area = (width * height) / max(1.0, float(frame.shape[0] * frame.shape[1]))
    return f"quad=True aspect={aspect:.3f} area={area:.3f}"


def draw_detection(frame: np.ndarray, detection: Detection | None, color: tuple[int, int, int] = (80, 220, 140)) -> np.ndarray:
    preview = frame.copy()
    if detection is None or not hasattr(detection, "polygon"):
        return preview
    pts = detection.polygon.reshape(-1, 1, 2).astype(np.int32)
    cv2.polylines(preview, [pts], True, color, 3)
    return preview
