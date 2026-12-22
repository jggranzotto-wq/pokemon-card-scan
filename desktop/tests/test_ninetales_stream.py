"""A small portrait stream grab of Base Set Ninetales, fingers on the sides."""

import sys
import unittest
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.cards import CatalogCard, CardIndex
from cardwatch.features import compute_features, decode_image
from cardwatch.http_util import get_bytes
from cardwatch.identify import WatchSession, identify_frame
from cardwatch.ocr import catalog_name_in_text

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "ninetales_base_stream.png"


class NinetalesStreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frame = cv2.imread(str(FIXTURE))
        if cls.frame is None:
            raise RuntimeError(str(FIXTURE))
        art = decode_image(
            get_bytes(
                "https://images.pokemontcg.io/base1/12_hires.png",
                headers={"Accept": "image/*"},
                timeout=30,
                attempts=3,
            )
        )
        if art is None:
            raise RuntimeError("base1-12 art")
        other = cv2.convertScaleAbs(cv2.flip(art, 1), alpha=0.85, beta=15)
        charizard = cv2.imread(str(Path(__file__).resolve().parent / "fixtures" / "ninetales_base_stream.png"))
        cards = [
            CatalogCard("base1-12", "Ninetales", "Base", "base1", "12", "102", "Rare Holo", 1999, "", ""),
            CatalogCard("base4-12", "Ninetales", "Base Set 2", "base4", "12", "130", "Rare Holo", 2000, "", ""),
            CatalogCard("base1-4", "Charizard", "Base", "base1", "4", "102", "Rare Holo", 1999, "", ""),
        ]
        cls.index = CardIndex(
            cards,
            [compute_features(art), compute_features(other), compute_features(charizard)],
        )

    def test_glued_ocr_still_finds_ninetales(self):
        self.assertEqual(
            catalog_name_in_text("SvecdgNinetales 80 HP", ["Ninetales", "Vulpix", "Charizard"]),
            "Ninetales",
        )

    def test_stream_grab_resolves_base_ninetales(self):
        match = identify_frame(self.frame, self.index, ocr=True)
        self.assertIsNotNone(match.best)
        self.assertEqual(match.ocr_name, "Ninetales")
        self.assertEqual(match.best.card.id, "base1-12")
        self.assertEqual(match.status, "matched")
        session = WatchSession()
        stable, _event = session.push(self.frame, self.index, ocr=True, force=True)
        self.assertEqual(stable.best.card.id, "base1-12")
        self.assertEqual(stable.status, "matched")
        print(
            f"ninetales {match.status} {match.best.card.id} dist={match.best.distance:.3f} "
            f"conf={match.confidence:.2f} session={stable.status}"
        )


if __name__ == "__main__":
    unittest.main()
