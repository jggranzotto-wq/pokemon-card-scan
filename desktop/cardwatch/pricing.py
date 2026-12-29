"""Prices for a known card.

TCGPlayer market numbers come from the free pokemontcg.io snapshot, with
TCGdex as a second free snapshot of the same TCGPlayer market. Graded prices
are shown only when Collectr's official API returns one. Nothing here invents
a number.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlencode

from .http_util import get_json

COLLECTR_REGISTER_URL = "https://getcollectr.com/api"
COLLECTR_TERMS_URL = "https://getcollectr.com/api-terms-and-conditions.html"
COLLECTR_NOT_CONNECTED = (
    "Not connected. Add a key from the Collectr API portal in Settings. "
    "This app calls that official API only and does not scrape Collectr."
)

VARIANTS: list[tuple[str, str]] = [
    ("standard", "Standard / non-holo"),
    ("holo", "Holo"),
    ("reverse holo", "Reverse holo"),
    ("1st edition", "1st edition"),
    ("1st edition holo", "1st edition holo"),
    ("shadowless", "Shadowless"),
    ("unlimited", "Unlimited"),
    ("unknown", "Unknown"),
]

GRADES = [
    "Raw",
    "PSA 10",
    "PSA 9",
    "PSA 8",
    "PSA 7",
    "BGS 10",
    "BGS 9.5",
    "BGS 9",
    "CGC 10",
    "CGC 9.5",
    "CGC 9",
]

TCGDEX_VARIANT_KEYS = {
    "1st-edition": "1stEdition",
    "1st-edition-holofoil": "1stEditionHolofoil",
    "unlimited-holofoil": "unlimitedHolofoil",
    "reverse-holofoil": "reverseHolofoil",
    "holo": "holofoil",
}


def normalize_price_map(prices: dict | None) -> dict:
    """Accept pokemontcg.io rows and TCGdex kebab-case rows as one price table."""
    if not isinstance(prices, dict):
        return {}
    cleaned: dict[str, dict] = {}
    for key, row in prices.items():
        if not isinstance(row, dict):
            continue
        market = row.get("market")
        if not isinstance(market, (int, float)):
            market = row.get("marketPrice")
        if not isinstance(market, (int, float)) or not market > 0:
            continue
        mapped = TCGDEX_VARIANT_KEYS.get(str(key), str(key))
        cleaned[mapped] = {
            "market": float(market),
            "low": row.get("low", row.get("lowPrice")),
            "mid": row.get("mid", row.get("midPrice")),
            "high": row.get("high", row.get("highPrice")),
            "currency": row.get("currency") or "USD",
        }
    return cleaned


PREFERRED: dict[str, list[str]] = {
    "1st edition holo": ["1stEditionHolofoil", "1stEdition", "1st-edition-holofoil", "1st-edition"],
    "1st edition": ["1stEditionNormal", "1stEdition", "1stEditionHolofoil", "1st-edition", "1st-edition-holofoil"],
    "reverse holo": ["reverseHolofoil"],
    "holo": ["holofoil", "unlimitedHolofoil"],
    "shadowless": ["1stEditionHolofoil", "holofoil"],
    "unlimited": ["unlimitedHolofoil", "unlimited", "holofoil", "normal"],
    "standard": ["normal"],
    "unknown": ["holofoil", "reverseHolofoil", "1stEditionHolofoil", "unlimitedHolofoil", "normal"],
}

PRINTING_LABELS = {
    "holofoil": "Holofoil",
    "reverseHolofoil": "Reverse holofoil",
    "1stEditionHolofoil": "1st edition holofoil",
    "1stEditionNormal": "1st edition",
    "1stEdition": "1st edition",
    "1st-edition": "1st edition",
    "1st-edition-holofoil": "1st edition holofoil",
    "unlimitedHolofoil": "Unlimited holofoil",
    "unlimited": "Unlimited",
    "normal": "Normal",
}

NO_TCGPLAYER = "No TCGPlayer market price"
NO_GRADED = "No graded price available"


@dataclass
class Quote:
    source: str
    status: str
    amount_usd: float | None
    label: str
    detail: str
    external_id: str | None = None
    observed_at: str | None = None


@dataclass
class PriceView:
    headline_title: str
    headline_amount: str
    headline_detail: str
    headline_usd: float | None
    raw_title: str
    raw_amount: str
    raw_detail: str
    collectr_title: str
    collectr_amount: str
    collectr_detail: str
    cad_line: str


def normalize_variant(value: str | None) -> str:
    text = (value or "").strip().lower()
    if not text or text == "unknown":
        return "unknown"
    if "reverse" in text:
        return "reverse holo"
    if "shadowless" in text:
        return "shadowless"
    if ("1st" in text or "first edition" in text) and "holo" in text:
        return "1st edition holo"
    if "1st" in text or "first edition" in text:
        return "1st edition"
    if "unlimited" in text:
        return "unlimited"
    if text in {"normal", "standard"} or "non-holo" in text:
        return "standard"
    if "holo" in text:
        return "holo"
    return text[:40]


def variant_label(variant_id: str) -> str:
    for key, label in VARIANTS:
        if key == variant_id:
            return label
    return variant_id


def printing_label(key: str) -> str:
    return PRINTING_LABELS.get(key, key)


def is_graded(condition: str | None) -> bool:
    return bool(re.search(r"\b(PSA|BGS|CGC|SGC|ACE|TAG)\b", condition or "", re.I))


def _positive(row: dict | None) -> float | None:
    if not row:
        return None
    market = row.get("market")
    if isinstance(market, (int, float)) and market > 0:
        return float(market)
    return None


def pick_variant_price(prices: dict | None, variant: str | None) -> dict | None:
    """Match the web app: a reverse-holo request never borrows a holo price."""
    prices = normalize_price_map(prices)
    if not prices:
        return None
    normalized = normalize_variant(variant)
    keys = PREFERRED.get(normalized, PREFERRED["unknown"])
    for key in keys:
        market = _positive(prices.get(key))
        if market is not None:
            row = prices[key]
            return {"key": key, "market": market, "low": row.get("low"), "mid": row.get("mid"), "high": row.get("high"), "currency": row.get("currency") or "USD"}
    if normalized != "unknown":
        return None
    for key, row in prices.items():
        market = _positive(row if isinstance(row, dict) else None)
        if market is not None and isinstance(row, dict):
            return {"key": key, "market": market, "low": row.get("low"), "mid": row.get("mid"), "high": row.get("high"), "currency": row.get("currency") or "USD"}
    return None


def default_variant(rarity: str | None, prices: dict | None) -> str:
    """Scans price the Unlimited printing unless the user picks another edition."""
    return "unlimited"


def format_usd(amount: float | None) -> str:
    if amount is None:
        return ""
    return f"${amount:,.2f} USD"


def _source_detail(price_source: str, updated: str) -> str:
    source = price_source or "pokemontcg.io"
    if source == "tcgdex":
        base = "TCGdex snapshot of the TCGPlayer market (USD). Free source, no TCGPlayer key."
    else:
        base = "pokemontcg.io snapshot of the TCGPlayer market (USD). No paid TCGPlayer key."
    if updated:
        return f"{base} Dated {updated}."
    return base


def raw_tcg_quote(prices: dict | None, variant: str, price_source: str, updated: str) -> tuple[str, str, str, float | None]:
    picked = pick_variant_price(prices, variant)
    if not picked:
        return (
            f"TCGPlayer market · {variant_label(variant)}",
            NO_TCGPLAYER,
            "The free catalog has no market price for this printing. Nothing was invented.",
            None,
        )
    if str(picked.get("currency") or "USD").upper() == "EUR":
        amount = picked["market"]
        return (
            "Cardmarket",
            f"€{amount:,.2f} EUR",
            f"TCGdex Cardmarket price in euros. Not converted to USD. Dated {updated}." if updated else "TCGdex Cardmarket price in euros. Not converted to USD.",
            None,
        )
    title = f"TCGPlayer market · {printing_label(picked['key'])}"
    return title, format_usd(picked["market"]), _source_detail(price_source, updated), picked["market"]


def build_price_view(
    *,
    prices: dict | None,
    variant: str,
    grade: str,
    price_source: str,
    price_updated: str,
    collectr: Quote | None,
    cad_rate: float | None,
    cad_label: str,
) -> PriceView:
    raw_title, raw_amount, raw_detail, raw_usd = raw_tcg_quote(prices, variant, price_source, price_updated)
    collectr = collectr or Quote("collectr", "not_connected", None, "Collectr", COLLECTR_NOT_CONNECTED)
    graded = is_graded(grade)

    if not graded:
        headline_title = raw_title
        headline_amount = raw_amount
        headline_detail = raw_detail
        headline_usd = raw_usd
        shown_raw_title = ""
        shown_raw_amount = ""
        shown_raw_detail = ""
    else:
        graded_amount = collectr.amount_usd if collectr.status == "ok" and "graded" in collectr.label.lower() else None
        if graded_amount is not None:
            headline_title = collectr.label
            headline_amount = format_usd(graded_amount)
            headline_detail = collectr.detail
            headline_usd = graded_amount
        else:
            headline_title = f"Graded · {grade}"
            headline_amount = NO_GRADED
            headline_detail = (
                "No free graded-price source returned a number for this grade. "
                "The raw market below is not a graded price."
            )
            headline_usd = None
        shown_raw_title = f"Raw reference · {raw_title}"
        shown_raw_amount = raw_amount
        shown_raw_detail = raw_detail

    if headline_usd is not None and cad_rate and cad_rate > 0:
        cad = headline_usd * cad_rate
        cad_line = f"≈ ${cad:,.2f} CAD ({cad_label})"
    elif cad_rate:
        cad_line = ""
    else:
        cad_line = "CAD conversion unavailable (Frankfurter did not respond)."

    if collectr.status == "ok":
        collectr_amount = format_usd(collectr.amount_usd)
    elif collectr.status == "not_connected":
        collectr_amount = "Not connected"
    else:
        collectr_amount = collectr.label

    return PriceView(
        headline_title=headline_title,
        headline_amount=headline_amount,
        headline_detail=headline_detail,
        headline_usd=headline_usd,
        raw_title=shown_raw_title,
        raw_amount=shown_raw_amount,
        raw_detail=shown_raw_detail,
        collectr_title=collectr.label,
        collectr_amount=collectr_amount,
        collectr_detail=collectr.detail,
        cad_line=cad_line,
    )


def clean_tcgplayer_prices(tcgplayer: dict | None) -> tuple[dict, str, str]:
    if not isinstance(tcgplayer, dict):
        return {}, "", ""
    updated = str(tcgplayer.get("updatedAt") or "")
    url = str(tcgplayer.get("url") or "")
    cleaned: dict[str, dict] = {}
    for key, row in (tcgplayer.get("prices") or {}).items():
        if not isinstance(row, dict):
            continue
        market = row.get("market")
        if not isinstance(market, (int, float)) or not market > 0:
            continue
        cleaned[key] = {
            "market": float(market),
            "low": float(row["low"]) if isinstance(row.get("low"), (int, float)) else None,
            "mid": float(row["mid"]) if isinstance(row.get("mid"), (int, float)) else None,
            "high": float(row["high"]) if isinstance(row.get("high"), (int, float)) else None,
        }
    return cleaned, updated, url


def prices_from_tcgdex(body: object) -> tuple[dict, str]:
    """Pull TCGPlayer USD rows out of a TCGdex card payload. Skip EUR Cardmarket."""
    if not isinstance(body, dict):
        return {}, ""
    prices: dict[str, dict] = {}
    updated = ""
    for variant in body.get("variants_detailed") or []:
        if not isinstance(variant, dict):
            continue
        tcgplayer = (variant.get("pricing") or {}).get("tcgplayer") or {}
        if not isinstance(tcgplayer, dict):
            continue
        if tcgplayer.get("updated"):
            updated = str(tcgplayer["updated"])[:10]
        for key, row in tcgplayer.items():
            if key in {"unit", "updated"} or not isinstance(row, dict):
                continue
            market = row.get("marketPrice")
            if not isinstance(market, (int, float)) or not market > 0:
                continue
            prices[key] = {
                "market": float(market),
                "low": float(row["lowPrice"]) if isinstance(row.get("lowPrice"), (int, float)) else None,
                "mid": float(row["midPrice"]) if isinstance(row.get("midPrice"), (int, float)) else None,
                "high": float(row["highPrice"]) if isinstance(row.get("highPrice"), (int, float)) else None,
            }
    top = (body.get("pricing") or {}).get("tcgplayer") if isinstance(body.get("pricing"), dict) else None
    if isinstance(top, dict):
        if top.get("updated") and not updated:
            updated = str(top["updated"])[:10]
        for key, row in top.items():
            if key in {"unit", "updated"} or not isinstance(row, dict):
                continue
            market = row.get("marketPrice")
            if not isinstance(market, (int, float)) or not market > 0:
                continue
            prices.setdefault(
                key,
                {
                    "market": float(market),
                    "low": float(row["lowPrice"]) if isinstance(row.get("lowPrice"), (int, float)) else None,
                    "mid": float(row["midPrice"]) if isinstance(row.get("midPrice"), (int, float)) else None,
                    "high": float(row["highPrice"]) if isinstance(row.get("highPrice"), (int, float)) else None,
                },
            )
    return normalize_price_map(prices), updated


def cardmarket_prices(body: object) -> tuple[dict, str]:
    """Cardmarket EUR from TCGdex. This is not converted into US dollars."""
    if not isinstance(body, dict):
        return {}, ""
    market = (body.get("pricing") or {}).get("cardmarket") or {}
    if not isinstance(market, dict):
        return {}, ""
    amount = market.get("trend") or market.get("avg") or market.get("trend-holo") or market.get("avg-holo")
    if not isinstance(amount, (int, float)) or not amount > 0:
        return {}, ""
    updated = str(market.get("updated") or "")[:10]
    return {"holofoil": {"market": float(amount), "currency": "EUR"}}, updated


def _as_record(value: object) -> dict | None:
    return value if isinstance(value, dict) else None


def _as_number(value: object) -> float | None:
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            parsed = float(re.sub(r"[^0-9.]", "", value))
        except ValueError:
            return None
        if parsed > 0:
            return parsed
    return None


def _first_number(record: dict | None, keys: list[str]) -> float | None:
    if not record:
        return None
    for key in keys:
        amount = _as_number(record.get(key))
        if amount is not None:
            return amount
    nested = _as_record(record.get("price")) or _as_record(record.get("market"))
    if nested:
        for key in keys:
            amount = _as_number(nested.get(key))
            if amount is not None:
                return amount
    return None


_PRICE_KEYS = ["market_price", "marketPrice", "price", "market", "ungraded_price", "current_price"]


def _product_array(body: object) -> list:
    if isinstance(body, list):
        return body
    record = _as_record(body)
    if not record:
        return []
    for key in ("products", "data", "results", "items"):
        if isinstance(record.get(key), list):
            return record[key]
    return []


def parse_collectr_products(body: object) -> list[dict]:
    products = []
    for entry in _product_array(body):
        record = _as_record(entry)
        if not record:
            continue
        product_id = str(record.get("id") or record.get("product_id") or record.get("productId") or "").strip()
        name = str(record.get("name") or record.get("product_name") or record.get("productName") or "").strip()
        if not product_id or not name:
            continue
        set_name = str(record.get("set") or record.get("set_name") or record.get("setName") or "").strip()
        number = str(record.get("number") or record.get("card_number") or record.get("cardNumber") or "").strip()
        ungraded = _first_number(record, _PRICE_KEYS) or _first_number(_as_record(record.get("ungraded")), _PRICE_KEYS)
        graded = _first_number(_as_record(record.get("graded")), _PRICE_KEYS) or _first_number(
            _as_record(record.get("graded_price")), _PRICE_KEYS
        )
        products.append(
            {"id": product_id, "name": name, "setName": set_name, "number": number, "ungraded": ungraded, "graded": graded}
        )
    return products


def parse_collectr_price(body: object) -> tuple[float | None, float | None]:
    record = _as_record(body)
    data = _as_record(record.get("data") if record else None) or _as_record(record.get("product") if record else None) or record
    ungraded = _first_number(data, _PRICE_KEYS) or _first_number(_as_record(data.get("ungraded") if data else None), _PRICE_KEYS)
    graded = _first_number(_as_record(data.get("graded") if data else None), _PRICE_KEYS) or _first_number(
        _as_record(data.get("graded_price") if data else None), _PRICE_KEYS
    )
    return ungraded, graded


def score_collectr_product(product: dict, *, name: str, number: str, set_name: str) -> int:
    score = 0
    wanted = name.strip().lower()
    if not wanted:
        return 0
    product_name = product["name"].lower()
    if product_name == wanted:
        score += 5
    elif wanted in product_name:
        score += 3
    wanted_number = number.strip().lower()
    product_number = product["number"].lower()
    if wanted_number and product_number:
        wanted_base = wanted_number.split("/")[0].lstrip("0") or "0"
        product_base = product_number.split("/")[0].lstrip("0") or "0"
        if product_number == wanted_number or wanted_base == product_base:
            score += 5
    set_text = set_name.strip().lower()
    if set_text and set_text[:16] in product["setName"].lower():
        score += 3
    return score


def choose_collectr_product(products: list[dict], *, name: str, number: str, set_name: str) -> dict | None:
    ranked = sorted(
        ((score_collectr_product(product, name=name, number=number, set_name=set_name), product) for product in products),
        key=lambda item: item[0],
        reverse=True,
    )
    if not ranked:
        return None
    best_score, best = ranked[0]
    if number.strip() and best_score < 8:
        return None
    if not number.strip() and best_score < 6:
        return None
    return best


def _scrub(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "***")
    return text


def quote_collectr(
    *,
    name: str,
    number: str,
    set_name: str,
    grade: str,
    env: dict[str, str] | None = None,
    get_json_fn: Callable[..., object] | None = None,
) -> Quote:
    env = env if env is not None else os.environ
    key = (env.get("COLLECTR_API_KEY") or "").strip()
    if not key:
        return Quote("collectr", "not_connected", None, "Collectr", COLLECTR_NOT_CONNECTED)
    fetch = get_json_fn or get_json
    base = (env.get("COLLECTR_API_BASE") or "https://api.getcollectr.com").rstrip("/")
    search_path = (env.get("COLLECTR_SEARCH_PATH") or "/v1/catalog/search").strip()
    product_template = (env.get("COLLECTR_PRODUCT_PATH") or "/v1/catalog/products/{id}").strip()
    headers = {"Authorization": f"Bearer {key}", "X-Api-Key": key, "Accept": "application/json"}
    graded = is_graded(grade)
    try:
        query = urlencode(
            {
                "q": " ".join(part for part in (name, number, set_name, "pokemon") if part),
                "query": " ".join(part for part in (name, number, set_name) if part),
                "game": "pokemon",
            }
        )
        body = fetch(f"{base}{search_path}?{query}", headers=headers)
        chosen = choose_collectr_product(parse_collectr_products(body), name=name, number=number, set_name=set_name)
        if not chosen:
            return Quote(
                "collectr",
                "unavailable",
                None,
                "No Collectr match",
                "Collectr's catalog search did not return a confident match for this name, number, and set.",
            )
        product_path = product_template.replace("{id}", chosen["id"])
        detail = fetch(f"{base}{product_path}", headers=headers)
        ungraded, graded_amount = parse_collectr_price(detail)
        ungraded = ungraded if ungraded is not None else chosen["ungraded"]
        graded_amount = graded_amount if graded_amount is not None else chosen["graded"]
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if graded:
            if graded_amount is None:
                return Quote(
                    "collectr",
                    "unavailable",
                    None,
                    "Collectr",
                    "Collectr's product has no graded market price. The raw price was not substituted.",
                    external_id=chosen["id"],
                )
            return Quote(
                "collectr",
                "ok",
                graded_amount,
                f"Collectr graded market · {grade}",
                f"USD graded market from the Collectr partner API. Fetched {today}.",
                external_id=chosen["id"],
                observed_at=today,
            )
        if ungraded is None:
            return Quote(
                "collectr",
                "unavailable",
                None,
                "No Collectr price",
                "The matched Collectr product has no market price.",
                external_id=chosen["id"],
            )
        return Quote(
            "collectr",
            "ok",
            ungraded,
            "Collectr market",
            f"USD market price from the Collectr partner API. Fetched {today}.",
            external_id=chosen["id"],
            observed_at=today,
        )
    except Exception as error:
        message = _scrub(str(error), key)[:180]
        return Quote("collectr", "error", None, "Collectr lookup failed", message)


def fetch_usd_cad(env: dict[str, str] | None = None, get_json_fn: Callable[..., object] | None = None) -> tuple[float | None, str]:
    env = env if env is not None else os.environ
    override = (env.get("USD_CAD_RATE") or "").strip()
    if override:
        try:
            rate = float(override)
        except ValueError:
            rate = 0
        if rate > 0:
            return rate, f"USD→CAD {rate} from USD_CAD_RATE"
        return None, "USD_CAD_RATE is set but not a positive number."
    fetch = get_json_fn or get_json
    try:
        body = fetch("https://api.frankfurter.app/latest?from=USD&to=CAD")
    except Exception:
        return None, "CAD conversion unavailable"
    if not isinstance(body, dict):
        return None, "CAD conversion unavailable"
    rate = (body.get("rates") or {}).get("CAD")
    if not isinstance(rate, (int, float)) or rate <= 0:
        return None, "CAD conversion unavailable"
    date = body.get("date") or "daily"
    return float(rate), f"Frankfurter {date}, estimate"
