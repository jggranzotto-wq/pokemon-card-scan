"""Command line for CardWatch. Imported by `python -m cardwatch` and by the frozen exe."""

from __future__ import annotations

import argparse
import sys

from . import __version__


def import_all() -> None:
    """Import every module the window needs. Used by the packaged smoke test."""
    import cardwatch.app  # noqa: F401
    import cardwatch.capture  # noqa: F401
    import cardwatch.cards  # noqa: F401
    import cardwatch.catalog  # noqa: F401
    import cardwatch.collection_client  # noqa: F401
    import cardwatch.collection_store  # noqa: F401
    import cardwatch.collection_view  # noqa: F401
    import cardwatch.slab  # noqa: F401
    import cardwatch.config  # noqa: F401
    import cardwatch.coords  # noqa: F401
    import cardwatch.detect  # noqa: F401
    import cardwatch.embed  # noqa: F401
    import cardwatch.dpi  # noqa: F401
    import cardwatch.features  # noqa: F401
    import cardwatch.hotkeys  # noqa: F401
    import cardwatch.http_util  # noqa: F401
    import cardwatch.identify  # noqa: F401
    import cardwatch.manual_lock  # noqa: F401
    import cardwatch.ocr  # noqa: F401
    import cardwatch.panel  # noqa: F401
    import cardwatch.thumbs  # noqa: F401
    import cardwatch.pricing  # noqa: F401
    import cardwatch.selfcheck  # noqa: F401
    import cardwatch.simulate  # noqa: F401
    import cv2  # noqa: F401
    import mss  # noqa: F401
    import numpy  # noqa: F401
    from PIL import Image  # noqa: F401
    from PySide6 import QtCore, QtGui, QtWidgets  # noqa: F401


def _emit(text: str) -> None:
    stream = sys.stdout
    if stream is None:
        return
    try:
        stream.write(text + "\n")
        stream.flush()
    except Exception:
        return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Watch a screen region and price Pokémon cards.")
    parser.add_argument("--selftest", action="store_true", help="Import every module and exit.")
    parser.add_argument("--version", action="store_true", help="Print the version and exit.")
    parser.add_argument("--self-check", action="store_true", help="Run the offline recognition check and exit.")
    parser.add_argument("--sync", action="store_true", help="Download catalog fingerprints and exit.")
    parser.add_argument("--sets", default="", help="Comma-separated pokemontcg.io set ids for --sync.")
    parser.add_argument("--soak", type=int, default=0, help="Replay fixture frames through the worker for N seconds.")
    args = parser.parse_args(argv)
    from .dpi import enable_dpi_awareness

    enable_dpi_awareness()
    if args.selftest or args.version:
        import os
        import tempfile

        if args.selftest and not os.environ.get("CARDWATCH_DATA_DIR"):
            os.environ["CARDWATCH_DATA_DIR"] = tempfile.mkdtemp(prefix="cardwatch-selftest-")
        import_all()
        if args.selftest:
            from .coords import exercise_coords
            from .manual_lock import exercise_manual_lock
            from .thumbs import exercise_thumb_cache

            exercise_thumb_cache()
            exercise_manual_lock()
            exercise_coords()
            from .ocr import exercise_ocr

            exercise_ocr()
        _emit(f"CardWatch {__version__}")
        return 0
    if args.soak:
        from .soak import run_soak

        return run_soak(args.soak)
    if args.self_check:
        from .selfcheck import run_self_check

        return run_self_check()
    if args.sync:
        from .app import configure_logging
        from .catalog import sync_catalog
        from .config import catalog_path, load_config, setting

        configure_logging()
        set_ids = [part.strip() for part in args.sets.split(",") if part.strip()] or None
        result = sync_catalog(
            str(catalog_path()),
            set_ids=set_ids,
            api_key=setting(load_config(), "pokemon_tcg_api_key"),
            progress=lambda done, total, message: _emit(f"{done}/{total} {message}"),
        )
        _emit(str(result))
        return 0 if result["hashed"] or result["cached"] else 1
    from .app import run_app

    run_app()
    return 0
