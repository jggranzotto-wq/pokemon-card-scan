"""Replay the 1.5.0 scan lines that left a correct name read unpriced."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.cards import CatalogCard
from cardwatch.detect import Detection, quad_fits_card
from cardwatch.identify import Candidate, FrameMatch, WatchSession, confirm_named_match, names_agree
from cardwatch.panel import _worth_showing


def card(card_id: str, name: str) -> CatalogCard:
    return CatalogCard(
        id=card_id,
        name=name,
        set_name=card_id.split("-")[0],
        set_id=card_id.split("-")[0],
        number=card_id.split("-")[1],
        printed_total="",
        rarity="",
        set_year=2000,
        image_small="",
        image_large="",
    )


def detection() -> Detection:
    polygon = np.array([[10, 10], [90, 12], [88, 140], [8, 138]], np.float32)
    return Detection(warp=np.zeros((40, 28, 3), np.uint8), polygon=polygon, score=1.0)


class LogReplayTests(unittest.TestCase):
    def test_dark_golbat_name_match_is_priced(self):
        golbat = card("base5-24", "Dark Golbat")
        other = card("ex7-34", "Dark Golbat")
        third = card("base5-7", "Dark Golbat")
        match = FrameMatch(
            status="uncertain",
            confidence=0.35,
            best=Candidate(golbat, 0.218),
            alternatives=[
                Candidate(golbat, 0.218),
                Candidate(other, 0.219),
                Candidate(third, 0.244),
            ],
            ocr_name="Dark Golbat",
            detection=detection(),
        )
        confirmed = confirm_named_match(match)
        self.assertEqual(confirmed.status, "matched")
        self.assertGreaterEqual(confirmed.confidence, 0.64)
        short = confirm_named_match(
            FrameMatch(
                "uncertain",
                0.35,
                Candidate(card("xy3-72", "Sylveon"), 0.22),
                [Candidate(card("xy3-72", "Sylveon"), 0.22)],
                ocr_name="Sylveon",
                detection=detection(),
            ),
            ["Sylveon", "Sylveon ex"],
        )
        self.assertEqual(short.status, "uncertain")
        self.assertTrue(_worth_showing(short))
        self.assertEqual(confirmed.best.card.id, "base5-24")
        self.assertEqual([item.card.id for item in confirmed.alternatives], ["base5-24", "ex7-34", "base5-7"])
        self.assertTrue(_worth_showing(confirmed))
        self.assertEqual(confirmed.status, "matched")

        session = WatchSession()
        shown, _event = session.consider(confirmed, sharpness=668)
        self.assertEqual(shown.status, "matched")
        self.assertEqual(shown.best.card.id, "base5-24")
        self.assertNotEqual(shown.alternatives[0].distance, 0.0)
        self.assertTrue(all(item.distance > 0.0 for item in shown.alternatives[:3]))
        blank, _event = session.consider(FrameMatch("no_card", 0.0, None), sharpness=200)
        self.assertEqual(blank.best.card.id, "base5-24")
        self.assertEqual(blank.status, "matched")

    def test_venomoth_name_match_is_priced(self):
        venomoth = card("base2-13", "Venomoth")
        match = confirm_named_match(
            FrameMatch(
                "uncertain",
                0.35,
                Candidate(venomoth, 0.23),
                [Candidate(venomoth, 0.23)],
                ocr_name="Venomoth",
                detection=detection(),
            )
        )
        self.assertEqual(match.status, "matched")
        self.assertTrue(_worth_showing(match))

    def test_dark_prefix_is_not_plain_golbat(self):
        self.assertTrue(names_agree("Dark Golbat", "Dark Golbat"))
        self.assertTrue(names_agree("Dark Golbatt", "Dark Golbat"))
        self.assertFalse(names_agree("Dark Golbat", "Golbat"))
        self.assertFalse(names_agree("Golbat", "Dark Golbat"))
        self.assertFalse(names_agree("Light Jolteon", "Jolteon"))

    def test_full_region_quad_is_rejected(self):
        frame_w, frame_h = 400, 560
        full = np.array([[0, 0], [frame_w - 1, 0], [frame_w - 1, frame_h - 1], [0, frame_h - 1]], np.float32)
        self.assertFalse(quad_fits_card(full, frame_w, frame_h))
        # aspect 0.808, area 0.995 from the user's log
        wide = np.array([[0, 0], [323, 0], [323, 400], [0, 400]], np.float32)
        self.assertFalse(quad_fits_card(wide, 324, 402))
        card_quad = np.array([[40, 20], [40 + 143, 20], [40 + 143, 20 + 200], [40, 20 + 200]], np.float32)
        self.assertTrue(quad_fits_card(card_quad, 400, 560))
        slab = np.array([[10, 10], [10 + 140, 10], [10 + 140, 10 + 100], [10, 10 + 100]], np.float32)
        self.assertTrue(quad_fits_card(slab, 400, 300))
