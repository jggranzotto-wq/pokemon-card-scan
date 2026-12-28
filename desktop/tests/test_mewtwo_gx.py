"""Holo Mewtwo-GX name read. The office upload was a pot, so this fixture is the card."""

import sys
import unittest
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.cards import CatalogCard, CardIndex
from cardwatch.features import compute_features, decode_image
from cardwatch.http_util import get_bytes
from cardwatch.identify import identify_frame
from cardwatch.ocr import catalog_name_in_text

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "mewtwo_gx_stream.png"


class MewtwoGxTests(unittest.TestCase):
    def test_gx_suffix_fuzzy_match(self):
        names = ["Mewtwo", "Mewtwo-GX", "Vanilluxe"]
        self.assertEqual(catalog_name_in_text("Mewtwor Gx 190", names), "Mewtwo-GX")
        self.assertEqual(catalog_name_in_text("Mewtwo GX", names), "Mewtwo-GX")

    def test_mewtwo_gx_is_in_the_top_three(self):
        frame = cv2.imread(str(FIXTURE))
        self.assertIsNotNone(frame)
        art = decode_image(
            get_bytes(
                "https://images.pokemontcg.io/sm35/78_hires.png",
                headers={"Accept": "image/*"},
                timeout=30,
                attempts=3,
            )
        )
        self.assertIsNotNone(art)
        cards = [
            CatalogCard("sm35-78", "Mewtwo-GX", "Shining Legends", "sm35", "78", "73", "Rare Holo", 2017, "", ""),
            CatalogCard("sm35-39", "Mewtwo-GX", "Shining Legends", "sm35", "39", "73", "", 2017, "", ""),
            CatalogCard("sv6-1", "Vanilluxe", "Twilight Masquerade", "sv6", "1", "167", "", 2024, "", ""),
        ]
        index = CardIndex(cards, [compute_features(art), compute_features(cv2.flip(art, 1)), compute_features(frame)])
        match = identify_frame(frame, index, ocr=True)
        top = [item.card.name for item in (match.alternatives or [])[:3]]
        self.assertIn("Mewtwo-GX", top)
        print(f"mewtwo ocr={match.ocr_name!r} crop={match.ocr_crop} top={top} status={match.status}")
