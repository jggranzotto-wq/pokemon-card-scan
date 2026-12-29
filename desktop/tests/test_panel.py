import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication

from cardwatch.cards import CatalogCard
from cardwatch.identify import FrameMatch
from cardwatch.panel import PricePanel
from cardwatch.pricing import NO_GRADED, Quote


def sample(prices, rarity="Rare Holo") -> CatalogCard:
    return CatalogCard(
        id="sv1-1",
        name="Sprigatito",
        set_name="Scarlet & Violet",
        set_id="sv1",
        number="1",
        printed_total="198",
        rarity=rarity,
        set_year=2023,
        image_small="",
        image_large="",
        prices=prices,
        price_updated="2026-12-01",
        price_source="pokemontcg.io",
    )


class PanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_variant_and_grade_change_the_price(self):
        panel = PricePanel()
        card = sample({"holofoil": {"market": 40}, "reverseHolofoil": {"market": 8}})
        panel.show_card(card, [card], FrameMatch("matched", 0.9, None))
        panel.set_fx(1.25, "Frankfurter 2026-12-13, estimate")
        self.assertIn("40.00", panel.headline_amount.text())
        self.assertIn("50.00", panel.cad.text())

        panel.variant.setCurrentIndex(panel.variant.findData("reverse holo"))
        self.assertIn("8.00", panel.headline_amount.text())
        self.assertIn("Reverse", panel.headline_title.text())

        panel.grade.setCurrentText("PSA 10")
        self.assertEqual(panel.headline_amount.text(), NO_GRADED)
        self.assertIn("8.00", panel.raw_amount.text())

        panel.set_collectr(
            Quote("collectr", "ok", 120.0, "Collectr graded market · PSA 10", "Fetched today.", observed_at="2026-12-14")
        )
        self.assertIn("120.00", panel.headline_amount.text())
        self.assertIn("Collectr graded", panel.headline_title.text())

        panel.cad_toggle.setChecked(False)
        self.assertEqual(panel.cad.text(), "")

    def test_gemini_lock_shows_unlimited_then_first_edition(self):
        panel = PricePanel()
        panel.set_edition("unlimited")
        arbok = sample(
            {"1stEdition": {"market": 17.07}, "unlimited": {"market": 9.1}},
            rarity="Rare",
        )
        arbok.id = "gym2-25"
        arbok.name = "Koga's Arbok"
        panel.show_card(arbok, [arbok], FrameMatch("matched", 0.9, None))
        self.assertIn("9.10", panel.headline_amount.text())
        self.assertNotIn("17.07", panel.headline_amount.text())
        panel.variant.setCurrentIndex(panel.variant.findData("1st edition"))
        self.assertIn("17.07", panel.headline_amount.text())

        kingdra = sample({"normal": {"market": 1.25}, "reverseHolofoil": {"market": 4.5}}, rarity="Rare")
        kingdra.id = "ecard2-19"
        kingdra.name = "Kingdra"
        panel.set_edition("unlimited")
        panel.show_card(kingdra, [kingdra], FrameMatch("matched", 0.9, None))
        self.assertIn("1.25", panel.headline_amount.text())


if __name__ == "__main__":
    unittest.main()
