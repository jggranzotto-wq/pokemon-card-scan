"""Disk cache for card thumbnails. One download, then reused from AppData."""

from __future__ import annotations

from pathlib import Path

from .config import data_dir


def thumb_dir() -> Path:
    path = data_dir() / "thumbs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def thumb_path(card_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in card_id)[:80]
    return thumb_dir() / f"{safe or 'card'}.img"


def remember(card_id: str, data: bytes) -> Path:
    path = thumb_path(card_id)
    path.write_bytes(data)
    return path


def recall(card_id: str) -> bytes | None:
    path = thumb_path(card_id)
    if not path.is_file():
        return None
    data = path.read_bytes()
    return data if len(data) > 32 else None


def exercise_thumb_cache() -> None:
    """Used by --selftest. Writes one thumbnail and reads it back from disk."""
    payload = b"\x89PNG\r\n\x1a\n" + b"cardwatch-thumb" * 4
    remember("selftest-card", payload)
    again = recall("selftest-card")
    if again != payload:
        raise RuntimeError("thumbnail cache did not round-trip")
