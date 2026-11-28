"""
L1: the application's real DOM, over the Chrome DevTools Protocol.

Why this exists
---------------
The accessibility tree is a courtesy an application extends, and Electron apps
extend it unevenly: Discord publishes its sidebar and refuses its composer, its
search field and its conversation list. Everything built on that tree therefore
works for some apps and not others, which is the per-application patching this
project is trying to end.

The debug protocol has no such gaps. Every element exists, by selector, with its
value, and a field can be written with real input events so the framework behind it
notices. That is the difference between "typed 8 units, target did not read them"
and "the value is now this, read back and confirmed".

Cost and shape
--------------
Playwright is used only as a CDP client (`connect_over_cdp`), so no browser binary
is downloaded and nothing new is installed on the machine: it speaks to the Chromium
the application already runs. The endpoint has to exist at launch time, which is why
`launch_with_debug` exists here rather than advice in a document.

Deliberate limits: this talks to Chromium. Native applications have no DOM and will
always need the accessibility layer.
"""

from __future__ import annotations

import glob
import json
import os
import subprocess
import time
import urllib.request

try:
    from playwright.sync_api import sync_playwright
    _PW = True
except Exception:                                              # noqa: BLE001
    _PW = False

DEFAULT_PORT = 9222
PORT_RANGE = (9222, 9223, 9224, 9225, 9226, 9227, 9228, 9229, 9333)

# What to type into, per application, discovered once by hand and kept here until
# the capability registry exists. A missing entry means "probe with a generic
# selector", not "impossible".
FIELDS = {
    "spotify": 'input[data-testid="search-input"]',
    "discord": 'div[role="textbox"]',
    "slack": 'div[data-qa="message_input"], div[role="textbox"]',
    "teams": 'div[role="textbox"]',
}


def field_for(app: str) -> str:
    key = app.lower().replace(".exe", "")
    for name, selector in FIELDS.items():
        if name in key or key in name:
            return selector
    return 'div[role="textbox"], textarea, input'


# How to tell one attached app from another over the protocol: the targets each port
# serves have URLs, and the URL says which application it is.
_MARKS = {
    "discord": ("discord.com", "discord"),
    "spotify": ("spotify",),
    "slack": ("slack.com", "slack"),
    "code": ("workbench", "vscode"),
    "vscode": ("workbench", "vscode"),
    "teams": ("teams",),
    "notion": ("notion",),
    "figma": ("figma",),
}


def _targets(port: int) -> list[dict]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
            data = json.loads(r.read())
        return data if isinstance(data, list) else []
    except Exception:                                          # noqa: BLE001
        return []


def endpoint_for(app: str) -> int | None:
    """The port whose application is the one being asked for.

    Discovering "any live endpoint" was wrong in a way that mattered: asked to drive
    Discord, it found Spotify's port and reported Spotify's URL as Discord's. An app
    is identified by what its targets say they are, not by being first.
    """
    key = app.lower().replace(".exe", "")
    marks = next((m for name, m in _MARKS.items() if name in key or key in name), (key,))
    for port in PORT_RANGE:
        for target in _targets(port):
            haystack = f"{target.get('url', '')} {target.get('title', '')}".lower()
            if any(mark in haystack for mark in marks):
                return port
    return None


def any_endpoint() -> tuple[int, str] | tuple[None, str]:
    """The first live debugging endpoint, and its port.

    A port per application was the assumption, and it is wrong: Spotify was listening
    on 9223 because that is what it was started with, so every call aimed at 9222
    reported "nothing is listening" while a perfectly good endpoint sat one number
    away. Look first, then decide.
    """
    for port in PORT_RANGE:
        if endpoint(port):
            return port, f"port {port}"
    return None, "no debugging endpoint on any known port"


def endpoint(port: int = DEFAULT_PORT) -> str | None:
    """The CDP websocket for a port, or None when nothing is listening."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=2) as r:
            return json.loads(r.read()).get("webSocketDebuggerUrl")
    except Exception:                                          # noqa: BLE001
        return None


def available() -> bool:
    return _PW


# ── starting an application with a debug port ───────────────────────────────

def _squirrel_args(exe: str, args: list[str]) -> list[str] | None:
    """Electron apps packaged with Squirrel drop command line arguments.

    Discord's Discord.exe is a 2 MB stub whose only job is to hand off to the real
    binary through Update.exe; the flag passed to the stub is discarded and the port
    never opens. Going through the updater is what makes the endpoint appear, and the
    window then belongs to the same pid, which is what attachment needs.
    """
    root = os.path.dirname(os.path.dirname(exe))
    updater = os.path.join(root, "Update.exe")
    if not os.path.isfile(updater):
        return None
    return [updater, "--processStart", os.path.basename(exe),
            "--process-start-args", " ".join(args)]


def launch_with_debug(exe: str, port: int = DEFAULT_PORT,
                      extra: list[str] | None = None) -> tuple[bool, str]:
    """Start an Electron app so its DOM is reachable. Returns (ok, message)."""
    if not os.path.isfile(exe):
        return False, f"{exe} does not exist"

    args = [f"--remote-debugging-port={port}"] + (extra or [])
    argv = _squirrel_args(exe, args) or [exe, *args]
    try:
        subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:                                     # noqa: BLE001
        return False, f"could not start {exe}: {e}"

    for _ in range(20):
        time.sleep(1.0)
        if endpoint(port):
            return True, f"debugging endpoint up on {port} (via {os.path.basename(argv[0])})"
    return False, (f"{os.path.basename(exe)} started but nothing is listening on "
                   f"{port}; this build may have remote debugging disabled")


def close_app(name: str) -> int:
    """Ask every process of an app to close. Returns how many were asked."""
    try:
        import psutil
    except Exception:                                          # noqa: BLE001
        return 0
    want = name.lower().replace(".exe", "")
    asked = 0
    for proc in psutil.process_iter(["name"]):
        if want not in str(proc.info.get("name") or "").lower().replace(".exe", ""):
            continue
        try:
            subprocess.run(["taskkill", "/PID", str(proc.pid)],
                           capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            asked += 1
        except Exception:                                      # noqa: BLE001
            pass
    if asked:
        for _ in range(20):
            time.sleep(0.5)
            alive = [p for p in psutil.process_iter(["name"])
                     if want in str(p.info.get("name") or "").lower().replace(".exe", "")]
            if not alive:
                break
    return asked


def find_exe(name: str) -> str | None:
    """Best guess at an Electron app's executable, for the Squirrel launch path."""
    # Application layouts differ and guessing one is how "Could not find an
    # executable for Spotify" happened while Spotify.exe sat in %APPDATA%. Squirrel
    # apps live under Local with a versioned folder, Spotify under Roaming, others
    # under Program Files.
    local = os.environ.get("LOCALAPPDATA", "")
    roaming = os.environ.get("APPDATA", "")
    prog = os.environ.get("PROGRAMFILES", "")
    prog86 = os.environ.get("PROGRAMFILES(X86)", "")
    patterns = [
        os.path.join(local, name, "app-*", f"{name}.exe"),
        os.path.join(local, "Programs", name, f"{name}.exe"),
        os.path.join(local, name, f"{name}.exe"),
        os.path.join(local, "*", name, f"{name}.exe"),
        os.path.join(roaming, name, f"{name}.exe"),
        os.path.join(roaming, "*", name, f"{name}.exe"),
        os.path.join(prog, name, f"{name}.exe"),
        os.path.join(prog86, name, f"{name}.exe"),
    ]
    for pattern in patterns:
        hits = sorted(glob.glob(pattern))
        if hits:
            return hits[-1]
    return None


# ── talking to a page ───────────────────────────────────────────────────────

class Page:
    """One attached page, with the few operations a task actually needs."""

    def __init__(self, browser, page):
        self._browser = browser
        self._page = page

    # reading
    def url(self) -> str:
        try:
            return self._page.url
        except Exception:                                      # noqa: BLE001
            return ""

    def title(self) -> str:
        try:
            return self._page.title()
        except Exception:                                      # noqa: BLE001
            return ""

    def query(self, selector: str, limit: int = 40) -> list[dict]:
        """Elements matching a selector, with what identifies them."""
        script = """
        (args) => {
          const [sel, lim] = args;
          const out = [];
          for (const el of document.querySelectorAll(sel)) {
            if (out.length >= lim) break;
            const box = el.getBoundingClientRect();
            if (box.width < 2 || box.height < 2) continue;
            out.push({
              tag: el.tagName.toLowerCase(),
              role: el.getAttribute('role') || '',
              name: el.getAttribute('aria-label') || el.getAttribute('title') || '',
              testid: el.getAttribute('data-testid') || '',
              placeholder: el.getAttribute('placeholder') || '',
              text: (el.innerText || '').trim().slice(0, 80),
              value: ('value' in el ? el.value : (el.innerText || '')).slice(0, 120),
              box: {x: Math.round(box.x), y: Math.round(box.y),
                    w: Math.round(box.width), h: Math.round(box.height)}
            });
          }
          return out;
        }
        """
        try:
            return self._page.evaluate(script, [selector, limit])
        except Exception:                                      # noqa: BLE001
            return []

    def text(self, limit: int = 3000) -> str:
        try:
            return (self._page.inner_text("body") or "")[:limit]
        except Exception:                                      # noqa: BLE001
            return ""

    # acting
    def click(self, selector: str, timeout: int = 5000) -> bool:
        """Click, and insist.

        A player's transport button is often behind an overlay or mid-animation, so
        Playwright's actionability check declines and returns a clean failure while the
        button is perfectly clickable. Force, then a direct DOM click, before giving up.
        """
        try:
            self._page.click(selector, timeout=timeout)
            return True
        except Exception:                                      # noqa: BLE001
            pass
        try:
            self._page.click(selector, timeout=timeout, force=True)
            return True
        except Exception:                                      # noqa: BLE001
            pass
        try:
            return bool(self._page.evaluate(
                "(sel) => { const el = document.querySelector(sel); "
                "if (!el) return false; el.click(); return true; }", selector))
        except Exception:                                      # noqa: BLE001
            return False

    def fill(self, selector: str, text: str, timeout: int = 5000) -> tuple[bool, str]:
        """Write a field and read it back.

        Playwright dispatches the input events a framework listens for, which is the
        trap this is here to avoid: assigning `value` leaves React or Vue showing the
        right text while submitting the old one.
        """
        try:
            self._page.fill(selector, text, timeout=timeout)
        except Exception as e:                                 # noqa: BLE001
            return False, f"could not write to {selector}: {str(e)[:120]}"
        readback = self.query(selector, limit=1)
        actual = readback[0].get("value", "") if readback else ""
        if text and text not in str(actual):
            return False, f"field holds {actual!r} after writing {text!r}"
        return True, f"field holds {actual!r}"

    # acting by name, because a model should not have to write an app's markup
    def click_text(self, text: str, timeout: int = 6000) -> bool:
        """Click the first element whose visible text is this. No selector needed."""
        try:
            self._page.get_by_text(text, exact=False).first.click(timeout=timeout)
            return True
        except Exception:                                      # noqa: BLE001
            return False

    def click_label(self, label: str, timeout: int = 6000) -> bool:
        """Click by accessible name: aria-label, or a button/role with that name."""
        for build in (
            lambda: self._page.get_by_role("button", name=label).first,
            lambda: self._page.locator(f'[aria-label="{label}"]').first,
            lambda: self._page.get_by_label(label).first,
        ):
            try:
                build().click(timeout=timeout)
                return True
            except Exception:                                  # noqa: BLE001
                continue
        return False

    def click_in_row(self, row_text: str, control: str = "",
                     timeout: int = 6000) -> tuple[bool, str]:
        """Click a control inside the row that matches some text.

        This is the move the accessibility tree makes easy and raw CSS makes
        miserable: "the play button belonging to this song", not "the play button".

        Matching is by words, not by phrase. A person asks for "God's Plan by Drake"
        and the row reads "God's Plan / Song / Drake", so a substring test finds
        nothing and reports that the song does not exist.
        """
        script = r"""
        (args) => {
          const [needle, ctrl] = args;
          const wanted = (needle || "").toLowerCase();
          const rows = Array.from(document.querySelectorAll(
            '[role="row"], [data-testid="tracklist-row"], li, article'));
          const stop = ['by','the','a','an','in','on','of','for','song','track','music','from'];
          const words = wanted.split(/\s+/).filter(w => w.length > 1 && stop.indexOf(w) < 0);

          let best = null, bestScore = 0;
          for (const row of rows) {
            const txt = (row.innerText || "").toLowerCase();
            let score = 0;
            for (const w of words) if (txt.indexOf(w) >= 0) score++;
            if (score > bestScore) { bestScore = score; best = row; }
          }
          const need = Math.max(1, Math.ceil(words.length * 0.6));
          if (!best || bestScore < need) {
            return {clicked: false, rows: rows.length, words: words, bestScore: bestScore};
          }

          // "Some button in this row" is not "the play button in this row": the first
          // is often a like or a drag handle.
          const preferred = ctrl || [
            'button[data-testid="play-button"]',
            '[data-testid*="play"]',
            'button[aria-label^="Play"]',
            '[role="button"][aria-label^="Play"]',
            '[aria-label*="Play"]'
          ].join(', ');

          const target = best.querySelector(preferred)
                      || best.querySelector('button, [role="button"], a');
          if (!target) {
            return {clicked: false, rows: rows.length, why: "row had no control"};
          }
          const b = target.getBoundingClientRect();
          if (b.width < 2 || b.height < 2) {
            target.click();
            return {clicked: true, row: (best.innerText || "").trim().slice(0, 80),
                    control: "hidden control"};
          }
          target.click();
          return {clicked: true, row: (best.innerText || "").trim().slice(0, 80),
                  control: ctrl || "play control", score: bestScore};
        }
        """
        try:
            got = self._page.evaluate(script, [row_text, control or ""])
        except Exception as e:                                 # noqa: BLE001
            return False, f"could not look for {row_text!r}: {str(e)[:110]}"
        if got.get("clicked"):
            return True, f"clicked {got.get('control')} inside {got.get('row')!r}"
        if got.get("why"):
            return False, f"{got.get('why')} (of {got.get('rows')} rows)"
        return False, (f"no row matched {row_text!r} well enough "
                       f"({got.get('bestScore')} of {len(got.get('words') or [])} words, "
                       f"{got.get('rows')} rows searched)")

    def press(self, key: str) -> bool:
        try:
            self._page.keyboard.press(key)
            return True
        except Exception:                                      # noqa: BLE001
            return False

    def wait_for(self, selector: str, timeout_ms: int = 5000) -> bool:
        try:
            self._page.wait_for_selector(selector, timeout=timeout_ms)
            return True
        except Exception:                                      # noqa: BLE001
            return False

    def wait_for_text(self, needle: str, timeout_ms: int = 5000) -> bool:
        deadline = time.time() + timeout_ms / 1000.0
        while time.time() < deadline:
            if needle.lower() in self.text(20000).lower():
                return True
            time.sleep(0.3)
        return False

    def close(self) -> None:
        try:
            self._browser.close()
        except Exception:                                      # noqa: BLE001
            pass


class Attached:
    """Context manager: `with attach(9222) as page:`."""

    def __init__(self, port: int = DEFAULT_PORT):
        self.port = port
        self._pw = None
        self.page: Page | None = None
        self.error = ""

    def __enter__(self) -> "Page | None":
        if not _PW:
            self.error = "playwright is not installed"
            return None
        ws = endpoint(self.port)
        if not ws:
            self.error = f"nothing is listening on {self.port}"
            return None
        try:
            self._pw = sync_playwright().start()
            browser = self._pw.chromium.connect_over_cdp(f"http://127.0.0.1:{self.port}")
            pages = [p for c in browser.contexts for p in c.pages]
            if not pages:
                self.error = "attached, but the app exposes no page"
                return None
            # The visible page is the one with content and a real title.
            pages.sort(key=lambda p: (not p.url.startswith("http"),))
            self.page = Page(browser, pages[0])
            return self.page
        except Exception as e:                                 # noqa: BLE001
            self.error = f"could not attach: {str(e)[:160]}"
            return None

    def __exit__(self, *exc) -> None:
        if self.page:
            self.page.close()
        if self._pw:
            try:
                self._pw.stop()
            except Exception:                                  # noqa: BLE001
                pass
        return None


def attach(port: int = DEFAULT_PORT) -> Attached:
    return Attached(port)
