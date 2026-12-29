"""Replay fixture frames through the recognition worker."""

from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

from .worker import start_worker


def run_soak(seconds: int) -> int:
    os.environ.setdefault("CARDWATCH_DATA_DIR", tempfile.mkdtemp(prefix="cardwatch-soak-"))
    fixtures = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
    if getattr(__import__("sys"), "frozen", False):
        fixtures = Path(getattr(__import__("sys"), "_MEIPASS", ".")) / "fixtures"
    process, commands, results = start_worker()
    commands.put(("replay", str(fixtures)))
    deadline = time.time() + max(1, seconds)
    seen = 0
    try:
        while time.time() < deadline:
            if not process.is_alive():
                return 2
            try:
                item = results.get(timeout=1.0)
            except Exception:
                continue
            if item and item[0] == "scan":
                seen += 1
        if not process.is_alive() or seen < 1:
            return 3
        return 0
    finally:
        commands.put(("quit",))
        process.join(timeout=3)
