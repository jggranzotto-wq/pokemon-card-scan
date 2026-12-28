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


def _attach_worker_stdio() -> None:
    """A windowed worker has no console. Never leave stderr as None."""
    import sys
    from pathlib import Path

    if sys.stdout is not None and sys.stderr is not None:
        return
    folder = Path(os.environ.get("APPDATA") or os.environ.get("TEMP") or ".") / "CardWatch"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handle = open(folder / "worker.log", "a", encoding="utf-8")
    except OSError:
        handle = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = handle
    if sys.stderr is None:
        sys.stderr = handle


def recognition_worker(commands: Queue, results: Queue) -> None:
    _attach_worker_stdio()
    limit_threads()
    session = WatchSession()
    try:
        from .gemini import ensure_gemini

        ensure_gemini()
    except Exception:
        pass
    index = None
    capture = None
    region = None
    running = False
    frozen = False
    force = False
    replay: list[str] = []
    replay_at = 0
    scans = 0
    last_thumb = None
    while True:
        pending = []
        try:
            pending.append(commands.get(timeout=0.05))
        except Empty:
            pending = []
        while True:
            try:
                pending.append(commands.get_nowait())
            except Empty:
                break
        # A newer F8 replaces an older queued scan instead of waiting behind it.
        if any(item and item[0] == "force" for item in pending):
            pending = [item for item in pending if not item or item[0] != "force"] + [("force", True)]
        for command in pending or [None]:
          if command is not None:
            kind = command[0]
            if kind == "quit":
                command = ("quit",)
                break
            if kind == "index":
                index = load_index(command[1]) if command[1] else None
                session.reset()
                try:
                    from .embed import start_warmup

                    start_warmup(index)
                except Exception:
                    pass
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
            elif kind == "replay":
                from pathlib import Path

                replay = [str(path) for path in sorted(Path(command[1]).glob("*.png"))]
                running = True
                frozen = False
                if index is None and replay:
                    import cv2 as _cv2
                    from .cards import CardIndex, CatalogCard
                    from .features import compute_features

                    sample = _cv2.imread(replay[0])
                    card = CatalogCard("soak-1", "Soak", "Soak", "soak", "1", "", "", 2026, "", "")
                    index = CardIndex([card], [compute_features(sample)])
        if pending and pending[-1] and pending[-1][0] == "quit":
            break
        if index is None or (not replay and region is None) or (not running and not force) or frozen:
            continue
        if not replay and capture is None:
            try:
                capture = RegionCapture(*region)
            except Exception as error:
                _put_latest(results, ("error", str(error)))
                time.sleep(0.4)
                continue
        started = time.perf_counter()
        capture_started = started
        try:
            if replay:
                import cv2 as _cv2

                frame = _cv2.imread(replay[replay_at % len(replay)])
                replay_at += 1
                if frame is None:
                    raise RuntimeError("replay frame missing")
            else:
                frame = capture.read()
            captured = time.perf_counter()
            thumb = cv2.resize(frame, (32, 32), interpolation=cv2.INTER_AREA)
            changed = last_thumb is None or float(cv2.absdiff(thumb, last_thumb).mean()) > 4.0
            last_thumb = thumb
            # Watch mode stays on the fast path so a changed frame is scanned
            # again within about a second. F8 still runs the full holo pass.
            _put_latest(results, ("scanning",))
            # F8 uses the fast local path when Gemini misses. The full holo pass
            # is what made a cached Gemini scan sit for more than a minute.
            match, event = session.push(frame, index, ocr=True, force=force, fast=True)
            identified = time.perf_counter()
            scans += 1
            if not changed and not force:
                time.sleep(0.05)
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
                from .gemini import last_scan_log
                from .identify import last_stage_timing

                stages = last_stage_timing()
                log_line = (
                    f"{log_line} {last_scan_log()} "
                    f"timing capture_ms={int((captured - capture_started) * 1000)} "
                    f"identify_ms={int((identified - captured) * 1000)} "
                    f"ocr_ms={stages.get('ocr_ms', 0)} embed_ms={stages.get('embed_ms', 0)} "
                    f"gemini_ms={stages.get('gemini_ms', 0)} price_ms=0 "
                    f"total_ms={int((time.perf_counter() - started) * 1000)}"
                )
            except Exception:
                pass
            try:
                from .captures import save_scan_crop

                detection = match.detection if hasattr(match.detection, "warp") else None
                warp = None if detection is None else detection.warp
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
        except Exception as error:
            try:
                import traceback

                traceback.print_exc()
            except Exception:
                pass
            _put_latest(results, ("error", str(error)))
            if capture is not None:
                try:
                    capture.close()
                except Exception:
                    pass
                capture = None
            force = False
            time.sleep(0.2)
            continue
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
