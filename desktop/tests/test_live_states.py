import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["CARDWATCH_DATA_DIR"] = tempfile.mkdtemp(prefix="cardwatch-live-")

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtWidgets import QApplication

from cardwatch.cards import CardIndex, CatalogCard
from cardwatch.collection_store import add_card, export_csv, list_cards, set_quantity, totals
from cardwatch.hotkeys import parse_hotkey, registration_plan
from cardwatch.identify import Candidate, FrameMatch, WatchSession
from cardwatch.panel import PricePanel
from cardwatch.slab import parse_slab


def card(card_id: str, name: str, price: float = 0) -> CatalogCard:
    prices = {"holofoil": {"market": price}} if price else {}
    return CatalogCard(
        id=card_id,
        name=name,
        set_name="Neo Destiny",
        set_id="neo4",
        number="113",
        printed_total="105",
        rarity="Rare",
        set_year=2002,
        image_small="",
        image_large="",
        prices=prices,
        price_source="pokemontcg.io" if price else "",
    )


class LiveStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_no_card_clears_the_previous_price(self):
        panel = PricePanel()
        panel.show_card(card("neo4-113", "Shining Tyranitar", 345), [], FrameMatch("uncertain", 0.05, None))
        panel.headline_amount.setText("$345.00 USD")
        panel.update_live(FrameMatch("no_card", 0.0, None))
        self.assertIsNone(panel.card)
        self.assertFalse(panel.headline_amount.isVisible())
        self.assertIn("No card", panel.name.text())
        self.assertEqual(panel.lock_label.text(), "Live")

    def test_weak_candidates_stay_visible_without_a_price(self):
        panel = PricePanel()
        strong = card("neo4-113", "Shining Tyranitar", 10)
        noise = card("swsh-1", "Kricketune V")
        match = FrameMatch(
            "uncertain",
            0.38,
            Candidate(strong, 0.37),
            [Candidate(strong, 0.37), Candidate(noise, 0.50)],
        )
        panel.update_live(match)
        labels = [panel.alts.item(row).text() for row in range(panel.alts.count())]
        self.assertTrue(any("Tyranitar" in label for label in labels))
        self.assertTrue(any("Kricketune" in label for label in labels))
        self.assertEqual(panel.card.id, "neo4-113")
        self.assertFalse(panel.headline_amount.isHidden())
        self.assertIn("10.00", panel.headline_amount.text())
        self.assertIn("Best guess", panel.banner.text())

    def test_search_finds_lvx_and_pins(self):
        darkrai = card("dp-1", "Darkrai LV.X")
        panel = PricePanel()
        panel.bind_index(CardIndex.from_images([])) if False else None
        index = CardIndex([darkrai], [_features()])
        panel.bind_index(index)
        panel.candidate_panel.show()
        panel.search.setText("darkrai lv x")
        deadline = __import__("time").time() + 2
        while panel.alts.count() == 0 and __import__("time").time() < deadline:
            self.app.processEvents()
            __import__("time").sleep(0.02)
        self.assertTrue(panel.back_live.isVisible())
        self.assertIn("Darkrai", panel.alts.item(0).text())
        panel.pick_ranked(1)
        self.assertEqual(panel.card.id, "dp-1")
        self.assertTrue(panel.manual_locked)
        panel._back_to_live()
        self.assertFalse(panel._searching)

    def test_unlock_clears_a_pin(self):
        panel = PricePanel()
        panel.show_card(card("neo4-113", "Shining Tyranitar", 345), [], None)
        panel.set_manual_lock(True)
        panel.go_live()
        self.assertIsNone(panel.card)
        self.assertFalse(panel.manual_locked)
        self.assertEqual(panel.lock_label.text(), "Live")
        self.assertFalse(panel.unlock_button.isEnabled())

    def test_auto_lock_releases_when_the_card_leaves(self):
        session = WatchSession()
        held = card("neo4-113", "Shining Tyranitar")
        other = card("xy-1", "Sandslash")
        session.consider(
            FrameMatch("uncertain", 0.5, Candidate(held, 0.2), [Candidate(held, 0.2), Candidate(other, 0.3)], detection=_box()),
            sharpness=120,
        )
        session.leader_since -= 2
        session.consider(
            FrameMatch("uncertain", 0.5, Candidate(held, 0.2), [Candidate(held, 0.2), Candidate(other, 0.3)], detection=_box()),
            sharpness=120,
        )
        self.assertEqual(session.locked_id, "neo4-113")
        match, _event = session.consider(FrameMatch("no_card", 0.0, None), sharpness=80)
        self.assertIsNotNone(match.best)
        self.assertEqual(match.best.card.id, "neo4-113")
        session.held_at -= 6
        match, _event = session.consider(FrameMatch("no_card", 0.0, None), sharpness=80)
        self.assertIsNone(match.best)
        self.assertIsNone(session.locked_id)

    def test_slab_label_and_hotkey_fallback(self):
        slab = parse_slab(
            "Steelix / Pokemon (2000) Japanese / Trainers Magazine Promo / Volume 5 - Holo / MINT 9 CGC"
        )
        self.assertIsNotNone(slab)
        self.assertEqual(slab.name, "Steelix")
        self.assertEqual(slab.language, "ja")
        self.assertEqual(slab.grade, "9")
        self.assertIn("not in catalog", slab.summary)
        parsed = parse_hotkey("Ctrl+Shift+F10")
        self.assertIsNotNone(parsed)
        plan = registration_plan({"scan": "F8", "watch": "F9", "unlock": "F10"})
        self.assertEqual(plan[2][4], "Ctrl+Shift+F10")

    def test_local_collection_totals_and_csv(self):
        added, message = add_card(card("neo4-113", "Shining Tyranitar", 10), "holo", "Raw")
        self.assertIn("this PC", message)
        add_card(card("neo4-113", "Shining Tyranitar", 10), "holo", "Raw")
        rows = list_cards("tyranitar")
        self.assertEqual(len(rows), 1)
        self.assertEqual(int(rows[0]["quantity"]), 2)
        usd, _cad = totals(rows, None)
        self.assertEqual(usd, 20)
        path = str(Path(os.environ["CARDWATCH_DATA_DIR"]) / "out.csv")
        export_csv(path, rows)
        self.assertIn("Shining Tyranitar", Path(path).read_text(encoding="utf-8"))
        set_quantity(added, 0)
        self.assertEqual(list_cards(), [])


def _features():
    from cardwatch.features import compute_features
    import numpy as np

    image = np.zeros((120, 86, 3), np.uint8)
    image[:] = (20, 40, 80)
    return compute_features(image)


def _box():
    import numpy as np
    from cardwatch.detect import Detection

    return Detection(np.zeros((8, 8, 3), np.uint8), np.array([[0, 0], [10, 0], [10, 20], [0, 20]], np.float32), 1.0)


if __name__ == "__main__":
    unittest.main()
