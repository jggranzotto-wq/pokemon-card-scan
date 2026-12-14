import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.ocr import numbers_match
from cardwatch.selfcheck import run_self_check


class RecognizeTests(unittest.TestCase):
    def test_number_normalization(self):
        self.assertTrue(numbers_match("004", "4"))
        self.assertTrue(numbers_match("SV049", "49"))
        self.assertFalse(numbers_match("15", "4"))

    def test_stream_frames_do_not_lock_the_wrong_card(self):
        self.assertEqual(run_self_check(), 0)


if __name__ == "__main__":
    unittest.main()
