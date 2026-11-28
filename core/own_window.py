"""
Knows where this application's own windows are, so nothing clicks itself.

The failure this exists for, from `dist/JARVIS/logs/jarvis.log`:

    computer_control(click, x=291, y=871) -> Clicked (291, 871) [NO VISIBLE CHANGE]
    computer_control(click, x=291, y=871) -> Clicked (291, 871) [NO VISIBLE CHANGE]
    SYS: Microphone muted.

Those coordinates were over JARVIS's own microphone button. A coordinate click
cannot see what is underneath it, and the assistant had just failed to reach
Spotify, so it guessed twice and muted itself.

The existing guard in `computer_control` protects the *user's* hands from being
taken mid-typing. This is the other half: the app must not aim at itself.

Implementation is Win32 directly rather than the automation driver, because this
has to work even when the driver is unavailable, and it is called on a path where
spending a subprocess round trip would be unreasonable.
"""

from __future__ import annotations

import os
import sys

try:
    import ctypes
    from ctypes import wintypes
    _WIN = sys.platform == "win32"
except Exception:                                              # noqa: BLE001
    _WIN = False

# Cached rectangles, refreshed on a timer: a click storm should not enumerate every
# window each time, but the HUD moves and resizes.
_CACHE: list[tuple[int, int, int, int]] = []
_CACHE_AT = 0.0
_TTL = 1.0


def _rects() -> list[tuple[int, int, int, int]]:
    """Screen rectangles of visible top-level windows owned by this process."""
    if not _WIN:
        return []

    class RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG),
                    ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    found: list[tuple[int, int, int, int]] = []
    own_pid = os.getpid()
    user32 = ctypes.windll.user32

    CALLBACK = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd, _lparam):
        try:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != own_pid:
                return True
            if not user32.IsWindowVisible(hwnd):
                return True
            rect = RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return True
            width = rect.right - rect.left
            height = rect.bottom - rect.top
            if width > 40 and height > 40:
                found.append((rect.left, rect.top, width, height))
        except Exception:                                      # noqa: BLE001
            pass
        return True

    try:
        user32.EnumWindows(CALLBACK(visit), 0)
    except Exception:                                          # noqa: BLE001
        return []
    return found


def rects(refresh: bool = False) -> list[tuple[int, int, int, int]]:
    global _CACHE, _CACHE_AT
    import time
    now = time.monotonic()
    if refresh or not _CACHE or (now - _CACHE_AT) > _TTL:
        _CACHE = _rects()
        _CACHE_AT = now
    return _CACHE


def contains(x: int, y: int) -> bool:
    """True when the point is inside one of this app's own windows."""
    try:
        x, y = int(x), int(y)
    except Exception:                                          # noqa: BLE001
        return False
    for left, top, width, height in rects():
        if left <= x <= left + width and top <= y <= top + height:
            return True
    return False


def describe(x: int, y: int) -> str:
    """A refusal that explains itself and says what to do instead."""
    return (f"Refusing to click ({x}, {y}): that point is inside JARVIS's own "
            f"window. Clicking itself is how the microphone got muted. Drive the "
            f"target application with computer_use instead, by element label, and "
            f"if that is not possible, say what failed rather than clicking blind.")
