import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.ocr import catalog_name_in_text, numbers_match
from cardwatch.selfcheck import run_self_check


class RecognizeTests(unittest.TestCase):
    def test_ocr_name_prefers_the_pokemon_over_evolves_from(self):
        names = ["Eevee", "Sylveon", "Warp Energy"]
        self.assertEqual(catalog_name_in_text("Sylveon\nEvolves from Eevee", names), "Sylveon")
        self.assertIsNone(catalog_name_in_text("Magical Shot 100", names))

    def test_stream_banner_is_not_a_card_name(self):
        names = ["Shellder", "Will", "Dark Charmeleon", "Ninetales"]
        banner = (
            "Shipping will be more expensive\n"
            "Because this seller ships from another country, additional tariffs "
            "and fees will apply prior to delivery"
        )
        self.assertIsNone(catalog_name_in_text(banner, names))
        self.assertEqual(catalog_name_in_text("Will", names), "Will")
        self.assertEqual(catalog_name_in_text("Dark Charmeleon 50 HP", names), "Dark Charmeleon")

    def test_number_normalization(self):
        self.assertTrue(numbers_match("004", "4"))
        self.assertTrue(numbers_match("SV049", "SV49"))
        self.assertFalse(numbers_match("44", "SV44"))
        self.assertFalse(numbers_match("210", "SM210"))
        self.assertFalse(numbers_match("15", "4"))

    def test_stream_frames_do_not_lock_the_wrong_card(self):
        self.assertEqual(run_self_check(), 0)


if __name__ == "__main__":
    unittest.main()
