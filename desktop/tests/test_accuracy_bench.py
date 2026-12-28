"""Exact-card benchmark on the stream fixtures."""

import sys
import unittest
from pathlib import Path

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cardwatch.cards import CatalogCard, CardIndex
from cardwatch.features import compute_features, decode_image
from cardwatch.http_util import get_bytes
from cardwatch.identify import identify_frame

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def _art(set_id: str, number: str):
    image = decode_image(
        get_bytes(
            f"https://images.pokemontcg.io/{set_id}/{number}_hires.png",
            headers={"Accept": "image/*"},
            timeout=30,
            attempts=3,
        )
    )
    if image is None:
        raise RuntimeError(f"{set_id}-{number}")
    return image


class AccuracyBenchTests(unittest.TestCase):
    def test_labeled_stream_frames(self):
        cases = [
            ("ninetales_base_stream.png", "base1-12", "Ninetales", "base1", "12", "102"),
            ("tauros_office_region.png", "ex6-16", "Tauros", "ex6", "16", "112"),
            ("mewtwo_gx_stream.png", "sm35-78", "Mewtwo-GX", "sm35", "78", "73"),
        ]
        hits = 0
        for filename, card_id, name, set_id, number, total in cases:
            frame = cv2.imread(str(FIXTURES / filename))
            art = _art(set_id, number)
            cards = [
                CatalogCard(card_id, name, set_id, set_id, number, total, "", 2004, "", ""),
                CatalogCard("base1-4", "Charizard", "Base", "base1", "4", "102", "", 1999, "", ""),
            ]
            index = CardIndex(cards, [compute_features(art), compute_features(frame)])
            match = identify_frame(frame, index, ocr=True)
            ok = match.best is not None and match.best.card.id == card_id and match.ocr_name == name
            hits += int(ok)
            print(f"bench {filename} -> {None if match.best is None else match.best.card.id} ocr={match.ocr_name!r} ok={ok}")
        capture = cv2.imread(str(FIXTURES / "office_last_capture.png"))
        visible = {"Infernape", "Darkrai", "Charizard", "Lugia"}
        cards = [
            CatalogCard("dp1-5", "Infernape", "Diamond & Pearl", "dp1", "5", "130", "", 2007, "", ""),
            CatalogCard("base1-4", "Charizard", "Base", "base1", "4", "102", "", 1999, "", ""),
            CatalogCard("ex7-4", "Darkrai", "Team Rocket Returns", "ex7", "4", "109", "", 2004, "", ""),
            CatalogCard("ex1-1", "Lugia", "Ruby & Sapphire", "ex1", "1", "109", "", 2003, "", ""),
        ]
        index = CardIndex(cards, [compute_features(capture) for _ in cards])
        match = identify_frame(capture, index, ocr=True)
        capture_ok = match.ocr_name in visible
        print(f"bench office_last_capture -> ocr={match.ocr_name!r} status={match.status} ok={capture_ok}")
        self.assertEqual(hits, 3)
        if not capture_ok:
            from cardwatch.ocr import read_holo_name
            print("capture holo", repr(read_holo_name(capture, fast=True)[:400]))
        self.assertTrue(capture_ok)
        print(f"bench exact {hits}/3 labeled, capture name {capture_ok}")
