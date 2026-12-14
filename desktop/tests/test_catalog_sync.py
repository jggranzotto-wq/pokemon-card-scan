import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.cards import CatalogCard, open_db
from cardwatch.catalog import refresh_card_price, sync_catalog


def _png() -> bytes:
    image = np.zeros((80, 56, 3), dtype=np.uint8)
    image[:] = (30, 80, 200)
    ok, encoded = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError("png")
    return encoded.tobytes()


class CatalogSyncTests(unittest.TestCase):
    def test_one_bad_set_does_not_drop_the_rest(self):
        calls = []

        def list_one(meta):
            calls.append(meta["id"])
            if meta["id"] == "mcd19":
                return [], "none", "no cards"
            if meta["id"] == "boom":
                raise RuntimeError("pokemontcg.io timed out")
            return (
                [
                    {
                        "id": "base1-1",
                        "name": "Alakazam",
                        "number": "1",
                        "images": {"small": "mem://alakazam"},
                        "set": {"id": "base1", "name": "Base", "printedTotal": 102, "releaseDate": "1999/01/09"},
                    }
                ],
                "tcgdex",
                "",
            )

        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "catalog.sqlite")
            metas = [
                {"id": "base1", "name": "Base"},
                {"id": "mcd19", "name": "McDonald's Collection 2019"},
                {"id": "boom", "name": "Broken"},
            ]
            result = sync_catalog(
                path,
                set_metas=metas,
                list_one=list_one,
                fetch_image=lambda _url: _png(),
                refresh_prices=False,
                workers=1,
            )
            self.assertEqual(result["listed"], 1)
            self.assertEqual(result["skipped"], 1)
            self.assertEqual(result["errors"], 1)
            self.assertEqual(result["hashed"], 1)
            connection = open_db(path)
            stored = connection.execute("SELECT id, name FROM cards WHERE art_dhash IS NOT NULL").fetchall()
            statuses = dict(connection.execute("SELECT id, status FROM sets").fetchall())
            connection.close()
            self.assertEqual(stored, [("base1-1", "Alakazam")])
            self.assertEqual(statuses["base1"], "listed")
            self.assertEqual(statuses["mcd19"], "skipped")
            self.assertEqual(statuses["boom"], "error")

            again_calls = []

            def list_again(meta):
                again_calls.append(meta["id"])
                return [], "none", "no cards"

            again = sync_catalog(
                path,
                set_metas=metas,
                list_one=list_again,
                fetch_image=lambda _url: _png(),
                refresh_prices=False,
                workers=1,
            )
            self.assertEqual(again["listed"], 0)
            self.assertEqual(again["hashed"], 0)
            self.assertEqual(again["cached"], 1)
            self.assertEqual(again_calls, ["boom"])

    def test_shown_card_price_uses_tcgdex_when_pokemontcg_fails(self):
        import cardwatch.catalog as catalog

        def fake_get(url, **_kwargs):
            if "pokemontcg.io" in url:
                raise RuntimeError("HTTP 502")
            if "name=eq:" in url:
                return [{"id": "sv08.5-040", "name": "Sylveon", "localId": "040"}]
            return {
                "variants_detailed": [
                    {
                        "pricing": {
                            "tcgplayer": {
                                "updated": "2026-12-13T00:00:00Z",
                                "holofoil": {"marketPrice": 2.4, "lowPrice": 1.0, "midPrice": 2.0, "highPrice": 4.0},
                            }
                        }
                    }
                ]
            }

        card = CatalogCard(
            id="sv8pt5-40",
            name="Sylveon",
            set_name="Prismatic Evolutions",
            set_id="sv8pt5",
            number="40",
            printed_total="131",
            rarity="Rare",
            set_year=2025,
            image_small="",
            image_large="",
        )
        original = catalog.get_json
        catalog.get_json = fake_get
        try:
            refresh_card_price(card)
        finally:
            catalog.get_json = original
        self.assertEqual(card.price_source, "tcgdex")
        self.assertEqual(card.prices["holofoil"]["market"], 2.4)
        self.assertEqual(card.price_updated, "2026-12-13")


if __name__ == "__main__":
    unittest.main()
