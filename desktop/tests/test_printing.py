"""Exact printing: collector number, artwork re-rank, and saved crops."""

import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["CARDWATCH_DATA_DIR"] = tempfile.mkdtemp(prefix="cardwatch-print-")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cv2

from cardwatch.artwork import artwork_score, rerank_by_artwork
from cardwatch.captures import captures_dir, save_scan_crop
from cardwatch.cards import CatalogCard
from cardwatch.features import decode_image
from cardwatch.http_util import get_bytes
from cardwatch.identify import Candidate
from cardwatch.ocr import read_number_strip


def _art(set_id: str, number: str):
    image = decode_image(
        get_bytes(
            f"https://images.pokemontcg.io/{set_id}/{number}_hires.png",
            headers={"Accept": "image/*"},
            timeout=30,
            attempts=3,
        )
    )
    if image is None:
        raise RuntimeError(set_id)
    return image


class PrintingTests(unittest.TestCase):
    def test_clean_tauros_number_reads(self):
        art = _art("ex6", "16")
        strip = read_number_strip(art)
        self.assertEqual(strip.number, "16")
        self.assertEqual(strip.total, "112")

    def test_artwork_prefers_the_matching_tauros_printing(self):
        warp = cv2.imread(str(Path(__file__).resolve().parent / "fixtures" / "tauros_office_region.png"))
        right = _art("ex6", "16")
        wrong = _art("base2", "47")
        self.assertGreater(artwork_score(warp, right), artwork_score(warp, wrong))
        cards = [
            CatalogCard("base2-47", "Tauros", "Jungle", "base2", "47", "64", "", 1999, "", "https://images.pokemontcg.io/base2/47_hires.png"),
            CatalogCard("ex6-16", "Tauros", "FireRed & LeafGreen", "ex6", "16", "112", "", 2004, "", "https://images.pokemontcg.io/ex6/16_hires.png"),
        ]
        ranked = rerank_by_artwork(warp, [Candidate(cards[0], 0.2), Candidate(cards[1], 0.3)])
        self.assertEqual(ranked[0].card.id, "ex6-16")
        print(f"artwork top {ranked[0].card.id} score-distance {ranked[0].distance:.3f}")

    def test_capture_roll_keeps_the_crop_and_result(self):
        frame = cv2.imread(str(Path(__file__).resolve().parent / "fixtures" / "tauros_office_region.png"))
        path = save_scan_crop(frame, frame, {"card_id": "ex6-16", "ocr_name": "Tauros"})
        self.assertIsNotNone(path)
        self.assertTrue(path.is_file())
        self.assertTrue(path.with_suffix(".json").is_file())
        self.assertTrue(str(captures_dir()).endswith("captures"))
