"""The collection lives on this PC. A remote tracker is optional."""

from __future__ import annotations

import csv
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .cards import CatalogCard
from .config import data_dir


def collection_path() -> Path:
    return data_dir() / "collection.sqlite"


def _connect() -> sqlite3.Connection:
    connection = sqlite3.connect(collection_path())
    connection.row_factory = sqlite3.Row
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS collection (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            card_id TEXT NOT NULL,
            name TEXT NOT NULL,
            english_name TEXT,
            set_name TEXT,
            set_id TEXT,
            number TEXT,
            language TEXT,
            variant TEXT,
            grade TEXT,
            price_usd REAL,
            price_text TEXT,
            added_at TEXT NOT NULL,
            image TEXT,
            quantity INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    connection.commit()
    return connection


def _price_usd(card: CatalogCard) -> float | None:
    for row in (card.prices or {}).values():
        if isinstance(row, dict) and isinstance(row.get("market"), (int, float)) and row["market"] > 0:
            if str(row.get("currency") or "USD").upper() == "USD":
                return float(row["market"])
    return None


def add_card(card: CatalogCard, variant: str, grade: str) -> tuple[int, str]:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    price = _price_usd(card)
    price_text = f"${price:,.2f} USD" if price is not None else ""
    connection = _connect()
    existing = connection.execute(
        """
        SELECT id, quantity FROM collection
        WHERE card_id=? AND variant=? AND grade=?
        """,
        (card.id, variant, grade),
    ).fetchone()
    if existing:
        quantity = int(existing["quantity"]) + 1
        connection.execute("UPDATE collection SET quantity=? WHERE id=?", (quantity, existing["id"]))
        connection.commit()
        connection.close()
        return int(existing["id"]), f"Added another {card.name}. Quantity {quantity}."
    cursor = connection.execute(
        """
        INSERT INTO collection (
            card_id, name, english_name, set_name, set_id, number, language,
            variant, grade, price_usd, price_text, added_at, image, quantity
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        """,
        (
            card.id,
            card.name,
            getattr(card, "english_name", "") or "",
            card.set_name,
            card.set_id,
            card.printed_number,
            getattr(card, "language", "") or "en",
            variant,
            grade,
            price,
            price_text,
            now,
            card.image_small or card.image_large or "",
        ),
    )
    connection.commit()
    row_id = int(cursor.lastrowid)
    connection.close()
    return row_id, f"Saved {card.name} to the collection on this PC."


def list_cards(query: str = "") -> list[sqlite3.Row]:
    connection = _connect()
    rows = connection.execute("SELECT * FROM collection ORDER BY added_at DESC, id DESC").fetchall()
    connection.close()
    folded = query.strip().casefold()
    if not folded:
        return list(rows)
    return [
        row
        for row in rows
        if folded in " ".join(
            str(row[key] or "") for key in ("name", "english_name", "set_name", "number", "language")
        ).casefold()
    ]


def set_quantity(row_id: int, quantity: int) -> None:
    connection = _connect()
    if quantity <= 0:
        connection.execute("DELETE FROM collection WHERE id=?", (row_id,))
    else:
        connection.execute("UPDATE collection SET quantity=? WHERE id=?", (quantity, row_id))
    connection.commit()
    connection.close()


def remove_card(row_id: int) -> None:
    connection = _connect()
    connection.execute("DELETE FROM collection WHERE id=?", (row_id,))
    connection.commit()
    connection.close()


def totals(rows: list[sqlite3.Row], cad_rate: float | None) -> tuple[float, float | None]:
    usd = 0.0
    for row in rows:
        if row["price_usd"] is not None:
            usd += float(row["price_usd"]) * int(row["quantity"])
    cad = usd * cad_rate if cad_rate and cad_rate > 0 else None
    return usd, cad


def export_csv(path: str, rows: list[sqlite3.Row]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["name", "english_name", "set", "number", "language", "variant", "grade", "quantity", "price_usd", "added_at"]
        )
        for row in rows:
            writer.writerow(
                [
                    row["name"],
                    row["english_name"],
                    row["set_name"],
                    row["number"],
                    row["language"],
                    row["variant"],
                    row["grade"],
                    row["quantity"],
                    row["price_usd"] if row["price_usd"] is not None else "",
                    row["added_at"],
                ]
            )
