"""Rolling store of scan crops so real stream frames can be replayed."""

from __future__ import annotations

import json
import time
from pathlib import Path

import cv2
import numpy as np

from .config import data_dir

MAX_CAPTURES = 500


def captures_dir() -> Path:
    folder = data_dir() / "captures"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def save_scan_crop(frame: np.ndarray | None, warp: np.ndarray | None, result: dict) -> Path | None:
    if frame is None or frame.size == 0:
        return None
    folder = captures_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    millis = int((time.time() % 1) * 1000)
    stem = f"{stamp}-{millis:03d}"
    image = warp if warp is not None and warp.size else frame
    path = folder / f"{stem}.jpg"
    cv2.imwrite(str(path), image, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    (folder / f"{stem}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    _trim(folder)
    return path


def _trim(folder: Path) -> None:
    images = sorted(folder.glob("*.jpg"))
    extra = len(images) - MAX_CAPTURES
    for path in images[: max(0, extra)]:
        path.unlink(missing_ok=True)
        path.with_suffix(".json").unlink(missing_ok=True)
