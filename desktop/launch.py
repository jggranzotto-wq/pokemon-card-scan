"""PyInstaller entry point.

This file lives outside the package on purpose. Pointing PyInstaller at
cardwatch/__main__.py runs that file as a loose script, and its relative
imports then fail with "no known parent package".
"""

from __future__ import annotations

import sys
import traceback
from pathlib import Path


class _NullWriter:
    def write(self, _text: str) -> int:
        return 0

    def flush(self) -> None:
        return

    def isatty(self) -> bool:
        return False


def _crash_log(text: str) -> None:
    temp = Path(__import__("os").environ.get("TEMP") or __import__("os").environ.get("TMP") or ".")
    path = temp / "CardWatch-crash.log"
    try:
        path.write_text(text, encoding="utf-8")
    except OSError:
        return


def main() -> int:
    import multiprocessing

    # A windowed exe has no console. The worker child starts inside freeze_support,
    # so stdout and stderr must be real files before that call.
    if sys.stdout is None:
        sys.stdout = _NullWriter()  # type: ignore[assignment]
    if sys.stderr is None:
        sys.stderr = _NullWriter()  # type: ignore[assignment]
    multiprocessing.freeze_support()
    try:
        from cardwatch.dpi import enable_dpi_awareness

        enable_dpi_awareness()
        from cardwatch.cli import main as cli_main

        return int(cli_main())
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else (0 if code is None else 1)
    except Exception:
        _crash_log(traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
