"""
What is on the screen, and did it change? — the eyes, and the accountability,
for `actions.computer_control`.

Why this exists
---------------
Computer control used to be nine verbs that fired and forgot: `type`, `click`,
`press`, each pushed at whatever window held focus, with nothing read back. The
model was therefore free to narrate success it had never seen — "I've started
playback" after a keystroke that landed in the wrong window — and the user had
no way to tell the difference between the assistant working and the assistant
hoping.

Two cheap primitives fix most of that, and neither needs a language model:

  * `grab()` — a *window*, not the whole desktop. Capturing the target app
    instead of a 4K screen means the model sees the thing it is acting on at a
    usable size, and the request stays small.
  * `fingerprint()` / `difference()` — a downscaled grey thumbnail, compared
    before and after an action. A few hundred bytes and a few hundred
    microseconds answer "did anything actually change?", which is the question
    the old code never asked.

`idle_seconds()` is the third: how long since the human last touched a key or
the mouse. It is what lets control be *cooperative* — wait for a hand that is
already busy, rather than fighting it for the cursor.

Everything here is optional at import time. If mss or PIL is missing, each
function degrades to None and the caller simply loses its eyes, not the app.
"""

from __future__ import annotations

import ctypes
import io
import platform

_WINDOWS = platform.system() == "Windows"

try:
    import mss
    import mss.tools
    _MSS = True
except Exception:
    _MSS = False

try:
    from PIL import Image
    _PIL = True
except Exception:
    _PIL = False

# Thumbnail size for fingerprints. 32×32 greyscale is ~1 KB, is computed in
# about a millisecond, and still notices a list row appearing or a button
# changing state — which is all "did my action land?" needs.
_FP_W = 32
_FP_H = 32

# How a change is judged. Neither number is a percentage of the whole frame:
# one moving thing -- a video, a clock, a caret -- covers a few percent of any
# desktop at all times, and a whole-frame threshold either fires on that or is
# raised so high it misses real UI transitions.
#
# So the frame is divided into cells and a change has to be *extended*:
#   * a cell is "hot" when most of it moved,
#   * the screen changed if at least _HOT_CELLS cells are hot (a band of new
#     list rows, a dialog, a menu appearing),
#   * or if the change is spread over a large fraction of the frame anyway.
_CELLS      = 8        # 8x8 cells over the 32x32 thumbnail
_CELL_HOT   = 0.34     # fraction of a cell that must differ to count as hot
_HOT_CELLS  = 2        # how many hot cells mean "the screen changed"
_FP_SPREAD  = 0.14     # ...or this much of the whole frame changed


# ── geometry ────────────────────────────────────────────────────────────────

def window_rect(title: str):
    """Screen rectangle of the window whose title contains `title`.

    Returns (left, top, width, height) or None. Uses the same library the
    open_app focus path uses, so a window that can be focused can also be seen.
    """
    if not title:
        return None
    try:
        import pygetwindow as gw
        want = title.lower()
        for win in gw.getAllWindows():
            name = getattr(win, "title", "") or ""
            if want not in name.lower():
                continue
            w, h = int(win.width), int(win.height)
            if w < 80 or h < 60:          # tray ghosts and zero-size helpers
                continue
            return (int(win.left), int(win.top), w, h)
    except Exception:
        return None
    return None


def _clamp(rect):
    """Keep a capture inside the virtual desktop; mss returns garbage outside."""
    if not _MSS:
        return rect
    try:
        with mss.mss() as sct:
            desk = sct.monitors[0]
    except Exception:
        return rect
    left, top, w, h = rect
    x0 = max(left, desk["left"])
    y0 = max(top, desk["top"])
    x1 = min(left + w, desk["left"] + desk["width"])
    y1 = min(top + h, desk["top"] + desk["height"])
    if x1 - x0 < 8 or y1 - y0 < 8:
        return None
    return (x0, y0, x1 - x0, y1 - y0)


# ── capture ─────────────────────────────────────────────────────────────────

def capture_rect(window: str = ""):
    """The rectangle `grab()` will capture, in screen coordinates.

    Exposed because vision answers in *picture* coordinates while a click needs
    *desktop* coordinates. The difference is this rectangle's origin, and
    forgetting it is how a click lands on the wrong song.
    """
    if window:
        rect = window_rect(window)
        if rect is not None:
            clamped = _clamp(rect)
            if clamped is not None:
                return clamped
    if not _MSS:
        return None
    try:
        with mss.mss() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
        return (mon["left"], mon["top"], mon["width"], mon["height"])
    except Exception:
        return None


def grab(window: str = "", max_width: int = 1400):
    """A JPEG of the target window (or the whole desktop), plus its size.

    Returns (bytes, mime, (width, height)) or None. `max_width` is deliberately
    generous enough to read a list of song titles and small enough that the
    request stays cheap — a 4K screenshot is 8 MB of PNG and tells the model
    nothing a 1400 px wide one does not.
    """
    if not _MSS:
        return None

    rect = capture_rect(window)
    if rect is None:
        return None

    try:
        left, top, w, h = rect
        with mss.mss() as sct:
            shot = sct.grab({"left": left, "top": top, "width": w, "height": h})
            png = mss.tools.to_png(shot.rgb, shot.size)
    except Exception:
        return None

    if not _PIL:
        return png, "image/png", (w, h)

    try:
        img = Image.open(io.BytesIO(png)).convert("RGB")
        if img.width > max_width:
            ratio = max_width / float(img.width)
            img = img.resize((max_width, max(1, int(img.height * ratio))),
                             Image.BILINEAR)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=82, optimize=False)
        return buf.getvalue(), "image/jpeg", img.size
    except Exception:
        return png, "image/png", (w, h)


def brightness_report(window: str = "", buckets: int = 4):
    """Mean brightness across a coarse grid of the target window.

    Used to answer "is this window even rendering?" without a vision call — a
    window that came up blank, black, or still loading reads as a nearly flat
    grid, which is worth telling the model before it starts clicking at
    coordinates on an empty screen.
    """
    shot = grab(window=window, max_width=64)
    if shot is None or not _PIL:
        return None
    data = shot[0]
    try:
        img = Image.open(io.BytesIO(data)).convert("L")
        small = img.resize((buckets * 2, buckets), Image.BILINEAR)
        px = list(small.getdata())
    except Exception:
        return None
    means = [sum(px[i:i + 2]) / 2.0 for i in range(0, len(px), 2)]
    return {"mean": sum(means) / len(means),
            "spread": max(means) - min(means)}


# ── did it change? ──────────────────────────────────────────────────────────

def fingerprint(window: str = ""):
    """A small greyscale thumbnail of the target, as bytes, or None."""
    shot = grab(window=window, max_width=_FP_W * 4)
    if shot is None or not _PIL:
        return None
    try:
        img = Image.open(io.BytesIO(shot[0])).convert("L")
        img = img.resize((_FP_W, _FP_H), Image.BILINEAR)
        return img.tobytes()
    except Exception:
        return None


def difference(a, b):
    """Fraction of the thumbnail that differs, 0.0 .. 1.0. None if unusable."""
    if a is None or b is None or len(a) != len(b):
        return None
    diff = 0
    # 12/255 ignores JPEG noise and an antialiased caret; it still catches a row
    # of new search results or a button changing from Play to Pause.
    for x, y in zip(a, b):
        if abs(x - y) > 12:
            diff += 1
    return diff / float(len(a))


def difference_profile(a, b):
    """(overall fraction, number of hot cells) — the shape of the change.

    Returned separately from the verdict so the caller can log or reason about
    a borderline frame instead of being handed a bare True/False.
    """
    if a is None or b is None or len(a) != len(b) or len(a) != _FP_W * _FP_H:
        return None

    total = 0
    hot = 0
    cell_w = _FP_W // _CELLS
    cell_h = _FP_H // _CELLS
    for cy in range(_CELLS):
        for cx in range(_CELLS):
            moved = 0
            size = 0
            for y in range(cy * cell_h, (cy + 1) * cell_h):
                row = y * _FP_W
                for x in range(cx * cell_w, (cx + 1) * cell_w):
                    i = row + x
                    size += 1
                    if abs(a[i] - b[i]) > 12:
                        moved += 1
            total += moved
            if size and moved / float(size) >= _CELL_HOT:
                hot += 1
    return total / float(len(a)), hot


def changed(before, after) -> bool | None:
    """Whether the screen moved in a way an action could plausibly have caused.

    A caret blinking, a clock ticking or a video playing touches one cell and no
    more, so it no longer reads as "the action worked". A result list filling
    in, a menu opening or a dialog appearing covers several.
    """
    profile = difference_profile(before, after)
    if profile is None:
        return None
    overall, hot = profile
    return hot >= _HOT_CELLS or overall >= _FP_SPREAD


# ── is the human using the machine? ─────────────────────────────────────────

class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint),
                ("dwTime", ctypes.c_uint)]


def idle_seconds() -> float | None:
    """Seconds since the last real key press or mouse movement.

    This is the whole basis of working *with* the user rather than against them:
    under a second, their hands are on the machine and an injected click will
    fight them for the cursor. None on platforms we cannot ask.
    """
    if not _WINDOWS:
        return None
    try:
        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
        # GetTickCount wraps every ~49 days; the mask keeps the subtraction sane
        # across the wrap instead of returning a negative age.
        return max(0.0, ((now - info.dwTime) & 0xFFFFFFFF) / 1000.0)
    except Exception:
        return None
