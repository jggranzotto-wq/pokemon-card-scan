"""Typing in search must not stall the Qt event loop."""

import os
import sys
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["CARDWATCH_DATA_DIR"] = __import__("tempfile").mkdtemp(prefix="cardwatch-stall-")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from PySide6.QtWidgets import QApplication

from cardwatch.cards import CardIndex, CatalogCard
from cardwatch.features import compute_features
from cardwatch.panel import PricePanel


def _card(card_id: str, name: str, year: int) -> CatalogCard:
    return CatalogCard(card_id, name, "Test", card_id.split("-")[0], "1", "100", "", year, "", "")


class UiStallTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_fast_typing_does_not_stall_the_event_loop(self):
        cards = []
        for index in range(4000):
            name = "Steenee" if index % 17 == 0 else ("Tauros" if index % 19 == 0 else f"Filler{index}")
            cards.append(_card(f"t-{index}", name, 2000 + (index % 20)))
        blank = np.zeros((16, 12, 3), np.uint8)
        from cardwatch.thumbs import remember
        import cv2

        ok, encoded = cv2.imencode(".png", np.full((88, 64, 3), 180, np.uint8))
        self.assertTrue(ok)
        for card in cards:
            remember(card.id, encoded.tobytes())
        panel = PricePanel()
        panel.bind_index(CardIndex(cards, [compute_features(blank) for _ in cards]))
        panel.candidate_panel.show()
        gaps = []
        last = time.perf_counter()
        typed = ""
        for word in ("steenee", "tauros"):
            typed = ""
            for char in word:
                typed += char
                panel.search.setText(typed)
                # A scan result arriving while the user types must not freeze typing.
                panel.update_live(__import__("cardwatch.identify", fromlist=["FrameMatch"]).FrameMatch("no_card", 0.0, None))
                now = time.perf_counter()
                self.app.processEvents()
                gaps.append(time.perf_counter() - last)
                last = time.perf_counter()
                time.sleep(0.01)
        deadline = time.perf_counter() + 1.5
        while time.perf_counter() < deadline:
            self.app.processEvents()
            gaps.append(time.perf_counter() - last)
            last = time.perf_counter()
            time.sleep(0.01)
        self.assertLess(max(gaps), 0.200)
        self.assertGreater(panel.alts.count(), 0)
