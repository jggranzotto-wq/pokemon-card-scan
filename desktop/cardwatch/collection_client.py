"""Add a confirmed card to the existing collection tracker."""

from __future__ import annotations

from .cards import CatalogCard
from .http_util import post_json
from .pricing import is_graded


def collection_payload(card: CatalogCard, variant: str, grade: str) -> dict:
    condition = "NM" if not is_graded(grade) else grade
    return {
        "catalogId": card.id,
        "name": card.name,
        "setName": card.set_name,
        "setId": card.set_id,
        "setYear": card.set_year,
        "collectorNumber": card.number,
        "printedNumber": card.printed_number,
        "variant": variant,
        "language": "English",
        "rarity": card.rarity or None,
        "condition": condition,
        "quantity": 1,
        "imageUrl": card.image_large or card.image_small or None,
    }


def add_to_collection(origin: str, password: str, card: CatalogCard, variant: str, grade: str) -> tuple[bool, str]:
    base = origin.rstrip("/")
    if not base or not password.strip():
        return False, "Set the collection URL and password in Settings first."
    status, body = post_json(
        f"{base}/api/collection",
        collection_payload(card, variant, grade),
        headers={"Authorization": f"Bearer {password.strip()}"},
    )
    if status in (200, 201):
        return True, f"Saved {card.name} to the collection."
    if status == 401:
        return False, "The collection password was rejected."
    detail = body if isinstance(body, str) else ""
    if isinstance(body, dict):
        detail = str(body.get("error") or body.get("message") or "")
    return False, f"Collection save failed ({status}). {detail}".strip()
