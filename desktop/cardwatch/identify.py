"""Fuse the straightened card, the local catalog, and optional OCR.

A frame becomes a locked match only when the best card is close and clearly
ahead of the next one. A near tie stays uncertain so a similar printing is
not silently treated as the card in the picture.
"""

from __future__ import annotations

import re
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from difflib import SequenceMatcher

import cv2
import numpy as np

from .cards import CardIndex, CatalogCard
from .detect import Detection, detect_candidates, inset_polygon, warp_quad, warp_quad_for_ocr
from .features import compute_features
from .slab import parse_slab
from .ocr import (
    SET_CODES,
    OcrRead,
    catalog_name_in_text,
    numbers_match,
    read_card,
    read_number_strip,
    read_holo_name,
    read_scene,
    sharpness,
    upscale_for_ocr,
)

# Tuned on stream-like renders of real catalog art. A wrong auto-lock is worse
# than leaving the frame uncertain.
MAX_DISTANCE = 0.40
LOCK_DISTANCE = 0.30
LOCK_MARGIN = 0.045


@dataclass
class Candidate:
    card: CatalogCard
    distance: float
    label: str = ""


@dataclass
class FrameMatch:
    status: str
    confidence: float
    best: Candidate | None
    alternatives: list[Candidate] = field(default_factory=list)
    ocr_number: str = ""
    ocr_name: str = ""
    ocr_crop: str = ""
    detection: Detection | None = None
    margin: float = 0.0
    signals: str = ""
    note: str = ""


def _confidence(best: float, margin: float) -> float:
    similarity = max(0.0, 1.0 - best / 0.42)
    margin_score = min(1.0, max(0.0, margin) / 0.10)
    return max(0.0, min(1.0, 0.62 * similarity + 0.38 * margin_score))


# Team Rocket and gym-leader cards put the owner in front of the Pokémon name.
OWNER_PREFIXES = (
    "dark",
    "light",
    "brock's",
    "misty's",
    "erika's",
    "lt. surge's",
    "koga's",
    "sabrina's",
    "blaine's",
    "giovanni's",
    "rocket's",
)


def _fold_name(value: str) -> str:
    from .cards import canonical_card_name

    return " ".join(canonical_card_name(value).replace("-", " ").split())


def _owner_prefix(name: str) -> str:
    folded = _fold_name(name)
    for prefix in OWNER_PREFIXES:
        if folded == prefix or folded.startswith(prefix + " "):
            return prefix
    return ""


def _longer_name_exists(name: str, names: list[str] | None) -> bool:
    """Sylveon is not a finished read when the catalog also has Sylveon ex."""
    if not names:
        return False
    folded = _fold_name(name)
    return any(_fold_name(other).startswith(folded + " ") for other in names)


def names_agree(guess: str, card_name: str, minimum: float = 0.85) -> bool:
    """True when the OCR name is the same card name, including Dark / Light owners."""
    left = _fold_name(guess)
    right = _fold_name(card_name)
    if not left or not right:
        return False
    if _owner_prefix(left) != _owner_prefix(right):
        return False
    if left == right:
        return True
    return SequenceMatcher(None, left, right).ratio() >= minimum


def _name_agrees(guess: str, card_name: str) -> bool:
    return names_agree(guess, card_name)


def _rank(index: CardIndex, features, ocr: OcrRead | None) -> list[Candidate]:
    # An empty name needs a wider visual short list before artwork and CLIP re-rank it.
    limit = 8 if ocr and (ocr.number or ocr.name_guess) else 24
    nearest = index.nearest(features, limit=limit)
    pooled: dict[str, Candidate] = {card.id: Candidate(card, dist) for card, dist in nearest}
    best_visual = nearest[0][1] if nearest else 1.0
    if ocr and ocr.number:
        for card, dist in index.distance_for_ids(
            features, {item.id for item in index.rows_matching_number(ocr.number, ocr.total)}
        ):
            agrees = numbers_match(card.number, ocr.number)
            close = dist <= best_visual + 0.10 and dist <= MAX_DISTANCE
            if agrees and close:
                pooled[card.id] = Candidate(card, dist * 0.82)
    if ocr and ocr.name_guess:
        for card_id, candidate in list(pooled.items()):
            if _name_agrees(ocr.name_guess, candidate.card.name):
                pooled[card_id] = Candidate(candidate.card, candidate.distance * 0.94)
    ranked = sorted(pooled.values(), key=lambda item: item.distance)
    return ranked[:limit]


def _number_and_total(card: CatalogCard, ocr: OcrRead) -> bool:
    if not ocr.number or not numbers_match(card.number, ocr.number):
        return False
    if ocr.total.isdigit():
        return str(card.printed_total) == str(int(ocr.total))
    return True


def rank_by_name(index: CardIndex, features, name: str, ocr: OcrRead, detection: Detection | None) -> FrameMatch:
    """A readable Pokémon name limits the search to that name's printings."""
    pool = index.same_name(name)
    code = (ocr.set_code or "").upper()
    mapped = SET_CODES.get(code, "")
    if code:
        narrowed = [
            card
            for card in pool
            if card.set_id == mapped
            or code.casefold() in (card.set_id or "").casefold()
            or code.casefold() in (card.set_name or "").casefold()
        ]
        if narrowed:
            pool = narrowed
    if not pool:
        return FrameMatch("no_card", 0.0, None, ocr_name=name, detection=detection)
    ranked_pairs = index.distance_for_ids(features, {card.id for card in pool})
    if not ranked_pairs:
        return FrameMatch("no_card", 0.0, None, ocr_name=name, detection=detection)
    exact = [pair for pair in ranked_pairs if _number_and_total(pair[0], ocr)]
    if len(exact) == 1 and exact[0][1] <= 0.62:
        card, dist = exact[0]
        others = [pair for pair in ranked_pairs if pair[0].id != card.id]
        margin = (others[0][1] - dist) if others else 0.2
        return FrameMatch(
            status="matched",
            confidence=0.9,
            best=Candidate(card, dist),
            alternatives=[Candidate(item, distance) for item, distance in ([exact[0]] + others)[:5]],
            ocr_number=ocr.number,
            ocr_name=name,
            detection=detection,
            margin=margin,
        )
    ranked = [Candidate(card, dist) for card, dist in ranked_pairs]
    if detection is not None and not ocr.number:
        from .artwork import rerank_by_artwork

        artwork = rerank_by_artwork(detection.warp, ranked, cache_only=True)
        if artwork:
            ranked = artwork
    ranked = ranked[:8]
    best = ranked[0]
    second = ranked[1].distance if len(ranked) > 1 else best.distance + 0.2
    margin = second - best.distance
    # The name is known, so show that Pokémon even when the photo hashes poorly.
    # Lock only when this printing is clearly ahead of the other printings.
    confidence = _confidence(min(best.distance, 0.45), margin)
    # The name is already known. Price the best image match among that name's
    # printings. Other printings stay in the list as one-click alternatives.
    # A name read prices the card. Call it Matched only when the picture is
    # also close, so a dropped "ex" does not lock the wrong printing.
    number_hit = bool(ocr.number) and numbers_match(best.card.number, ocr.number)
    if number_hit and names_agree(name, best.card.name):
        status = "matched"
        confidence = max(confidence, 0.86)
    elif names_agree(name, best.card.name) and not _longer_name_exists(name, index.all_names()) and len(pool) == 1:
        status = "matched"
        confidence = max(confidence, 0.72)
    elif names_agree(name, best.card.name) and not _longer_name_exists(name, index.all_names()) and margin >= 0.04 and best.distance <= 0.28:
        status = "matched"
        confidence = max(confidence, 0.72)
    else:
        # A clean catalog name is enough to show the top printing.
        status = "uncertain"
        confidence = max(confidence, 0.45)
    return FrameMatch(
        status=status,
        confidence=confidence,
        best=best,
        alternatives=ranked,
        ocr_number=ocr.number,
        ocr_name=name,
        detection=detection,
        margin=margin,
    )


def _ocr_contradicts(ranked: list[Candidate], ocr: OcrRead | None) -> bool:
    if not ocr or not ocr.number or not ranked:
        return False
    best = ranked[0]
    if numbers_match(best.card.number, ocr.number):
        return False
    for other in ranked[1:4]:
        if numbers_match(other.card.number, ocr.number) and other.distance <= best.distance + 0.08:
            return True
    return False


def match_features(index: CardIndex, features, ocr: OcrRead | None = None, detection: Detection | None = None) -> FrameMatch:
    if len(index) == 0:
        return FrameMatch("no_card", 0.0, None, detection=detection)
    ranked = _rank(index, features, ocr)
    if not ranked:
        return FrameMatch("no_card", 0.0, None, detection=detection)
    best = ranked[0]
    second = ranked[1].distance if len(ranked) > 1 else best.distance + 0.2
    margin = second - best.distance
    confidence = _confidence(best.distance, margin)
    if best.distance > MAX_DISTANCE:
        # OCR missed the name. Keep the closest printing as a best guess.
        status = "uncertain"
        confidence = min(confidence, 0.35)
    elif best.distance <= LOCK_DISTANCE and margin >= LOCK_MARGIN and confidence >= 0.64 and not _ocr_contradicts(ranked, ocr):
        status = "matched"
    else:
        status = "uncertain"
        confidence = min(confidence, 0.63)
    return FrameMatch(
        status=status,
        confidence=confidence,
        best=best,
        alternatives=ranked[:12],
        ocr_number=ocr.number if ocr else "",
        ocr_name=ocr.name_guess if ocr else "",
        detection=detection,
        margin=margin,
    )


def _variant_warps(frame, detection: Detection) -> list[Detection]:
    variants = [detection]
    for fraction in (0.07, 0.12):
        polygon = inset_polygon(detection.polygon, fraction)
        warp = warp_quad(frame, polygon)
        if warp is not None:
            variants.append(Detection(warp=warp, polygon=polygon, score=detection.score))
    return variants


def _expand_polygon(polygon: np.ndarray, fraction: float) -> np.ndarray:
    pts = np.asarray(polygon, dtype=np.float32).reshape(-1, 2)
    center = pts.mean(axis=0)
    return center + (pts - center) * (1.0 + fraction)


def _ocr_warp(frame, detection: Detection) -> np.ndarray:
    """Straighten the card large enough to read, including a little of the bottom edge."""
    expanded = _expand_polygon(detection.polygon, 0.06)
    warped = warp_quad_for_ocr(frame, expanded)
    if warped is not None:
        return warped
    return upscale_for_ocr(detection.warp)


def _card_name(frame, detections: list[Detection], names: list[str]) -> tuple[str, OcrRead, str]:
    from .ocr import _overlay_text

    height, width = frame.shape[:2]
    frame_area = float(max(1, height * width))

    def area(detection: Detection) -> float:
        pts = detection.polygon.reshape(4, 2)
        return float(cv2.contourArea(pts.astype("float32")))

    # A full-region quad reads the stream banner. Prefer the held card.
    ordered = sorted(detections, key=area, reverse=True)
    usable = [item for item in ordered if 0.06 * frame_area <= area(item) <= 0.72 * frame_area]
    for detection in (usable or ordered)[:3]:
        warp = _ocr_warp(frame, detection)
        card_top = warp[: max(1, int(warp.shape[0] * 0.22))]
        name_band = card_top[:, : max(1, int(card_top.shape[1] * 0.78))]
        card_read = read_scene(name_band)
        text = f"{card_read.name_guess}\n{card_read.text}"
        if _overlay_text(text) or "shipping will" in text.casefold():
            continue
        named = catalog_name_in_text(text, names, strict=True) or ""
        if not named:
            holo = read_holo_name(name_band, fast=True)
            if not _overlay_text(holo):
                named = catalog_name_in_text(holo, names, strict=True) or ""
                if named:
                    card_read = OcrRead(holo, "", "", named, True)
        if named:
            return named, card_read, "card-top"
    return "", OcrRead("", "", "", "", False), ""


def _prefer_name(card_name: str, scene_name: str) -> str:
    """Keep the longer printed name when the card read only caught the species."""
    if card_name and scene_name:
        card_fold = card_name.casefold()
        scene_fold = scene_name.casefold()
        if card_fold in scene_fold and len(scene_fold) > len(card_fold):
            return scene_name
        return card_name
    return card_name or scene_name


def _fast_name(frame, detections: list[Detection], names: list[str]) -> tuple[str, OcrRead, str]:
    """Cheap name read for the watch loop. The card is read before the stream banner."""
    named, card_read, crop = _card_name(frame, detections, names)
    scene_read = read_scene(frame)
    scene_name = catalog_name_in_text(f"{scene_read.name_guess}\n{scene_read.text}", names) or ""
    chosen = _prefer_name(named, scene_name)
    if chosen and chosen == named:
        return chosen, card_read, crop or "card-top"
    if chosen:
        return chosen, scene_read, "region"
    return "", scene_read, "region"


def _read_frame_number(frame, detections: list[Detection], fast: bool = False) -> OcrRead:
    height, width = frame.shape[:2]
    frame_area = float(max(1, height * width))

    def area(detection: Detection) -> float:
        pts = detection.polygon.reshape(4, 2)
        return float(cv2.contourArea(pts.astype("float32")))

    ordered = sorted(detections, key=area, reverse=True)
    usable = [item for item in ordered if 0.06 * frame_area <= area(item) <= 0.85 * frame_area]
    for detection in (usable or ordered)[: 1 if fast else 2]:
        strip = read_number_strip(_ocr_warp(frame, detection), fast=fast)
        if strip.number:
            return strip
    return OcrRead("", "", "", "", True)


def identify_frame(frame, index: CardIndex, *, ocr: bool = False, fast: bool = False) -> FrameMatch:
    if len(index) == 0:
        return FrameMatch("no_card", 0.0, None)
    _stage_ms.update({"ocr_ms": 0, "embed_ms": 0, "gemini_ms": 0})
    detections = detect_candidates(frame, limit=3)
    if not detections:
        return FrameMatch("no_card", 0.0, None)
    if ocr:
        early = _gemini_first(frame, index, detections)
        if early is not None:
            return early
        from .gemini import last_scan_log

        if "reason=quota" in last_scan_log():
            return _quota_choices(frame, index, detections)
    names = index.all_names() if ocr else []
    named = ""
    scene_read = OcrRead("", "", "", "", False)
    ocr_crop = ""
    if ocr:
        if fast:
            named, scene_read, ocr_crop = _fast_name(frame, detections, names)
        else:
            named, card_read, ocr_crop = _card_name(frame, detections, names)
            scene_read = card_read if named else read_scene(frame)
            scene_name = "" if named else (catalog_name_in_text(f"{scene_read.name_guess}\n{scene_read.text}", names) or "")
            if not named:
                scene_read = read_scene(frame)
                scene_name = catalog_name_in_text(f"{scene_read.name_guess}\n{scene_read.text}", names) or ""
            named = _prefer_name(named, scene_name)
            if named and not ocr_crop:
                ocr_crop = "region"
            if not named:
                band = frame[: max(1, int(frame.shape[0] * 0.15))]
                band_read = read_scene(band)
                named = catalog_name_in_text(f"{band_read.name_guess}\n{band_read.text}", names) or ""
                ocr_crop = "region-top"
                if named:
                    scene_read = band_read
                elif detections:
                    for detection in detections:
                        card_top = detection.warp[: max(1, int(detection.warp.shape[0] * 0.20))]
                        # Price stickers often cover the right side of the name.
                        name_band = card_top[:, : max(1, int(card_top.shape[1] * 0.72))]
                        card_read = read_scene(name_band)
                        named = catalog_name_in_text(f"{card_read.name_guess}\n{card_read.text}", names) or ""
                        ocr_crop = "card-top"
                        if not named:
                            holo = read_holo_name(name_band, fast=True)
                            named = catalog_name_in_text(holo, names) or ""
                            ocr_crop = "card-top-holo"
                            if named:
                                card_read = OcrRead(holo, "", "", named, True)
                        if named:
                            scene_read = card_read
                            break
                    if not named:
                        holo = read_holo_name(frame, fast=True)
                        named = catalog_name_in_text(holo, names) or ""
                        if not named:
                            half = frame[: max(1, frame.shape[0] // 2)]
                            holo = read_holo_name(half, fast=False)
                            named = catalog_name_in_text(holo, names) or ""
                        ocr_crop = "region-holo"
                        if named:
                            scene_read = OcrRead(holo, scene_read.number, scene_read.total, named, True, scene_read.set_code)
        if not scene_read.number:
            strip = _read_frame_number(frame, detections, fast=fast)
            if strip.number and _number_fits(index, named, strip):
                scene_read.number = strip.number
                scene_read.total = strip.total
                scene_read.set_code = strip.set_code or scene_read.set_code
    slab = parse_slab(scene_read.text) if ocr else None
    if slab and slab.name and not named:
        named = catalog_name_in_text(slab.name, names) or ""
    winner: FrameMatch | None = None
    ocr_calls = 0
    variants: list[Detection] = []
    for detection in detections:
        variants.extend(_variant_warps(frame, detection)[:2])
    for variant in variants:
        read = scene_read
        variant_name = named
        if ocr and not fast and not variant_name and ocr_calls < 2:
            ocr_calls += 1
            read = read_card(variant.warp)
            if read.available:
                variant_name = catalog_name_in_text(f"{read.name_guess}\n{read.text}", names) or ""
                if variant_name and not scene_read.number:
                    scene_read = read
        features = compute_features(variant.warp)
        if variant_name:
            current = rank_by_name(index, features, variant_name, read if read.number else scene_read, variant)
        else:
            current = match_features(index, features, None, variant)
        current.ocr_crop = ocr_crop or ("quad" if variant_name else "")
        if winner is None or _better(current, winner):
            winner = current
    winner = winner or FrameMatch("no_card", 0.0, None)
    if (
        ocr
        and not fast
        and winner.detection is not None
        and not winner.ocr_number
        and sharpness(winner.detection.warp) >= 35
    ):
        strip = read_number_strip(winner.detection.warp)
        if strip.number:
            winner.ocr_number = strip.number
        if strip.number and winner.ocr_name:
            refined = rank_by_name(index, compute_features(winner.detection.warp), winner.ocr_name, strip, winner.detection)
            if refined.best is not None:
                winner = refined
    if winner.best is None and slab is not None:
        winner.note = slab.summary
        winner.ocr_name = slab.name or winner.ocr_name
    winner.ocr_crop = winner.ocr_crop or ocr_crop
    if named and winner.best is not None and winner.best.card.name.casefold() != named.casefold():
        features = compute_features(winner.detection.warp) if winner.detection is not None else None
        if features is not None:
            winner = rank_by_name(index, features, named, scene_read, winner.detection)
            winner.ocr_crop = ocr_crop
    # Empty OCR still gets a picture match: artwork hashes already cover the
    # catalog, then cached art and CLIP re-rank the short list.
    image_only = not named
    if winner.detection is not None and winner.alternatives and (image_only or not fast):
        from .artwork import rerank_by_artwork

        reranked = rerank_by_artwork(winner.detection.warp, list(winner.alternatives), cache_only=True)
        if reranked:
            winner.alternatives = reranked
            winner.best = reranked[0]
            if image_only and winner.status == "no_card":
                winner.status = "uncertain"
    if named:
        winner = _constrain_named_printings(winner, index, scene_read)
    elif image_only or not fast:
        winner = _rerank_embeddings(winner, index, cache_only=True)
        if image_only and winner.best is not None and winner.status == "no_card":
            winner.status = "uncertain"
            winner.confidence = min(max(winner.confidence, 0.28), 0.45)
    local = confirm_named_match(winner, index.all_names() if ocr else None)
    from .gemini import gemini_key

    if gemini_key() and local.status == "matched":
        # No Gemini name means the picture is only a guess. Show the top 3.
        local.status = "uncertain"
        local.confidence = min(local.confidence, 0.62)
        local.alternatives = (local.alternatives or ([local.best] if local.best else []))[:3]
        local.note = local.note or "Uncertain. Pick one."
    return apply_gemini_match(frame, index, local)


def _vision_set_matches(card: CatalogCard, set_name: str) -> bool:
    aliases = {
        "sun moon": "sm1",
        "sun base": "sm1",
        "sun and moon": "sm1",
    }
    alias = aliases.get(" ".join((set_name or "").casefold().replace("&", " ").replace("-", " ").split()))
    if alias and (card.set_id or "").casefold() == alias:
        return True
    wanted = " ".join((set_name or "").casefold().replace("-", " ").split())
    have = " ".join(f"{card.set_name} {card.set_id}".casefold().replace("-", " ").split())
    if not wanted:
        return False
    card_set = " ".join((card.set_name or "").casefold().split())
    if wanted == card_set or wanted == " ".join((card.set_id or "").casefold().split()):
        return True
    # "Base" must not match "Expedition Base Set" just because the word base appears.
    if card_set and card_set not in {"base", "set"} and (card_set == wanted or wanted.startswith(card_set + " ") or wanted.endswith(" " + card_set)):
        return True
    skip = {"base", "set", "the", "pokemon", "tcg"}
    tokens = [token for token in wanted.split() if token not in skip]
    return bool(tokens) and all(token in have for token in tokens)


def _printings_for_language(cards: list[CatalogCard], language: str, visible_name: str) -> list[CatalogCard]:
    """Gemini's language is a hint. English printed text keeps the English card."""
    latin = bool(re.search(r"[A-Za-z]", visible_name or "")) and not re.search(
        r"[\u3040-\u30ff\u4e00-\u9fff]", visible_name or ""
    )
    english = [card for card in cards if _language_ok(card, "en")]
    if latin and english:
        return english
    filtered = [card for card in cards if _language_ok(card, language or "en")]
    return filtered or english


def _language_ok(card: CatalogCard, language: str) -> bool:
    card_language = (getattr(card, "language", "") or "en").casefold()
    if language == "ja":
        return card_language == "ja"
    if language == "zh":
        return card_language in {"zh", "zh-cn", "zh-tw"}
    if language == "en":
        return card_language in {"", "en"}
    return True


def map_vision_card(index: CardIndex, vision) -> CatalogCard | None:
    """Map a Gemini reading onto one catalog printing."""
    from .ocr import parse_collector

    name = (vision.name or "").strip()
    if not name or name.casefold() == "unknown":
        return None
    if (vision.set_name or "").strip().casefold() == "unknown":
        vision.set_name = ""
    if (vision.collector_number or "").strip().casefold() == "unknown":
        vision.collector_number = ""
    number, total, _code = parse_collector(vision.collector_number or "")
    if not number:
        raw = (vision.collector_number or "").split("/", 1)[0].strip().upper().replace(" ", "")
        raw = raw.replace("SWSH0", "SWSH").replace("TG0", "TG").replace("RC0", "RC")
        if raw.isdigit():
            number = str(int(raw))
        else:
            number = raw
    hits = [card for card in index.same_name(name)]
    if not hits:
        query = " ".join(part for part in (name, vision.set_name, number) if part)
        hits = index.search_text(query, limit=12)
    language = (vision.language or "").strip().casefold()
    pool = _printings_for_language(hits, language, name)
    if language in {"ja", "zh"} and not pool:
        return None
    if not pool:
        pool = hits
    # Gemini's set beats a local OCR number. "Expedition Base Set" is ecard1.
    set_name = (vision.set_name or "").strip()
    if set_name:
        named_set = [card for card in pool if _vision_set_matches(card, set_name)]
        if named_set:
            pool = named_set
        elif number:
            # The named set has no printing of this card. Do not fall back to another set.
            return None
    if number:
        numbered = [card for card in pool if numbers_match(card.number, number)]
        if total.isdigit():
            exact = [card for card in numbered if str(card.printed_total).lstrip("0") == str(int(total))]
            if exact:
                numbered = exact
        if numbered:
            pool = numbered
        elif set_name and len(pool) == 1:
            pass
        elif set_name:
            return pool[0] if len({card.set_id for card in pool}) == 1 and len(pool) == 1 else None
    name_hits = [card for card in pool if names_agree(name, card.name) or card.name.casefold() == name.casefold()]
    if not name_hits:
        name_hits = [
            card
            for card in pool
            if SequenceMatcher(None, name.casefold(), card.name.casefold()).ratio() >= 0.78
            or SequenceMatcher(None, name.casefold(), (card.english_name or "").casefold()).ratio() >= 0.78
        ]
    if name_hits:
        pool = name_hits
    elif number:
        # A collector number can confirm the printing when the printed name is slightly off.
        numbered = [card for card in pool if numbers_match(card.number, number)]
        if len(numbered) == 1:
            pool = numbered
        else:
            return None
    else:
        return None
    return pool[0] if pool else None


def _same_printing(left: CatalogCard | None, right: CatalogCard | None) -> bool:
    if left is None or right is None:
        return False
    if left.id == right.id:
        return True
    return names_agree(left.name, right.name) and numbers_match(left.number, right.number) and left.set_id == right.set_id


_stage_ms = {"ocr_ms": 0, "embed_ms": 0, "gemini_ms": 0}


def last_stage_timing() -> dict[str, int]:
    return dict(_stage_ms)


def _quota_choices(frame, index: CardIndex, detections: list[Detection]) -> FrameMatch:
    """Quota means no Gemini name. Show three visual choices and do not lock."""
    chosen = detections[0]
    features = compute_features(chosen.warp)
    nearest = index.nearest(features, limit=3)
    alternatives = [Candidate(card, distance) for card, distance in nearest]
    best = alternatives[0] if alternatives else None
    return FrameMatch(
        "uncertain",
        0.4,
        best,
        alternatives,
        detection=chosen,
        note="AI quota reached",
    )


def _gemini_first(frame, index: CardIndex, detections: list[Detection]) -> FrameMatch | None:
    """Use a confident Gemini name before local OCR. A failed set map stays on that name."""
    from .gemini import gemini_key, note_catalog_result, read_card_vision

    if not gemini_key():
        return None
    chosen = detections[0]
    for detection in detections:
        height, width = detection.warp.shape[:2]
        if height >= width:
            chosen = detection
            break
    started = time.perf_counter()
    vision = read_card_vision(chosen.warp, frame)
    _stage_ms["gemini_ms"] = int((time.perf_counter() - started) * 1000)
    if vision is None or not vision.name:
        return None
    if vision.confidence > 0 and vision.confidence < 0.55:
        return None
    # Set and number are trusted only when the full printed number, prefix included,
    # resolves to a card with Gemini's name. Otherwise rank every printing of that name.
    ranked = _rank_gemini_name(index, chosen, vision)
    if ranked is None:
        note_catalog_result("none", False)
        return FrameMatch(
            "uncertain",
            0.4,
            None,
            ocr_name=vision.name,
            ocr_crop="gemini",
            detection=chosen,
            note=f"Gemini read {vision.name}, but no catalog printing matched.",
        )
    note_catalog_result(ranked.best.card.id if ranked.best is not None else "none", False)
    return ranked


def _collector_number(value: str) -> str:
    raw = (value or "").strip().upper().replace(" ", "")
    if raw.isdigit():
        return str(int(raw))
    return raw


def _secret_printing(number: str, total: str) -> bool:
    return bool(number.isdigit() and total.isdigit() and int(number) > int(total))


def _rank_gemini_name(index: CardIndex, detection: Detection, vision) -> FrameMatch | None:
    """Rank only the Gemini name. Never fall back to a different OCR name."""
    from .ocr import parse_collector

    language = (vision.language or "en").strip().casefold()
    named = index.same_name(vision.name)
    pool = _printings_for_language(named, language, vision.name)
    if not pool:
        return None
    embed_started = time.perf_counter()
    features = compute_features(detection.warp)
    pairs = index.distance_for_ids(features, {card.id for card in pool})
    pairs = _clip_named(detection.warp, [Candidate(card, dist) for card, dist in pairs])
    _stage_ms["embed_ms"] = int((time.perf_counter() - embed_started) * 1000)
    number, total, _code = parse_collector(vision.collector_number or "")
    if not number:
        number = (vision.collector_number or "").split("/", 1)[0].strip()
    numbered = [card for card in pool if _collector_number(card.number) == _collector_number(number)]
    if number and len(numbered) == 1:
        card = numbered[0]
        return FrameMatch(
            "matched",
            0.9,
            Candidate(card, 0.05, "Gemini"),
            [Candidate(card, 0.05, "Gemini")],
            ocr_name=vision.name,
            ocr_number=card.number,
            ocr_crop="gemini",
            detection=detection,
            note="Gemini name and collector number.",
        )
    if numbered:
        pool_ids = {card.id for card in numbered}
        pairs = [item for item in pairs if (item.card.id if isinstance(item, Candidate) else item[0].id) in pool_ids]
    secret = _secret_printing(number, total)
    rescored = []
    for item in pairs:
        card = item.card if isinstance(item, Candidate) else item[0]
        distance = item.distance if isinstance(item, Candidate) else item[1]
        if secret and _secret_printing(card.number, card.printed_total):
            distance = max(0.0, distance - 0.08)
        rescored.append(Candidate(card, distance, "Gemini"))
    mapped = map_vision_card(index, vision)
    set_name = (vision.set_name or "").strip()
    if set_name and set_name.casefold() != "unknown":
        in_set = [item for item in rescored if _vision_set_matches(item.card, set_name)]
        if number:
            in_set = [item for item in in_set if _collector_number(item.card.number) == _collector_number(number)]
        if len(in_set) == 1:
            chosen = in_set[0]
            return FrameMatch(
                "matched",
                0.9,
                chosen,
                [chosen],
                ocr_name=vision.name,
                ocr_number=chosen.card.number,
                ocr_crop="gemini",
                detection=detection,
                note="Gemini name and set.",
            )
        if in_set:
            rescored = in_set
    if mapped is not None and names_agree(vision.name, mapped.name):
        for item in rescored:
            if item.card.id == mapped.id:
                item.distance = max(0.0, item.distance - 0.03)
    rescored.sort(key=lambda item: item.distance)
    if len(rescored) > 1 and (rescored[1].distance - rescored[0].distance) < 0.04:
        chosen = _choose_with_gemini(detection.warp, rescored[:8])
        if chosen is not None:
            rescored = [chosen] + [item for item in rescored if item.card.id != chosen.card.id]
    best = rescored[0]
    second = rescored[1].distance if len(rescored) > 1 else best.distance + 0.2
    clear = len(rescored) == 1 or (second - best.distance) >= 0.04
    return FrameMatch(
        "matched" if clear else "uncertain",
        0.9 if clear else 0.55,
        best,
        rescored[:3] if len(rescored) > 1 else rescored[:1],
        ocr_name=vision.name,
        ocr_number=best.card.number,
        ocr_crop="gemini",
        detection=detection,
        margin=second - best.distance,
        note="Gemini name match." if clear else "Gemini name. Pick the printing.",
    )


def _choose_with_gemini(warp, candidates: list[Candidate]) -> Candidate | None:
    from .gemini import choose_printing

    rows = [
        {
            "id": item.card.id,
            "set_name": item.card.set_name,
            "number": item.card.printed_number,
            "rarity": item.card.rarity,
            "set_id": item.card.set_id,
        }
        for item in candidates
    ]
    picked = choose_printing(warp, rows)
    if not picked:
        return None
    for item in candidates:
        if item.card.id == picked:
            return item
    return None


def apply_gemini_match(frame, index: CardIndex, local: FrameMatch) -> FrameMatch:
    """Cross-check the local match with Gemini. Any Gemini failure keeps the local result."""
    from .gemini import gemini_key, note_catalog_result, read_card_vision

    if not gemini_key():
        read_card_vision(local.detection.warp if local.detection is not None else None, frame)
        return local
    if local.detection is None:
        read_card_vision(None, frame)
        return local
    vision = read_card_vision(local.detection.warp, frame)
    if vision is None or not vision.name:
        return local
    mapped = map_vision_card(index, vision)
    if mapped is None:
        note_catalog_result("none", False)
        return local
    local_card = local.best.card if local.best is not None else None
    ocr_agrees = bool(local.ocr_name) and names_agree(local.ocr_name, mapped.name)
    number_agrees = bool(local.ocr_number) and numbers_match(mapped.number, local.ocr_number)
    gemini_numbered = bool(vision.name and vision.collector_number)
    catalog_confirms = gemini_numbered and names_agree(vision.name, mapped.name) and (
        numbers_match(mapped.number, vision.collector_number.split("/", 1)[0].strip())
        or numbers_match(mapped.number, vision.collector_number)
    )
    local_agrees = _same_printing(local_card, mapped) or (
        local_card is not None and names_agree(local_card.name, mapped.name) and numbers_match(local_card.number, mapped.number)
    ) or (ocr_agrees and (number_agrees or not local.ocr_number) and local_card is not None and names_agree(local_card.name, mapped.name))
    from .gemini import note_catalog_result

    note_catalog_result(mapped.id, bool(local_agrees or catalog_confirms))
    # A catalog hit from Gemini is locked even when the local hash or OCR disagrees.
    low_confidence = vision.confidence > 0 and vision.confidence < 0.55
    if not low_confidence and mapped is not None:
        local.best = Candidate(mapped, 0.05, "Gemini")
        local.status = "matched"
        local.confidence = max(local.confidence, 0.9)
        local.ocr_name = local.ocr_name or mapped.name
        local.ocr_number = local.ocr_number or mapped.number
        local.note = "Gemini catalog match." if not local_agrees else "Gemini and the local read agree."
        if vision.edition_note:
            local.note = f"{local.note} {vision.edition_note}"
        return local
    rows = [Candidate(mapped, 0.04, "Gemini")]
    seen = {mapped.id}
    for candidate in [local.best, *local.alternatives]:
        if candidate is None or candidate.card.id in seen:
            continue
        rows.append(Candidate(candidate.card, candidate.distance, "Local"))
        seen.add(candidate.card.id)
        if len(rows) >= 3:
            break
    local.best = rows[0]
    local.alternatives = rows
    local.status = "uncertain"
    local.confidence = min(max(local.confidence, 0.45), 0.62)
    local.note = f"Gemini pick: {mapped.name} · {mapped.set_name} · {mapped.printed_number}"
    if vision.edition_note:
        local.note = f"{local.note} · {vision.edition_note}"
    return local


def _number_fits(index: CardIndex, name: str, strip: OcrRead) -> bool:
    """Keep a collector number only when the catalog has that printing."""
    rows = index.rows_matching_number(strip.number, strip.total)
    if not rows:
        return False
    if not name:
        return True
    return any(card.name.casefold() == name.casefold() or names_agree(name, card.name) for card in rows)


def _constrain_named_printings(match: FrameMatch, index: CardIndex, ocr: OcrRead) -> FrameMatch:
    """When the name is known, rank only that name's printings."""
    if not match.ocr_name or match.detection is None:
        return match
    pool = index.same_name(match.ocr_name)
    if not pool:
        return match
    features = compute_features(match.detection.warp)
    pairs = index.distance_for_ids(features, {card.id for card in pool})
    if not pairs:
        return match
    ranked = [Candidate(card, dist) for card, dist in pairs]
    from .artwork import rerank_by_artwork

    artwork = rerank_by_artwork(match.detection.warp, ranked, cache_only=True)
    if artwork:
        ranked = artwork
    ranked = _clip_named(match.detection.warp, ranked)
    if ocr.number or match.ocr_number:
        number = match.ocr_number or ocr.number
        hit = [item for item in ranked if numbers_match(item.card.number, number)]
        if ocr.total.isdigit():
            exact = [item for item in hit if str(item.card.printed_total) == str(int(ocr.total))]
            if exact:
                hit = exact
        if hit:
            rest = [item for item in ranked if item.card.id not in {row.card.id for row in hit}]
            ranked = hit + rest
    match.alternatives = ranked[:8]
    match.best = ranked[0]
    match.ocr_name = match.ocr_name
    if match.best.card.name.casefold() != match.ocr_name.casefold():
        match.status = "uncertain"
    return match


def _clip_named(warp, candidates: list[Candidate]) -> list[Candidate]:
    from .embed import card_embedding, embed_bgr, model_path

    if not candidates or not model_path().is_file():
        return candidates
    query = embed_bgr(warp)
    if query is None:
        return candidates
    rescored = []
    any_vector = False
    for candidate in candidates:
        vector = card_embedding(
            candidate.card.id,
            candidate.card.image_small or candidate.card.image_large,
            cache_only=True,
        )
        if vector is None:
            rescored.append(candidate)
            continue
        any_vector = True
        similarity = float(np.dot(query, vector))
        rescored.append(Candidate(candidate.card, max(0.0, 1.0 - similarity)))
    if not any_vector:
        return candidates
    rescored.sort(key=lambda item: item.distance)
    return rescored


def confirm_named_match(match: FrameMatch, names: list[str] | None = None) -> FrameMatch:
    """A name read that matches the top candidate is enough to price that card."""
    if match.best is None or not match.ocr_name:
        return match
    if not names_agree(match.ocr_name, match.best.card.name):
        return match
    if _longer_name_exists(match.ocr_name, names):
        # Genesect is still Genesect when Genesect EX is also in the catalog.
        # Show the top printing as a best guess instead of dropping the read.
        match.status = "uncertain"
        match.confidence = max(match.confidence, 0.45)
        return match
    match.status = "matched"
    match.confidence = max(match.confidence, 0.72)
    return match


def _rerank_embeddings(match: FrameMatch, index: CardIndex | None = None, *, cache_only: bool = False) -> FrameMatch:
    """When the CLIP model is already on disk, re-score the short list by image embedding."""
    if match.detection is None or not match.alternatives:
        return match
    from .embed import card_embedding, embed_bgr, model_path

    if not model_path().is_file():
        return match
    query = embed_bgr(match.detection.warp)
    if query is None:
        return match
    rescored: list[Candidate] = []
    for candidate in match.alternatives:
        vector = card_embedding(
            candidate.card.id,
            candidate.card.image_small or candidate.card.image_large,
            cache_only=cache_only,
        )
        if vector is None:
            rescored.append(candidate)
            continue
        similarity = float(np.dot(query, vector))
        rescored.append(Candidate(candidate.card, max(0.0, 1.0 - similarity)))
    rescored.sort(key=lambda item: item.distance)
    best = rescored[0]
    match.alternatives = rescored[:8]
    match.best = best
    # A name read must not drift to another Pokémon. Catalog CLIP is only for
    # a nameless frame, and only when one printing is clearly ahead.
    if match.ocr_name:
        kept = [item for item in rescored if item.card.name.casefold() == match.ocr_name.casefold()]
        if kept:
            match.alternatives = kept[:8]
            match.best = kept[0]
        return match
    if best.distance > 0.28 or not match.ocr_name:
        wider = _clip_catalog(query, index)
        if wider and _clip_confident(wider):
            match.alternatives = wider
            match.best = wider[0]
            if match.status == "no_card":
                match.status = "uncertain"
    return match


def _clip_confident(wider: list[Candidate]) -> bool:
    """Reject the recurring mid-distance CLIP bucket on stream frames."""
    if not wider:
        return False
    best = wider[0].distance
    second = wider[1].distance if len(wider) > 1 else best + 1.0
    return best <= 0.16 and (second - best) >= 0.03


def _clip_catalog(query, index: CardIndex | None) -> list[Candidate]:
    from .embed import embedding_cache_path

    if index is None:
        return []
    scored: list[Candidate] = []
    for card in index.cards:
        from .embed import card_embedding

        vector = card_embedding(card.id, "", cache_only=True)
        if vector is None:
            continue
        similarity = float(np.dot(query, vector))
        scored.append(Candidate(card, max(0.0, 1.0 - similarity)))
    if len(scored) < 3:
        return []
    scored.sort(key=lambda item: item.distance)
    return scored[:8]


def _better(current: FrameMatch, winner: FrameMatch) -> bool:
    if current.best is None:
        return False
    if winner.best is None:
        return True
    return current.best.distance < winner.best.distance


def _signal_text(name: bool, number: bool, set_hit: bool, image: bool) -> str:
    parts = []
    if name:
        parts.append("name")
    if number:
        parts.append("number")
    if set_hit:
        parts.append("set")
    if image:
        parts.append("image")
    return " · ".join(parts)


class WatchSession:
    """Keep the highlighted printing steady while a card is held and moved.

    Scores decay over about two seconds. A new printing replaces the highlight
    only after it leads by a clear margin for several frames. The vote resets
    when the Pokémon name changes or the card leaves the region.
    """

    DECAY = 0.72
    LEAD = 1.22
    HOLD_FRAMES = 4
    MISS_RESET = 6
    BLUR_SKIP = 35.0

    def __init__(self) -> None:
        self.history: deque[FrameMatch] = deque(maxlen=12)
        self.locked_id: str | None = None
        self.locked_confidence = 0.0
        self.scores: dict[str, float] = {}
        self.cards: dict[str, CatalogCard] = {}
        self.shown_name = ""
        self.challenger = 0
        self.misses = 0
        self.number_votes: Counter[str] = Counter()
        self.total_votes: Counter[str] = Counter()
        self.code_votes: Counter[str] = Counter()
        self._polygon: np.ndarray | None = None
        self.distances: dict[str, float] = {}
        self.held: FrameMatch | None = None
        self.held_at = 0.0
        self.HOLD_SECONDS = 5.0
        self.VOTE_SECONDS = 1.5
        self.leader_since = 0.0
        self.pending_id: str | None = None

    def reset(self) -> None:
        self.history.clear()
        self.locked_id = None
        self.locked_confidence = 0.0
        self.scores.clear()
        self.cards.clear()
        self.shown_name = ""
        self.challenger = 0
        self.misses = 0
        self.number_votes.clear()
        self.total_votes.clear()
        self.code_votes.clear()
        self._polygon = None
        self.distances.clear()
        self.held = None
        self.held_at = 0.0
        self.leader_since = 0.0
        self.pending_id = None

    def _forget_candidates(self) -> None:
        self.scores.clear()
        self.distances.clear()
        self.cards.clear()
        self.locked_id = None
        self.locked_confidence = 0.0
        self.shown_name = ""
        self.challenger = 0
        self.number_votes.clear()
        self.total_votes.clear()
        self.code_votes.clear()
        self.pending_id = None
        self.leader_since = 0.0

    def push(self, frame, index: CardIndex, *, ocr: bool = False, force: bool = False, fast: bool = False) -> tuple[FrameMatch, str]:
        match = identify_frame(frame, index, ocr=ocr or force, fast=fast and not force)
        sharp = sharpness(frame)
        if match.detection is not None:
            card_sharp = sharpness(match.detection.warp)
            sharp = max(sharp, card_sharp)
        return self.consider(match, sharpness=sharp, force=force)

    def consider(self, match: FrameMatch, *, sharpness: float = 100.0, force: bool = False) -> tuple[FrameMatch, str]:
        self.history.append(match)
        if match.note.startswith("Gemini") and match.best is not None:
            self.held = match
            self.held_at = time.monotonic()
            self.misses = 0
            self.locked_id = match.best.card.id
            self.cards[match.best.card.id] = match.best.card
            self.locked_confidence = match.confidence
            return match, "new_lock"
        if match.best is None or match.status == "no_card":
            self.misses += 1
            # A blank or full-region frame must not wipe a card that just matched.
            if self.held is not None and time.monotonic() - self.held_at < self.HOLD_SECONDS:
                return self.held, "hold"
            self.locked_id = None
            self.locked_confidence = 0.0
            self.held = None
            return match, "hold"
        locked_name = ""
        if self.locked_id and self.locked_id in self.cards:
            locked_name = self.cards[self.locked_id].name
        name_changed = bool(match.ocr_name and self.shown_name and not _name_agrees(match.ocr_name, self.shown_name))
        card_changed = bool(
            locked_name
            and match.best is not None
            and match.best.card.name.casefold() != locked_name.casefold()
            and (not match.ocr_name or not _name_agrees(match.ocr_name, locked_name))
        )
        if not self._same_card(match) or name_changed or card_changed:
            self._forget_candidates()
            if name_changed:
                self.shown_name = match.ocr_name
            elif card_changed:
                self.shown_name = match.ocr_name or ""
        self._polygon = None if match.detection is None else match.detection.polygon
        self.misses = 0
        if match.ocr_name and not self.shown_name:
            self.shown_name = match.ocr_name
        elif match.ocr_name and not self.shown_name:
            self.shown_name = match.ocr_name
        if sharpness < self.BLUR_SKIP and self.locked_id and not force:
            return self._stable(match, "hold"), "hold"
        self._vote(match, sharpness, force)
        return self._choose(match, force)

    def _same_card(self, match: FrameMatch) -> bool:
        if self._polygon is None or match.detection is None:
            return True
        previous = np.asarray(self._polygon, dtype=np.float32).reshape(-1, 2).mean(axis=0)
        current = np.asarray(match.detection.polygon, dtype=np.float32).reshape(-1, 2).mean(axis=0)
        return float(np.linalg.norm(current - previous)) < 80

    def _vote(self, match: FrameMatch, sharp: float, force: bool) -> None:
        weight = 1.0 if force else max(0.2, min(1.0, sharp / 180.0))
        if match.ocr_number and sharp >= self.BLUR_SKIP:
            self.number_votes[match.ocr_number] += 1
        voted_number = self.number_votes.most_common(1)[0][0] if self.number_votes else ""
        seen: set[str] = set()
        rows = list(match.alternatives)
        if match.best is not None and all(item.card.id != match.best.card.id for item in rows):
            rows.append(match.best)
        for candidate in rows:
            card = candidate.card
            if self.shown_name and match.ocr_name and not _name_agrees(self.shown_name, card.name):
                continue
            seen.add(card.id)
            self.cards[card.id] = card
            bonus = 1.0
            if voted_number and numbers_match(card.number, voted_number):
                bonus += 0.8
            self.distances[card.id] = candidate.distance
            self.scores[card.id] = self.scores.get(card.id, 0.0) * self.DECAY + weight * max(0.05, 1.0 - candidate.distance) * bonus
        for card_id in list(self.scores):
            if card_id not in seen:
                self.scores[card_id] *= self.DECAY
                if self.scores[card_id] < 0.03:
                    del self.scores[card_id]

    def _choose(self, match: FrameMatch, force: bool) -> tuple[FrameMatch, str]:
        if not self.scores:
            return match, "hold"
        ranked = sorted(self.scores, key=lambda card_id: self.scores[card_id], reverse=True)
        leader = ranked[0]
        if force and match.best is not None and match.status == "matched":
            leader = match.best.card.id
            self.scores[leader] = max(self.scores.get(leader, 0.0), 1.0)
        now = time.monotonic()
        if self.locked_id is None:
            if force or (self.pending_id == leader and now - self.leader_since >= self.VOTE_SECONDS):
                self.locked_id = leader
                self.challenger = 0
                event = "new_lock"
            else:
                if self.pending_id != leader:
                    self.pending_id = leader
                    self.leader_since = now
                held_id = self.pending_id
                if held_id and held_id in self.cards:
                    match = FrameMatch(
                        status=match.status,
                        confidence=match.confidence,
                        best=Candidate(self.cards[held_id], self.distances.get(held_id, 0.3)),
                        alternatives=match.alternatives,
                        ocr_number=match.ocr_number,
                        ocr_name=match.ocr_name,
                        ocr_crop=match.ocr_crop,
                        detection=match.detection,
                        margin=match.margin,
                        signals=match.signals,
                        note=match.note,
                    )
                if match.status == "matched" and match.best is not None:
                    self.held = match
                    self.held_at = time.monotonic()
                return match, "hold"
        elif leader != self.locked_id and self.scores[leader] >= self.scores.get(self.locked_id, 0.0) * self.LEAD:
            self.challenger += 1
            needed = 2 if self.number_votes else self.HOLD_FRAMES
            if self.challenger >= needed:
                self.locked_id = leader
                self.challenger = 0
                event = "new_lock"
            else:
                event = "hold"
        else:
            self.challenger = 0
            event = "hold"
        self.locked_confidence = match.confidence
        stable = self._stable(match, event)
        return stable, event

    def _stable(self, match: FrameMatch, event: str) -> FrameMatch:
        if self.locked_id is None or self.locked_id not in self.cards:
            return match
        card = self.cards[self.locked_id]
        ranked_ids = sorted(self.scores, key=lambda card_id: self.scores[card_id], reverse=True)
        alternatives = []
        for card_id in ranked_ids:
            stored = self.cards.get(card_id)
            if stored is None:
                continue
            if self.shown_name and not _name_agrees(self.shown_name, stored.name) and stored.name.casefold() != card.name.casefold():
                continue
            score = self.scores[card_id]
            alternatives.append(Candidate(stored, self.distances.get(card_id, 0.4)))
        if not alternatives:
            alternatives = [Candidate(card, 0.2)]
        best = next((item for item in alternatives if item.card.id == card.id), alternatives[0])
        voted_number = self.number_votes.most_common(1)[0][0] if self.number_votes else ""
        number_hit = bool(voted_number) and numbers_match(card.number, voted_number) and self.number_votes[voted_number] >= 2
        name_hit = bool(self.shown_name) and _name_agrees(self.shown_name, card.name)
        image_hit = match.best is not None and match.best.card.id == card.id and match.best.distance <= 0.48
        set_hit = bool(match.best) and match.best.card.set_id == card.set_id and number_hit
        signals = _signal_text(name_hit, number_hit, set_hit, image_hit)
        agreed = sum(1 for flag in (name_hit, number_hit, set_hit, image_hit) if flag)
        held_same = (
            self.held is not None
            and self.held.best is not None
            and self.held.best.card.id == card.id
            and self.held.status == "matched"
        )
        contradicted = bool(match.ocr_name) and not _name_agrees(match.ocr_name, card.name)
        if (match.status == "matched" and name_hit) or (agreed >= 2 and number_hit):
            status = "matched"
            confidence = max(match.confidence, 0.72)
        elif held_same and not contradicted:
            # The same locked card must not fall from matched to uncertain at 0.00.
            status = "matched"
            confidence = max(match.confidence, self.held.confidence, 0.72)
        elif name_hit or image_hit:
            status = "uncertain"
            confidence = match.confidence or 0.45
        else:
            status = match.status
            confidence = match.confidence
        self.locked_confidence = confidence
        stable = FrameMatch(
            status=status,
            confidence=confidence,
            best=best,
            alternatives=alternatives[:8],
            ocr_number=voted_number or match.ocr_number,
            ocr_name=self.shown_name or match.ocr_name,
            detection=match.detection,
            margin=match.margin,
            signals=signals,
        )
        if stable.best is not None:
            self.held = stable
            self.held_at = time.monotonic()
        return stable
