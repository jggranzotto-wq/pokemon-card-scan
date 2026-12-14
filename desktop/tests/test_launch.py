import os
import subprocess
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]


class LaunchTests(unittest.TestCase):
    def test_frozen_entry_has_no_relative_import(self):
        source = (ROOT / "launch.py").read_text(encoding="utf-8")
        self.assertNotIn("from .", source)
        self.assertNotIn("import .", source)
        spec = (ROOT / "CardWatch.spec").read_text(encoding="utf-8")
        self.assertIn('["launch.py"]', spec)
        self.assertNotIn("cardwatch/__main__.py", spec)

    def test_selftest_imports_and_exits_zero(self):
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        result = subprocess.run(
            [sys.executable, str(ROOT / "launch.py"), "--selftest"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        from cardwatch import __version__

        self.assertIn(f"CardWatch {__version__}", result.stdout)


if __name__ == "__main__":
    unittest.main()
