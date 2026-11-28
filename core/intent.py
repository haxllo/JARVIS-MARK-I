"""
Keeps the application the user actually named, and refuses substitutes for it.

The failure this exists to stop is in `spotify issue trsk.txt`, repeated across a
whole session: the user asked for a song *in their Spotify*, and the assistant
opened a browser tab, then a YouTube search, then the web player. Each step was
locally reasonable and every one of them was wrong, because the request named a
particular application and the answer was a different one.

Prompting alone did not fix it. Instruction competes with a model that finds the
browser easier, so the named target is recorded here and the tools that
substitute are made to check it. The rule the code enforces is the document's:

    the layer may change, the target application may not

Nothing here raises. A missing or stale request just means no opinion, and the
caller proceeds as before.
"""

from __future__ import annotations

import re
import time

# A request is only relevant while it is the thing being answered. Two minutes is
# long enough for a slow turn with several tool calls in it, and short enough that
# a later unrelated request cannot be blocked by an old one.
_WINDOW_SECONDS = 120.0

_request_text = ""
_request_at = 0.0


# Applications a person names, with the words that can stand in for them. The
# desktop entry is what a substitute must not replace; the web entry is the
# service behind it, so "play it on YouTube instead" can be recognised as a
# different service rather than as a different app.
DESKTOP = {
    "spotify": ("spotify",),
    "vlc": ("vlc", "media player"),
    "itunes": ("itunes", "apple music"),
    "musicbee": ("musicbee",),
    "foobar": ("foobar",),
    "steam": ("steam",),
    "discord": ("discord",),
    "slack": ("slack",),
    "teams": ("teams",),
    "telegram": ("telegram",),
    "whatsapp": ("whatsapp",),
    "obsidian": ("obsidian",),
    "notion": ("notion",),
    "code": ("vs code", "vscode", "visual studio code"),
    "explorer": ("file explorer", "explorer"),
}

# Services that are the same thing reached somewhere else. Used to tell "open it
# in the app I named" from "actually use the website instead".
WEB_ALIASES = {
    "spotify": ("open.spotify.com", "spotify web", "web player"),
    "youtube": ("youtube", "yt", "ytmusic", "youtube music"),
    "netflix": ("netflix",),
    "prime": ("prime video", "amazon prime"),
    "soundcloud": ("soundcloud",),
}

# What marks a request as asking for something to be *done* in the named
# application. "Run God's Plan by Drake in my Spotify" contains no playback word
# at all, only an imperative verb, and that is the sentence this guard exists for.
_IMPERATIVE = re.compile(
    r"\b(open|run|start|launch|play|put on|queue|search|find|show|skip|pause|"
    r"resume|stop|turn on|turn up|turn down|volume|next|previous|shuffle|"
    r"like|save|add to|listen)\b", re.I)

# A request asking *about* something rather than asking for it to happen.
# "What's new in Spotify" should not stop the assistant from looking it up.
_QUESTION = re.compile(r"^\s*(what|who|why|how|when|where|which|is|are|does|do|"
                       r"can|could|should|tell me)\b", re.I)

# Saying "in the browser" or naming a site is the request, not a substitute.
_WEB_HINT = re.compile(
    r"\b(in (chrome|firefox|edge|brave|helium|the browser|a browser)|"
    r"browser|website|web|google it|search the web|open\.spotify\.com)\b", re.I)


def note_request(text: str) -> None:
    """Record the user's current request. Called where their words arrive."""
    global _request_text, _request_at
    text = (text or "").strip()
    if not text:
        return
    _request_text, _request_at = text, time.monotonic()


def request_text() -> str:
    """The request being answered, or empty if there is no recent one."""
    if not _request_text:
        return ""
    if (time.monotonic() - _request_at) > _WINDOW_SECONDS:
        return ""
    return _request_text


def named_target() -> tuple[str, str]:
    """The desktop application the request names, and the matched word.

    Returns ("", "") when the request names no application, which is the common
    case and leaves every tool free to do what it was asked.
    """
    text = request_text().lower()
    if not text:
        return "", ""
    for app, words in DESKTOP.items():
        for word in words:
            if re.search(rf"\b{re.escape(word)}\b", text):
                return app, word
    return "", ""


def refusal_for(substitute: str, detail: str = "") -> str:
    """A refusal suitable for returning from a tool, or "" to allow the call.

    `substitute` is what the caller is about to do instead: "a browser tab",
    "a YouTube search". Only playback requests are guarded, because that is where
    the evidence is and a guard that fires on everything would block legitimate
    work such as looking something up while music plays.
    """
    app, word = named_target()
    if not app:
        return ""

    text = request_text()
    if _WEB_HINT.search(text):
        return ""
    if _QUESTION.match(text) and not _IMPERATIVE.search(text):
        return ""
    if not _IMPERATIVE.search(text):
        return ""

    # Asking for the web version explicitly is not a substitution, it is the
    # request. Only the app being named and the website hinted at separately is
    # ambiguous, and there the app wins.
    for alias in WEB_ALIASES.get(app, ()):
        if alias in text and app not in text:
            return ""

    where = [w for w in WEB_ALIASES.get(app, ()) if w in substitute.lower()]
    if not where and app not in substitute.lower() and substitute:
        # Caller named a different service outright (e.g. YouTube for Spotify).
        pass

    return (f"Not {substitute or 'doing that'}: the request names {word!r}. "
            f"Drive that application instead, with computer_use "
            f"(action=state on {word!r}, then act on the element), so the answer "
            f"is given in the app that was asked for and not a stand-in for it. "
            f"{detail}".strip())
