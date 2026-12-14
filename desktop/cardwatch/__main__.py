"""`python -m cardwatch`. The frozen exe uses ../launch.py instead of this file."""

from __future__ import annotations

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
