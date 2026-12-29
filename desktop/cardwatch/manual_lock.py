"""A user-chosen card that automatic detection is not allowed to replace."""

from __future__ import annotations


class ManualLock:
    def __init__(self) -> None:
        self.card_id: str | None = None

    @property
    def active(self) -> bool:
        return self.card_id is not None

    def lock(self, card_id: str) -> None:
        self.card_id = card_id

    def unlock(self) -> None:
        self.card_id = None

    def allows_auto(self, incoming_id: str | None) -> bool:
        """False while the user has pinned a card, even if the frame shows something else."""
        if not self.active:
            return True
        return incoming_id == self.card_id


def exercise_manual_lock() -> None:
    lock = ManualLock()
    if not lock.allows_auto("sv8pt5-40"):
        raise RuntimeError("an unlocked panel should follow the camera")
    lock.lock("sv8pt5-40")
    if lock.allows_auto("ex10-100"):
        raise RuntimeError("a manual lock must ignore a different auto match")
    if not lock.allows_auto("sv8pt5-40"):
        raise RuntimeError("the locked card itself is still allowed")
    lock.unlock()
    if lock.active or not lock.allows_auto("ex10-100"):
        raise RuntimeError("unlock should return to automatic detection")
