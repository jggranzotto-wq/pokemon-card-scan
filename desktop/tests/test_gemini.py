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


def _nidoking_index() -> CardIndex:
    cards = [
        _card("base1-11", "Nidoking", "11", "102", "Base"),
        _card("ecard1-74", "Nidoking", "74", "165", "Expedition Base Set"),
        _card("ecard2-24", "Nidoking", "24", "147", "Aquapolis"),
    ]
    images = [np.full((560, 400, 3), 40 + i * 30, np.uint8) for i in range(len(cards))]
    return CardIndex(cards, [compute_features(image) for image in images])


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
        self.assertEqual(ai_match_status(), "AI: off – no key")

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

    def test_kingdra_name_beats_a_wrong_ocr_name(self):
        art = np.full((560, 400, 3), 70, np.uint8)
        cards = [
            _card("neo3-8", "Houndoom", "8", "64", "Neo Revelation"),
            _card("neo3-19", "Kingdra", "19", "64", "Neo Revelation"),
            _card("sm1-1", "Elesa", "19", "64", "Neo Revelation"),
        ]
        index = CardIndex(cards, [compute_features(art), compute_features(art), compute_features(np.full((560, 400, 3), 5, np.uint8))])
        detection = Detection(warp=art, polygon=np.zeros((4, 2), np.float32), score=1.0)
        vision = VisionRead("Kingdra", "Neo Revelation", "8/64", "en", "", 0.95, True)
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ):
            from cardwatch.identify import _gemini_first

            matched = _gemini_first(art, index, [detection])
        self.assertEqual(matched.best.card.name, "Kingdra")
        self.assertEqual(matched.best.card.id, "neo3-19")

    def test_dragonite_gx_74_does_not_lock_white_kyurem(self):
        art = np.full((560, 400, 3), 55, np.uint8)
        cards = [
            _card("sm75-37", "Dragonite-GX", "37", "70", "Dragon Majesty"),
            _card("sm75-67", "Dragonite-GX", "67", "70", "Dragon Majesty"),
            _card("sm75-74", "White Kyurem GX", "74", "70", "Dragon Majesty"),
            _card("sm11-248", "Dragonite-GX", "248", "236", "Unified Minds"),
        ]
        for card in cards:
            card.set_id = card.id.split("-")[0]
        index = CardIndex(cards, [compute_features(np.full((560, 400, 3), 20 + i * 30, np.uint8)) for i in range(4)])
        detection = Detection(warp=art, polygon=np.zeros((4, 2), np.float32), score=1.0)
        vision = VisionRead("Dragonite-GX", "Dragon Majesty", "74/70", "en", "", 0.95, True)
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ), patch("cardwatch.gemini.choose_printing", return_value=""):
            from cardwatch.identify import _gemini_first

            matched = _gemini_first(art, index, [detection])
        self.assertNotEqual(matched.best.card.id, "sm75-74")
        self.assertTrue(all(item.card.name == "Dragonite-GX" for item in matched.alternatives))
        self.assertLessEqual(len(matched.alternatives), 3)

    def test_quota_fails_fast_without_retry(self):
        import cardwatch.gemini as gemini

        calls = []

        def fake_generate(model, key, card_jpeg, region_jpeg):
            calls.append(model)
            return 429, None, 12

        frame = np.full((80, 60, 3), 70, np.uint8)
        gemini._models[:] = ["gemini-3.5-flash-lite", "gemini-3.5-flash"]
        gemini._started = True
        gemini._backoff_until = 0
        started = __import__("time").perf_counter()
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch(
            "cardwatch.gemini._generate", side_effect=fake_generate
        ), patch("cardwatch.gemini.time.sleep") as slept:
            parsed = read_card_vision(frame, frame)
        self.assertIsNone(parsed)
        self.assertEqual(calls, ["gemini-3.5-flash-lite"])
        slept.assert_not_called()
        self.assertLess(__import__("time").perf_counter() - started, 1.0)
        self.assertIn("reason=quota", gemini.last_scan_log())

    def test_wrong_set_still_matches_name_and_collector_number(self):
        art = np.full((560, 400, 3), 25, np.uint8)
        cards = [
            _card("me2-13", "Mega Charizard X ex", "13", "94", "Phantasmal Flames"),
            _card("me2-109", "Mega Charizard X ex", "109", "94", "Phantasmal Flames"),
            _card("swsh8-80", "Chewtle", "80", "264", "Fusion Strike"),
        ]
        images = [np.full((560, 400, 3), 40 + i * 40, np.uint8) for i in range(3)]
        index = CardIndex(cards, [compute_features(image) for image in images])
        detection = Detection(warp=art, polygon=np.zeros((4, 2), np.float32), score=1.0)
        vision = VisionRead("Mega Charizard X ex", "Prismatic Evolutions", "109/096", "en", "", 0.99, True)
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ):
            from cardwatch.identify import _gemini_first

            matched = _gemini_first(art, index, [detection])
        self.assertEqual(matched.best.card.id, "me2-109")

    def test_morpeko_ex_does_not_fall_back_to_another_name(self):
        art = np.full((560, 400, 3), 60, np.uint8)
        cards = [
            _card("me5-55", "Morpeko ex", "55", "102", "Pitch Black"),
            _card("me5-102", "Morpeko ex", "102", "102", "Pitch Black"),
            _card("me5-117", "Morpeko ex", "117", "102", "Pitch Black"),
            _card("swsh12-116", "Morpeko", "116", "195", "Silver Tempest"),
            _card("sm1-122", "Lillie", "122", "149", "Sun & Moon"),
        ]
        images = [np.full((560, 400, 3), 30 + i * 20, np.uint8) for i in range(len(cards))]
        images[1] = art
        index = CardIndex(cards, [compute_features(image) for image in images])
        detection = Detection(warp=art, polygon=np.zeros((4, 2), np.float32), score=1.0)
        vision = VisionRead("Morpeko ex", "Paradox Rift", "221/182", "en", "", 0.99, True)
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ), patch("cardwatch.gemini.choose_printing", return_value=""):
            from cardwatch.identify import _gemini_first

            matched = _gemini_first(art, index, [detection])
        self.assertTrue(all(item.card.name == "Morpeko ex" for item in matched.alternatives))
        self.assertNotIn(matched.best.card.id, {"swsh12-116", "sm1-122"})
        self.assertLessEqual(len(matched.alternatives), 3)

    def test_espeon_hyphen_gx_stays_on_sun_and_moon(self):
        art = np.full((560, 400, 3), 90, np.uint8)
        cards = [
            _card("sm1-140", "Espeon GX", "140", "149", "Sun & Moon"),
            _card("base2-60", "Espeon", "60", "82", "Jungle"),
            _card("swsh11-19", "Dottler", "19", "196", "Lost Origin"),
        ]
        cards[0].set_id = "sm1"
        index = CardIndex(cards, [compute_features(art), compute_features(np.full((560, 400, 3), 10, np.uint8)), compute_features(np.full((560, 400, 3), 200, np.uint8))])
        detection = Detection(warp=art, polygon=np.zeros((4, 2), np.float32), score=1.0)
        vision = VisionRead("Espeon-GX", "Sun & Moon", "", "en", "", 0.99, True)
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ), patch("cardwatch.gemini.choose_printing", return_value=""):
            from cardwatch.identify import _gemini_first

            matched = _gemini_first(art, index, [detection])
        self.assertEqual(matched.best.card.id, "sm1-140")

    def test_prism_star_maps_to_the_english_diamond_card(self):
        art = np.full((560, 400, 3), 40, np.uint8)
        art[70:260, 40:350] = (180, 80, 40)
        other = np.full((560, 400, 3), 210, np.uint8)
        ditto = _card("sm8-154", "Ditto ◇", "154", "214", "Lost Thunder")
        ditto.prices = {"holofoil": {"market": 50.08}}
        ditto.price_updated = "2026/12/01"
        ditto.price_source = "pokemontcg.io"
        japanese = _card("ja-ditto", "メタモン", "43", "60", "Ultra Prism", "ja")
        japanese.english_name = "Ditto ◇"
        noise = _card("svp-106", "Some Promo", "106", "", "SVP")
        index = CardIndex(
            [noise, japanese, ditto],
            [compute_features(other), compute_features(other), compute_features(art)],
        )
        detection = Detection(warp=art, polygon=np.zeros((4, 2), np.float32), score=1.0)
        vision = VisionRead("Ditto Prism Star", "Ultra Prism", "043/060", "ja", "", 0.99, True)
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ), patch("cardwatch.gemini.choose_printing", return_value=""):
            from cardwatch.identify import _gemini_first

            matched = _gemini_first(art, index, [detection])
        self.assertIsNotNone(matched)
        self.assertIsNotNone(matched.best)
        self.assertEqual(matched.best.card.id, "sm8-154")
        self.assertNotEqual(matched.best.card.id, "svp-106")
        self.assertEqual(matched.best.card.language, "en")

    def test_sv_prefix_does_not_lock_hidden_fates_44(self):
        promo = np.full((560, 400, 3), 20, np.uint8)
        promo[60:300, 30:370] = (30, 40, 200)
        hidden = np.full((560, 400, 3), 180, np.uint8)
        cards = [
            _card("sm115-44", "Moltres & Zapdos & Articuno GX", "44", "68", "Hidden Fates"),
            _card("smp-SM210", "Moltres & Zapdos & Articuno GX", "SM210", "", "SM Black Star Promos"),
        ]
        index = CardIndex(cards, [compute_features(hidden), compute_features(promo)])
        detection = Detection(warp=promo, polygon=np.zeros((4, 2), np.float32), score=1.0)
        vision = VisionRead(
            "Moltres & Zapdos & Articuno GX",
            "Hidden Fates",
            "SV44/SV94",
            "en",
            "",
            0.99,
            True,
        )
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ), patch("cardwatch.gemini.choose_printing", return_value=""):
            from cardwatch.identify import _gemini_first

            matched = _gemini_first(promo, index, [detection])
        self.assertIsNotNone(matched)
        self.assertIsNotNone(matched.best)
        self.assertNotEqual(matched.best.card.id, "sm115-44")
        self.assertEqual(matched.best.card.id, "smp-SM210")
        self.assertGreaterEqual(len(matched.alternatives), 2)

    def test_confident_gemini_name_does_not_lock_a_different_ocr_name(self):
        kecleon = np.full((560, 400, 3), 30, np.uint8)
        kecleon[80:280, 40:360] = (20, 180, 40)
        other = np.full((560, 400, 3), 200, np.uint8)
        cards = [
            _card("dv1-18", "Exp. Share", "18", "20", "Dragon Vault"),
            _card("sv8-150", "Kecleon", "150", "191", "Surging Sparks"),
            _card("sv8-213", "Kecleon", "213", "191", "Surging Sparks"),
        ]
        index = CardIndex(cards, [compute_features(other), compute_features(kecleon), compute_features(kecleon)])
        detection = Detection(warp=kecleon, polygon=np.zeros((4, 2), np.float32), score=1.0)
        local = FrameMatch(
            "matched",
            0.72,
            Candidate(cards[0], 0.34),
            [Candidate(cards[0], 0.34)],
            ocr_name="Exp. Share",
            detection=detection,
        )
        vision = VisionRead("Kecleon", "Obsidian Flames", "197/197", "en", "", 0.99, True)
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ), patch("cardwatch.gemini.choose_printing", return_value=""):
            from cardwatch.identify import _gemini_first

            matched = _gemini_first(kecleon, index, [detection])
        self.assertIsNotNone(matched)
        self.assertIsNotNone(matched.best)
        self.assertEqual(matched.best.card.name, "Kecleon")
        self.assertNotEqual(matched.best.card.id, "dv1-18")
        self.assertTrue(all(item.card.name == "Kecleon" for item in matched.alternatives))
        # The old fallback kept the OCR lock. A confident Gemini name must replace it.
        self.assertNotEqual(local.best.card.name, matched.best.card.name)

    def test_gemini_set_beats_the_base_set_nidoking(self):
        card = map_vision_card(
            _nidoking_index(),
            VisionRead("Nidoking", "Expedition Base Set", "74/147", "en", "", True),
        )
        self.assertIsNotNone(card)
        self.assertEqual(card.id, "ecard1-74")
        self.assertNotEqual(card.set_id, "base1")
        missing = map_vision_card(
            CardIndex(
                [_card("base1-11", "Nidoking", "11", "102", "Base")],
                [compute_features(np.full((560, 400, 3), 40, np.uint8))],
            ),
            VisionRead("Nidoking", "Expedition Base Set", "74/147", "en", "", True),
        )
        self.assertIsNone(missing)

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
        vision = VisionRead("Charizard", "Base", "", "en", "holo", True)
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ):
            disagreed = apply_gemini_match(warp, index, local)
        self.assertEqual(disagreed.status, "matched")
        self.assertEqual(disagreed.best.card.id, "base1-4")

        agreed_local = FrameMatch(
            "matched",
            0.8,
            Candidate(index.cards[0], 0.1),
            [Candidate(index.cards[0], 0.1)],
            ocr_name="Charizard",
            ocr_number="4",
            detection=detection,
        )
        vision = VisionRead("Charizard", "Base", "4/102", "en", "holo", True)
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ):
            agreed = apply_gemini_match(warp, index, agreed_local)
        self.assertEqual(agreed.status, "matched")
        self.assertEqual(agreed.best.card.id, "base1-4")

    def test_identical_frame_uses_the_cache(self):
        calls = {"n": 0}

        def fake_post(body, key):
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
        def fake_generate(model, key, card_jpeg, region_jpeg):
            calls["n"] += 1
            return 200, fake_post({}, key), 12

        frame = np.full((120, 90, 3), 90, np.uint8)
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch(
            "cardwatch.gemini.ensure_gemini", return_value="AI: on (gemini-3.5-flash-lite)"
        ), patch("cardwatch.gemini._generate", side_effect=fake_generate), patch(
            "cardwatch.gemini._models", ["gemini-3.5-flash-lite"]
        ), patch("cardwatch.gemini._started", True):
            first = read_card_vision(frame, frame)
            second = read_card_vision(frame, frame)
        self.assertEqual(first.name, "Pikachu")
        self.assertEqual(second.name, "Pikachu")
        self.assertEqual(calls["n"], 1)

    def test_no_key_does_not_call_the_api(self):
        from cardwatch.gemini import last_scan_log

        frame = np.full((40, 30, 3), 10, np.uint8)
        with patch("cardwatch.gemini._generate") as generate:
            self.assertIsNone(read_card_vision(frame, frame))
            generate.assert_not_called()
        self.assertIn("reason=no_key", last_scan_log())
        self.assertNotIn("secret", last_scan_log())

    def test_model_preference_puts_newest_flash_lite_first(self):
        from cardwatch.gemini import rank_models

        ranked = rank_models(
            [
                "models/gemini-2.5-flash",
                "models/gemini-3.8-flash",
                "models/gemini-3.1-flash-lite",
                "models/gemini-3.5-flash-lite",
                "models/gemini-flash-latest",
                "models/gemini-flash-lite-latest",
                "models/gemini-3.1-pro",
            ]
        )
        self.assertEqual(
            ranked,
            [
                "gemini-3.5-flash-lite",
                "gemini-3.1-flash-lite",
                "gemini-3.8-flash",
                "gemini-2.5-flash",
                "gemini-flash-lite-latest",
                "gemini-flash-latest",
            ],
        )

    def test_promo_numbers_and_leading_zeros_map(self):
        index = _index()
        index.cards[0].number = "RC26"
        mapped = map_vision_card(index, VisionRead("Charizard", "Base", "RC26", "en", "", True))
        self.assertIsNotNone(mapped)
        self.assertEqual(mapped.number, "RC26")
        index.cards[1].number = "16"
        mapped = map_vision_card(index, VisionRead("Pikachu", "Base", "016/108", "en", "", True))
        self.assertIsNotNone(mapped)
        self.assertEqual(mapped.id, "base1-58")

    def test_landscape_capture_is_rotated_and_upscaled(self):
        from cardwatch.gemini import prepare_vision_image

        landscape = np.zeros((300, 450, 3), np.uint8)
        prepared = prepare_vision_image(landscape)
        self.assertGreater(prepared.shape[0], prepared.shape[1])
        self.assertGreaterEqual(max(prepared.shape[:2]), 768)

    def test_confident_name_and_number_lock_when_the_hash_is_weak(self):
        index = _index()
        warp = np.full((560, 400, 3), 80, np.uint8)
        detection = Detection(warp=warp, polygon=np.zeros((4, 2), np.float32), score=1.0)
        local = FrameMatch(
            "uncertain",
            0.12,
            Candidate(index.cards[1], 0.42),
            [Candidate(index.cards[1], 0.42)],
            detection=detection,
        )
        vision = VisionRead("Charizard", "Base", "4/102", "en", "", True)
        with patch("cardwatch.gemini.gemini_key", return_value="test-key"), patch(
            "cardwatch.gemini.read_card_vision", return_value=vision
        ):
            locked = apply_gemini_match(warp, index, local)
        self.assertEqual(locked.status, "matched")
        self.assertEqual(locked.best.card.id, "base1-4")

    def test_503_retries_then_falls_back_to_flash(self):
        import cardwatch.gemini as gemini

        calls = []

        def fake_generate(model, key, card_jpeg, region_jpeg):
            calls.append(model)
            if model == "gemini-3.5-flash-lite":
                return 503, None, 20
            return 200, {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": '{"name":"Pikachu","set_name":"Base","collector_number":"58/102","language":"en","edition_note":"","confidence":0.9}'
                                }
                            ]
                        }
                    }
                ]
            }, 30

        frame = np.full((80, 60, 3), 70, np.uint8)
        gemini._models[:] = ["gemini-3.5-flash-lite", "gemini-3.5-flash"]
        gemini._started = True
        gemini._status = "AI: on (gemini-3.5-flash-lite)"
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch(
            "cardwatch.gemini._generate", side_effect=fake_generate
        ), patch("cardwatch.gemini.time.sleep"):
            parsed = read_card_vision(frame, frame)
        self.assertEqual(parsed.name, "Pikachu")
        self.assertEqual(calls, ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.5-flash"])

    def test_429_rotates_and_does_not_disable_gemini(self):
        import cardwatch.gemini as gemini

        calls = []

        def fake_generate(model, key, card_jpeg, region_jpeg):
            calls.append(model)
            if model == "gemini-3.5-flash-lite":
                return 429, None, 5
            return 200, {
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
            }, 8

        frame = np.full((80, 60, 3), 70, np.uint8)
        gemini._models[:] = ["gemini-3.5-flash-lite", "gemini-3.8-flash"]
        gemini._started = True
        gemini._status = "AI: on (gemini-3.5-flash-lite)"
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}), patch(
            "cardwatch.gemini._generate", side_effect=fake_generate
        ), patch("cardwatch.gemini.time.sleep"):
            parsed = read_card_vision(frame, frame)
        self.assertIsNone(parsed)
        self.assertEqual(calls, ["gemini-3.5-flash-lite"])
        self.assertIn("reason=quota", gemini.last_scan_log())
        self.assertTrue(gemini.ai_match_status().startswith("AI: on"))


if __name__ == "__main__":
    unittest.main()
