"""Build a local fingerprint catalog from the free Pokémon TCG APIs.

Identity and TCGPlayer prices come from pokemontcg.io so card ids match the
existing collection tracker. The smaller TCGdex WebP is used for the picture
when the set and collector number line up. Prices are whatever those APIs
publish — a missing printing stays missing.
"""

from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable
from urllib.parse import quote, urlencode

from .cards import CatalogCard, open_db, upsert_card
from .features import FEATURE_VERSION, compute_features, decode_image
from .http_util import get_bytes, get_json
from .pricing import clean_tcgplayer_prices, prices_from_tcgdex

POKEMON_TCG = "https://api.pokemontcg.io/v2"
TCGDEX = "https://api.tcgdex.net/v2/en"

Progress = Callable[[int, int, str], None]
log = logging.getLogger("cardwatch.catalog")

_NAME_ALIASES = {
    "hs unleashed": "unleashed",
    "hs undaunted": "undaunted",
    "hs triumphant": "triumphant",
    "scarlet and violet black star promos": "svp black star promos",
    "scarlet and violet energies": "scarlet and violet energy",
    "pokemon futsal collection": "pokemon futsal 2020",
    "30th celebration classic collection": "30th classic collection",
}


def _headers(api_key: str) -> dict[str, str]:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["X-Api-Key"] = api_key
    return headers


def _norm_name(name: str) -> str:
    text = name.lower().replace("pokémon", "pokemon").replace("—", " ").replace("–", " ").replace("-", " ")
    text = text.replace("&", " and ")
    cleaned = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in text)
    words = [word for word in cleaned.split() if word != "the"]
    if words and words[-1] == "set":
        words = words[:-1]
    folded = " ".join(words)
    return _NAME_ALIASES.get(folded, folded)


def _year(release: str | None) -> int | None:
    if not release or len(release) < 4 or not release[:4].isdigit():
        return None
    year = int(release[:4])
    return year if 1990 <= year <= 2100 else None


def _number_keys(value: str) -> set[str]:
    raw = str(value or "").strip().upper().replace(" ", "")
    if not raw:
        return set()
    keys = {raw}
    if raw.isdigit():
        keys.add(str(int(raw)))
    return keys


def card_from_ptcg(raw: dict) -> CatalogCard:
    card_set = raw.get("set") or {}
    prices, updated, url = clean_tcgplayer_prices(raw.get("tcgplayer"))
    images = raw.get("images") or {}
    return CatalogCard(
        id=str(raw.get("id") or ""),
        name=str(raw.get("name") or ""),
        set_name=str(card_set.get("name") or ""),
        set_id=str(card_set.get("id") or ""),
        number=str(raw.get("number") or ""),
        printed_total=str(card_set.get("printedTotal") or card_set.get("total") or ""),
        rarity=str(raw.get("rarity") or ""),
        set_year=_year(str(card_set.get("releaseDate") or "")),
        image_small=str(images.get("small") or ""),
        image_large=str(images.get("large") or ""),
        prices=prices,
        price_updated=updated,
        price_source="pokemontcg.io" if prices else "",
        tcgplayer_url=url,
    )


def _page_ptcg_set(set_id: str | None, api_key: str, cancel: threading.Event | None):
    headers = _headers(api_key)
    page_size = 50
    page = 1
    while True:
        if cancel is not None and cancel.is_set():
            return
        params = {"page": str(page), "pageSize": str(page_size)}
        if set_id:
            params["q"] = f"set.id:{set_id}"
        url = f"{POKEMON_TCG}/cards?{urlencode(params)}"
        body = get_json(url, headers=headers, attempts=4, timeout=40)
        if not isinstance(body, dict):
            break
        batch = body.get("data") or []
        if not batch:
            break
        yield from batch
        total = int(body.get("totalCount") or 0)
        if len(batch) < page_size or page * page_size >= total:
            break
        page += 1
        time.sleep(0.1)


def _cards_from_tcgdex(set_id: str, api_key: str) -> list[dict]:
    """Build pokemontcg.io-shaped rows when that list endpoint is down.

    The id stays `{set id}-{collector number}` so it still matches the web app
    for sets whose numbers line up, which is the usual case.
    """
    headers = _headers(api_key)
    ptcg_set: dict = {"id": set_id, "name": set_id, "printedTotal": "", "releaseDate": ""}
    try:
        body = get_json(f"{POKEMON_TCG}/sets/{quote(set_id, safe='')}", headers=headers, attempts=3)
        if isinstance(body, dict) and isinstance(body.get("data"), dict):
            ptcg_set = body["data"]
    except Exception:
        pass
    dex_id = _dex_set_index().get(_norm_name(str(ptcg_set.get("name") or ""))) or set_id
    try:
        dex_body = get_json(f"{TCGDEX}/sets/{quote(dex_id, safe='.-')}", attempts=3)
    except Exception:
        return []
    if not isinstance(dex_body, dict):
        return []
    if not ptcg_set.get("printedTotal"):
        count = (dex_body.get("cardCount") or {}).get("official") or (dex_body.get("cardCount") or {}).get("total")
        ptcg_set = {
            **ptcg_set,
            "name": dex_body.get("name") or ptcg_set.get("name"),
            "printedTotal": count or "",
            "releaseDate": dex_body.get("releaseDate") or "",
        }
    rows = []
    for entry in dex_body.get("cards") or []:
        if not isinstance(entry, dict):
            continue
        local = str(entry.get("localId") or "").strip()
        number = str(int(local)) if local.isdigit() else local
        if not number or not entry.get("name"):
            continue
        rows.append(
            {
                "id": f"{set_id}-{number}",
                "name": entry.get("name"),
                "number": number,
                "rarity": "",
                "images": {},
                "set": ptcg_set,
            }
        )
    return rows


def _set_ids(api_key: str) -> list[str]:
    headers = _headers(api_key)
    body = get_json(f"{POKEMON_TCG}/sets?pageSize=250", headers=headers, attempts=4, timeout=40)
    if not isinstance(body, dict):
        return []
    return [str(item.get("id")) for item in body.get("data") or [] if item.get("id")]


def _iter_ptcg(set_ids: list[str] | None, api_key: str, cancel: threading.Event | None):
    """Page the free card list. A set that 502s falls back to TCGdex artwork metadata."""
    targets = list(set_ids) if set_ids else _set_ids(api_key)
    if not targets:
        raise RuntimeError("Could not list Pokémon sets from pokemontcg.io.")
    for target in targets:
        if cancel is not None and cancel.is_set():
            return
        try:
            rows = list(_page_ptcg_set(target, api_key, cancel))
        except Exception:
            rows = []
        if not rows:
            rows = _cards_from_tcgdex(target, api_key)
        if not rows:
            raise RuntimeError(f"No cards returned for set {target}.")
        log.info("listed %s: %s cards", target, len(rows))
        yield from rows


def _dex_set_index() -> dict[str, str]:
    body = get_json(f"{TCGDEX}/sets")
    if not isinstance(body, list):
        return {}
    grouped: dict[str, list[str]] = {}
    for entry in body:
        if not isinstance(entry, dict):
            continue
        grouped.setdefault(_norm_name(str(entry.get("name") or "")), []).append(str(entry.get("id") or ""))
    return {name: ids[0] for name, ids in grouped.items() if len(ids) == 1 and ids[0]}


def _dex_images_for_set(dex_set_id: str) -> dict[str, tuple[str, str, str]]:
    """Map a normalized collector number to (low webp, high webp, dex id)."""
    body = get_json(f"{TCGDEX}/sets/{quote(dex_set_id, safe='.-')}")
    found: dict[str, tuple[str, str, str]] = {}
    if not isinstance(body, dict):
        return found
    for entry in body.get("cards") or []:
        if not isinstance(entry, dict):
            continue
        image = str(entry.get("image") or "").rstrip("/")
        if not image:
            continue
        low = f"{image}/low.webp"
        high = f"{image}/high.webp"
        dex_id = str(entry.get("id") or "")
        for key in _number_keys(str(entry.get("localId") or "")):
            found.setdefault(key, (low, high, dex_id))
    return found


def _download_image(url: str) -> bytes | None:
    if not url:
        return None
    try:
        return get_bytes(url, headers={"Accept": "image/*"}, timeout=25, attempts=3)
    except Exception:
        return None


def refresh_card_price(card: CatalogCard, api_key: str = "") -> CatalogCard:
    """Fill a missing price from pokemontcg.io, then from TCGdex. Keeps a real snapshot only."""
    if card.prices:
        return card
    headers = _headers(api_key)
    try:
        body = get_json(f"{POKEMON_TCG}/cards/{card.id}", headers=headers, attempts=3)
        if isinstance(body, dict) and isinstance(body.get("data"), dict):
            prices, updated, url = clean_tcgplayer_prices(body["data"].get("tcgplayer"))
            if prices:
                card.prices = prices
                card.price_updated = updated
                card.price_source = "pokemontcg.io"
                card.tcgplayer_url = url or card.tcgplayer_url
                return card
    except Exception:
        pass
    dex_id = card.dex_id or card.id
    try:
        body = get_json(f"{TCGDEX}/cards/{dex_id}", attempts=3)
        prices, updated = prices_from_tcgdex(body)
        if prices:
            card.prices = prices
            card.price_updated = updated
            card.price_source = "tcgdex"
    except Exception:
        pass
    return card


def sync_catalog(
    db_path: str,
    *,
    set_ids: list[str] | None = None,
    api_key: str = "",
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    workers: int = 8,
) -> dict[str, int]:
    """Download missing fingerprints and refresh prices. Safe to stop and run again."""

    def report(done: int, total: int, message: str) -> None:
        if progress:
            progress(done, total, message)

    report(0, 0, "Fetching the free card list…")
    raw_cards = list(_iter_ptcg(set_ids, api_key, cancel))
    parsed = [card_from_ptcg(raw) for raw in raw_cards if raw.get("id") and raw.get("name")]
    connection = open_db(db_path)
    connection.execute(
        "INSERT INTO meta(key, value) VALUES('feature_version', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (FEATURE_VERSION,),
    )
    existing = {
        row[0]
        for row in connection.execute("SELECT id FROM cards WHERE art_dhash IS NOT NULL")
    }
    priced = 0
    for card in parsed:
        if card.id in existing and card.prices:
            upsert_card(connection, card, None)
            priced += 1
    connection.commit()

    pending = [card for card in parsed if card.id not in existing]
    report(0, len(pending), f"{len(existing)} cards already cached, {len(pending)} to fingerprint")
    if cancel is not None and cancel.is_set():
        connection.close()
        return {"cached": len(existing), "hashed": 0, "failed": 0, "prices_refreshed": priced}

    dex_sets = {}
    try:
        dex_sets = _dex_set_index()
    except Exception:
        dex_sets = {}
    images_by_set: dict[str, dict[str, tuple[str, str, str]]] = {}
    set_ids_needed = sorted({card.set_id for card in pending if card.set_id})
    for index, set_id in enumerate(set_ids_needed):
        if cancel is not None and cancel.is_set():
            break
        sample = next(card for card in pending if card.set_id == set_id)
        dex_id = dex_sets.get(_norm_name(sample.set_name), "")
        report(index, len(set_ids_needed), f"Linking artwork for {sample.set_name}")
        if not dex_id:
            images_by_set[set_id] = {}
            continue
        try:
            images_by_set[set_id] = _dex_images_for_set(dex_id)
        except Exception:
            images_by_set[set_id] = {}

    hashed = 0
    failed = 0

    def prepare(card: CatalogCard) -> tuple[CatalogCard, bytes | None]:
        lookup = images_by_set.get(card.set_id, {})
        hit = None
        for key in _number_keys(card.number):
            hit = lookup.get(key)
            if hit:
                break
        ptcg_small = card.image_small
        ptcg_large = card.image_large
        blob = None
        if hit:
            low, high, dex_id = hit
            blob = _download_image(low)
            if blob is not None:
                card.dex_id = dex_id
                card.image_small = low
                card.image_large = high
        if blob is None:
            blob = _download_image(ptcg_small)
            card.image_small = ptcg_small
            card.image_large = ptcg_large
        if blob is None and card.set_id and card.number:
            png = f"https://images.pokemontcg.io/{card.set_id}/{card.number}.png"
            blob = _download_image(png)
            if blob is not None:
                card.image_small = png
                card.image_large = png.replace(".png", "_hires.png")
        return card, blob

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(prepare, card) for card in pending]
        for done, future in enumerate(as_completed(futures), start=1):
            if cancel is not None and cancel.is_set():
                break
            try:
                card, blob = future.result()
            except Exception:
                failed += 1
                continue
            image = decode_image(blob or b"")
            if image is None:
                failed += 1
            else:
                upsert_card(connection, card, compute_features(image))
                hashed += 1
            if done % 20 == 0 or done == len(futures):
                connection.commit()
                report(done, len(pending), f"Fingerprinted {done} / {len(pending)} · {card.name}")
    connection.commit()
    connection.close()
    report(len(pending), len(pending), "Catalog ready")
    return {
        "cached": len(existing),
        "hashed": hashed,
        "failed": failed,
        "prices_refreshed": priced,
        "listed": len(parsed),
    }
