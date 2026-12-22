"""A catalog card and the in-memory fingerprint index."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field

import numpy as np

from .features import Features, compute_features, hamming

MATCH_WEIGHTS = {
    "art": 0.30,
    "full": 0.16,
    "bottom": 0.18,
    "phash": 0.08,
    "block": 0.20,
    "hist": 0.08,
}


@dataclass
class CatalogCard:
    id: str
    name: str
    set_name: str
    set_id: str
    number: str
    printed_total: str
    rarity: str
    set_year: int | None
    image_small: str
    image_large: str
    dex_id: str = ""
    language: str = "en"
    english_name: str = ""
    prices: dict = field(default_factory=dict)
    price_updated: str = ""
    price_source: str = ""
    tcgplayer_url: str = ""

    @property
    def printed_number(self) -> str:
        if self.printed_total:
            return f"{self.number}/{self.printed_total}"
        return self.number


class CardIndex:
    def __init__(self, cards: list[CatalogCard], features: list[Features]):
        if len(cards) != len(features):
            raise ValueError("Card and feature counts differ.")
        self.cards = cards
        self.art = _stack([f.art_dhash for f in features], 32)
        self.full = _stack([f.full_dhash for f in features], 32)
        self.bottom = _stack([f.bottom_dhash for f in features], 32)
        self.phash = _stack([f.phash for f in features], 8)
        self.blocks = _stack_float([f.blocks for f in features], 192)
        self.hist = _stack_float([f.hist for f in features], 64)
        self._by_name: dict[str, list[int]] = {}
        self._by_number: dict[str, list[int]] = {}
        for row, card in enumerate(cards):
            for label in (card.name, card.english_name):
                if label:
                    self._by_name.setdefault(label.casefold(), []).append(row)
            for key in _number_keys(card.number):
                self._by_number.setdefault(key, []).append(row)

    def __len__(self) -> int:
        return len(self.cards)

    @classmethod
    def from_images(cls, pairs: list[tuple[CatalogCard, np.ndarray]]) -> CardIndex:
        cards = []
        features = []
        for card, image in pairs:
            cards.append(card)
            features.append(compute_features(image))
        return cls(cards, features)

    def same_name(self, name: str) -> list[CatalogCard]:
        rows = self._by_name.get(name.casefold(), [])
        return [self.cards[row] for row in rows]

    def all_names(self) -> list[str]:
        seen: dict[str, str] = {}
        for card in self.cards:
            seen.setdefault(card.name.casefold(), card.name)
        return list(seen.values())

    def search_text(self, text: str, limit: int = 20) -> list[CatalogCard]:
        query = _fold_search(text)
        if len(query) < 2:
            return []
        tokens = query.split()
        hits = []
        for card in self.cards:
            hay = _fold_search(
                f"{card.name} {card.english_name} {card.set_name} {card.number} {card.printed_number}"
            )
            if all(token in hay for token in tokens):
                hits.append(card)
            if len(hits) >= limit:
                break
        return hits

    def components(self, features: Features) -> dict[str, np.ndarray]:
        art = hamming(self.art, features.art_dhash) / 256.0
        full = hamming(self.full, features.full_dhash) / 256.0
        bottom = hamming(self.bottom, features.bottom_dhash) / 256.0
        phash = hamming(self.phash, features.phash) / 64.0
        if len(self.blocks):
            block = 1.0 - np.clip(self.blocks @ features.blocks.astype(np.float32), -1.0, 1.0)
            hist = np.abs(self.hist - features.hist.astype(np.float32)).sum(axis=1) / 2.0
        else:
            block = np.zeros((0,), dtype=np.float32)
            hist = np.zeros((0,), dtype=np.float32)
        return {"art": art, "full": full, "bottom": bottom, "phash": phash, "block": block, "hist": hist}

    def distances(self, features: Features) -> np.ndarray:
        parts = self.components(features)
        if len(self) == 0:
            return np.zeros((0,), dtype=np.float32)
        total = np.zeros((len(self),), dtype=np.float32)
        for name, weight in MATCH_WEIGHTS.items():
            total += parts[name] * weight
        return total

    def nearest(self, features: Features, limit: int = 8) -> list[tuple[CatalogCard, float]]:
        distances = self.distances(features)
        if distances.size == 0:
            return []
        count = min(limit, distances.size)
        rows = np.argpartition(distances, count - 1)[:count]
        rows = rows[np.argsort(distances[rows])]
        return [(self.cards[int(row)], float(distances[int(row)])) for row in rows]

    def distance_for_ids(self, features: Features, card_ids: set[str]) -> list[tuple[CatalogCard, float]]:
        if not card_ids:
            return []
        distances = self.distances(features)
        found = []
        for row, card in enumerate(self.cards):
            if card.id in card_ids:
                found.append((card, float(distances[row])))
        found.sort(key=lambda item: item[1])
        return found

    def rows_matching_number(self, number: str, total: str = "") -> list[CatalogCard]:
        keys = _number_keys(number)
        rows: set[int] = set()
        for key in keys:
            rows.update(self._by_number.get(key, []))
        cards = [self.cards[row] for row in rows]
        if total and total.isdigit():
            exact = [card for card in cards if str(card.printed_total) == str(int(total))]
            if exact:
                return exact
        return cards


def _stack(rows: list[np.ndarray], width: int) -> np.ndarray:
    if not rows:
        return np.zeros((0, width), dtype=np.uint8)
    return np.stack([row.astype(np.uint8).reshape(-1)[:width] for row in rows], axis=0)


def _stack_float(rows: list[np.ndarray], width: int) -> np.ndarray:
    if not rows:
        return np.zeros((0, width), dtype=np.float32)
    return np.stack([row.astype(np.float32).reshape(-1)[:width] for row in rows], axis=0)


def _fold_search(text: str) -> str:
    folded = (text or "").casefold().replace(".", " ")
    folded = folded.replace("lv.x", "lv x").replace("lvx", "lv x")
    folded = re.sub(r"[^a-z0-9\u3040-\u30ff\u4e00-\u9fff]+", " ", folded)
    return " ".join(folded.split())


def _number_keys(value: str) -> set[str]:
    raw = (value or "").strip().upper().replace(" ", "")
    if not raw:
        return set()
    keys = {raw}
    if raw.isdigit():
        keys.add(str(int(raw)))
    return keys


def open_db(path: str) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS cards (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            set_name TEXT,
            set_id TEXT,
            number TEXT,
            printed_total TEXT,
            rarity TEXT,
            set_year INTEGER,
            image_small TEXT,
            image_large TEXT,
            dex_id TEXT,
            prices_json TEXT,
            price_updated TEXT,
            price_source TEXT,
            tcgplayer_url TEXT,
            art_dhash BLOB,
            full_dhash BLOB,
            bottom_dhash BLOB,
            phash BLOB,
            blocks BLOB,
            hist BLOB
        )
        """
    )
    connection.execute("CREATE INDEX IF NOT EXISTS idx_cards_name ON cards(name)")
    existing = {row[1] for row in connection.execute("PRAGMA table_info(cards)")}
    if "language" not in existing:
        connection.execute("ALTER TABLE cards ADD COLUMN language TEXT NOT NULL DEFAULT 'en'")
    if "english_name" not in existing:
        connection.execute("ALTER TABLE cards ADD COLUMN english_name TEXT NOT NULL DEFAULT ''")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS sets (
            id TEXT PRIMARY KEY,
            name TEXT,
            status TEXT NOT NULL,
            source TEXT,
            card_count INTEGER,
            note TEXT,
            prices_checked INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    connection.commit()
    return connection


def _blob_features(row: sqlite3.Row) -> Features | None:
    try:
        return Features(
            art_dhash=np.frombuffer(row["art_dhash"], dtype=np.uint8).copy(),
            full_dhash=np.frombuffer(row["full_dhash"], dtype=np.uint8).copy(),
            bottom_dhash=np.frombuffer(row["bottom_dhash"], dtype=np.uint8).copy(),
            phash=np.frombuffer(row["phash"], dtype=np.uint8).copy(),
            blocks=np.frombuffer(row["blocks"], dtype=np.float32).copy(),
            hist=np.frombuffer(row["hist"], dtype=np.float32).copy(),
        )
    except (TypeError, ValueError):
        return None


def load_index(path: str) -> CardIndex:
    connection = open_db(path)
    connection.row_factory = sqlite3.Row
    rows = connection.execute(
        "SELECT * FROM cards WHERE art_dhash IS NOT NULL ORDER BY id"
    ).fetchall()
    cards: list[CatalogCard] = []
    features: list[Features] = []
    for row in rows:
        feat = _blob_features(row)
        if feat is None or feat.art_dhash.size != 32:
            continue
        prices = {}
        try:
            parsed = json.loads(row["prices_json"] or "{}")
            if isinstance(parsed, dict):
                prices = parsed
        except json.JSONDecodeError:
            prices = {}
        cards.append(
            CatalogCard(
                id=row["id"],
                name=row["name"],
                set_name=row["set_name"] or "",
                set_id=row["set_id"] or "",
                number=row["number"] or "",
                printed_total=row["printed_total"] or "",
                rarity=row["rarity"] or "",
                set_year=row["set_year"],
                image_small=row["image_small"] or "",
                image_large=row["image_large"] or "",
                dex_id=row["dex_id"] or "",
                language=row["language"] if "language" in row.keys() else "en",
                english_name=row["english_name"] if "english_name" in row.keys() else "",
                prices=prices,
                price_updated=row["price_updated"] or "",
                price_source=row["price_source"] or "",
                tcgplayer_url=row["tcgplayer_url"] or "",
            )
        )
        features.append(feat)
    connection.close()
    return CardIndex(cards, features)


def upsert_card(connection: sqlite3.Connection, card: CatalogCard, features: Features | None) -> None:
    payload = (
        card.id,
        card.name,
        card.set_name,
        card.set_id,
        card.number,
        card.printed_total,
        card.rarity,
        card.set_year,
        card.image_small,
        card.image_large,
        card.dex_id,
        json.dumps(card.prices),
        card.price_updated,
        card.price_source,
        card.tcgplayer_url,
    )
    if features is None:
        connection.execute(
            """
            UPDATE cards SET
                name=?, set_name=?, set_id=?, number=?, printed_total=?, rarity=?, set_year=?,
                image_small=?, image_large=?, dex_id=?, prices_json=?, price_updated=?,
                price_source=?, tcgplayer_url=?
            WHERE id=?
            """,
            payload[1:] + (card.id,),
        )
        return
    connection.execute(
        """
        INSERT INTO cards (
            id, name, set_name, set_id, number, printed_total, rarity, set_year,
            image_small, image_large, dex_id, prices_json, price_updated, price_source,
            tcgplayer_url, art_dhash, full_dhash, bottom_dhash, phash, blocks, hist
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name=excluded.name,
            set_name=excluded.set_name,
            set_id=excluded.set_id,
            number=excluded.number,
            printed_total=excluded.printed_total,
            rarity=excluded.rarity,
            set_year=excluded.set_year,
            image_small=excluded.image_small,
            image_large=excluded.image_large,
            dex_id=excluded.dex_id,
            prices_json=excluded.prices_json,
            price_updated=excluded.price_updated,
            price_source=excluded.price_source,
            tcgplayer_url=excluded.tcgplayer_url,
            art_dhash=excluded.art_dhash,
            full_dhash=excluded.full_dhash,
            bottom_dhash=excluded.bottom_dhash,
            phash=excluded.phash,
            blocks=excluded.blocks,
            hist=excluded.hist
        """,
        payload
        + (
            features.art_dhash.tobytes(),
            features.full_dhash.tobytes(),
            features.bottom_dhash.tobytes(),
            features.phash.tobytes(),
            features.blocks.astype(np.float32).tobytes(),
            features.hist.astype(np.float32).tobytes(),
        ),
    )


def upsert_listing(connection: sqlite3.Connection, card: CatalogCard) -> None:
    """Save a listed card without touching a fingerprint that is already stored."""
    connection.execute(
        """
        INSERT INTO cards (
            id, name, set_name, set_id, number, printed_total, rarity, set_year,
            image_small, image_large, dex_id, prices_json, price_updated, price_source, tcgplayer_url
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name=excluded.name,
            set_name=excluded.set_name,
            set_id=excluded.set_id,
            number=excluded.number,
            printed_total=excluded.printed_total,
            rarity=CASE WHEN excluded.rarity != '' THEN excluded.rarity ELSE cards.rarity END,
            set_year=COALESCE(excluded.set_year, cards.set_year),
            image_small=CASE WHEN excluded.image_small != '' THEN excluded.image_small ELSE cards.image_small END,
            image_large=CASE WHEN excluded.image_large != '' THEN excluded.image_large ELSE cards.image_large END,
            dex_id=CASE WHEN excluded.dex_id != '' THEN excluded.dex_id ELSE cards.dex_id END,
            prices_json=CASE WHEN excluded.prices_json != '{}' THEN excluded.prices_json ELSE cards.prices_json END,
            price_updated=CASE WHEN excluded.price_updated != '' THEN excluded.price_updated ELSE cards.price_updated END,
            price_source=CASE WHEN excluded.price_source != '' THEN excluded.price_source ELSE cards.price_source END,
            tcgplayer_url=CASE WHEN excluded.tcgplayer_url != '' THEN excluded.tcgplayer_url ELSE cards.tcgplayer_url END
        """,
        (
            card.id,
            card.name,
            card.set_name,
            card.set_id,
            card.number,
            card.printed_total,
            card.rarity,
            card.set_year,
            card.image_small,
            card.image_large,
            card.dex_id,
            json.dumps(card.prices) if card.prices else "{}",
            card.price_updated,
            card.price_source,
            card.tcgplayer_url,
        ),
    )


def mark_set(
    connection: sqlite3.Connection,
    *,
    set_id: str,
    name: str,
    status: str,
    source: str,
    card_count: int,
    note: str,
    prices_checked: int,
) -> None:
    connection.execute(
        """
        INSERT INTO sets (id, name, status, source, card_count, note, prices_checked)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name=excluded.name,
            status=excluded.status,
            source=excluded.source,
            card_count=excluded.card_count,
            note=excluded.note,
            prices_checked=excluded.prices_checked
        """,
        (set_id, name, status, source, card_count, note[:300], prices_checked),
    )
