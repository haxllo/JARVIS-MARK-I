import json
import re
import subprocess
import sys
import time
from pathlib import Path

try:
    import pyautogui
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE    = 0.06
    _PYAUTOGUI = True
except ImportError:
    _PYAUTOGUI = False

try:
    import pyperclip
    _PYPERCLIP = True
except ImportError:
    _PYPERCLIP = False

def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

def _get_os() -> str:
    try:
        cfg = json.loads(
            (_base_dir() / "config" / "api_keys.json").read_text(encoding="utf-8")
        )
        return cfg.get("os_system", "windows").lower()
    except Exception:
        return "windows"


def _require_pyautogui():
    if not _PYAUTOGUI:
        raise RuntimeError("PyAutoGUI not installed. Run: pip install pyautogui")


def _paste_text(text: str) -> None:
    _require_pyautogui()

    os_name = _get_os()
    paste_hotkey = ("command", "v") if os_name == "mac" else ("ctrl", "v")

    if _PYPERCLIP:
        pyperclip.copy(text)
        time.sleep(0.15)
        pyautogui.hotkey(*paste_hotkey)
        time.sleep(0.1)
    else:
        pyautogui.write(text, interval=0.03)


def _clear_and_paste(text: str) -> None:
    _require_pyautogui()
    os_name = _get_os()
    select_all = ("command", "a") if os_name == "mac" else ("ctrl", "a")
    pyautogui.hotkey(*select_all)
    time.sleep(0.1)
    pyautogui.press("delete")
    time.sleep(0.1)
    _paste_text(text)

def _open_app(app_name: str) -> bool:
    _require_pyautogui()
    os_name = _get_os()

    try:
        if os_name == "windows":
            pyautogui.press("win")
            time.sleep(0.5)
            _paste_text(app_name)
            time.sleep(0.6)
            pyautogui.press("enter")
            time.sleep(2.5)
            return True

        elif os_name == "mac":
            result = subprocess.run(
                ["open", "-a", app_name],
                capture_output=True, text=True, timeout=10,
            )
            if result.returncode != 0:
                result = subprocess.run(
                    ["open", "-a", f"{app_name}.app"],
                    capture_output=True, text=True, timeout=10,
                )
            time.sleep(2.5)
            return result.returncode == 0

        else: 
            launched = False
            for launcher in [
                ["gtk-launch", app_name.lower()],
                [app_name.lower()],
            ]:
                try:
                    subprocess.Popen(
                        launcher,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    launched = True
                    break
                except FileNotFoundError:
                    continue
            time.sleep(2.5)
            return launched

    except Exception as e:
        print(f"[SendMessage] ⚠️ Could not open {app_name}: {e}")
        return False


def _open_browser_url(url: str) -> bool:
    import webbrowser
    try:
        webbrowser.open(url)
        time.sleep(4.0) 
        return True
    except Exception as e:
        print(f"[SendMessage] ⚠️ Could not open browser: {e}")
        return False

def _search_in_app(query: str) -> None:
    _require_pyautogui()
    os_name = _get_os()
    search_hotkey = ("command", "f") if os_name == "mac" else ("ctrl", "f")

    pyautogui.hotkey(*search_hotkey)
    time.sleep(0.5)
    _clear_and_paste(query)
    time.sleep(1.0)

def _flat(text: str) -> str:
    import re
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text).lower()).split())


def _confirm_chat(app_name: str, receiver: str, tries: int = 4) -> tuple[bool, str]:
    """Check which conversation actually opened, before typing into it.

    Sending is the one action here that cannot be undone by a retry, and the old
    path opened whatever the search matched and then said "sent". A name that is a
    prefix of somebody else, a nickname, or a group with the same word in it is
    enough to deliver a private message to the wrong person.
    """
    try:
        from actions.computer_use import computer_use
    except Exception as e:                                     # noqa: BLE001
        return True, f"(no way to confirm the chat: {e})"

    want = _flat(receiver)
    if not want:
        return True, ""

    for _ in range(tries):
        out = computer_use({"action": "state", "window": app_name})
        if out.startswith("No window") or "not available" in out[:60].lower():
            # Unverifiable is not the same as fine. A message cannot be taken back,
            # so a chat that cannot be checked does not get typed into.
            return False, (f"{app_name} is not showing a readable window, so there "
                           f"is no way to confirm which conversation is open.")
        title = out.splitlines()[0].replace("WINDOW:", "").strip()
        if want in _flat(title):
            return True, ""
        # The conversation header usually sits in the first rows of the tree.
        head = " ".join(out.splitlines()[1:24])
        if want in _flat(head):
            return True, ""
        time.sleep(1.2)

    return False, (f"the conversation that opened is titled {title!r}, which does not "
                   f"match {receiver!r}. Nothing was sent.")


def _ax_available(app_name: str) -> bool:
    """True when this app publishes a usable interface, so names beat coordinates."""
    try:
        from actions.computer_use import computer_use
        out = computer_use({"action": "state", "window": app_name})
        return not out.startswith("No window") and "publishes almost nothing" not in out
    except Exception:                                          # noqa: BLE001
        return False


def _ax_find_best(app_name: str, needle: str) -> str:
    """The closest thing on screen to a name, so a near miss can be reported."""
    try:
        from actions.computer_use import computer_use
        out = computer_use({"action": "state", "window": app_name, "filter": needle})
        rows = [l.strip() for l in out.splitlines() if l.strip().startswith(("Button", "ListItem", "Edit", "ComboBox", "DataItem", "Hyperlink"))]
        return "; ".join(rows[:6])
    except Exception:                                          # noqa: BLE001
        return ""


def _ax_send(app_name: str, receiver: str, message: str) -> str | None:
    """Send by naming things instead of clicking at them.

    The pointer path sent the same message four times and typed fragments of it
    while guessing where the input box was. Names do not need to be guessed: the
    conversation is a row with the person's name on it, and the input box is a
    field the window publishes. Returns None when this app cannot be driven this
    way, so the caller can decide what to do about it.
    """
    try:
        from actions.computer_use import computer_use
    except Exception:                                          # noqa: BLE001
        return None

    if not _ax_available(app_name):
        return None

    # 1. Open the conversation by name, searching first if it is not on screen.
    opened = computer_use({"action": "act", "window": app_name, "verb": "click",
                           "label": receiver})
    if "Nothing in the window matches" in opened:
        searched = False
        for box in ("Search", "Find or start a conversation", "Search or start new chat"):
            typed = computer_use({"action": "act", "window": app_name, "verb": "type",
                                  "label": box, "text": receiver, "clear": "true"})
            if "Nothing in the window matches" not in typed:
                searched = True
                break
        if not searched:
            return (f"Could not find a search box in {app_name}, so {receiver!r} could "
                    f"not be opened. On screen: {_ax_find_best(app_name, receiver) or 'nothing named'}")
        opened = computer_use({"action": "act", "window": app_name, "verb": "click",
                               "label": receiver})
        if "Nothing in the window matches" in opened:
            return (f"{receiver!r} did not appear in {app_name} after searching. "
                    f"Closest on screen: {_ax_find_best(app_name, receiver) or 'nothing named'}. "
                    f"Nothing was sent.")

    # 2. Type into the message field. It is the last editable field in the window,
    # below the conversation, which is why it is picked from the end rather than
    # the first Edit row the tree offers.
    out = computer_use({"action": "state", "window": app_name})
    fields = [l for l in out.splitlines()
              if re.search(r'\[\d+\] (Edit|ComboBox)', l)]
    for line in reversed(fields):
        label = re.search(r'(Edit|ComboBox) "([^"]*)"', line)
        if not label:
            continue
        typed = computer_use({"action": "act", "window": app_name, "verb": "type",
                              "label": label.group(2), "text": message, "clear": "true"})
        if "did NOT see" in typed or "Nothing in the window matches" in typed:
            continue
        pressed = computer_use({"action": "act", "window": app_name, "verb": "key",
                                "label": label.group(2), "keys": "enter"})
        if "Could not" in pressed:
            continue
        return f"Message sent to {receiver} via {app_name}, by name and confirmed in the field."

    return (f"Opened {receiver!r} in {app_name} but found no message field to type "
            f"into, so nothing was sent.")


def _message_visible(app_name: str, message: str) -> bool | None:
    """Is the message in the thread now? None when it cannot be read."""
    try:
        from actions.computer_use import computer_use
    except Exception:                                          # noqa: BLE001
        return None
    needle = " ".join(message.split())[:32]
    if not needle:
        return None
    out = computer_use({"action": "state", "window": app_name, "filter": needle})
    if "publishes almost nothing" in out or out.startswith("No window"):
        return None
    if re.search(r"MATCHING .*: 0 of", out):
        return False
    return True


def _dom_send(app_name: str, receiver: str, message: str) -> str | None:
    """Send through the app's real DOM, when it has one.

    Chromium chat apps publish an uneven accessibility tree: Discord refuses its
    composer, its search field and its conversation list, so the tree path reports
    "no search box" and gives up. The DOM has all three by selector. This is tried
    first, and it returns None (not a failure string) when the route is unavailable,
    so the caller can fall back without reporting a dead end that was never a dead
    end.
    """
    try:
        from actions.app_dom import app_dom
    except Exception:                                          # noqa: BLE001
        return None

    reached = app_dom({"action": "probe", "app": app_name, "port": 0})
    if reached.startswith(("Could not", "Nothing is", "Restarted", "CDP is not")):
        return None
    if "EDITABLE NODES: 0" in reached:
        return None

    # The page must be about the person being written to. The DOM route can type into
    # whatever conversation is open, which is how a message reaches the wrong chat;
    # without confirmation the caller falls back to the tree, which checks the title.
    title_line = next((l for l in reached.splitlines() if l.startswith("TITLE:")), "")
    url_line = next((l for l in reached.splitlines() if l.startswith("URL:")), "")
    where = _flat(title_line + " " + url_line)
    if _flat(receiver) not in where:
        return None

    # Open the conversation by URL when the app exposes channel routes, otherwise
    # search in the DOM. Both are best effort; the message only counts when the text
    # is seen in the page afterwards.
    fast = app_dom({"action": "send", "app": app_name,
                    "selector": 'div[role="textbox"], textarea',
                    "text": message})
    if "confirmed in" in fast:
        return f"{fast} (via the DOM; the conversation was whichever one was open)"
    return None


def _desktop_send(app_name: str, receiver: str, message: str) -> str:
    dom = _dom_send(app_name, receiver, message)
    if dom:
        return dom

    result = _ax_send(app_name, receiver, message)
    if result is not None:
        return result

    # It is running but not publishing an interface, which is why the previous
    # attempt at this drove it by clicking at coordinates: it typed the same
    # message four times into the wrong place and half of them went nowhere.
    # Restoring the interface is worth one restart, and it is the difference
    # between a conversation and a guess.
    try:
        from actions.computer_use import computer_use
        recovered = computer_use({"action": "recover", "app": app_name})
        print(f"[SendMessage] {app_name}: {recovered[:120]}")
        result = _ax_send(app_name, receiver, message)
        if result is not None:
            return result
    except Exception as e:                                     # noqa: BLE001
        print(f"[SendMessage] could not recover {app_name}: {e}")

    if not _open_app(app_name):
        return f"Could not open {app_name}."

    time.sleep(1.0)
    _search_in_app(receiver)
    pyautogui.press("enter")
    time.sleep(1.2)

    ok, why = _confirm_chat(app_name, receiver)
    if not ok:
        return f"Not sending to {receiver!r} via {app_name}: {why}"

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(1.2)

    # Typing and pressing Return is a claim about keystrokes. Whether the message
    # is in the thread is a separate question, and the only one worth reporting.
    visible = _message_visible(app_name, message)
    if visible is True:
        return f"Message sent to {receiver} via {app_name}, and it is in the thread."
    if visible is False:
        return (f"Typed {message[:40]!r} to {receiver!r} via {app_name} and pressed "
                f"Return, but it does not appear in the thread. Treat this as NOT "
                f"sent and say so.")
    return (f"Typed to {receiver!r} via {app_name} and pressed Return. {app_name} "
            f"does not publish enough of its window to confirm delivery, so this is "
            f"unverified rather than confirmed.")


def _send_whatsapp(receiver: str, message: str) -> str:
    return _desktop_send("WhatsApp", receiver, message)

def _send_telegram(receiver: str, message: str) -> str:
    return _desktop_send("Telegram", receiver, message)

def _send_signal(receiver: str, message: str) -> str:
    return _desktop_send("Signal", receiver, message)


def _send_discord(receiver: str, message: str) -> str:
    return _desktop_send("Discord", receiver, message)


def _send_instagram(receiver: str, message: str) -> str:
    _require_pyautogui()

    if not _open_browser_url("https://www.instagram.com/direct/new/"):
        return "Could not open Instagram in browser."

    _paste_text(receiver)
    time.sleep(1.5)

    pyautogui.press("down")
    time.sleep(0.3)
    pyautogui.press("enter")   
    time.sleep(0.4)

    for _ in range(4):
        pyautogui.press("tab")
        time.sleep(0.15)
    pyautogui.press("enter")
    time.sleep(2.0)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)

    return f"Message sent to {receiver} via Instagram."


def _send_messenger(receiver: str, message: str) -> str:
    _require_pyautogui()

    if not _open_browser_url("https://www.messenger.com/"):
        return "Could not open Messenger in browser."


    _search_in_app(receiver)
    time.sleep(0.5)
    pyautogui.press("down")
    time.sleep(0.3)
    pyautogui.press("enter")
    time.sleep(1.0)

    _paste_text(message)
    time.sleep(0.2)
    pyautogui.press("enter")
    time.sleep(0.3)

    return f"Message sent to {receiver} via Messenger."

_PLATFORM_MAP = [
    ({"whatsapp", "wp", "wapp"},              _send_whatsapp),
    ({"telegram", "tg"},                      _send_telegram),
    ({"instagram", "ig", "insta"},            _send_instagram),
    ({"signal"},                               _send_signal),
    ({"discord"},                              _send_discord),
    ({"messenger", "facebook", "fb"},         _send_messenger),
]


def _resolve_platform(platform_str: str):
    key = platform_str.lower().strip()
    for keywords, handler in _PLATFORM_MAP:
        if any(k in key for k in keywords):
            return handler
    return lambda r, m: _desktop_send(platform_str.strip().title(), r, m)


def send_message(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params       = parameters or {}
    receiver     = params.get("receiver", "").strip()
    message_text = params.get("message_text", "").strip()
    platform     = params.get("platform", "whatsapp").strip()

    if not receiver:
        return "Please specify a recipient."
    if not message_text:
        return "Please specify the message content."
    if not _PYAUTOGUI:
        return "PyAutoGUI is not installed — cannot control the desktop."

    preview = message_text[:50] + ("…" if len(message_text) > 50 else "")
    print(f"[SendMessage] 📨 {platform} → {receiver}: {preview}")
    if player:
        player.write_log(f"[msg] {platform} → {receiver}")

    try:
        handler = _resolve_platform(platform)
        result  = handler(receiver, message_text)
    except Exception as e:
        result = f"Could not send message: {e}"

    print(f"[SendMessage] {'✅' if 'sent' in result.lower() else '❌'} {result}")
    if player:
        player.write_log(f"[msg] {result}")

    return result


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "send_message",
    "description": "Sends a text message via WhatsApp, Telegram, or other messaging platform.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "receiver": {
                "type": "STRING",
                "description": "Recipient contact name"
            },
            "message_text": {
                "type": "STRING",
                "description": "The message to send"
            },
            "platform": {
                "type": "STRING",
                "description": "Platform: WhatsApp, Telegram, etc."
            }
        },
        "required": [
            "receiver",
            "message_text",
            "platform"
        ]
    },
    "handler": send_message,
}
