"""Global hotkeys on Windows, so a key works while Chrome is focused.

F10 is often taken by NVIDIA, Steam, or the Windows menu bar. Each registration
is logged. If a key cannot be registered, Ctrl+Shift plus the same function key
is tried instead.
"""

from __future__ import annotations

import ctypes
import logging
import os
import threading
from ctypes import wintypes

from PySide6.QtCore import QObject, Signal

log = logging.getLogger("cardwatch.hotkeys")

WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000

_FN = {f"F{number}": 0x6F + number for number in range(1, 13)}
ACTIONS = ("scan", "watch", "unlock")
DEFAULTS = {"scan": "F8", "watch": "F9", "unlock": "F10"}
FALLBACKS = {"scan": "Ctrl+Shift+F8", "watch": "Ctrl+Shift+F9", "unlock": "Ctrl+Shift+F10"}


class HotkeyBridge(QObject):
    force_scan = Signal()
    toggle_watch = Signal()
    unlock = Signal()
    report = Signal(str)


def parse_hotkey(text: str) -> tuple[int, int] | None:
    """Return (modifiers, virtual key) for a string like 'Ctrl+Shift+F10'."""
    parts = [part.strip() for part in (text or "").replace(" ", "").split("+") if part.strip()]
    if not parts:
        return None
    mods = MOD_NOREPEAT
    key = ""
    for part in parts:
        folded = part.casefold()
        if folded in {"ctrl", "control"}:
            mods |= MOD_CONTROL
        elif folded == "shift":
            mods |= MOD_SHIFT
        elif folded == "alt":
            mods |= MOD_ALT
        elif folded in {"win", "meta"}:
            mods |= MOD_WIN
        else:
            key = part.upper()
    vk = _FN.get(key)
    if vk is None:
        return None
    return mods, vk


def registration_plan(configured: dict[str, str]) -> list[tuple[str, str, int, int]]:
    """Each action, the chord to try first, and its fallback chord."""
    plan = []
    for action in ACTIONS:
        chosen = (configured.get(action) or DEFAULTS[action]).strip() or DEFAULTS[action]
        primary = parse_hotkey(chosen) or parse_hotkey(DEFAULTS[action])
        fallback = parse_hotkey(FALLBACKS[action])
        if primary is None or fallback is None:
            continue
        plan.append((action, chosen, primary[0], primary[1], FALLBACKS[action], fallback[0], fallback[1]))
    return plan


def start_windows_hotkeys(bridge: HotkeyBridge, configured: dict[str, str] | None = None) -> threading.Thread | None:
    if os.name != "nt":
        log.info("global hotkeys skipped (not Windows)")
        return None
    thread = threading.Thread(
        target=_loop,
        args=(bridge, configured or dict(DEFAULTS)),
        name="cardwatch-hotkeys",
        daemon=True,
    )
    thread.start()
    return thread


def _loop(bridge: HotkeyBridge, configured: dict[str, str]) -> None:
    user32 = ctypes.windll.user32
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
    user32.RegisterHotKey.restype = wintypes.BOOL
    lines = []
    ids = {}
    for index, item in enumerate(registration_plan(configured), start=1):
        action, label, mods, vk, fallback_label, fallback_mods, fallback_vk = item
        if user32.RegisterHotKey(None, index, mods, vk):
            ids[index] = action
            message = f"{action} registered {label}"
            log.info(message)
            lines.append(message)
            continue
        error = ctypes.get_last_error()
        failed = f"{action} failed {label} (Windows error {error})"
        log.warning(failed)
        if user32.RegisterHotKey(None, index, fallback_mods, fallback_vk):
            ids[index] = action
            message = f"{failed}; using {fallback_label}"
            log.info(message)
            lines.append(message)
        else:
            fallback_error = ctypes.get_last_error()
            message = f"{failed}; fallback {fallback_label} also failed (Windows error {fallback_error})"
            log.warning(message)
            lines.append(message)
    summary = "; ".join(lines) if lines else "no hotkeys registered"
    bridge.report.emit(summary)
    message = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(message), None, 0, 0) != 0:
        if message.message == WM_HOTKEY:
            action = ids.get(int(message.wParam), "")
            log.info("hotkey pressed %s", action or message.wParam)
            if action == "scan":
                bridge.force_scan.emit()
            elif action == "watch":
                bridge.toggle_watch.emit()
            elif action == "unlock":
                bridge.unlock.emit()
        user32.TranslateMessage(ctypes.byref(message))
        user32.DispatchMessageW(ctypes.byref(message))
