"""Recognition accuracy on stream-like frames of real catalog art.

Downloads a few complete sets (so lookalikes and reprints are in the index),
then tilts, scales, glares, blurs, and JPEG-compresses each sample the way a
live auction frame does. Writes desktop/eval-report.json.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cardwatch.catalog import sync_catalog
from cardwatch.cards import load_index
from cardwatch.features import decode_image
from cardwatch.http_util import get_bytes
from cardwatch.identify import WatchSession, identify_frame
from cardwatch.simulate import simulate_stream

import numpy as np

# base2 is Jungle. base4 is Base Set 2, the Charizard reprint of base1-4.
SET_IDS = ["base1", "base2", "base4", "sv3pt5", "sv1"]
CACHE = ROOT / ".cache"
DB = CACHE / "eval-catalog.sqlite"


def main() -> int:
    CACHE.mkdir(parents=True, exist_ok=True)
    print("syncing", ", ".join(SET_IDS), flush=True)
    stats = sync_catalog(str(DB), set_ids=SET_IDS, workers=12, progress=lambda d, t, m: print(f"  {m}", flush=True))
    print("sync", stats, flush=True)
    index = load_index(str(DB))
    print("index", len(index), flush=True)
    if len(index) < 100:
        print("not enough cards to evaluate")
        return 1

    wanted_names = {"Charizard", "Charizard ex", "Pikachu", "Mew", "Blastoise", "Venusaur", "Mewtwo"}
    sample = []
    seen = set()
    for card in index.cards:
        if card.name in wanted_names or (len(sample) < 28 and hash(card.id) % 17 == 0):
            if card.id not in seen:
                sample.append(card)
                seen.add(card.id)
        if len(sample) >= 32:
            break
    if not any(card.id == "base1-4" for card in sample):
        for card in index.cards:
            if card.id == "base1-4":
                sample.append(card)
    if not any(card.id == "base4-4" for card in sample):
        for card in index.cards:
            if card.id == "base4-4":
                sample.append(card)

    images = {}
    for card in sample:
        url = card.image_small or card.image_large
        blob = get_bytes(url, headers={"Accept": "image/*"}, timeout=30, attempts=3)
        image = decode_image(blob)
        if image is not None:
            images[card.id] = image
    print("sample images", len(images), flush=True)

    rows = []
    top1 = 0
    locked_right = 0
    locked_wrong = 0
    uncertain_right = 0
    trials = 0
    for card_id, image in images.items():
        for severity in ("mild", "hard"):
            rng = np.random.default_rng(abs(hash((card_id, severity))) % (2**32))
            frame = simulate_stream(image, rng, severity)
            match = identify_frame(frame, index, ocr=True)
            trials += 1
            guess = match.best.card.id if match.best else ""
            hit = guess == card_id
            if hit:
                top1 += 1
            if match.status == "matched":
                if hit:
                    locked_right += 1
                else:
                    locked_wrong += 1
            elif hit:
                uncertain_right += 1
            alts = [item.card.id for item in match.alternatives[:3]]
            rows.append(
                {
                    "id": card_id,
                    "severity": severity,
                    "status": match.status,
                    "guess": guess,
                    "confidence": round(match.confidence, 3),
                    "distance": None if match.best is None else round(match.best.distance, 4),
                    "margin": round(match.margin, 4),
                    "top3": alts,
                    "hit": hit,
                    "ocr": match.ocr_number,
                }
            )
            mark = "ok" if hit else "MISS"
            print(f"{mark} {severity:4} {card_id:16} {match.status:10} {guess:16} {match.confidence:.2f}", flush=True)

    blank_locks = 0
    for n in range(10):
        rng = np.random.default_rng(9000 + n)
        frame = rng.integers(0, 50, (720, 1280, 3), dtype=np.uint8)
        match = identify_frame(frame, index, ocr=False)
        if match.status == "matched":
            blank_locks += 1

    session_locks = 0
    session_trials = 0
    session = WatchSession()
    for card_id, image in list(images.items())[:8]:
        session.reset()
        locked = False
        for n in range(4):
            rng = np.random.default_rng(abs(hash((card_id, "session", n))) % (2**32))
            frame = simulate_stream(image, rng, "mild")
            _match, event = session.push(frame, index, ocr=False)
            if event == "new_lock" and session.locked_id == card_id:
                locked = True
        session_trials += 1
        session_locks += int(locked)

    report = {
        "sets": SET_IDS,
        "catalog_cards": len(index),
        "trials": trials,
        "top1": top1,
        "top1_rate": round(top1 / trials, 3) if trials else 0,
        "locked_right": locked_right,
        "locked_wrong": locked_wrong,
        "uncertain_but_top1": uncertain_right,
        "blank_auto_locks": blank_locks,
        "session_locks": session_locks,
        "session_trials": session_trials,
        "rows": rows,
    }
    out = ROOT / "eval-report.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "rows"}, indent=2))
    print("wrote", out)
    return 0 if locked_wrong == 0 and blank_locks == 0 and top1 / trials >= 0.7 else 1


if __name__ == "__main__":
    sys.exit(main())
