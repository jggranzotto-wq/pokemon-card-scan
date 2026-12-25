"""The vote window must keep a real detection, not a margin float."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.cards import CatalogCard
from cardwatch.detect import Detection, draw_detection
from cardwatch.identify import Candidate, FrameMatch, WatchSession


class VoteDetectionTests(unittest.TestCase):
    def test_second_vote_frame_can_be_drawn(self):
        card = CatalogCard("base5-24", "Dark Golbat", "Team Rocket", "base5", "24", "82", "", 2000, "", "")
        polygon = np.array([[4, 4], [36, 4], [36, 48], [4, 48]], np.float32)
        detection = Detection(warp=np.zeros((48, 36, 3), np.uint8), polygon=polygon, score=1.0)
        match = FrameMatch(
            status="matched",
            confidence=0.72,
            best=Candidate(card, 0.22),
            alternatives=[Candidate(card, 0.22)],
            ocr_name="Dark Golbat",
            detection=detection,
            margin=0.11,
        )
        session = WatchSession()
        session.consider(match, sharpness=200)
        shown, _event = session.consider(match, sharpness=200)
        self.assertIsNotNone(shown.detection)
        self.assertTrue(hasattr(shown.detection, "polygon"))
        preview = draw_detection(np.zeros((60, 40, 3), np.uint8), shown.detection)
        self.assertEqual(preview.shape[0], 60)
