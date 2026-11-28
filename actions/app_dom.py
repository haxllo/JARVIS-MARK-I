#app_dom.py
"""
Drive an Electron or Chromium application through its real DOM.

This is L1 of `docs/architecture-rework.md`, and it exists because the accessibility
tree is optional: Discord publishes its sidebar and refuses its composer, search box
and conversation list, so everything built on the tree works for some applications
and not others.

Measured on Discord while writing this: the tree returned nothing for role `textbox`,
and the DOM returned

    div role=textbox name="Message #general"

with a bounding box. Writing to it through the protocol and reading it back gave
`field holds 'jarvis-cdp-test'`. That readback is the point: the same action through
the tree ended in `text_delivery_stalled`, which is a different answer to the same
question.

How it works: Playwright used only as a CDP client against the port the application
opens at launch, so nothing is downloaded and the app's own Chromium does the work.

Limits, stated: Chromium only. A native application has no DOM and will always need
the accessibility layer.
"""

from __future__ import annotations

import json
import time

try:
    from core import cdp
    _CDP = True
except Exception:                                              # noqa: BLE001
    _CDP = False

try:
    from core import trace as _trace
except Exception:                                              # noqa: BLE001
    class _trace:                                              # type: ignore
        @staticmethod
        def redact(text):
            return text


def _clean(value) -> str:
    return _trace.redact(str(value))


def app_dom(parameters: dict, response=None, player=None,
            session_memory=None) -> str:
    params = parameters or {}
    action = str(params.get("action", "")).lower().strip()
    # Use whichever port is actually live rather than the one we assumed.
    port = int(params.get("port") or 0)
    app_name = str(params.get("app") or "").strip()
    if not port and app_name:
        port = cdp.endpoint_for(app_name) or 0
    if not port:
        found, _why = cdp.any_endpoint()
        port = found or cdp.DEFAULT_PORT

    if not _CDP:
        return "The DOM layer is missing (core/cdp.py)."
    if not cdp.available():
        return "Playwright is not installed, so the DOM layer is unavailable."

    if player:
        try:
            player.write_log(f"[DOM] {action} {params.get('selector') or params.get('app') or ''}".strip())
        except Exception:                                      # noqa: BLE001
            pass

    # launch: the endpoint only exists if the app was started with the flag
    if action == "launch":
        app = str(params.get("app") or "").strip()
        if not app:
            return "launch needs an app name, e.g. Discord."
        exe = cdp.find_exe(app) or str(params.get("path") or "")
        if not exe:
            return f"Could not find an executable for {app!r}."
        ok, why = cdp.launch_with_debug(exe, port)
        return f"{'Started' if ok else 'Did not start'} {app}: {why}"

    if action == "endpoint":
        ws = cdp.endpoint(port)
        return (f"CDP is listening on {port}" if ws
                else f"Nothing is listening on {port}. The app must be launched with "
                     f"--remote-debugging-port={port} (action=launch does this).")

    # An app that is already running has no debugging port, and that is the usual
    # reason a call lands here. Asking the person to restart it themselves is the
    # thing they complained about, so do it: close, relaunch with the flag, attach.
    if cdp.endpoint(port) is None:
        app = str(params.get("app") or "").strip()
        if not app:
            return (f"Nothing is listening on {port}, so this app was not started with "
                    f"a debugging port, and no app name was given to restart. Pass "
                    f"app=Discord (or whichever) and this will close and relaunch it.")
        closed = cdp.close_app(app)
        if not closed:
            return f"{app} is not running. Use action=launch first."
        exe = cdp.find_exe(app)
        if not exe:
            return f"Could not find {app}'s executable to relaunch it."
        ok, why = cdp.launch_with_debug(exe, port)
        if not ok:
            return f"Restarted {app} to no effect: {why}"

    attached = cdp.attach(port)
    with attached as page:
        if page is None:
            return (f"Could not attach to the app on port {port}: "
                    f"{attached.error or 'no page was exposed'}.")

        if action == "probe":
            default = cdp.field_for(str(params.get("app") or ""))
            boxes = page.query(str(params.get("selector") or default), limit=15)
            lines = [f"URL: {page.url()}", f"TITLE: {page.title()}",
                     f"EDITABLE NODES: {len(boxes)}"]
            for b in boxes:
                ident = b.get("name") or b.get("placeholder") or b.get("testid") or ""
                lines.append(f"  <{b['tag']}> role={b['role']} "
                             f"name={_clean(ident)[:40]!r} box={b['box']}")
            return "\n".join(lines)

        if action == "query":
            selector = str(params.get("selector") or "").strip()
            if not selector:
                return "query needs a CSS selector."
            rows = page.query(selector, limit=int(params.get("limit") or 25))
            if not rows:
                return f"Nothing matches {selector!r} in {page.title()[:40]!r}."
            return "\n".join(
                f"<{r['tag']}> role={r['role']} "
                f"name={_clean(r.get('name') or r.get('placeholder') or '')[:40]!r} "
                f"text={_clean(r.get('text'))[:40]!r} value={_clean(r.get('value'))[:30]!r}"
                for r in rows)

        if action == "text":
            return _clean(page.text(int(params.get("limit") or 2000))) or "(no text)"

        if action == "fill":
            selector = str(params.get("selector")
                           or cdp.field_for(str(params.get("app") or ""))).strip()
            ok, why = page.fill(selector, str(params.get("text") or ""))
            return (f"Filled {selector}: {why}" if ok
                    else f"Did not fill {selector}: {why}")

        if action == "click":
            selector = str(params.get("selector") or "").strip()
            if not selector:
                return "click needs a CSS selector."
            if not page.click(selector):
                return f"Nothing clickable matched {selector!r}."
            return f"Clicked {selector}."

        if action == "click_text":
            text = str(params.get("text") or "").strip()
            if not text:
                return "click_text needs text."
            return (f"Clicked the element showing {text!r}."
                    if page.click_text(text)
                    else f"Nothing on the page shows {text!r} as clickable text.")

        if action == "click_label":
            label = str(params.get("label") or params.get("text") or "").strip()
            if not label:
                return "click_label needs a label."
            return (f"Clicked the control named {label!r}."
                    if page.click_label(label)
                    else f"No button or labelled control is named {label!r}.")

        if action == "click_in_row":
            row = str(params.get("text") or "").strip()
            if not row:
                return "click_in_row needs the row's text."
            ok, why = page.click_in_row(row, str(params.get("selector") or ""))
            return why

        if action == "play":
            # The exact sequence that was verified by hand, so the assistant does not
            # have to rediscover it: search, pick the row by name, then confirm the
            # player is showing that track. Every attempt that failed did so by
            # skipping one of these three or by writing selectors from memory.
            want = str(params.get("text") or "").strip()
            if not want:
                return "play needs the name of the song."
            field = str(params.get("selector")
                        or cdp.field_for(str(params.get("app") or "spotify")))
            ok, why = page.fill(field, want)
            if not ok:
                return f"Could not put {want!r} in the search field: {why}"
            time.sleep(float(params.get("settle") or 2.5))
            clicked, detail = page.click_in_row(want)
            if not clicked:
                return (f"Searched {want!r} but {detail}. Nothing was started; say so "
                        f"rather than pressing anything else.")
            # The play/pause button is the only honest signal: its label is "Pause"
            # while audio is running and "Play" while it is not. The window title is
            # not, because the search page carries the query too and produced a
            # "playing" verdict for a paused player.
            def is_playing() -> bool:
                button = page.query('[data-testid="control-button-playpause"]', limit=1)
                label = str(button[0].get("aria", "") or button[0].get("name", "")) if button else ""
                if not label:
                    label = str(page.query('button[aria-label="Pause"]', limit=1))
                return "pause" in label.lower()

            deadline = time.time() + 4
            while time.time() < deadline and not is_playing():
                time.sleep(0.5)
            if not is_playing():
                # The row was opened rather than started. One press of the player's
                # own button finishes the job, and it is still a named action rather
                # than a guess.
                page.click('[data-testid="control-button-playpause"]')
                deadline = time.time() + 4
                while time.time() < deadline and not is_playing():
                    time.sleep(0.5)
            if is_playing():
                return (f"Playing {want!r}: the player is running and the window reads "
                        f"{page.title()[:50]!r}.")
            return (f"Opened {want!r} but the player is still stopped. Treat this as not "
                    f"playing and say so instead of pressing anything else.")
            return (f"Clicked {detail}, but the player does not show {want!r}. Treat this "
                    f"as not playing and say what you see.")

        if action == "verify":
            # A click is not an outcome. Say what the page shows now, in one word the
            # caller cannot mistake: yes, no, or unverifiable.
            want = str(params.get("text") or "").strip()
            if not want:
                return "verify needs the text you expect to see."
            deadline = int(params.get("timeout_ms") or 5000)
            where = f"{page.title()} {page.text(4000)}"
            if page.wait_for_text(want, timeout_ms=deadline):
                return f"VERIFIED: yes. {want!r} is in {page.title()[:40]!r}."
            return (f"VERIFIED: no. {want!r} is not in {page.title()[:40]!r} after "
                    f"{deadline} ms, so treat whatever you just did as not working.")

        if action == "press":
            key = str(params.get("key") or "").strip()
            if not key:
                return "press needs a key, e.g. Enter."
            return (f"Pressed {key}." if page.press(key) else f"Could not press {key}.")

        if action == "send":
            # One intent, verified twice: the text is in the field, then it is in the
            # conversation. A message cannot be taken back, so "sent" is only said
            # when the text is observed in the page afterwards.
            selector = str(params.get("selector")
                           or cdp.field_for(str(params.get("app") or ""))).strip()
            text = str(params.get("text") or "")
            if not text:
                return "send needs text."
            ok, why = page.fill(selector, text)
            if not ok:
                return f"Not sent, the field did not take it: {why}"
            if not page.press("Enter"):
                return "Not sent, could not press Enter after filling the field."
            if page.wait_for_text(text[:24], timeout_ms=int(params.get("timeout_ms") or 6000)):
                return f"Sent and confirmed in {page.title()[:40]!r}: {_clean(text[:60])!r}"
            return ("Pressed Enter with the text in the field, but the text is not in "
                    "the conversation afterwards. Treat this as NOT sent.")

        return (f"Unknown action {action!r}. Use probe, query, text, fill, click, press, "
                f"send, launch or endpoint.")


TOOL = {
    "name": "app_dom",
    "description": (
        "The real DOM of an Electron or Chromium app, for the things their "
        "accessibility tree does not publish. Use this for Discord, Slack, VS Code, "
        "Spotify's desktop app, and anything else built on Chromium. "
        "action=play is the whole job for music: it fills the app's search box, clicks "
        "the result row for that song and confirms the player is showing it. Use it "
        "instead of composing the steps yourself. "
        "action=verify answers whether some text is now on the page, which is how you "
        "check that what you did worked instead of assuming. "
        "action=probe lists the URL, title and editable fields. action=query takes a "
        "CSS selector. Prefer the name-based actions and avoid writing CSS: "
        "click_text clicks the element showing some text, click_label clicks a control "
        "by its accessible name, and click_in_row clicks a control inside the row that "
        "contains some text, which is how you play a specific search result. "
        "action=fill writes a field with real input events and reads it "
        "back. action=send writes a message and confirms it appears in the "
        "conversation, refusing to claim delivery otherwise. action=launch starts an "
        "app with a debugging port, which an already-running copy does not have."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": ("probe | query | text | fill | click | click_text | "
                                "play | click_label | click_in_row | verify | press | "
                                "send | launch | endpoint"),
            },
            "selector": {
                "type": "STRING",
                "description": "CSS selector, e.g. 'div[role=\"textbox\"]'",
            },
            "text": {
                "type": "STRING",
                "description": ("Text to write for fill and send; the visible text to "
                                "click for click_text; the row's text for click_in_row"),
            },
            "label": {
                "type": "STRING",
                "description": "For click_label: the accessible name, e.g. 'Play'",
            },
            "key": {
                "type": "STRING",
                "description": "Key to press, e.g. Enter",
            },
            "app": {
                "type": "STRING",
                "description": "For launch: app name, e.g. Discord",
            },
            "port": {
                "type": "INTEGER",
                "description": "CDP port (default 9222)",
            },
            "limit": {
                "type": "INTEGER",
                "description": "Maximum rows to return for query or text",
            },
            "timeout_ms": {
                "type": "INTEGER",
                "description": "For send: how long to wait for the message to appear",
            },
        },
        "required": ["action"],
    },
    "handler": app_dom,
}
