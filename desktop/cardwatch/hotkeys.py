"""Global F8 / F9 on Windows, so a hotkey works while Chrome is focused."""

from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes

from PySide6.QtCore import QObject, Signal

WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000
VK_F8 = 0x77
VK_F9 = 0x78
VK_F10 = 0x79


class HotkeyBridge(QObject):
    force_scan = Signal()
    toggle_watch = Signal()
    unlock = Signal()


def start_windows_hotkeys(bridge: HotkeyBridge) -> threading.Thread | None:
    if os.name != "nt":
        return None
    thread = threading.Thread(target=_loop, args=(bridge,), name="cardwatch-hotkeys", daemon=True)
    thread.start()
    return thread


def _loop(bridge: HotkeyBridge) -> None:
    user32 = ctypes.windll.user32
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
    user32.RegisterHotKey.restype = wintypes.BOOL
    user32.RegisterHotKey(None, 1, MOD_NOREPEAT, VK_F8)
    user32.RegisterHotKey(None, 2, MOD_NOREPEAT, VK_F9)
    user32.RegisterHotKey(None, 3, MOD_NOREPEAT, VK_F10)
    message = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(message), None, 0, 0) != 0:
        if message.message == WM_HOTKEY:
            if message.wParam == 1:
                bridge.force_scan.emit()
            elif message.wParam == 2:
                bridge.toggle_watch.emit()
            elif message.wParam == 3:
                bridge.unlock.emit()
        user32.TranslateMessage(ctypes.byref(message))
        user32.DispatchMessageW(ctypes.byref(message))
