"""The window must keep processing events while recognition runs."""

import os
import sys
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from cardwatch.worker import start_worker


class WatchdogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_ui_timer_keeps_ticking_while_worker_runs(self):
        ticks = []
        timer = QTimer()
        timer.timeout.connect(lambda: ticks.append(time.perf_counter()))
        timer.start(50)
        process, commands, results = start_worker()
        try:
            deadline = time.perf_counter() + 1.5
            while time.perf_counter() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            self.assertGreaterEqual(len(ticks), 10)
            self.assertTrue(process.is_alive())
        finally:
            commands.put(("quit",))
            process.join(timeout=2)
            timer.stop()
