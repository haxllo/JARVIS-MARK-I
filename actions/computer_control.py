#computer_control.py
import io
import json
import platform
import re
import string
import subprocess
import sys

if platform.system() == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}
import time
import random
from pathlib import Path

try:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE    = 0.05
    _PYAUTOGUI = True
except ImportError:
    _PYAUTOGUI = False

try:
    import pyperclip
    _PYPERCLIP = True
except ImportError:
    _PYPERCLIP = False

try:
    from core import screen_state
    _SCREEN_STATE = True
except Exception:
    _SCREEN_STATE = False

try:
    from core import own_window
    _OWN_WINDOW = True
except Exception:                                              # noqa: BLE001
    _OWN_WINDOW = False

def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


_BASE         = _base_dir()
_CONFIG_PATH  = _BASE / "config" / "api_keys.json"
_MEMORY_PATH  = _BASE / "memory" / "long_term.json"

def _load_config() -> dict:
    try:
        return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}

def _platform_os() -> str:
    return {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(
        platform.system(), "linux"
    )

def _get_os() -> str:
    return _load_config().get("os_system", _platform_os()).lower()


def _get_api_key() -> str:
    return _load_config().get("gemini_api_key", "")

_SAFE_SCREENSHOT_ROOTS = (
    Path.home(),
)

def _safe_screenshot_path(requested: str | None) -> Path:
    fallback = Path.home() / "Desktop" / "jarvis_screenshot.png"
    if not requested:
        return fallback
    try:
        p = Path(requested).expanduser().resolve()
        for root in _SAFE_SCREENSHOT_ROOTS:
            if p.is_relative_to(root.resolve()):
                p.parent.mkdir(parents=True, exist_ok=True)
                return p
    except Exception:
        pass
    return fallback

def _require_pyautogui():
    if not _PYAUTOGUI:
        raise RuntimeError("PyAutoGUI not installed. Run: pip install pyautogui")


# -- working with the user, not against them ---------------------------------
#
# Injected input and a human share one cursor and one focus. A click that
# arrives mid-sentence lands in the wrong place and takes their focus with it,
# which is what "it interrupts my work" means in practice. So a mutating action
# waits for a hand that is already busy, and then gives up rather than fight:
# the model is told to try again and nothing is left half-done.
_YIELD_IDLE   = 0.45     # seconds of quiet before we are willing to act
_YIELD_BUDGET = 12.0     # how long we will wait for it: people pause constantly,
                         # and two and a half seconds of patience is why this used
                         # to answer "you are using the mouse" while the user was
                         # only moving it across the screen

# Verbs that change something. Reading the clipboard does not move the screen,
# so it does not need the guard or the before/after comparison.
_MUTATING = {
    "type", "smart_type", "click", "double_click", "right_click", "move",
    "drag", "hotkey", "press", "scroll", "paste", "clear_field", "screen_click",
}


# Actions that move the real pointer or type into whatever holds focus. When the
# window underneath publishes an interface, these are the wrong tool: the same job
# is done by naming an element, with no pointer and no guessing. The escape hatch is
# an explicit force=true, for a canvas region inside an app that otherwise has a
# tree.
_AX_BETTER = {"click", "double_click", "right_click", "move", "drag", "scroll",
              "type", "smart_type", "clear_field", "paste", "copy"}
_AX_MIN_ELEMENTS = 20


def _foreground_hwnd() -> int:
    """The window the user is actually looking at, by Win32's own answer."""
    try:
        import ctypes
        return int(ctypes.windll.user32.GetForegroundWindow() or 0)
    except Exception:                                          # noqa: BLE001
        return 0


def _published_elements() -> tuple[int, str]:
    """How much the window the user is looking at publishes, and its name.

    This asked the window list for its top entry, which is not the foreground
    window: it answered "Program Manager" with 228 elements and used that to refuse
    typing into a chat that was open in front. Program Manager is the desktop, and
    the count was some other window's. GetForegroundWindow is the only thing that
    knows what is in front.
    """
    try:
        from actions.computer_use import _windows
        from core import cua
    except Exception:                                          # noqa: BLE001
        return 0, ""

    windows = [w for w in _windows() if w.get("title")]
    if not windows:
        return 0, ""
    hwnd = _foreground_hwnd()
    target = next((w for w in windows if int(w.get("window_id") or 0) == hwnd), None)
    if target is None:
        windows.sort(key=lambda w: (w.get("z_index") is None, w.get("z_index") or 0))
        target = windows[0]
    got = cua.call("get_window_state",
                   {"pid": int(target.get("pid") or 0),
                    "window_id": target.get("window_id"),
                    "tree_format": "markdown"}, timeout=60)
    if not got.get("ok"):
        return 0, str(target.get("title") or "")
    return int(got.get("total_element_count") or 0), str(got.get("window_title") or target.get("title") or "")


def _prefer_ax(action: str, params: dict) -> str:
    """Refuse the pointer path when the target window can be driven by name."""
    if action not in _AX_BETTER:
        return ""
    if str(params.get("force", "")).lower() in ("true", "1", "yes"):
        return ""
    count, title = _published_elements()
    if count < _AX_MIN_ELEMENTS:
        return ""
    return (f"Not using the pointer for this: {title!r} publishes {count} elements, "
            f"so the same action can be done by name with computer_use "
            f"(action=state, then act on the element's label, then verify). That "
            f"route moves no cursor and cannot click the wrong thing. Use "
            f"force=true only for a canvas region inside the window.")


def _yield_to_user(seconds: float = _YIELD_BUDGET) -> bool:
    """Wait until the user has been hands-off a moment. False if they never were."""
    if not _SCREEN_STATE:
        return True
    end = time.time() + seconds
    while time.time() < end:
        idle = screen_state.idle_seconds()
        if idle is None or idle >= _YIELD_IDLE:
            return True
        time.sleep(0.10)
    return False


def _fp(window: str = ""):
    return screen_state.fingerprint(window) if _SCREEN_STATE else None


def _describe_change(before, window: str = "", settle: float = 0.55) -> str:
    """What actually happened, appended to the action's own answer.

    This is the difference between reporting an action and reporting its
    effect. A stale screen is the machine's own evidence that the keystroke
    went somewhere else — and without it the assistant is free to narrate
    success it never saw, which is exactly what it used to do.
    """
    if before is None or not _SCREEN_STATE:
        return ""
    time.sleep(settle)
    moved = screen_state.changed(before, _fp(window))
    if moved is None:
        return ""
    if moved:
        return " [screen changed]"
    return (" [NO VISIBLE CHANGE — this may not have landed. Do not tell the "
            "user it worked until you have checked with wait_until or scan.]")


def _target_window(params: dict) -> str:
    """Which window this action is aimed at, resolved to its real title.

    A music player renames its window after the track, so "Spotify" stops matching
    the title the moment something plays. That made a scan report "no window
    matching 'Spotify' is open" about a window that was open and playing. Resolving
    through the same resolver the accessibility layer uses means the name the user
    speaks keeps working.
    """
    wanted = str(params.get("window", "") or "").strip()
    if not wanted:
        return ""
    try:
        from actions.computer_use import _pick
        win, _why = _pick({"window": wanted})
        if win and win.get("title"):
            return str(win["title"])
    except Exception:                                          # noqa: BLE001
        pass
    return wanted


def _origin(window: str) -> tuple[int, int]:
    """Screen position of the captured region's top-left corner."""
    if _SCREEN_STATE:
        rect = screen_state.capture_rect(window)
        if rect:
            return int(rect[0]), int(rect[1])
    return 0, 0


def _preflight(window: str = "") -> str | None:
    """The first reason a look cannot happen, in the order it would fail.

    Returned as a sentence for the user, because the alternative is what this
    tool used to do: blame the window when the real problem was the key.
    """
    if not _SCREEN_STATE:
        return ("screen capture is unavailable on this machine (mss or Pillow is "
                "missing)")
    if not _get_api_key():
        return ("no API key is configured, so I cannot look at the screen at all")
    if window and screen_state.window_rect(window) is None:
        return (f"no window matching {window!r} is open — open or focus it first "
                f"(open_app, or focus_window)")
    return None


def _vision(prompt: str, window: str, max_width: int = 1400) -> str | None:
    """One look at the target window, answered as text."""
    if not _SCREEN_STATE or not _get_api_key():
        return None
    shot = screen_state.grab(window=window, max_width=max_width)
    if shot is None:
        return None
    data, mime, size = shot
    try:
        from google.genai import types as gtypes
        from core import gemini
        response = gemini.call(
            [gtypes.Part.from_bytes(data=data, mime_type=mime),
             prompt.format(w=size[0], h=size[1])],
            tier=gemini.FAST, timeout_ms=25_000,
        )
        return (response.text or "").strip() if response is not None else None
    except Exception as e:
        print(f"[ComputerControl] vision failed: {e}")
        return None


_SCAN_PROMPT = (
    "This is a screenshot of one application window, {w}x{h} pixels.\n"
    "Describe it in exactly this shape and nothing else:\n"
    "STATE: <one line: which app, which screen it is showing, what is selected "
    "or focused, whether anything is loading>\n"
    "ELEMENTS:\n"
    "1. <role> \"<label or visible text>\" @ x,y\n"
    "   (repeat, at most 14, most useful first: search fields, buttons, list "
    "rows, menu items. x,y is the CENTRE of the element in the screenshot's "
    "own pixels.)\n"
    "If the window is blank, still loading, or shows no usable UI, write "
    "STATE: EMPTY and stop."
)

_WAIT_PROMPT = (
    "This is a screenshot of an application window, {w}x{h} pixels.\n"
    "Is this present on it: {q}\n"
    "Reply with ONLY the centre coordinates as x,y in the screenshot's pixels, "
    "or the single word NOT_YET."
)


def _scan(window: str = "", question: str = "") -> str:
    """Look at the target window: one state line, then a coordinate list.

    The 'look' half of look-then-act. The old tool asked the model to click
    things it had never been shown, which is how a four-step sequence like
    "search, press enter, claim it is playing" could run without one of the
    steps being checked.
    """
    why = _preflight(window)
    if why:
        return f"Cannot scan: {why}."
    answer = _vision(_SCAN_PROMPT, window)
    if not answer:
        return ("Cannot scan: the capture or the vision call failed. That is a "
                "fault, not an empty screen — say so rather than guessing.")

    ox, oy = _origin(window)
    if ox or oy:
        answer += (f"\n(picture coordinates are offset by {ox},{oy} from the "
                   f"screen — add it before clicking.)")

    if question.strip():
        extra = _vision(
            "Look only at this screenshot and answer in one short sentence. "
            "Question: " + question.strip(), window)
        if extra:
            answer += "\nANSWER: " + extra

    flat = screen_state.brightness_report(window) if _SCREEN_STATE else None
    if flat and flat["spread"] < 6:
        answer += ("\nNOTE: the window is almost uniformly flat — it may still "
                   "be loading or showing nothing.")
    return answer


def _wait_until(description: str, timeout: float = 10.0, window: str = "",
                interval: float = 1.0) -> str:
    """Poll the window until `description` appears. The verification primitive.

    "I pressed enter" and "the track is playing" are different claims, and only
    one of them is checkable. This checks, and says which.
    """
    if not description.strip():
        return "wait_until needs a description of what to wait for."
    why = _preflight(window)
    if why:
        return f"Cannot check: {why}."
    timeout = max(1.0, min(60.0, float(timeout)))
    interval = max(0.3, min(5.0, float(interval)))
    ox, oy = _origin(window)

    start = time.time()
    attempts = 0
    while time.time() - start < timeout:
        attempts += 1
        answer = _vision(_WAIT_PROMPT.replace("{q}", description), window)
        if answer:
            upper = answer.upper()
            if "NOT_YET" not in upper and "NOT FOUND" not in upper:
                match = re.search(r"(\d+)\s*,\s*(\d+)", answer)
                took = time.time() - start
                if match:
                    x = int(match.group(1)) + ox
                    y = int(match.group(2)) + oy
                    return (f"Appeared after {took:.1f}s at {x},{y} "
                            f"({attempts} check{'s' if attempts != 1 else ''}).")
                return f"Appeared after {took:.1f}s: {answer}"
        time.sleep(interval)

    return (f"Still not there after {timeout:.0f}s and {attempts} checks: "
            f"{description!r}. Whatever was meant to produce it probably did not "
            f"happen — do not report it as done.")

_FIRST_NAMES = [
    "Alex", "Jordan", "Taylor", "Morgan", "Casey", "Riley", "Drew", "Quinn",
    "Avery", "Blake", "Cameron", "Dakota", "Emerson", "Finley", "Harper",
]
_LAST_NAMES = [
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller",
    "Davis", "Wilson", "Moore", "Taylor", "Anderson", "Thomas", "Jackson",
]
_DOMAINS = ["gmail.com", "yahoo.com", "outlook.com", "proton.me", "mail.com"]


def _random_data(data_type: str) -> str:
    dt = data_type.lower().strip()

    if dt == "first_name":
        return random.choice(_FIRST_NAMES)

    if dt == "last_name":
        return random.choice(_LAST_NAMES)

    if dt == "name":
        return f"{random.choice(_FIRST_NAMES)} {random.choice(_LAST_NAMES)}"

    if dt == "email":
        first = random.choice(_FIRST_NAMES).lower()
        last  = random.choice(_LAST_NAMES).lower()
        num   = random.randint(10, 999)
        return f"{first}.{last}{num}@{random.choice(_DOMAINS)}"

    if dt == "username":
        return f"{random.choice(_FIRST_NAMES).lower()}{random.randint(100, 9999)}"

    if dt == "password":
        chars = string.ascii_letters + string.digits + "!@#$%"
        raw   = (
            random.choice(string.ascii_uppercase)
            + random.choice(string.digits)
            + random.choice("!@#$%")
            + "".join(random.choices(chars, k=9))
        )
        return "".join(random.sample(raw, len(raw)))

    if dt == "phone":
        return f"+1{random.randint(200,999)}{random.randint(1_000_000, 9_999_999)}"

    if dt == "birthday":
        y = random.randint(1980, 2000)
        m = random.randint(1, 12)
        d = random.randint(1, 28)
        return f"{m:02d}/{d:02d}/{y}"

    if dt == "address":
        num    = random.randint(100, 9999)
        street = random.choice(["Main St", "Oak Ave", "Park Blvd", "Elm St", "Cedar Ln"])
        return f"{num} {street}"

    if dt == "zip_code":
        return str(random.randint(10000, 99999))

    if dt == "city":
        return random.choice(["New York", "Los Angeles", "Chicago", "Houston", "Phoenix"])

    return f"random_{data_type}_{random.randint(1000, 9999)}"

def _user_profile() -> dict:
    """Read identity fields from long-term memory."""
    try:
        if _MEMORY_PATH.exists():
            data     = json.loads(_MEMORY_PATH.read_text(encoding="utf-8"))
            identity = data.get("identity", {})
            return {k: v.get("value", "") for k, v in identity.items()}
    except Exception:
        pass
    return {}

def _type(text: str, interval: float = 0.03) -> str:
    _require_pyautogui()
    time.sleep(0.3)
    pyautogui.typewrite(text, interval=interval)
    return f"Typed: {text[:60]}{'…' if len(text) > 60 else ''}"


def _smart_type(text: str, clear_first: bool = True) -> str:
    _require_pyautogui()
    if clear_first:
        _clear_field()
        time.sleep(0.1)

    if len(text) > 20 and _PYPERCLIP:
        pyperclip.copy(text)
        time.sleep(0.1)
        paste_key = "command" if _get_os() == "mac" else "ctrl"
        pyautogui.hotkey(paste_key, "v")
        return f"Smart-typed (clipboard): {text[:60]}{'…' if len(text) > 60 else ''}"

    pyautogui.typewrite(text, interval=0.04)
    return f"Smart-typed: {text[:60]}{'…' if len(text) > 60 else ''}"


def _own(x, y) -> str:
    """A refusal when a coordinate lands on this application's own window.

    See core/own_window.py: two blind clicks on the HUD muted the microphone that
    had just been asked to listen.
    """
    if _OWN_WINDOW and x is not None and y is not None and own_window.contains(x, y):
        return own_window.describe(x, y)
    return ""


def _click(x=None, y=None, button: str = "left", clicks: int = 1) -> str:
    _require_pyautogui()
    refused = _own(x, y)
    if refused:
        return refused
    if x is None or y is None:
        # "Click where the pointer happens to be" is not an instruction anybody
        # gives. In a logged session it was issued after a name lookup failed and
        # the window under the pointer was the target's neighbour, which is one
        # step away from clicking anything at all. No coordinates means no target.
        return ("Refusing to click: no coordinates were given, and clicking wherever "
                "the pointer happens to be is not a target. Either give x and y, or "
                "use computer_use with the element's label, which does not depend on "
                "where the mouse is.")
    pyautogui.click(x, y, button=button, clicks=clicks)
    return f"{'Double-c' if clicks == 2 else 'C'}licked ({x}, {y}) [{button}]"


def _hotkey(*keys) -> str:
    _require_pyautogui()
    pyautogui.hotkey(*keys)
    return f"Hotkey: {'+'.join(keys)}"


# Media keys, by the names a person would use for them. On Windows the OS
# routes these to whatever is playing, so they work on a window that is
# minimised, hidden in the tray, or behind the assistant — no focus required.
_MEDIA_ALIASES = {
    "play": "playpause", "pause": "playpause", "play_pause": "playpause",
    "play/pause": "playpause", "playpause": "playpause", "toggle": "playpause",
    "resume": "playpause",
    "next": "nexttrack", "next_track": "nexttrack", "nexttrack": "nexttrack",
    "skip": "nexttrack", "forward": "nexttrack",
    "previous": "prevtrack", "prev": "prevtrack", "back": "prevtrack",
    "prev_track": "prevtrack", "prevtrack": "prevtrack", "last": "prevtrack",
    "mute": "volumemute", "unmute": "volumemute", "volumemute": "volumemute",
    "volume_up": "volumeup", "louder": "volumeup", "volup": "volumeup",
    "volume_down": "volumedown", "quieter": "volumedown", "voldown": "volumedown",
}


def _press(key: str) -> str:
    """Press one key, with the media keys spelled the way people say them.

    `pyautogui` already knows how to send `playpause` / `nexttrack` / `prevtrack`
    / `volumeup` and the rest, and on Windows the OS routes those to whatever is
    playing — so they reach a player **without focusing its window**, which is
    the only way to drive one that sits in the tray.

    The aliases are the point: the natural request is "play" or "next", not
    `playpause`. Without them the model either typed p-l-a-y into whatever had
    focus or concluded it could not control playback at all.
    """
    key = str(key or "").strip().lower()
    key = _MEDIA_ALIASES.get(key, key)
    _require_pyautogui()
    pyautogui.press(key)
    if key.endswith(("track", "pause")) or key.startswith("volume") or key == "stop":
        return f"Pressed media key: {key}"
    return f"Pressed: {key}"


def _scroll(direction: str = "down", amount: int = 3) -> str:
    _require_pyautogui()
    vertical   = direction in ("up", "down")
    clicks     = amount if direction in ("up", "right") else -amount
    pyautogui.scroll(clicks) if vertical else pyautogui.hscroll(clicks)
    return f"Scrolled {direction} ×{amount}"


def _move(x: int, y: int, duration: float = 0.3) -> str:
    _require_pyautogui()
    refused = _own(x, y)
    if refused:
        return refused
    pyautogui.moveTo(x, y, duration=duration)
    return f"Mouse → ({x}, {y})"


def _drag(x1: int, y1: int, x2: int, y2: int, duration: float = 0.5) -> str:
    _require_pyautogui()
    refused = _own(x1, y1)
    if refused:
        return refused
    pyautogui.moveTo(x1, y1, duration=0.2)
    pyautogui.dragTo(x2, y2, duration=duration, button="left")
    return f"Dragged ({x1},{y1}) → ({x2},{y2})"


def _clipboard_get() -> str:
    if _PYPERCLIP:
        return pyperclip.paste()
    _hotkey("ctrl", "c")
    time.sleep(0.2)
    return "(copied — pyperclip unavailable for read)"


def _clipboard_paste(text: str) -> str:
    if _PYPERCLIP:
        pyperclip.copy(text)
        time.sleep(0.1)
        _require_pyautogui()
        paste_key = "command" if _get_os() == "mac" else "ctrl"
        pyautogui.hotkey(paste_key, "v")
        return f"Pasted: {text[:60]}{'…' if len(text) > 60 else ''}"
    return "pyperclip not available"


def _screenshot(save_path: str | None = None) -> str:
    _require_pyautogui()
    path = _safe_screenshot_path(save_path)
    img  = pyautogui.screenshot()
    img.save(str(path))
    return f"Screenshot saved: {path}"


def _clear_field() -> str:
    _require_pyautogui()
    select_key = "command" if _get_os() == "mac" else "ctrl"
    pyautogui.hotkey(select_key, "a")
    time.sleep(0.1)
    pyautogui.press("delete")
    return "Field cleared"

def _focus_window(title: str) -> str:
    os_name = _get_os()

    if os_name == "windows":
        try:
            script = f'(New-Object -ComObject WScript.Shell).AppActivate("{title}")'
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True, timeout=5, **_WIN_HIDE,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except Exception as e:
            return f"focus_window (Windows) failed: {e}"

    if os_name == "mac":
        script = (
            f'tell application "System Events" to '
            f'set frontmost of (first process whose name contains "{title}") to true'
        )
        try:
            subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except Exception as e:
            return f"focus_window (macOS) failed: {e}"

    if os_name == "linux":
        try:
            result = subprocess.run(
                ["wmctrl", "-a", title],
                capture_output=True, timeout=5,
            )
            if result.returncode == 0:
                time.sleep(0.3)
                return f"Focused window: {title}"
        except FileNotFoundError:
            pass
        try:
            result = subprocess.run(
                ["xdotool", "search", "--name", title, "windowactivate"],
                capture_output=True, timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except FileNotFoundError:
            return "focus_window (Linux) requires wmctrl or xdotool"
        except Exception as e:
            return f"focus_window (Linux) failed: {e}"

    return f"focus_window: unknown OS '{os_name}'"

def _screen_find(description: str, window: str = "") -> tuple[int, int] | None:
    """Where is this element? Coordinates are returned in *screen* pixels.

    Captures the target window rather than the whole desktop when one is named:
    the element is then large enough in the picture to be located precisely, and
    the offset of the window itself is added back on so the answer can be
    clicked.
    """
    if not description.strip() or _preflight(window):
        return None

    prompt = (
        "This is a screenshot of an application window, {w}x{h} pixels. "
        "Locate the UI element described as: '" + description + "'. "
        "Reply with ONLY its centre as x,y in the screenshot's pixels. "
        "If it is not visible, reply: NOT_FOUND"
    )
    text = _vision(prompt, window)
    if not text or "NOT_FOUND" in text.upper():
        return None

    match = re.search(r"(\d+)\s*,\s*(\d+)", text)
    if not match:
        return None
    ox, oy = _origin(window)
    return int(match.group(1)) + ox, int(match.group(2)) + oy

def _dispatch(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """
    Dispatch table for all computer control actions.

    parameters keys (all optional unless noted):
      action        : (required) one of the actions listed below
      text          : text to type or paste
      x, y          : screen coordinates
      button        : 'left' | 'right' (default: left)
      keys          : hotkey string, e.g. 'ctrl+c'
      key           : single key name, e.g. 'enter'
      direction     : 'up' | 'down' | 'left' | 'right'
      amount        : scroll amount (default: 3)
      seconds       : wait duration
      title         : window title fragment for focus_window
      description   : natural-language element description for screen_find/click
      type          : data type for random_data
      field         : memory field name for user_data
      clear_first   : bool, clear field before typing (default: true)
      path          : save path for screenshot (must be inside home dir)
      window        : window title fragment to LOOK AT. Highly recommended for
                      scan / wait_until / screen_find / screen_click: the capture
                      is then that window at usable size instead of the desktop
      question      : optional extra question for scan
      timeout       : seconds for wait_until (default 10)
      interval      : seconds between wait_until checks (default 1)

    Actions:
      type          — type text at cursor
      smart_type    — clear field + type (clipboard-backed)
      click         — left click
      double_click  — double left click
      right_click   — right click
      move          — move mouse
      drag          — click-drag between two points
      hotkey        — key combination
      press         — single key
      scroll        — scroll the wheel
      copy          — read clipboard
      paste         — write + paste clipboard
      screenshot    — capture screen (safe path only)
      wait          — sleep N seconds
      clear_field   — select-all + delete
      focus_window  — bring window to foreground
      screen_find   — AI element finder (returns x,y)
      screen_click  — AI element finder + click
      random_data   — generate fake form data
      user_data     — pull real data from memory
      scan          — LOOK FIRST: screenshot the window, return its state and a
                      numbered list of elements with coordinates
      wait_until    — CHECK AFTER: poll until something appears, or report that
                      it never did

    Working on screen, in order: focus_window → scan → act → wait_until.
    Mutating actions reply with [screen changed] or [NO VISIBLE CHANGE], and
    refuse to fire while the user is typing. Never tell the user an action
    worked on the strength of having called it — wait_until or scan is what
    proves it.
    """
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    if not action:
        return "No action specified for computer_control."

    if player:
        player.write_log(f"[Computer] {action}")

    print(f"[ComputerControl] ▶ {action}  {params}")

    try:

        if action == "type":
            return _type(params.get("text", ""))

        if action == "smart_type":
            return _smart_type(
                params.get("text", ""),
                clear_first=params.get("clear_first", True),
            )

        if action in ("click", "left_click"):
            return _click(params.get("x"), params.get("y"), "left", 1)

        if action == "double_click":
            return _click(params.get("x"), params.get("y"), "left", 2)

        if action == "right_click":
            return _click(params.get("x"), params.get("y"), "right", 1)

        if action == "move":
            return _move(int(params.get("x", 0)), int(params.get("y", 0)))

        if action == "drag":
            return _drag(
                int(params.get("x1", 0)), int(params.get("y1", 0)),
                int(params.get("x2", 0)), int(params.get("y2", 0)),
            )

        if action == "hotkey":
            raw  = params.get("keys", "")
            keys = [k.strip() for k in raw.split("+")] if isinstance(raw, str) else raw
            return _hotkey(*keys)

        if action == "press":
            return _press(params.get("key", "enter"))

        if action == "scroll":
            return _scroll(
                direction=params.get("direction", "down"),
                amount=int(params.get("amount", 3)),
            )

        if action == "copy":
            return _clipboard_get()

        if action == "paste":
            return _clipboard_paste(params.get("text", ""))

        if action == "screenshot":
            return _screenshot(params.get("path"))

        if action == "scan":
            return _scan(_target_window(params), params.get("question", ""))

        if action == "wait_until":
            return _wait_until(params.get("description", ""),
                               params.get("timeout", 10.0),
                               _target_window(params),
                               params.get("interval", 1.0))

        if action == "screen_find":
            coords = _screen_find(params.get("description", ""),
                                  _target_window(params))
            return f"{coords[0]},{coords[1]}" if coords else "NOT_FOUND"

        if action == "screen_click":
            desc   = params.get("description", "")
            coords = _screen_find(desc, _target_window(params))
            if coords:
                time.sleep(0.2)
                _click(x=coords[0], y=coords[1])
                return f"Clicked '{desc}' at {coords}"
            return f"Element not found on screen: '{desc}'"

        if action == "wait":
            secs = float(params.get("seconds", 1.0))
            secs = min(secs, 30.0)
            time.sleep(secs)
            return f"Waited {secs}s"

        if action == "clear_field":
            return _clear_field()

        if action == "focus_window":
            return _focus_window(params.get("title", ""))

        if action == "random_data":
            dt     = params.get("type", "name")
            result = _random_data(dt)
            print(f"[ComputerControl] 🎲 random {dt} → {result}")
            return result

        if action == "user_data":
            field   = params.get("field", "name")
            profile = _user_profile()
            value   = profile.get(field, "")
            if not value:
                value = _random_data(field)
                print(f"[ComputerControl] ⚠️ No '{field}' in memory, using random: {value}")
            return value

        return f"Unknown action: '{action}'"

    except Exception as e:
        print(f"[ComputerControl] ❌ {action}: {e}")
        return f"computer_control '{action}' failed: {e}"


def computer_control(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    """Look-then-act wrapper around `_dispatch`.

    Every mutating verb now has three things it did not have before: it waits
    for the user to stop typing, it records what the screen looked like first,
    and it reports whether the screen actually moved. The verbs themselves are
    unchanged.
    """
    params = parameters or {}
    action = str(params.get("action", "")).lower().strip()
    window = _target_window(params)

    if action in _MUTATING:
        preferred = _prefer_ax(action, params)
        if preferred:
            return preferred
        if not _yield_to_user():
            return (f"Not {action}ing: this action needs the physical mouse and "
                    f"the keyboard is in use right now. Do not ask the user to stop "
                    f"using it, and do not wait for permission. Do the same thing "
                    f"with computer_use instead (state, then act on the element by "
                    f"label, then verify), which works without touching the pointer "
                    f"at all. Only canvas or game targets with no interface at all "
                    f"need this layer, and only they may ask the user to pause.")
        before = _fp(window)
    else:
        before = None

    result = _dispatch(parameters, response=response, player=player,
                       session_memory=session_memory)
    if before is not None:
        if action in ("type", "smart_type", "copy", "paste"):
            # Typing into a field changes a few dozen pixels, which the cell
            # comparison does not consider a change, so it reported "nothing
            # happened" after every successful keystroke. A verdict that is wrong
            # half the time trains the reader to ignore it.
            result += (" (typed; a text field does not register as a screen "
                       "change, so read the field back to confirm)")
        else:
            result += _describe_change(before, window)
    return result


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────
TOOL = {
    "name": "computer_control",
    "description": "Legacy pointer control: type, click, hotkeys, scroll, move mouse, screenshots, find elements on screen. This moves the REAL mouse and takes the cursor, so it is the wrong tool for a normal application window: use computer_use for anything with an accessibility tree. Use this for canvases, games, and windows that publish nothing. ALWAYS scan a window before clicking into it and wait_until after, so you know the action landed instead of assuming it. For music or video playback use the `press` action with a media key ('playpause', 'nexttrack', 'prevtrack') — it reaches the running player without needing its window focused.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "type | smart_type | click | double_click | right_click | hotkey | "
                    "press | scroll | move | copy | paste | screenshot | wait | "
                    "clear_field | focus_window | scan | wait_until | screen_find | "
                    "screen_click | random_data | user_data. "
                    "Use 'scan' to look at a window and get element coordinates, "
                    "and 'wait_until' to confirm an action actually took effect."
                )
            },
            "text": {
                "type": "STRING",
                "description": "Text to type or paste"
            },
            "x": {
                "type": "INTEGER",
                "description": "X coordinate"
            },
            "y": {
                "type": "INTEGER",
                "description": "Y coordinate"
            },
            "keys": {
                "type": "STRING",
                "description": "Key combination e.g. 'ctrl+c'"
            },
            "key": {
                "type": "STRING",
                "description": (
                    "Single key e.g. 'enter'. Also accepts the media keys, which "
                    "control playback in ANY running player without focusing it: "
                    "'playpause' (or 'play'/'pause'), 'nexttrack', 'prevtrack', "
                    "'volumeup', 'volumedown', 'volumemute'."
                )
            },
            "direction": {
                "type": "STRING",
                "description": "up | down | left | right"
            },
            "amount": {
                "type": "INTEGER",
                "description": "Scroll amount (default: 3)"
            },
            "seconds": {
                "type": "NUMBER",
                "description": "Seconds to wait"
            },
            "title": {
                "type": "STRING",
                "description": "Window title for focus_window"
            },
            "description": {
                "type": "STRING",
                "description": "Element description for screen_find/screen_click"
            },
            "type": {
                "type": "STRING",
                "description": "Data type for random_data"
            },
            "field": {
                "type": "STRING",
                "description": "Field for user_data: name|email|city"
            },
            "clear_first": {
                "type": "BOOLEAN",
                "description": "Clear field before typing (default: true)"
            },
            "path": {
                "type": "STRING",
                "description": "Save path for screenshot"
            },
            "window": {
                "type": "STRING",
                "description": (
                    "Window title fragment to look at, e.g. 'Spotify'. Use it for "
                    "scan, wait_until, screen_find and screen_click: the capture is "
                    "then that window at a readable size instead of the whole "
                    "desktop, and coordinates come back in screen pixels."
                )
            },
            "question": {
                "type": "STRING",
                "description": "Extra question to answer about the window, for scan"
            },
            "timeout": {
                "type": "NUMBER",
                "description": "Seconds to keep checking, for wait_until (default 10)"
            },
            "interval": {
                "type": "NUMBER",
                "description": "Seconds between checks, for wait_until (default 1)"
            }
        },
        "required": [
            "action"
        ]
    },
    "handler": computer_control,
}
