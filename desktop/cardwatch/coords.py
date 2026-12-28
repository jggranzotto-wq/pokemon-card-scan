"""Map the region overlay to the pixels the screen capture reads.

Qt draws the overlay in logical pixels. mss, once the process is Per-Monitor
DPI aware, reads physical pixels. Those two spaces differ on a mixed-DPI
desktop, and a monitor left of the primary has a negative origin in both.
"""

from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Monitor:
    name: str
    logical: tuple[int, int, int, int]
    physical: tuple[int, int, int, int]
    dpi: int
    dpr: float


def _contains(rect: tuple[int, int, int, int], x: int, y: int) -> bool:
    left, top, width, height = rect
    return left <= x < left + width and top <= y < top + height


def _distance(rect: tuple[int, int, int, int], x: int, y: int) -> int:
    left, top, width, height = rect
    clamped_x = min(max(x, left), left + width)
    clamped_y = min(max(y, top), top + height)
    return (x - clamped_x) ** 2 + (y - clamped_y) ** 2


def monitor_for_point(x: int, y: int, monitors: list[Monitor]) -> Monitor:
    if not monitors:
        raise ValueError("no monitors")
    for monitor in monitors:
        if _contains(monitor.logical, x, y):
            return monitor
    return min(monitors, key=lambda monitor: _distance(monitor.logical, x, y))


def logical_point_to_physical(x: int, y: int, monitors: list[Monitor]) -> tuple[int, int]:
    monitor = monitor_for_point(x, y, monitors)
    logical_x, logical_y, logical_w, logical_h = monitor.logical
    physical_x, physical_y, physical_w, physical_h = monitor.physical
    scale_x = physical_w / logical_w if logical_w else 1.0
    scale_y = physical_h / logical_h if logical_h else 1.0
    return (
        physical_x + int(round((x - logical_x) * scale_x)),
        physical_y + int(round((y - logical_y) * scale_y)),
    )


def logical_rect_to_physical(
    left: int,
    top: int,
    width: int,
    height: int,
    monitors: list[Monitor],
) -> tuple[int, int, int, int]:
    """Convert a logical overlay rect. The far corner is exclusive, like Qt and mss."""
    x1, y1 = logical_point_to_physical(left, top, monitors)
    x2, y2 = logical_point_to_physical(left + width, top + height, monitors)
    return x1, y1, max(1, x2 - x1), max(1, y2 - y1)


def region_on_a_monitor(left: int, top: int, width: int, height: int, monitors: list[Monitor]) -> bool:
    """True when the physical rect sits entirely inside one current monitor."""
    if width < 1 or height < 1 or not monitors:
        return False
    right = left + width
    bottom = top + height
    for monitor in monitors:
        mx, my, mw, mh = monitor.physical
        if left >= mx and top >= my and right <= mx + mw and bottom <= my + mh:
            return True
    return False


def describe_monitors(monitors: list[Monitor]) -> str:
    parts = []
    for monitor in monitors:
        lx, ly, lw, lh = monitor.logical
        px, py, pw, ph = monitor.physical
        parts.append(
            f"{monitor.name} dpi={monitor.dpi} dpr={monitor.dpr:.2f} "
            f"logical={lx},{ly} {lw}x{lh} physical={px},{py} {pw}x{ph}"
        )
    return "; ".join(parts) if parts else "no monitors"


def _win32_monitors() -> list[tuple[str, tuple[int, int, int, int], int]]:
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    user32 = ctypes.windll.user32
    found: list[tuple[str, tuple[int, int, int, int], int]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    def callback(handle, _hdc, _rect, _lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if not user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            return True
        rect = info.rcMonitor
        dpi = 96
        try:
            dpi_x = wintypes.UINT()
            dpi_y = wintypes.UINT()
            # MDT_EFFECTIVE_DPI = 0
            if ctypes.windll.shcore.GetDpiForMonitor(handle, 0, ctypes.byref(dpi_x), ctypes.byref(dpi_y)) == 0:
                dpi = int(dpi_x.value) or 96
        except Exception:
            dpi = 96
        found.append(
            (
                info.szDevice,
                (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top),
                dpi,
            )
        )
        return True

    user32.EnumDisplayMonitors(0, 0, callback, 0)
    return found


def current_monitors() -> list[Monitor]:
    """Pair each Qt screen (logical) with the Windows monitor rect (physical)."""
    screens: list[tuple[str, tuple[int, int, int, int], float]] = []
    try:
        from PySide6.QtWidgets import QApplication

        if QApplication.instance() is not None:
            for screen in QApplication.screens():
                geo = screen.geometry()
                screens.append(
                    (
                        screen.name(),
                        (geo.x(), geo.y(), geo.width(), geo.height()),
                        float(screen.devicePixelRatio()),
                    )
                )
    except Exception:
        screens = []

    native = _win32_monitors()
    if native and screens:
        by_name = {name: (physical, dpi) for name, physical, dpi in native}
        paired: list[Monitor] = []
        used: set[str] = set()
        for name, logical, dpr in screens:
            match = by_name.get(name)
            if match is None:
                continue
            physical, dpi = match
            used.add(name)
            paired.append(Monitor(name, logical, physical, dpi, dpr))
        if len(paired) == len(screens):
            return paired
        # Names did not line up. Pair left-to-right, which is stable on two monitors.
        native_sorted = sorted(native, key=lambda item: item[1][0])
        screens_sorted = sorted(screens, key=lambda item: item[1][0])
        if len(native_sorted) == len(screens_sorted):
            return [
                Monitor(screen[0], screen[1], native_item[1], native_item[2], screen[2])
                for screen, native_item in zip(screens_sorted, native_sorted)
            ]
    if screens:
        return [
            Monitor(name, logical, logical, int(round(96 * dpr)), dpr)
            for name, logical, dpr in screens
        ]
    return [
        Monitor(name, physical, physical, dpi, (dpi / 96.0) if dpi else 1.0)
        for name, physical, dpi in native
    ]


def exercise_coords() -> None:
    """Mixed-DPI layout with the Surface panel left of a 100% primary."""
    monitors = [
        Monitor("DISPLAY1", (-1536, 0, 1536, 1024), (-2304, 0, 2304, 1536), 144, 1.5),
        Monitor("DISPLAY2", (0, 0, 1920, 1080), (0, 0, 1920, 1080), 96, 1.0),
    ]
    if logical_point_to_physical(-1536, 0, monitors) != (-2304, 0):
        raise AssertionError("left monitor origin did not map to the physical origin")
    if logical_rect_to_physical(1313, 434, 335, 361, monitors) != (1313, 434, 335, 361):
        raise AssertionError("primary monitor selection changed under 100% scaling")
    mapped = logical_rect_to_physical(-1400, 100, 200, 300, monitors)
    if mapped[0] >= 0 or mapped[2] != 300 or mapped[3] != 450:
        raise AssertionError(f"150% selection mapped incorrectly: {mapped}")
    if not region_on_a_monitor(1313, 434, 335, 361, monitors):
        raise AssertionError("saved primary region was rejected")
    if region_on_a_monitor(2000, 10, 40, 40, monitors):
        raise AssertionError("a region past the primary monitor was accepted")
