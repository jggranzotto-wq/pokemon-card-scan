"""Manual search reads the catalog by name, not the current scan."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.cards import CardIndex, CatalogCard
from cardwatch.features import compute_features


def card(card_id: str, name: str, set_name: str, number: str, total: str, year: int) -> CatalogCard:
    return CatalogCard(
        id=card_id,
        name=name,
        set_name=set_name,
        set_id=card_id.split("-")[0],
        number=number,
        printed_total=total,
        rarity="",
        set_year=year,
        image_small="",
        image_large="",
        prices={"normal": {"market": 1.5}},
    )


class SearchTests(unittest.TestCase):
    def setUp(self):
        self.cards = [
            card("base2-47", "Tauros", "Jungle", "47", "64", 1999),
            card("ex3-16", "Tauros", "Dragon", "16", "97", 2003),
            card("ex6-16", "Tauros", "FireRed & LeafGreen", "16", "112", 2004),
            card("neo2-65", "Blaine's Tauros", "Neo Discovery", "65", "75", 2001),
            card("sv1-1", "Sprigatito", "Scarlet & Violet", "1", "198", 2023),
        ]
        blank = np.zeros((32, 24, 3), np.uint8)
        self.index = CardIndex(self.cards, [compute_features(blank) for _ in self.cards])

    def test_tauros_returns_every_printing_exact_name_first(self):
        hits = self.index.search_text("tauros")
        names = [item.name for item in hits]
        self.assertEqual(names[:3], ["Tauros", "Tauros", "Tauros"])
        self.assertEqual({item.id for item in hits if item.name == "Tauros"}, {"base2-47", "ex3-16", "ex6-16"})
        self.assertEqual(hits[0].set_year, 2004)
        self.assertIn("Blaine's Tauros", names)
        self.assertLess(names.index("Tauros"), names.index("Blaine's Tauros"))
        self.assertNotIn("Sprigatito", names)

    def test_name_number_and_set_words(self):
        numbered = self.index.search_text("tauros 16/112")
        self.assertEqual([item.id for item in numbered], ["ex6-16"])
        dragon = self.index.search_text("tauros ex dragon")
        self.assertEqual([item.id for item in dragon], ["ex3-16"])
