"""Turn on Per-Monitor V2 DPI awareness before Qt or the capture library starts."""

from __future__ import annotations

import ctypes
import os

# DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
_PER_MONITOR_V2 = -4
# PROCESS_PER_MONITOR_DPI_AWARE
_PER_MONITOR = 2

_result = "not-called"


def enable_dpi_awareness() -> str:
    """Safe to call more than once. Must run before QApplication and mss."""
    global _result
    if _result != "not-called":
        return _result
    if os.name != "nt":
        _result = "not-windows"
        return _result
    try:
        user32 = ctypes.windll.user32
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_bool
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(_PER_MONITOR_V2)):
            _result = "per-monitor-v2"
            return _result
    except Exception:
        pass
    try:
        shcore = ctypes.windll.shcore
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_long
        if shcore.SetProcessDpiAwareness(_PER_MONITOR) == 0:
            _result = "per-monitor"
            return _result
    except Exception:
        pass
    _result = "unchanged"
    return _result
