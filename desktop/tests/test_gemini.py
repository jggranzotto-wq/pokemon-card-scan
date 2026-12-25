import os
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

os.environ["CARDWATCH_DATA_DIR"] = tempfile.mkdtemp(prefix="cardwatch-gemini-")

from cardwatch.cards import CardIndex, CatalogCard
from cardwatch.detect import Detection
from cardwatch.features import compute_features
from cardwatch.gemini import VisionRead, ai_match_status, parse_vision_json, read_card_vision, reset_gemini_state
from cardwatch.identify import Candidate, FrameMatch, apply_gemini_match, map_vision_card


def _card(card_id: str, name: str, number: str, total: str, set_name: str, language: str = "en") -> CatalogCard:
    return CatalogCard(
        id=card_id,
        name=name,
        set_name=set_name,
        set_id=card_id.split("-")[0],
        number=number,
        printed_total=total,
        rarity="",
        set_year=1999,
        image_small="",
        image_large="",
        language=language,
    )


def _index() -> CardIndex:
    cards = [
        _card("base1-4", "Charizard", "4", "102", "Base"),
        _card("base1-58", "Pikachu", "58", "102", "Base"),
        _card("ja-1", "リザードン", "4", "102", "Base", "ja"),
    ]
    images = [np.full((560, 400, 3), 40 + i * 30, np.uint8) for i in range(len(cards))]
    return CardIndex(cards, [compute_features(image) for image in images])


class GeminiTests(unittest.TestCase):
    def setUp(self):
        reset_gemini_state()
        os.environ.pop("GEMINI_API_KEY", None)

    def test_status_without_key(self):
        self.assertEqual(ai_match_status(), "AI match off (no key)")

    def test_parse_strict_json(self):
        parsed = parse_vision_json(
            '{"name":"Charizard","set_name":"Base","collector_number":"4/102","language":"en","edition_note":"holo"}'
        )
        self.assertEqual(parsed.name, "Charizard")
        self.assertEqual(parsed.collector_number, "4/102")
        self.assertEqual(parsed.language, "en")

    def test_map_name_set_and_number(self):
        card = map_vision_card(
            _index(),
            VisionRead("Charizard", "Base", "4/102", "en", "", True),
        )
        self.assertIsNotNone(card)
        self.assertEqual(card.id, "base1-4")

    def test_japanese_read_does_not_take_the_english_printing(self):
        card = map_vision_card(
            _index(),
            VisionRead("リザードン", "Base", "4/102", "ja", "", True),
        )
        self.assertIsNotNone(card)
        self.assertEqual(card.language, "ja")

    def test_agreement_locks_and_disagreement_lists_gemini_first(self):
        index = _index()
        warp = np.full((560, 400, 3), 80, np.uint8)
        detection = Detection(warp=warp, polygon=np.zeros((4, 2), np.float32), score=1.0)
        local = FrameMatch(
            "uncertain",
            0.4,
            Candidate(index.cards[1], 0.3),
            [Candidate(index.cards[1], 0.3), Candidate(index.cards[0], 0.4)],
            detection=detection,
        )
        vision = VisionRead("Charizard", "Base", "4/102", "en", "holo", True)
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ):
            disagreed = apply_gemini_match(warp, index, local)
        self.assertEqual(disagreed.status, "uncertain")
        self.assertEqual(disagreed.best.card.id, "base1-4")
        self.assertEqual(disagreed.alternatives[0].label, "Gemini")
        self.assertLessEqual(len(disagreed.alternatives), 3)

        agreed_local = FrameMatch(
            "matched",
            0.8,
            Candidate(index.cards[0], 0.1),
            [Candidate(index.cards[0], 0.1)],
            ocr_name="Charizard",
            ocr_number="4",
            detection=detection,
        )
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ):
            agreed = apply_gemini_match(warp, index, agreed_local)
        self.assertEqual(agreed.status, "matched")
        self.assertEqual(agreed.best.card.id, "base1-4")

    def test_identical_frame_uses_the_cache(self):
        calls = {"n": 0}

        def fake_post(body, key):
            calls["n"] += 1
            return {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": '{"name":"Pikachu","set_name":"Base","collector_number":"58/102","language":"en","edition_note":""}'
                                }
                            ]
                        }
                    }
                ]
            }

        frame = np.full((120, 90, 3), 90, np.uint8)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch("cardwatch.gemini._post", side_effect=fake_post):
            first = read_card_vision(frame, frame)
            second = read_card_vision(frame, frame)
        self.assertEqual(first.name, "Pikachu")
        self.assertEqual(second.name, "Pikachu")
        self.assertEqual(calls["n"], 1)

    def test_no_key_does_not_call_the_api(self):
        frame = np.full((40, 30, 3), 10, np.uint8)
        with patch("cardwatch.gemini._post") as post:
            self.assertIsNone(read_card_vision(frame, frame))
            post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
