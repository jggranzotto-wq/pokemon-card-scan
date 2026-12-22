"""Capture and recognition run in a separate process so the window stays alive."""

from __future__ import annotations

import os
import time
from multiprocessing import Process, Queue
from queue import Empty

import cv2

from .capture import RegionCapture
from .cards import load_index
from .detect import draw_detection, quad_stats
from .identify import WatchSession
from .ocr import sharpness


def limit_threads() -> None:
    os.environ["OMP_THREAD_LIMIT"] = "2"
    os.environ["OMP_NUM_THREADS"] = "2"
    os.environ["OPENBLAS_NUM_THREADS"] = "2"
    os.environ["MKL_NUM_THREADS"] = "2"


def recognition_worker(commands: Queue, results: Queue) -> None:
    limit_threads()
    session = WatchSession()
    index = None
    capture = None
    region = None
    running = False
    frozen = False
    force = False
    while True:
        try:
            command = commands.get(timeout=0.05)
        except Empty:
            command = None
        if command is not None:
            kind = command[0]
            if kind == "quit":
                break
            if kind == "index":
                index = load_index(command[1]) if command[1] else None
                session.reset()
            elif kind == "region":
                region = command[1]
                if capture is not None:
                    capture.close()
                    capture = None
            elif kind == "run":
                running = bool(command[1])
                frozen = False
            elif kind == "freeze":
                frozen = True
                running = False
            elif kind == "force":
                force = True
                frozen = False
        if index is None or region is None or (not running and not force) or frozen:
            continue
        if capture is None:
            try:
                capture = RegionCapture(*region)
            except Exception as error:
                _put_latest(results, ("error", str(error)))
                time.sleep(0.4)
                continue
        started = time.perf_counter()
        try:
            frame = capture.read()
            match, event = session.push(frame, index, ocr=True, force=force)
        except Exception as error:
            _put_latest(results, ("error", str(error)))
            force = False
            continue
        color = (80, 220, 140) if match.status == "matched" else (80, 180, 255)
        preview = draw_detection(frame, match.detection, color)
        ok, encoded = cv2.imencode(".jpg", preview, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
        top = [(item.card.id, round(item.distance, 3)) for item in (match.alternatives or [])[:3]]
        log_line = (
            f"scan {quad_stats(match.detection, frame)} sharp={sharpness(frame):.0f} "
            f"ocr_crop={match.ocr_crop or '-'} ocr_name={match.ocr_name!r} "
            f"ocr_number={match.ocr_number!r} status={match.status} conf={match.confidence:.2f} top={top}"
        )
        try:
            from .captures import save_scan_crop

            warp = None if match.detection is None else match.detection.warp
            save_scan_crop(
                frame,
                warp,
                {
                    "ocr_name": match.ocr_name,
                    "ocr_number": match.ocr_number,
                    "status": match.status,
                    "confidence": match.confidence,
                    "card_id": None if match.best is None else match.best.card.id,
                    "top": top,
                },
            )
        except Exception:
            pass
        _put_latest(results, ("scan", match, event, encoded.tobytes() if ok else b"", log_line))
        if force:
            force = False
            frozen = True
            running = False
        elapsed = time.perf_counter() - started
        time.sleep(max(0.0, 0.25 - elapsed))
    if capture is not None:
        capture.close()


def _put_latest(results: Queue, item) -> None:
    try:
        while True:
            results.get_nowait()
    except Empty:
        pass
    results.put(item)


def start_worker() -> tuple[Process, Queue, Queue]:
    commands: Queue = Queue()
    results: Queue = Queue(maxsize=1)
    process = Process(target=recognition_worker, args=(commands, results), name="cardwatch-recognize", daemon=True)
    process.start()
    return process, commands, results
