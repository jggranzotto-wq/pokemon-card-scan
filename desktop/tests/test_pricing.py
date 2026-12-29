import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.collection_client import collection_payload
from cardwatch.cards import CatalogCard
from cardwatch.pricing import (
    NO_GRADED,
    NO_TCGPLAYER,
    build_price_view,
    choose_collectr_product,
    default_variant,
    parse_collectr_products,
    pick_variant_price,
    prices_from_tcgdex,
    quote_collectr,
)


def card(**kwargs) -> CatalogCard:
    base = dict(
        id="base1-4",
        name="Charizard",
        set_name="Base",
        set_id="base1",
        number="4",
        printed_total="102",
        rarity="Rare Holo",
        set_year=1999,
        image_small="https://images.pokemontcg.io/base1/4.png",
        image_large="",
        prices={"holofoil": {"market": 40.0, "low": 20.0, "mid": 30.0, "high": 80.0}},
        price_updated="2026/10/15",
        price_source="pokemontcg.io",
    )
    base.update(kwargs)
    return CatalogCard(**base)


class PricingTests(unittest.TestCase):
    def test_variant_does_not_borrow_another_printing(self):
        prices = {"holofoil": {"market": 40}, "reverseHolofoil": {"market": 8}}
        self.assertEqual(pick_variant_price(prices, "reverse holo")["key"], "reverseHolofoil")
        self.assertEqual(pick_variant_price(prices, "reverse holo")["market"], 8)
        self.assertIsNone(pick_variant_price({"holofoil": {"market": 40}}, "standard"))

    def test_raw_headline_and_graded_refusal(self):
        view = build_price_view(
            prices={"holofoil": {"market": 40}},
            variant="holo",
            grade="Raw",
            price_source="pokemontcg.io",
            price_updated="2026/10/15",
            collectr=None,
            cad_rate=1.4,
            cad_label="Frankfurter 2026-12-13, estimate",
        )
        self.assertEqual(view.headline_amount, "$40.00 USD")
        self.assertIn("2026/10/15", view.headline_detail)
        self.assertIn("56.00", view.cad_line)
        self.assertIn("Not connected", view.collectr_amount)

        graded = build_price_view(
            prices={"holofoil": {"market": 40}},
            variant="holo",
            grade="PSA 10",
            price_source="pokemontcg.io",
            price_updated="2026/10/15",
            collectr=None,
            cad_rate=1.4,
            cad_label="estimate",
        )
        self.assertEqual(graded.headline_amount, NO_GRADED)
        self.assertEqual(graded.headline_usd, None)
        self.assertIn("40.00", graded.raw_amount)
        self.assertNotIn("$0.00", graded.headline_amount)

    def test_missing_printing_is_not_zero(self):
        view = build_price_view(
            prices={"holofoil": {"market": 40}},
            variant="reverse holo",
            grade="Raw",
            price_source="pokemontcg.io",
            price_updated="",
            collectr=None,
            cad_rate=None,
            cad_label="",
        )
        self.assertEqual(view.headline_amount, NO_TCGPLAYER)
        self.assertIsNone(view.headline_usd)

    def test_collectr_requires_name_number_and_set(self):
        products = parse_collectr_products(
            {
                "products": [
                    {"id": "1", "name": "Pikachu", "setName": "Base", "number": "58", "marketPrice": 2},
                    {"id": "2", "name": "Charizard", "setName": "Base", "number": "4", "marketPrice": 90},
                ]
            }
        )
        chosen = choose_collectr_product(products, name="Charizard", number="4", set_name="Base")
        self.assertEqual(chosen["id"], "2")
        weak = choose_collectr_product(products, name="Charizard", number="15", set_name="Jungle")
        self.assertIsNone(weak)

        calls = []

        def fake_get(url, headers=None):
            calls.append(url)
            if "search" in url:
                return {"products": [{"id": "2", "name": "Charizard", "setName": "Base", "number": "4", "marketPrice": 90}]}
            return {"marketPrice": 91, "graded": {"marketPrice": 400}}

        raw = quote_collectr(
            name="Charizard",
            number="4/102",
            set_name="Base",
            grade="Raw",
            env={"COLLECTR_API_KEY": "secret-key"},
            get_json_fn=fake_get,
        )
        self.assertEqual(raw.status, "ok")
        self.assertEqual(raw.amount_usd, 91)
        self.assertNotIn("secret-key", raw.detail)

        graded = quote_collectr(
            name="Charizard",
            number="4/102",
            set_name="Base",
            grade="PSA 10",
            env={"COLLECTR_API_KEY": "secret-key"},
            get_json_fn=fake_get,
        )
        self.assertEqual(graded.amount_usd, 400)
        self.assertIn("graded", graded.label.lower())

        disconnected = quote_collectr(name="Charizard", number="4", set_name="Base", grade="Raw", env={})
        self.assertEqual(disconnected.status, "not_connected")
        self.assertIsNone(disconnected.amount_usd)

    def test_tcgdex_price_rows(self):
        prices, updated = prices_from_tcgdex(
            {
                "variants_detailed": [
                    {
                        "pricing": {
                            "cardmarket": {"avg": 10, "unit": "EUR"},
                            "tcgplayer": {
                                "updated": "2026-12-13T00:00:00Z",
                                "holofoil": {"marketPrice": 12.5, "lowPrice": 9, "midPrice": 11, "highPrice": 20},
                            },
                        }
                    }
                ]
            }
        )
        self.assertEqual(prices["holofoil"]["market"], 12.5)
        self.assertEqual(updated, "2026-12-13")
        self.assertNotIn("cardmarket", prices)

    def test_default_variant_is_unlimited(self):
        self.assertEqual(default_variant("Rare Holo", {"holofoil": {"market": 3}}), "unlimited")
        self.assertEqual(default_variant("1st Edition Holofoil", {"1stEditionHolofoil": {"market": 90}}), "unlimited")
        picked = pick_variant_price(
            {"1stEditionHolofoil": {"market": 90}, "unlimitedHolofoil": {"market": 12}},
            "unlimited",
        )
        self.assertEqual(picked["market"], 12)
        self.assertNotEqual(picked["key"], "1stEditionHolofoil")
        tcgdex = {"1st-edition": {"market": 35.49}, "unlimited": {"market": 24.78}}
        self.assertEqual(pick_variant_price(tcgdex, "unlimited")["market"], 24.78)
        self.assertEqual(pick_variant_price(tcgdex, "1st edition")["market"], 35.49)
        kebab = {"1st-edition": {"marketPrice": 17.07}, "unlimited": {"marketPrice": 9.1}}
        self.assertEqual(pick_variant_price(kebab, "unlimited")["market"], 9.1)
        self.assertEqual(pick_variant_price(kebab, "1st edition")["market"], 17.07)

    def test_collection_payload_uses_tracker_fields(self):
        payload = collection_payload(card(), "holo", "PSA 10")
        self.assertEqual(payload["catalogId"], "base1-4")
        self.assertEqual(payload["variant"], "holo")
        self.assertEqual(payload["condition"], "PSA 10")
        self.assertEqual(payload["printedNumber"], "4/102")
        raw = collection_payload(card(), "holo", "Raw")
        self.assertEqual(raw["condition"], "NM")


if __name__ == "__main__":
    unittest.main()
