"""Build a local fingerprint catalog from the free Pokémon TCG APIs.

Identity and TCGPlayer prices come from pokemontcg.io so card ids match the
existing collection tracker. The smaller TCGdex WebP is used for the picture
when the set and collector number line up. Prices are whatever those APIs
publish — a missing printing stays missing.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable
from urllib.parse import quote, urlencode

from .cards import CatalogCard, mark_set, open_db, upsert_card, upsert_listing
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
    "scarlet violet black star promos": "svp black star promos",
    "scarlet violet energies": "scarlet violet energy",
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
    text = text.replace("&", " ")
    cleaned = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in text)
    words = [word for word in cleaned.split() if word not in {"the", "and"}]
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
        dex_id=str(raw.get("dexId") or ""),
    )


def _page_ptcg_set(
    set_id: str,
    api_key: str,
    cancel: threading.Event | None,
    *,
    page_size: int = 250,
    attempts: int = 2,
    timeout: float = 18,
):
    headers = _headers(api_key)
    page = 1
    while page <= 6:
        if cancel is not None and cancel.is_set():
            return
        params = {"page": str(page), "pageSize": str(page_size), "q": f"set.id:{set_id}"}
        url = f"{POKEMON_TCG}/cards?{urlencode(params)}"
        body = get_json(url, headers=headers, attempts=attempts, timeout=timeout)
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


def _rows_from_dex_set(meta: dict, body: object) -> list[dict]:
    if not isinstance(body, dict):
        return []
    printed = str(meta.get("printedTotal") or "")
    if not printed:
        count = (body.get("cardCount") or {}).get("official") or (body.get("cardCount") or {}).get("total") or ""
        printed = str(count)
    ptcg_set = {
        "id": meta["id"],
        "name": meta.get("name") or body.get("name") or meta["id"],
        "printedTotal": printed,
        "releaseDate": meta.get("releaseDate") or body.get("releaseDate") or "",
    }
    rows = []
    for entry in body.get("cards") or []:
        if not isinstance(entry, dict):
            continue
        local = str(entry.get("localId") or "").strip()
        number = str(int(local)) if local.isdigit() else local
        if not number or not entry.get("name"):
            continue
        image = str(entry.get("image") or "").rstrip("/")
        images = {"small": f"{image}/low.webp", "large": f"{image}/high.webp"} if image else {}
        rows.append(
            {
                "id": f"{meta['id']}-{number}",
                "name": entry.get("name"),
                "number": number,
                "rarity": "",
                "images": images,
                "set": ptcg_set,
                "dexId": str(entry.get("id") or ""),
            }
        )
    return rows


def _list_one(
    meta: dict,
    dex_by_name: dict[str, str],
    api_key: str,
    cancel: threading.Event | None,
) -> tuple[list[dict], str, str]:
    """TCGdex first (one call for the whole set), then pokemontcg.io. Never raises."""
    if cancel is not None and cancel.is_set():
        return [], "cancelled", "cancelled"
    errors: list[str] = []
    dex_id = dex_by_name.get(_norm_name(str(meta.get("name") or "")))
    if dex_id:
        try:
            body = get_json(f"{TCGDEX}/sets/{quote(str(dex_id), safe='.-')}", attempts=2, timeout=20)
            rows = _rows_from_dex_set(meta, body)
            if rows:
                return rows, "tcgdex", ""
        except Exception as exc:
            errors.append(f"tcgdex: {exc}")
            log.info("TCGdex miss %s via %s: %s", meta.get("id"), dex_id, exc)
    try:
        rows = list(_page_ptcg_set(str(meta["id"]), api_key, cancel))
        if rows:
            return rows, "pokemontcg.io", ""
    except Exception as exc:
        errors.append(f"pokemontcg.io: {exc}")
        log.info("pokemontcg.io miss %s: %s", meta.get("id"), exc)
    note = "; ".join(errors) if errors else "no cards"
    if errors:
        note = "error: " + note
    return [], "none", note[:300]


def _ptcg_set_metas(api_key: str) -> list[dict]:
    headers = _headers(api_key)
    metas: list[dict] = []
    page = 1
    while page <= 3:
        body = get_json(
            f"{POKEMON_TCG}/sets?{urlencode({'pageSize': '250', 'page': str(page)})}",
            headers=headers,
            attempts=3,
            timeout=30,
        )
        if not isinstance(body, dict):
            break
        batch = body.get("data") or []
        for item in batch:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            metas.append(
                {
                    "id": str(item["id"]),
                    "name": str(item.get("name") or item["id"]),
                    "printedTotal": item.get("printedTotal") or item.get("total") or "",
                    "releaseDate": str(item.get("releaseDate") or ""),
                }
            )
        total = int(body.get("totalCount") or 0)
        if len(batch) < 250 or page * 250 >= total:
            break
        page += 1
    return metas


def _dex_set_metas() -> list[dict]:
    body = get_json(f"{TCGDEX}/sets", attempts=3, timeout=30)
    if not isinstance(body, list):
        return []
    metas = []
    for item in body:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        count = (item.get("cardCount") or {}).get("total") if isinstance(item.get("cardCount"), dict) else ""
        metas.append(
            {
                "id": str(item["id"]),
                "name": str(item.get("name") or item["id"]),
                "printedTotal": count or "",
                "releaseDate": "",
            }
        )
    return metas


def _set_metas(set_ids: list[str] | None, api_key: str) -> list[dict]:
    try:
        metas = _ptcg_set_metas(api_key)
    except Exception as exc:
        log.warning("pokemontcg.io set list failed (%s); using TCGdex sets", exc)
        metas = []
    if not metas:
        metas = _dex_set_metas()
    if not metas:
        raise RuntimeError("Could not list Pokémon sets from pokemontcg.io or TCGdex.")
    if not set_ids:
        return metas
    by_id = {meta["id"]: meta for meta in metas}
    chosen = []
    for set_id in set_ids:
        chosen.append(by_id.get(set_id) or {"id": set_id, "name": set_id, "printedTotal": "", "releaseDate": ""})
    return chosen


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


def _apply_tcgdex_prices(card: CatalogCard, body: object) -> bool:
    prices, updated = prices_from_tcgdex(body)
    if not prices:
        return False
    card.prices = prices
    card.price_updated = updated
    card.price_source = "tcgdex"
    return True


def _tcgdex_by_name(card: CatalogCard) -> bool:
    """pokemontcg.io ids and TCGdex ids differ. Search the name, then the collector number."""
    if not card.name:
        return False
    try:
        found = get_json(f"{TCGDEX}/cards?name=eq:{quote(card.name)}", attempts=2, timeout=15)
    except Exception:
        return False
    if not isinstance(found, list):
        return False
    wanted = card.number.lstrip("0") or card.number
    matches = []
    for item in found:
        if not isinstance(item, dict) or not item.get("id"):
            continue
        local = str(item.get("localId") or "")
        local_number = str(int(local)) if local.isdigit() else local
        if wanted and (local_number == wanted or local.upper() == card.number.upper()):
            matches.append(str(item["id"]))
    if not matches and len(found) == 1 and isinstance(found[0], dict) and found[0].get("id"):
        matches = [str(found[0]["id"])]
    for dex_id in matches[:4]:
        try:
            body = get_json(f"{TCGDEX}/cards/{quote(dex_id, safe='.-')}", attempts=2, timeout=15)
        except Exception:
            continue
        if _apply_tcgdex_prices(card, body):
            card.dex_id = card.dex_id or dex_id
            return True
    return False


def _apply_localized_price(card: CatalogCard, body: object) -> bool:
    prices, updated = prices_from_tcgdex(body)
    source = "tcgdex"
    if not prices:
        from .pricing import cardmarket_prices

        prices, updated = cardmarket_prices(body)
        source = "tcgdex-cardmarket"
    if not prices:
        return False
    card.prices = prices
    card.price_updated = updated
    card.price_source = source
    return True


def price_needs_fetch(card: CatalogCard) -> bool:
    """Missing or undated prices are fetched again. A dated snapshot is kept."""
    return not card.prices or not (card.price_updated or "").strip()


def store_card_price(card: CatalogCard) -> None:
    from .config import catalog_path

    path = catalog_path()
    if not path.is_file():
        return
    connection = open_db(str(path))
    try:
        connection.execute(
            """
            UPDATE cards
            SET prices_json=?, price_updated=?, price_source=?, tcgplayer_url=?
            WHERE id=?
            """,
            (
                json.dumps(card.prices or {}),
                card.price_updated or "",
                card.price_source or "",
                card.tcgplayer_url or "",
                card.id,
            ),
        )
        connection.commit()
    finally:
        connection.close()


def refresh_card_price(card: CatalogCard, api_key: str = "") -> CatalogCard:
    """Fill a missing price from pokemontcg.io, then from TCGdex. Keeps a real snapshot only."""
    started = time.perf_counter()
    source = "none"
    http = 0
    if card.prices and (card.price_updated or "").strip():
        return card
    language = getattr(card, "language", "") or "en"
    if language not in {"", "en"}:
        # A Japanese or Chinese card never borrows an English printing's price.
        local_id = card.dex_id or card.id.split(":", 1)[-1]
        try:
            body = get_json(f"https://api.tcgdex.net/v2/{language}/cards/{quote(local_id, safe='.-')}", attempts=2, timeout=12)
        except Exception:
            body = None
        _apply_localized_price(card, body)
        if not card.price_updated:
            card.price_updated = time.strftime("%Y-%m-%d")
        _log_price_fetch(card, "tcgdex", 200 if body else 0, started)
        return card
    # pokemontcg.io is returning HTTP 500, so the free TCGdex snapshot goes first.
    for dex_id in tcgdex_ids_for(card):
        if not dex_id:
            continue
        try:
            body = get_json(f"{TCGDEX}/cards/{quote(dex_id, safe='.-')}", attempts=2, timeout=12)
            http = 200
            source = "tcgdex"
        except Exception as exc:
            http = _http_from_error(exc)
            source = "tcgdex"
            continue
        if _apply_tcgdex_prices(card, body):
            if not card.price_updated:
                card.price_updated = time.strftime("%Y-%m-%d")
            _log_price_fetch(card, source, http, started)
            return card
    _tcgdex_by_name(card)
    if not card.prices:
        headers = _headers(api_key)
        try:
            body = get_json(f"{POKEMON_TCG}/cards/{quote(card.id, safe='')}", headers=headers, attempts=2, timeout=12)
            http = 200
            source = "pokemontcg.io"
            if isinstance(body, dict) and isinstance(body.get("data"), dict):
                prices, updated, url = clean_tcgplayer_prices(body["data"].get("tcgplayer"))
                if prices:
                    card.prices = prices
                    card.price_updated = updated or time.strftime("%Y-%m-%d")
                    card.price_source = "pokemontcg.io"
                    card.tcgplayer_url = url or card.tcgplayer_url
        except Exception as exc:
            http = _http_from_error(exc)
            source = "pokemontcg.io"
    if card.prices and not card.price_updated:
        card.price_updated = time.strftime("%Y-%m-%d")
    elif not card.prices:
        card.price_updated = time.strftime("%Y-%m-%d")
        card.price_source = source if source != "none" else "pokemontcg.io"
    _log_price_fetch(card, source, http, started)
    return card


def _http_from_error(exc: Exception) -> int:
    text = str(exc)
    for token in text.split():
        if token.isdigit() and len(token) == 3:
            return int(token)
    return 0


def _log_price_fetch(card: CatalogCard, source: str, http: int, started: float) -> None:
    result = "priced" if card.prices else "empty"
    log.info(
        "price fetch id=%s source=%s http=%s ms=%s result=%s",
        card.id,
        source,
        http,
        int((time.perf_counter() - started) * 1000),
        result,
    )


def start_price_backfill(api_key: str = "") -> None:
    """Fill sets with prices_checked=0 without blocking identification."""

    def work() -> None:
        from .config import catalog_path

        path = catalog_path()
        if not path.is_file():
            return
        log.info("price backfill start")
        connection = open_db(str(path))
        try:
            updated = _refresh_prices(
                connection,
                api_key=api_key,
                workers=1,
                cancel=None,
                report=lambda *_args: None,
            )
            log.info("price backfill finish updated=%s", updated)
        except Exception:
            log.exception("price backfill finish reason=error")
        finally:
            connection.close()

    threading.Thread(target=work, name="cardwatch-price-backfill", daemon=True).start()


def _finished_set_ids(connection) -> set[str]:
    rows = connection.execute("SELECT id, status, note FROM sets").fetchall()
    done = set()
    for set_id, status, note in rows:
        if status == "listed":
            done.add(set_id)
        elif status == "skipped" and not str(note or "").startswith("error:"):
            done.add(set_id)
    return done


def _save_listing(connection, meta: dict, rows: list[dict], source: str) -> int:
    saved = 0
    for raw in rows:
        if not raw.get("id") or not raw.get("name"):
            continue
        upsert_listing(connection, card_from_ptcg(raw))
        saved += 1
    mark_set(
        connection,
        set_id=str(meta["id"]),
        name=str(meta.get("name") or meta["id"]),
        status="listed",
        source=source,
        card_count=saved,
        note="",
        prices_checked=1 if source == "pokemontcg.io" else 0,
    )
    connection.commit()
    return saved


def _remember_skip(connection, meta: dict, source: str, note: str) -> None:
    status = "error" if note.startswith("error:") or note == "cancelled" else "skipped"
    if note == "cancelled":
        return
    mark_set(
        connection,
        set_id=str(meta["id"]),
        name=str(meta.get("name") or meta["id"]),
        status=status,
        source=source,
        card_count=0,
        note=note,
        prices_checked=0 if status == "error" else 1,
    )
    connection.commit()
    log.warning("skipped set %s (%s): %s", meta.get("id"), meta.get("name"), note)


def _fetch_tcgdex_price_rows(cards: list[tuple[str, str]]) -> list[tuple[str, str, str, str, str]]:
    """Price cards from the free TCGdex snapshot when pokemontcg.io is down."""
    found: list[tuple[str, str, str, str, str]] = []
    for card_id, dex_id in cards:
        stub = CatalogCard(card_id, "", "", card_id.split("-")[0], card_id.split("-")[-1], "", "", None, "", "", dex_id=dex_id)
        for candidate in tcgdex_ids_for(stub):
            if not candidate:
                continue
            try:
                body = get_json(f"{TCGDEX}/cards/{quote(candidate, safe='.-')}", attempts=2, timeout=12)
            except Exception:
                continue
            prices, updated = prices_from_tcgdex(body)
            if prices:
                found.append((card_id, json.dumps(prices), updated, "", "tcgdex"))
                break
        time.sleep(0.05)
    return found


def tcgdex_ids_for(card: CatalogCard) -> list[str]:
    """pokemontcg.io ids such as sv8-213 are sv08-213 on TCGdex."""
    import re

    found: list[str] = []
    for value in (card.dex_id, card.id):
        if value and value not in found:
            found.append(value)
    match = re.fullmatch(r"sv(\d+)(pt5)?-(.+)", card.id or "")
    if match:
        set_id = f"sv{int(match.group(1)):02d}" + (".5" if match.group(2) else "")
        mapped = f"{set_id}-{card.number or match.group(3)}"
        if mapped not in found:
            found.append(mapped)
    mega = re.fullmatch(r"me(\d+)-(.+)", card.id or "")
    if mega:
        set_id = f"me{int(mega.group(1)):02d}"
        number = card.number or mega.group(2)
        for candidate in (f"{set_id}-{number}", f"{set_id}-{number.zfill(3)}" if number.isdigit() else ""):
            if candidate and candidate not in found:
                found.append(candidate)
    return found


def _fetch_price_rows(set_id: str, api_key: str, cards: list[tuple[str, str]] | None = None) -> list[tuple[str, str, str, str, str]]:
    rows = _fetch_tcgdex_price_rows(cards or [])
    if rows:
        return rows
    try:
        return _fetch_pokemontcg_price_rows(set_id, api_key)
    except Exception as exc:
        log.warning("pokemontcg prices skipped for %s: %s", set_id, exc)
        return []


def _fetch_pokemontcg_price_rows(set_id: str, api_key: str) -> list[tuple[str, str, str, str, str]]:
    headers = _headers(api_key)
    found: list[tuple[str, str, str, str, str]] = []
    page = 1
    while page <= 6:
        params = {"q": f"set.id:{set_id}", "pageSize": "250", "page": str(page)}
        body = get_json(f"{POKEMON_TCG}/cards?{urlencode(params)}", headers=headers, attempts=2, timeout=18)
        if not isinstance(body, dict):
            break
        batch = body.get("data") or []
        for raw in batch:
            if not isinstance(raw, dict) or not raw.get("id"):
                continue
            prices, price_updated, url = clean_tcgplayer_prices(raw.get("tcgplayer"))
            if not prices:
                continue
            found.append((str(raw["id"]), json.dumps(prices), price_updated, url, "pokemontcg.io"))
        total = int(body.get("totalCount") or 0)
        if len(batch) < 250 or page * 250 >= total:
            break
        page += 1
    return found


def _refresh_prices(connection, *, api_key: str, workers: int, cancel: threading.Event | None, report: Progress) -> int:
    price_sets = [
        row[0]
        for row in connection.execute(
            "SELECT id FROM sets WHERE status='listed' AND prices_checked=0 ORDER BY id"
        ).fetchall()
    ]
    if not price_sets:
        return 0
    updated = 0
    missing = {
        set_id: connection.execute(
            """
            SELECT id, COALESCE(dex_id, '') FROM cards
            WHERE set_id=? AND (prices_json IS NULL OR prices_json='{}')
            """,
            (set_id,),
        ).fetchall()
        for set_id in price_sets
    }
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_fetch_price_rows, set_id, api_key, missing.get(set_id) or []): set_id
            for set_id in price_sets
        }
        done = 0
        for future in as_completed(futures):
            set_id = futures[future]
            done += 1
            if cancel is not None and cancel.is_set():
                break
            try:
                rows = future.result()
            except Exception as exc:
                log.warning("prices skipped for %s: %s", set_id, exc)
                report(done, len(price_sets), f"Prices · {set_id} skipped")
                continue
            for card_id, prices_json, price_updated, url, source in rows:
                cursor = connection.execute(
                    """
                    UPDATE cards
                    SET prices_json=?, price_updated=?, price_source=?, tcgplayer_url=?
                    WHERE id=? AND (prices_json IS NULL OR prices_json='{}')
                    """,
                    (prices_json, price_updated, source, url, card_id),
                )
                if cursor.rowcount and cursor.rowcount > 0:
                    updated += cursor.rowcount
            connection.execute("UPDATE sets SET prices_checked=1 WHERE id=?", (set_id,))
            connection.commit()
            report(done, len(price_sets), f"Prices · {set_id}")
    return updated


def _hash_pending(connection, *, workers: int, cancel: threading.Event | None, report: Progress, fetch_image) -> tuple[int, int, int]:
    already = connection.execute("SELECT COUNT(*) FROM cards WHERE art_dhash IS NOT NULL").fetchone()[0]
    rows = connection.execute(
        """
        SELECT id, name, set_name, set_id, number, printed_total, rarity, set_year,
               image_small, image_large, dex_id, prices_json, price_updated, price_source, tcgplayer_url
        FROM cards WHERE art_dhash IS NULL
        """
    ).fetchall()
    if not rows:
        report(already, already, f"Fingerprints already saved · {already} cards")
        return 0, 0, already

    def download(row):
        small, large, set_id, number = row[8], row[9], row[3], row[4]
        blob = fetch_image(small) if small else None
        if blob is None and large and large != small:
            blob = fetch_image(large)
        if blob is None and set_id and number:
            blob = fetch_image(f"https://images.pokemontcg.io/{set_id}/{number}.png")
        return row, blob

    hashed = 0
    failed = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(download, row) for row in rows]
        for done, future in enumerate(as_completed(futures), start=1):
            if cancel is not None and cancel.is_set():
                break
            try:
                row, blob = future.result()
            except Exception:
                failed += 1
                continue
            name = row[1]
            image = decode_image(blob or b"")
            if image is None:
                failed += 1
                report(done, len(rows), f"Fingerprinting {name} · no image")
                continue
            prices: dict = {}
            try:
                parsed = json.loads(row[11] or "{}")
                if isinstance(parsed, dict):
                    prices = parsed
            except json.JSONDecodeError:
                prices = {}
            card = CatalogCard(
                id=row[0],
                name=name,
                set_name=row[2] or "",
                set_id=row[3] or "",
                number=row[4] or "",
                printed_total=row[5] or "",
                rarity=row[6] or "",
                set_year=row[7],
                image_small=row[8] or "",
                image_large=row[9] or "",
                dex_id=row[10] or "",
                prices=prices,
                price_updated=row[12] or "",
                price_source=row[13] or "",
                tcgplayer_url=row[14] or "",
            )
            upsert_card(connection, card, compute_features(image))
            connection.commit()
            hashed += 1
            report(done, len(rows), f"Fingerprinting {name}")
    return hashed, failed, already


def sync_catalog(
    db_path: str,
    *,
    set_ids: list[str] | None = None,
    api_key: str = "",
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
    workers: int = 8,
    on_searchable: Callable[[], None] | None = None,
    list_one: Callable[[dict], tuple[list[dict], str, str]] | None = None,
    fetch_image: Callable[[str], bytes | None] | None = None,
    set_metas: list[dict] | None = None,
    refresh_prices: bool = True,
) -> dict[str, int]:
    """List, fingerprint, and price cards. Each finished set or card is committed.

    A set that is empty or whose request fails is logged and skipped. Restarting
    continues from the sets and fingerprints already stored.
    """

    def report(done: int, total: int, message: str) -> None:
        if progress:
            progress(done, total, message)

    connection = open_db(db_path)
    connection.execute(
        "INSERT INTO meta(key, value) VALUES('feature_version', ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (FEATURE_VERSION,),
    )
    connection.commit()
    report(0, 0, "Fetching the set list…")
    metas = set_metas if set_metas is not None else _set_metas(set_ids, api_key)
    already = _finished_set_ids(connection)
    pending_sets = [meta for meta in metas if str(meta["id"]) not in already]
    report(0, len(metas), f"Listing sets · {len(already)} already saved, {len(pending_sets)} to fetch")

    dex_by_name: dict[str, str] = {}
    if list_one is None and pending_sets:
        try:
            dex_by_name = _dex_set_index()
        except Exception as exc:
            log.warning("TCGdex set index failed: %s", exc)

    listed = 0
    skipped = 0
    errored = 0
    if pending_sets and (cancel is None or not cancel.is_set()):
        with ThreadPoolExecutor(max_workers=1 if list_one is not None else min(8, max(1, workers))) as pool:
            if list_one is None:
                futures = {pool.submit(_list_one, meta, dex_by_name, api_key, cancel): meta for meta in pending_sets}
            else:
                futures = {pool.submit(list_one, meta): meta for meta in pending_sets}
            finished = 0
            for future in as_completed(futures):
                meta = futures[future]
                finished += 1
                if cancel is not None and cancel.is_set():
                    break
                try:
                    rows, source, note = future.result()
                except Exception as exc:
                    rows, source, note = [], "none", f"error: {exc}"
                name = str(meta.get("name") or meta["id"])
                if rows:
                    count = _save_listing(connection, meta, rows, source)
                    listed += 1
                    log.info("listed %s: %s cards via %s", meta["id"], count, source)
                    report(finished, len(pending_sets), f"Listing {name} · {count} cards via {source}")
                else:
                    _remember_skip(connection, meta, source, note or "no cards")
                    if str(note).startswith("error:"):
                        errored += 1
                    else:
                        skipped += 1
                    report(finished, len(pending_sets), f"Listing {name} · skipped ({note or 'no cards'})")

    hashed, failed, already_hashed = _hash_pending(
        connection,
        workers=workers,
        cancel=cancel,
        report=report,
        fetch_image=fetch_image or _download_image,
    )
    if on_searchable is not None:
        on_searchable()

    priced = 0
    if refresh_prices and list_one is None and (cancel is None or not cancel.is_set()):
        priced = _refresh_prices(connection, api_key=api_key, workers=min(4, max(1, workers)), cancel=cancel, report=report)

    connection.close()
    report(1, 1, "Catalog ready")
    return {
        "cached": already_hashed,
        "hashed": hashed,
        "failed": failed,
        "prices_refreshed": priced,
        "listed": listed,
        "skipped": skipped,
        "errors": errored,
    }


def sync_tcgdex_languages(
    db_path: str,
    languages: list[str],
    *,
    progress: Progress | None = None,
    cancel: threading.Event | None = None,
) -> dict[str, dict[str, int]]:
    """Add Japanese and Chinese sets from TCGdex. One failed set does not stop the rest."""
    connection = open_db(db_path)
    finished = _finished_set_ids(connection)
    counts: dict[str, dict[str, int]] = {}
    for lang in languages:
        if lang in {"", "en"}:
            continue
        added_sets = 0
        added_cards = 0
        failed = 0
        try:
            listing = get_json(f"https://api.tcgdex.net/v2/{lang}/sets", attempts=2, timeout=30)
        except Exception as exc:
            log.warning("language %s set list failed: %s", lang, exc)
            counts[lang] = {"sets": 0, "cards": 0, "errors": 1}
            continue
        if not isinstance(listing, list):
            counts[lang] = {"sets": 0, "cards": 0, "errors": 1}
            continue
        for index, meta in enumerate(listing, start=1):
            if cancel is not None and cancel.is_set():
                break
            set_id = str(meta.get("id") or "")
            stored_id = f"{lang}:{set_id}"
            if not set_id or stored_id in finished:
                continue
            name = str(meta.get("name") or set_id)
            if progress:
                progress(index, len(listing), f"{lang} · {name}")
            try:
                body = get_json(
                    f"https://api.tcgdex.net/v2/{lang}/sets/{quote(set_id, safe='.-')}",
                    attempts=2,
                    timeout=20,
                )
                rows = _rows_from_dex_set({"id": set_id, "name": name, "releaseDate": meta.get("releaseDate") or ""}, body)
            except Exception as exc:
                _remember_skip(connection, {"id": stored_id, "name": name}, "tcgdex", f"error: {exc}")
                failed += 1
                continue
            saved = 0
            for raw in rows:
                if not raw.get("id") or not raw.get("name"):
                    continue
                raw = dict(raw)
                raw["id"] = f"{lang}:{raw['id']}"
                card = card_from_ptcg(raw)
                card.language = lang
                upsert_listing(connection, card)
                connection.execute(
                    "UPDATE cards SET language=?, english_name=? WHERE id=?",
                    (lang, card.english_name or "", card.id),
                )
                saved += 1
            if saved:
                mark_set(connection, set_id=stored_id, name=name, status="listed", source="tcgdex", card_count=saved, note=lang, prices_checked=0)
                connection.commit()
                added_sets += 1
                added_cards += saved
                finished.add(stored_id)
            else:
                _remember_skip(connection, {"id": stored_id, "name": name}, "tcgdex", "no cards")
        counts[lang] = {"sets": added_sets, "cards": added_cards, "errors": failed}
        log.info("language %s listed %s sets, %s cards, %s errors", lang, added_sets, added_cards, failed)
    connection.close()
    return counts
