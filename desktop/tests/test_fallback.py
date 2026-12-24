"""Empty OCR still shows a visual best guess, and a clean name shows a printing."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.cards import CardIndex, CatalogCard
from cardwatch.features import compute_features
from cardwatch.identify import identify_frame, rank_by_name
from cardwatch.ocr import OcrRead


class FallbackTests(unittest.TestCase):
    def test_visual_miss_still_returns_a_best_guess(self):
        import cv2

        frame = cv2.imread(str(Path(__file__).resolve().parent / "fixtures" / "ninetales_base_stream.png"))
        self.assertIsNotNone(frame)
        other = np.zeros_like(frame)
        other[:] = (20, 20, 200)
        cards = [
            CatalogCard("a-1", "Genesect", "Set", "a", "1", "10", "", 2013, "", ""),
            CatalogCard("b-1", "Sneasel", "Set", "b", "1", "10", "", 2001, "", ""),
        ]
        index = CardIndex(cards, [compute_features(other), compute_features(cv2.flip(other, 1))])
        match = identify_frame(frame, index, ocr=False)
        self.assertIsNotNone(match.best)
        self.assertNotEqual(match.status, "no_card")

    def test_clean_name_shows_the_top_printing(self):
        image = np.zeros((80, 60, 3), np.uint8)
        cards = [
            CatalogCard("g-1", "Genesect", "Plasma", "g", "1", "100", "", 2013, "", ""),
            CatalogCard("g-2", "Genesect", "Other", "h", "2", "100", "", 2013, "", ""),
        ]
        index = CardIndex(cards, [compute_features(image), compute_features(image)])
        match = rank_by_name(index, compute_features(image), "Genesect", OcrRead("", "", "", "Genesect", True), None)
        self.assertIsNotNone(match.best)
        self.assertEqual(match.best.card.name, "Genesect")
        self.assertIn(match.status, {"matched", "uncertain"})

    def test_fast_watch_scan_stays_near_one_second(self):
        import time

        import cv2

        frame = cv2.imread(str(Path(__file__).resolve().parent / "fixtures" / "ninetales_base_stream.png"))
        self.assertIsNotNone(frame)
        cards = [
            CatalogCard("base1-12", "Ninetales", "Base", "base1", "12", "102", "", 1999, "", ""),
            CatalogCard("base1-4", "Charizard", "Base", "base1", "4", "102", "", 1999, "", ""),
        ]
        index = CardIndex(cards, [compute_features(frame), compute_features(cv2.flip(frame, 1))])
        started = time.perf_counter()
        match = identify_frame(frame, index, ocr=True, fast=True)
        elapsed = time.perf_counter() - started
        self.assertIsNotNone(match.best)
        self.assertLess(elapsed, 2.5, f"fast scan took {elapsed:.2f}s")
        print(f"fast ninetales {elapsed:.2f}s {match.status} {match.ocr_name!r} {match.best.card.name}")
