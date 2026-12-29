"""Camera-like frames of real catalog art, including the Sylveon the app missed.

The user's screenshot was a sleeved Sylveon (Safeguard, Magical Shot, 120 HP,
040/131 Prismatic Evolutions) that stayed on the previous card, Warp Energy.
The pixels of that grab were not stored, so this rebuilds the same situation:
official art, sleeve, thumb, shelf clutter, glare, and JPEG.
"""

import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.cards import CardIndex, CatalogCard
from cardwatch.features import decode_image
from cardwatch.http_util import get_bytes
from cardwatch.identify import identify_frame, rank_by_name
from cardwatch.ocr import OcrRead

SAMPLES = [
    ("sv8pt5-40", "Sylveon", "Prismatic Evolutions", "sv8pt5", "40", "131", "https://assets.tcgdex.net/en/sv/sv08.5/040/high.webp"),
    ("sv8pt5-41", "Sylveon ex", "Prismatic Evolutions", "sv8pt5", "41", "131", "https://assets.tcgdex.net/en/sv/sv08.5/041/high.webp"),
    ("swsh10pt5-35", "Sylveon", "Pokémon GO", "swsh10pt5", "35", "78", "https://assets.tcgdex.net/en/swsh/swsh10.5/035/high.webp"),
    ("xy3-72", "Sylveon", "Furious Fists", "xy3", "72", "111", "https://assets.tcgdex.net/en/xy/xy3/72/high.webp"),
    ("ex10-100", "Warp Energy", "Unseen Forces", "ex10", "100", "115", "https://assets.tcgdex.net/en/ex/ex10/100/high.webp"),
    ("base1-4", "Charizard", "Base", "base1", "4", "102", "https://assets.tcgdex.net/en/base/base1/4/high.webp"),
    ("sv3pt5-199", "Charizard ex", "151", "sv3pt5", "199", "165", "https://assets.tcgdex.net/en/sv/sv03.5/199/high.webp"),
]


def _load(url: str) -> np.ndarray:
    image = decode_image(get_bytes(url, headers={"Accept": "image/*"}, timeout=30, attempts=3))
    if image is None:
        raise RuntimeError(url)
    return image


def handheld(card: np.ndarray, rng: np.random.Generator) -> np.ndarray:
    """Sleeve, thumb, shelf of other cards, glare, white balance, and stream JPEG."""
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    frame[:, :] = (35, 28, 26)
    for _ in range(18):
        x, y = int(rng.integers(0, 1100)), int(rng.integers(0, 600))
        w, h = int(rng.integers(70, 180)), int(rng.integers(100, 240))
        color = rng.integers(20, 220, size=3).tolist()
        cv2.rectangle(frame, (x, y), (min(1279, x + w), min(719, y + h)), color, -1)
    h, w = card.shape[:2]
    src = np.array([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]], np.float32)
    dst = np.array([[40, 30], [w - 55, 10], [w - 20, h - 25], [25, h - 15]], np.float32)
    warped = cv2.warpPerspective(card, cv2.getPerspectiveTransform(src, dst), (w, h))
    scale = 0.62
    resized = cv2.resize(warped, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    rh, rw = resized.shape[:2]
    x = 280
    y = 40
    # Clear sleeve, slightly larger than the card.
    pad = 18
    sleeve = frame[y - pad : y + rh + pad, x - pad : x + rw + pad].astype(np.float32)
    sleeve = sleeve * 0.82 + np.array([230, 230, 235]) * 0.18
    frame[y - pad : y + rh + pad, x - pad : x + rw + pad] = sleeve.astype(np.uint8)
    roi = frame[y : y + rh, x : x + rw]
    mask = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY) > 8
    roi[mask] = resized[mask]
    # Thumb.
    cv2.ellipse(frame, (x + rw - 30, y + rh - 40), (70, 48), 20, 0, 360, (90, 110, 170), -1)
    glare = frame.copy()
    cv2.ellipse(glare, (x + rw // 3, y + rh // 3), (90, 40), -25, 0, 360, (255, 255, 255), -1)
    frame = cv2.addWeighted(glare, 0.28, frame, 0.72, 0)
    warm = frame.astype(np.int16)
    warm[:, :, 2] = np.clip(warm[:, :, 2] + 18, 0, 255)
    warm[:, :, 0] = np.clip(warm[:, :, 0] - 8, 0, 255)
    frame = warm.astype(np.uint8)
    ok, encoded = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 48])
    return cv2.imdecode(encoded, cv2.IMREAD_COLOR) if ok else frame


class HandheldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        images = []
        cards = []
        for card_id, name, set_name, set_id, number, total, url in SAMPLES:
            image = _load(url)
            images.append(image)
            cards.append(
                CatalogCard(
                    id=card_id,
                    name=name,
                    set_name=set_name,
                    set_id=set_id,
                    number=number,
                    printed_total=total,
                    rarity="Rare",
                    set_year=2025,
                    image_small=url,
                    image_large=url,
                )
            )
        cls.images = images
        cls.index = CardIndex.from_images(list(zip(cards, images)))
        cls.sylveon = images[0]

    def test_number_and_set_resolve_prismatic_sylveon(self):
        from cardwatch.features import compute_features

        features = compute_features(self.sylveon)
        read = OcrRead("040/131 PRE", "40", "131", "Sylveon", True, set_code="PRE")
        match = rank_by_name(self.index, features, "Sylveon", read, None)
        self.assertIsNotNone(match.best)
        self.assertEqual(match.best.card.id, "sv8pt5-40")

    def test_sleeved_sylveon_is_not_warp_energy(self):
        frame = handheld(self.sylveon, np.random.default_rng(7))
        visual = identify_frame(frame, self.index, ocr=False)
        named = identify_frame(frame, self.index, ocr=True)
        visual_name = visual.best.card.name if visual.best else "(none)"
        self.assertIsNotNone(named.best)
        self.assertEqual(named.best.card.name, "Sylveon")
        self.assertNotEqual(named.best.card.name, "Warp Energy")
        if named.status == "matched":
            self.assertEqual(named.best.card.name, "Sylveon")
        # The printing in the photo is 40/131. Accept that id when the number is read.
        if named.ocr_number == "40" and named.ocr_name == "Sylveon":
            self.assertEqual(named.best.card.id, "sv8pt5-40")
        print(
            f"visual-only {visual.status} {visual_name} {visual.confidence:.2f}; "
            f"with-ocr {named.status} {named.best.card.id} {named.best.card.name} "
            f"ocr={named.ocr_name!r}/{named.ocr_number} conf={named.confidence:.2f}"
        )

    def test_handheld_set_does_not_lock_the_wrong_card(self):
        wrong_locks = 0
        top1 = 0
        trials = 0
        for index, image in enumerate(self.images):
            expected = SAMPLES[index][1]
            frame = handheld(image, np.random.default_rng(20 + index))
            match = identify_frame(frame, self.index, ocr=True)
            trials += 1
            got = match.best.card.name if match.best else ""
            if got == expected:
                top1 += 1
            if match.status == "matched" and got != expected:
                wrong_locks += 1
            print(f"handheld {expected:16} -> {match.status:10} {got:16} {match.confidence:.2f}")
        self.assertEqual(wrong_locks, 0)
        self.assertGreaterEqual(top1, 4)


if __name__ == "__main__":
    unittest.main()
