"""The JasonOffice region capture of EX FireRed & LeafGreen Tauros."""

import sys
import unittest
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.cards import CatalogCard, CardIndex
from cardwatch.detect import detect_candidates, quad_stats
from cardwatch.features import compute_features, decode_image
from cardwatch.http_util import get_bytes
from cardwatch.identify import identify_frame

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "tauros_office_region.png"


def _card(card_id: str, name: str, set_name: str, number: str, total: str) -> CatalogCard:
    set_id = card_id.split("-")[0]
    return CatalogCard(card_id, name, set_name, set_id, number, total, "", 2004, "", "")


class TaurosOfficeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frame = cv2.imread(str(FIXTURE))
        if cls.frame is None:
            raise RuntimeError(str(FIXTURE))
        tauros = decode_image(
            get_bytes(
                "https://images.pokemontcg.io/ex6/16_hires.png",
                headers={"Accept": "image/*"},
                timeout=30,
                attempts=3,
            )
        )
        if tauros is None:
            raise RuntimeError("ex6-16 art")
        cards = [
            _card("ex6-16", "Tauros", "FireRed & LeafGreen", "16", "112"),
            _card("swsh8-204", "Other", "Fusion Strike", "204", "264"),
            _card("swsh1-146", "Other Two", "Sword & Shield", "146", "202"),
            _card("sm12-170", "Other Three", "Cosmic Eclipse", "170", "236"),
        ]
        images = [tauros, cls.frame, cv2.flip(cls.frame, 1), cv2.rotate(cls.frame, cv2.ROTATE_180)]
        cls.index = CardIndex(cards, [compute_features(image) for image in images])

    def test_outer_card_and_tauros_name(self):
        detections = detect_candidates(self.frame)
        self.assertTrue(detections)
        stats = quad_stats(detections[0], self.frame)
        self.assertIn("quad=True", stats)
        area = float(stats.split("area=")[1])
        self.assertGreaterEqual(area, 0.30)
        match = identify_frame(self.frame, self.index, ocr=True)
        self.assertEqual(match.ocr_name, "Tauros")
        self.assertIsNotNone(match.best)
        self.assertEqual(match.best.card.id, "ex6-16")
        self.assertEqual(match.best.card.name, "Tauros")
        print(
            f"tauros {match.status} {match.best.card.id} ocr={match.ocr_name!r} "
            f"crop={match.ocr_crop} {stats} dist={match.best.distance:.3f}"
        )
