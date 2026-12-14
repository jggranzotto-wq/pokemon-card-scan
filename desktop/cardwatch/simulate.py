"""Build stream-like frames from a clean catalog scan.

Used to measure recognition. The pictures are the real card art with the kind
of trouble a live auction adds: tilt, scale, glare, motion blur, and JPEG.
"""

from __future__ import annotations

import numpy as np
import cv2


def simulate_stream(card: np.ndarray, rng: np.random.Generator, severity: str = "mild") -> np.ndarray:
    if severity == "hard":
        scale = float(rng.uniform(0.36, 0.68))
        angle = float(rng.uniform(-16, 16))
        glare = float(rng.uniform(0.35, 0.62))
        blur = int(rng.integers(5, 11))
        jpeg = int(rng.integers(38, 55))
        crop = float(rng.uniform(0.03, 0.10))
        jitter = 0.06
    else:
        scale = float(rng.uniform(0.52, 0.86))
        angle = float(rng.uniform(-7, 7))
        glare = float(rng.uniform(0.12, 0.30))
        blur = 0
        jpeg = int(rng.integers(62, 80))
        crop = 0.0
        jitter = 0.025

    image = card[:, :, :3].copy()
    if crop > 0:
        h, w = image.shape[:2]
        cut_y = int(h * crop) if rng.random() < 0.5 else 0
        cut_x = int(w * crop) if rng.random() < 0.5 else 0
        image = image[cut_y : h - int(h * crop * 0.3), cut_x : w - int(w * crop * 0.3)]

    image = _perspective(image, rng, jitter)
    if glare > 0:
        image = _glare(image, rng, glare)
    if blur >= 3:
        kernel = np.zeros((blur, blur), dtype=np.float32)
        kernel[blur // 2, :] = 1.0 / blur
        image = cv2.filter2D(image, -1, kernel)
    image, mask = _rotate(image, angle)

    frame_h, frame_w = 720, 1280
    frame = np.zeros((frame_h, frame_w, 3), dtype=np.uint8)
    frame[:, :] = (28, 22, 32)
    noise = rng.integers(0, 22, (frame_h, frame_w, 1), dtype=np.uint8)
    frame = cv2.add(frame, noise)
    frame[:, 1000:] = (18, 18, 22)
    cv2.rectangle(frame, (1030, 40), (1240, 680), (40, 40, 48), 1)

    target_h = max(120, int(frame_h * scale))
    target_w = max(80, int(image.shape[1] * (target_h / image.shape[0])))
    if target_w > 940:
        target_w = 940
        target_h = int(image.shape[0] * (target_w / image.shape[1]))
    resized = cv2.resize(image, (target_w, target_h), interpolation=cv2.INTER_AREA)
    resized_mask = cv2.resize(mask, (target_w, target_h), interpolation=cv2.INTER_NEAREST)
    max_x = max(1, 980 - target_w)
    max_y = max(1, frame_h - target_h - 10)
    x = int(rng.integers(10, max_x))
    y = int(rng.integers(10, max_y))
    roi = frame[y : y + target_h, x : x + target_w]
    keep = resized_mask > 0
    roi[keep] = resized[keep]

    warm = frame.astype(np.int16)
    warm[:, :, 2] = np.clip(warm[:, :, 2] + 8, 0, 255)
    frame = warm.astype(np.uint8)
    ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), jpeg])
    if not ok:
        return frame
    decoded = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    return decoded if decoded is not None else frame


def _perspective(image: np.ndarray, rng: np.random.Generator, amount: float) -> np.ndarray:
    h, w = image.shape[:2]
    src = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], dtype=np.float32)
    jitter = np.array(
        [
            [w * amount, h * amount],
            [-w * amount, h * amount * 0.6],
            [-w * amount * 0.4, -h * amount],
            [w * amount * 0.5, -h * amount * 0.7],
        ],
        dtype=np.float32,
    )
    jitter *= rng.uniform(0.4, 1.0)
    dst = src + jitter
    matrix = cv2.getPerspectiveTransform(src, dst)
    return cv2.warpPerspective(image, matrix, (w, h), borderValue=(0, 0, 0))


def _glare(image: np.ndarray, rng: np.random.Generator, strength: float) -> np.ndarray:
    overlay = image.copy()
    h, w = image.shape[:2]
    center = (int(rng.integers(w // 5, 4 * w // 5)), int(rng.integers(h // 5, 4 * h // 5)))
    axes = (int(w * rng.uniform(0.18, 0.34)), int(h * rng.uniform(0.12, 0.22)))
    angle = float(rng.uniform(-30, 30))
    cv2.ellipse(overlay, center, axes, angle, 0, 360, (255, 255, 255), -1)
    mask = np.zeros((h, w), dtype=np.uint8)
    cv2.ellipse(mask, center, axes, angle, 0, 360, 255, -1)
    blended = cv2.addWeighted(overlay, strength, image, 1.0 - strength, 0)
    image = image.copy()
    image[mask > 0] = blended[mask > 0]
    return image


def _rotate(image: np.ndarray, angle: float) -> tuple[np.ndarray, np.ndarray]:
    h, w = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    cos = abs(matrix[0, 0])
    sin = abs(matrix[0, 1])
    bound_w = int(h * sin + w * cos)
    bound_h = int(h * cos + w * sin)
    matrix[0, 2] += bound_w / 2 - w / 2
    matrix[1, 2] += bound_h / 2 - h / 2
    warped = cv2.warpAffine(image, matrix, (bound_w, bound_h), borderValue=(0, 0, 0))
    mask = cv2.warpAffine(np.full((h, w), 255, np.uint8), matrix, (bound_w, bound_h))
    return warped, mask
