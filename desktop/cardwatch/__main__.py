"""Launch CardWatch, or run a headless self-check of the matcher."""

from __future__ import annotations

import argparse
import sys

from .app import configure_logging, run_app
from .selfcheck import run_self_check


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Watch a screen region and price Pokémon cards.")
    parser.add_argument("--self-check", action="store_true", help="Run the offline recognition check and exit.")
    parser.add_argument("--sync", action="store_true", help="Download catalog fingerprints and exit.")
    parser.add_argument("--sets", default="", help="Comma-separated pokemontcg.io set ids for --sync.")
    args = parser.parse_args(argv)
    if args.self_check:
        return run_self_check()
    if args.sync:
        configure_logging()
        from .catalog import sync_catalog
        from .config import catalog_path, load_config, setting

        set_ids = [part.strip() for part in args.sets.split(",") if part.strip()] or None
        result = sync_catalog(
            str(catalog_path()),
            set_ids=set_ids,
            api_key=setting(load_config(), "pokemon_tcg_api_key"),
            progress=lambda done, total, message: print(f"{done}/{total} {message}", flush=True),
        )
        print(result)
        return 0 if result["hashed"] or result["cached"] else 1
    run_app()
    return 0


if __name__ == "__main__":
    sys.exit(main())
