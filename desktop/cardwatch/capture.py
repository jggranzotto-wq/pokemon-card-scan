"""Grab a screen region. Window titles are listed with the Win32 API."""

from __future__ import annotations

import os
import sys

import numpy as np

class RegionCapture:
    def __init__(self, left: int, top: int, width: int, height: int):
        import mss

        self.box = {"left": int(left), "top": int(top), "width": max(1, int(width)), "height": max(1, int(height))}
        self._mss = mss.mss()

    def read(self) -> np.ndarray:
        import time

        import mss

        last_error: Exception | None = None
        for _attempt in range(3):
            try:
                shot = self._mss.grab(self.box)
                # mss is BGRA. Copy now — the next grab reuses the buffer.
                return np.asarray(shot)[:, :, :3].copy()
            except Exception as error:
                last_error = error
                try:
                    self._mss.close()
                except Exception:
                    pass
                time.sleep(0.2)
                self._mss = mss.mss()
        raise last_error or RuntimeError("screen capture failed")

    def close(self) -> None:
        self._mss.close()


def list_windows() -> list[tuple[str, int, int, int, int]]:
    """Visible top-level windows as (title, left, top, width, height). Windows only."""
    if os.name != "nt":
        return []
    from ctypes import WINFUNCTYPE, byref, create_unicode_buffer, windll, wintypes

    user32 = windll.user32
    items: list[tuple[str, int, int, int, int]] = []

    @WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, byref(rect))
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        title = buffer.value.strip()
        if title and width >= 80 and height >= 80:
            items.append((title, rect.left, rect.top, width, height))
        return True

    user32.EnumWindows(callback, 0)
    # Keep the callback alive until EnumWindows returns (it has).
    del callback
    return items


def import_error_hint() -> str:
    if sys.platform.startswith("win"):
        return "Screen capture needs the mss package, which the Windows build includes."
    return "Screen capture needs the mss package."
