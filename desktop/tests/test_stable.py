import unittest

import numpy as np

from cardwatch.cards import CatalogCard
from cardwatch.detect import Detection
from cardwatch.identify import Candidate, FrameMatch, WatchSession
from cardwatch.ocr import parse_collector


def card(card_id: str, name: str, number: str, total: str, set_id: str) -> CatalogCard:
    return CatalogCard(
        id=card_id,
        name=name,
        set_name=set_id,
        set_id=set_id,
        number=number,
        printed_total=total,
        rarity="",
        set_year=2025,
        image_small="",
        image_large="",
    )


A = card("sv8pt5-40", "Sylveon", "40", "131", "sv8pt5")
B = card("xy3-72", "Sylveon", "72", "111", "xy3")
ENERGY = card("ex10-100", "Warp Energy", "100", "115", "ex10")


def detection(x: float) -> Detection:
    polygon = np.array([[x, 10], [x + 80, 12], [x + 78, 140], [x + 4, 138]], np.float32)
    return Detection(warp=np.zeros((20, 16, 3), np.uint8), polygon=polygon, score=1.0)


def frame(best: CatalogCard, other: CatalogCard, distance: float, name: str = "Sylveon", origin: float = 40) -> FrameMatch:
    return FrameMatch(
        status="uncertain",
        confidence=0.5,
        best=Candidate(best, distance),
        alternatives=[Candidate(best, distance), Candidate(other, distance + 0.15)],
        ocr_name=name,
        detection=detection(origin),
    )


class StableTests(unittest.TestCase):
    def test_collector_parse(self):
        self.assertEqual(parse_collector("040/131 PRE"), ("40", "131", "PRE"))
        self.assertEqual(parse_collector("SVP 123"), ("SVP123", "", "SVP"))
        self.assertEqual(parse_collector("SWSH045"), ("SWSH45", "", ""))
        self.assertEqual(parse_collector("no number"), ("", "", ""))
        self.assertEqual(parse_collector("9 / TARY"), ("", "", ""))
        self.assertEqual(parse_collector("112/113"), ("112", "113", ""))

    def test_highlight_stays_through_jitter_and_blur(self):
        session = WatchSession()
        shown = []
        sequence = [A, A, A, B, A, A, B, A, A, A]
        for index, best in enumerate(sequence):
            other = B if best is A else A
            match, _event = session.consider(frame(best, other, 0.22, origin=40 + (index % 3) * 8), sharpness=120)
            shown.append(match.best.card.id)
        blur, _event = session.consider(frame(B, A, 0.1), sharpness=8)
        shown.append(blur.best.card.id)
        changes = sum(left != right for left, right in zip(shown, shown[1:]))
        self.assertEqual(shown[0], "sv8pt5-40")
        self.assertEqual(changes, 0)
        self.assertTrue(all(card_id == "sv8pt5-40" for card_id in shown))

    def test_a_new_character_resets_the_highlight(self):
        session = WatchSession()
        session.consider(frame(A, B, 0.2), sharpness=120)
        match, _event = session.consider(
            FrameMatch(
                "uncertain",
                0.4,
                Candidate(ENERGY, 0.2),
                [Candidate(ENERGY, 0.2)],
                ocr_name="Warp Energy",
                detection=detection(40),
            ),
            sharpness=120,
        )
        self.assertEqual(match.best.card.id, "ex10-100")

    def test_identical_frames_keep_a_confident_match(self):
        session = WatchSession()
        shown = None
        for _ in range(3):
            first = frame(A, B, 0.18)
            first.status = "matched"
            first.confidence = 0.8
            shown, _event = session.consider(first, sharpness=140, force=True)
        again = frame(A, B, 0.18)
        again.status = "uncertain"
        again.confidence = 0.0
        again.ocr_name = ""
        held, _event = session.consider(again, sharpness=140, force=True)
        self.assertEqual(held.best.card.id, "sv8pt5-40")
        self.assertEqual(held.status, "matched")
        self.assertGreaterEqual(held.confidence, 0.72)
        self.assertEqual(shown.best.card.id, held.best.card.id)

    def test_a_far_jump_is_a_different_card(self):
        session = WatchSession()
        session.consider(frame(A, B, 0.2, origin=20), sharpness=120)
        match, _event = session.consider(frame(B, A, 0.2, origin=400), sharpness=120)
        self.assertEqual(match.best.card.id, "xy3-72")


if __name__ == "__main__":
    unittest.main()
