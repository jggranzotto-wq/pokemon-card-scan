"""Offline check used by --self-check and the Windows build."""

from __future__ import annotations

import numpy as np
import cv2

from .cards import CardIndex, CatalogCard
from .features import compute_features
from .identify import identify_frame
from .simulate import simulate_stream


def _card(seed: int, name: str) -> np.ndarray:
    rng = np.random.default_rng(seed)
    image = np.zeros((560, 400, 3), dtype=np.uint8)
    image[:, :] = (230, 220, 200)
    art = rng.integers(0, 255, (300, 320, 3), dtype=np.uint8)
    art = cv2.GaussianBlur(art, (0, 0), 9)
    cv2.circle(art, (60 + (seed * 17) % 180, 80 + (seed * 11) % 120), 36 + seed % 20, (int(seed * 40) % 255, 60, 220), -1)
    cv2.rectangle(art, (20, 160), (80 + seed % 90, 250), (20, int(seed * 15) % 255, 80), -1)
    image[70:370, 40:360] = art
    cv2.putText(image, name, (24, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (20, 20, 20), 2, cv2.LINE_AA)
    cv2.putText(image, f"{seed}/100", (250, 530), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (20, 20, 20), 2, cv2.LINE_AA)
    cv2.rectangle(image, (8, 8), (391, 551), (40, 40, 40), 4)
    return image


def run_self_check() -> int:
    images = [_card(seed, f"Card{seed}") for seed in range(1, 9)]
    cards = [
        CatalogCard(
            id=f"demo-{seed}",
            name=f"Card{seed}",
            set_name="Demo",
            set_id="demo",
            number=str(seed),
            printed_total="100",
            rarity="Rare Holo" if seed % 2 == 0 else "Common",
            set_year=2024,
            image_small="",
            image_large="",
            prices={"holofoil": {"market": 10.0 + seed}} if seed % 2 == 0 else {"normal": {"market": 1.5}},
            price_updated="2026-01-01",
            price_source="pokemontcg.io",
        )
        for seed in range(1, 9)
    ]
    index = CardIndex.from_images(list(zip(cards, images)))
    clean = compute_features(images[0])
    distance = index.distances(clean)[0]
    if distance > 0.02:
        print(f"self-check failed: identical art distance {distance:.3f}")
        return 1
    correct = 0
    wrong_locks = 0
    trials = 0
    for seed, image in enumerate(images, start=1):
        for severity in ("mild", "hard"):
            rng = np.random.default_rng(1000 + seed * 10 + (0 if severity == "mild" else 1))
            frame = simulate_stream(image, rng, severity)
            match = identify_frame(frame, index, ocr=False)
            trials += 1
            if match.status == "matched" and match.best and match.best.card.id != f"demo-{seed}":
                wrong_locks += 1
            if match.best and match.best.card.id == f"demo-{seed}":
                correct += 1
    blank_locks = 0
    for n in range(8):
        rng = np.random.default_rng(5000 + n)
        frame = rng.integers(0, 40, (720, 1280, 3), dtype=np.uint8)
        match = identify_frame(frame, index, ocr=False)
        if match.status == "matched":
            blank_locks += 1
    print(f"top1 {correct}/{trials} wrong_locks {wrong_locks} blank_locks {blank_locks}")
    if wrong_locks or blank_locks or correct < trials * 0.75:
        print("self-check failed")
        return 1
    print("self-check ok")
    return 0
