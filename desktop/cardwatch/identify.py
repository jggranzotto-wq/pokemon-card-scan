"""Fuse the straightened card, the local catalog, and optional OCR.

A frame becomes a locked match only when the best card is close and clearly
ahead of the next one. A near tie stays uncertain so a similar printing is
not silently treated as the card in the picture.
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field

from .cards import CardIndex, CatalogCard
from .detect import Detection, detect_candidates, inset_polygon, warp_quad
from .features import compute_features
from .ocr import OcrRead, catalog_name_in_text, numbers_match, read_card, read_scene

# Tuned on stream-like renders of real catalog art. A wrong auto-lock is worse
# than leaving the frame uncertain.
MAX_DISTANCE = 0.40
LOCK_DISTANCE = 0.30
LOCK_MARGIN = 0.045


@dataclass
class Candidate:
    card: CatalogCard
    distance: float


@dataclass
class FrameMatch:
    status: str
    confidence: float
    best: Candidate | None
    alternatives: list[Candidate] = field(default_factory=list)
    ocr_number: str = ""
    ocr_name: str = ""
    detection: Detection | None = None
    margin: float = 0.0


def _confidence(best: float, margin: float) -> float:
    similarity = max(0.0, 1.0 - best / 0.42)
    margin_score = min(1.0, max(0.0, margin) / 0.10)
    return max(0.0, min(1.0, 0.62 * similarity + 0.38 * margin_score))


def _name_agrees(guess: str, card_name: str) -> bool:
    tokens = {part.casefold() for part in guess.split() if len(part) >= 3}
    if not tokens:
        return False
    name_tokens = {part.casefold() for part in card_name.replace("-", " ").split()}
    return bool(tokens & name_tokens)


def _rank(index: CardIndex, features, ocr: OcrRead | None) -> list[Candidate]:
    nearest = index.nearest(features, limit=8)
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
    return ranked[:8]


def _number_and_total(card: CatalogCard, ocr: OcrRead) -> bool:
    if not ocr.number or not numbers_match(card.number, ocr.number):
        return False
    if ocr.total.isdigit():
        return str(card.printed_total) == str(int(ocr.total))
    return True


def rank_by_name(index: CardIndex, features, name: str, ocr: OcrRead, detection: Detection | None) -> FrameMatch:
    """A readable Pokémon name limits the search to that name's printings."""
    pool = index.same_name(name)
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
    ranked = [Candidate(card, dist) for card, dist in ranked_pairs[:5]]
    best = ranked[0]
    second = ranked[1].distance if len(ranked) > 1 else best.distance + 0.2
    margin = second - best.distance
    # The name is known, so show that Pokémon even when the photo hashes poorly.
    # Lock only when this printing is clearly ahead of the other printings.
    confidence = _confidence(min(best.distance, 0.45), margin)
    if best.distance <= 0.48 and margin >= 0.04 and confidence >= 0.64:
        status = "matched"
    else:
        status = "uncertain"
        confidence = min(confidence, 0.6)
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
        status = "no_card"
        confidence = min(confidence, 0.2)
    elif best.distance <= LOCK_DISTANCE and margin >= LOCK_MARGIN and confidence >= 0.64 and not _ocr_contradicts(ranked, ocr):
        status = "matched"
    else:
        status = "uncertain"
        confidence = min(confidence, 0.63)
    return FrameMatch(
        status=status,
        confidence=confidence,
        best=None if status == "no_card" else best,
        alternatives=[] if status == "no_card" else ranked[:5],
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


def identify_frame(frame, index: CardIndex, *, ocr: bool = False) -> FrameMatch:
    if len(index) == 0:
        return FrameMatch("no_card", 0.0, None)
    detections = detect_candidates(frame, limit=3)
    if not detections:
        return FrameMatch("no_card", 0.0, None)
    names = index.all_names() if ocr else []
    named = ""
    scene_read = OcrRead("", "", "", "", False)
    if ocr:
        scene_read = read_scene(frame)
        named = catalog_name_in_text(f"{scene_read.name_guess}\n{scene_read.text}", names) or ""
    winner: FrameMatch | None = None
    ocr_calls = 0
    variants: list[Detection] = []
    for detection in detections:
        variants.extend(_variant_warps(frame, detection)[:2])
    for variant in variants:
        read = scene_read
        variant_name = named
        if ocr and not variant_name and ocr_calls < 2:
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
        if winner is None or _better(current, winner):
            winner = current
        if current.ocr_name and current.status == "matched" and current.best and current.best.distance <= 0.45:
            return current
        if current.best and current.best.distance < 0.08 and current.status == "matched" and not current.ocr_name:
            return current
    return winner or FrameMatch("no_card", 0.0, None)


def _better(current: FrameMatch, winner: FrameMatch) -> bool:
    if current.best is None:
        return False
    if winner.best is None:
        return True
    return current.best.distance < winner.best.distance


class WatchSession:
    """Lock a card after repeated confident frames. A single glance does not replace the lock."""

    def __init__(self) -> None:
        self.history: deque[FrameMatch] = deque(maxlen=5)
        self.locked_id: str | None = None
        self.locked_confidence = 0.0

    def reset(self) -> None:
        self.history.clear()
        self.locked_id = None
        self.locked_confidence = 0.0

    def push(self, frame, index: CardIndex, *, ocr: bool = False, force: bool = False) -> tuple[FrameMatch, str]:
        match = identify_frame(frame, index, ocr=ocr or force)
        self.history.append(match)
        if match.best is None:
            return match, "hold"
        if match.ocr_name and not _name_agrees(match.ocr_name, match.best.card.name):
            return match, "hold"
        if (
            self.locked_id
            and match.ocr_name
            and _name_agrees(match.ocr_name, match.best.card.name)
            and match.status in {"matched", "uncertain"}
        ):
            locked_cards = [card for card in index.cards if card.id == self.locked_id]
            if locked_cards and not _name_agrees(match.ocr_name, locked_cards[0].name):
                self.locked_id = None
        if force and match.status == "matched":
            event = "new_lock" if self.locked_id != match.best.card.id else "hold"
            self.locked_id = match.best.card.id
            self.locked_confidence = match.confidence
            return match, event
        votes = [
            item.best.card.id
            for item in self.history
            if item.status == "matched" and item.best is not None
        ]
        if not votes:
            return match, "hold"
        top, count = Counter(votes).most_common(1)[0]
        very_clear = match.status == "matched" and match.confidence >= 0.86 and match.best.card.id == top
        if (count >= 2 and match.best.card.id == top) or very_clear:
            event = "new_lock" if self.locked_id != top else "hold"
            self.locked_id = top
            self.locked_confidence = match.confidence
            return match, event
        return match, "hold"
