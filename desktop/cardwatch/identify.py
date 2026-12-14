"""Fuse the straightened card, the local catalog, and optional OCR.

A frame becomes a locked match only when the best card is close and clearly
ahead of the next one. A near tie stays uncertain so a similar printing is
not silently treated as the card in the picture.
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field

from .cards import CardIndex, CatalogCard
from .detect import Detection, detect_candidates
from .features import compute_features
from .ocr import OcrRead, numbers_match, read_card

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


def identify_frame(frame, index: CardIndex, *, ocr: bool = False) -> FrameMatch:
    if len(index) == 0:
        return FrameMatch("no_card", 0.0, None)
    detections = detect_candidates(frame, limit=4)
    if not detections:
        return FrameMatch("no_card", 0.0, None)
    winner: FrameMatch | None = None
    for detection in detections:
        features = compute_features(detection.warp)
        current = match_features(index, features, None, detection)
        if winner is None or _better(current, winner):
            winner = current
        if current.best and current.best.distance < 0.08 and current.status == "matched":
            break
    if winner is None:
        return FrameMatch("no_card", 0.0, None)
    if ocr and winner.detection is not None and winner.best is not None:
        read = read_card(winner.detection.warp)
        if read.available and (read.number or read.name_guess):
            features = compute_features(winner.detection.warp)
            refined = match_features(index, features, read, winner.detection)
            if refined.best is not None:
                winner = refined
    return winner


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
