import os
import tempfile
import unittest

os.environ["CARDWATCH_DATA_DIR"] = tempfile.mkdtemp(prefix="cardwatch-thumbs-")

from cardwatch.manual_lock import ManualLock, exercise_manual_lock
from cardwatch.thumbs import exercise_thumb_cache, recall, remember


class LockThumbTests(unittest.TestCase):
    def test_cache_reuses_the_file(self):
        payload = b"\x89PNG\r\n\x1a\n" + b"thumb" * 20
        path = remember("sv8pt5-40", payload)
        self.assertTrue(path.is_file())
        self.assertEqual(recall("sv8pt5-40"), payload)
        exercise_thumb_cache()

    def test_manual_lock_blocks_a_different_card(self):
        lock = ManualLock()
        lock.lock("sv8pt5-40")
        self.assertFalse(lock.allows_auto("ex10-100"))
        self.assertTrue(lock.allows_auto("sv8pt5-40"))
        lock.unlock()
        self.assertTrue(lock.allows_auto("ex10-100"))
        exercise_manual_lock()


if __name__ == "__main__":
    unittest.main()
