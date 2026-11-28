#app_script.py
"""
One programme per intent, instead of one tool call per step.

The driver exposes `run_script`: a JavaScript body run against one window, with a
`cua` API for finding elements by role and name, clicking and typing them, waiting
for a condition and verifying one. Targets are looked up fresh at the moment of use
and waited for, loops and conditionals live inside the programme, and only the
result comes back.

That combination is what the last two days were being hand-built one verb at a time.
A live messaging session used twenty-six tool calls, repeated the same sentence four
times and typed into nothing twice; the same intent is one programme:

    const app = await cua.getApp({pid, windowId});
    const box = app.query({role: "textbox"})[0];
    if (!box) return {ok: false, why: "no message field is published"};
    await app.click(box);
    await app.typeText("hello", box);
    await app.pressKey("return", box);
    return {ok: await app.waitFor({text: "hello", timeout_ms: 4000})};

This tool is that, with the window binding filled in so the caller does not have to
know a pid, and with the result scrubbed before it goes anywhere near a model.

Deliberate limits: it reads the same accessibility tree as `computer_use`, so it is
a better L2 and not an L1. An app that does not publish its composer still will not
publish it here. And a programme is only as good as its verification: a script that
returns `{ok: true}` without checking anything has claimed success, which is the
failure this project keeps finding.
"""

from __future__ import annotations

import json

try:
    from core import cua
    _CUA = True
except Exception:                                              # noqa: BLE001
    _CUA = False

try:
    from actions.computer_use import _pick
    _PICK = True
except Exception:                                              # noqa: BLE001
    _PICK = False

_PREAMBLE = ("const app = await cua.getApp({pid: %d, windowId: %d});\n")


def app_script(parameters: dict, response=None, player=None,
               session_memory=None) -> str:
    params = parameters or {}
    script = str(params.get("script") or "").strip()
    if not script:
        return "script is empty: pass the body of an async function that returns a value."

    if not _CUA or not _PICK:
        return "The desktop driver is not available, so no programme can run."

    why = cua.ensure_daemon()
    if why:
        return f"Desktop driver unavailable: {why}"

    if player and params.get("window"):
        try:
            player.write_log(f"[App] script → {params.get('window')}")
        except Exception:                                      # noqa: BLE001
            pass

    # Bind the window here rather than making the caller carry a pid around. Every
    # script starts with `app` already referring to the window that was named.
    body = script
    if params.get("window") or params.get("pid"):
        win, why = _pick(params)
        if win is None:
            return why
        body = _PREAMBLE % (int(win.get("pid") or 0), int(win.get("window_id") or 0)) + script

    got = cua.call("run_script",
                   {"script": body,
                    "timeout_ms": int(params.get("timeout_ms") or 60000)},
                   timeout=float(params.get("timeout") or 120))
    if not got.get("ok"):
        return f"Programme failed: {got.get('error')}"

    value = got.get("value", got.get("result"))
    shown = value if isinstance(value, str) else json.dumps(value, default=str, indent=1)
    made = got.get("calls_made") or got.get("max_calls")
    took = got.get("elapsed_ms")
    footer = ""
    if took:
        footer = f"\n({took} ms" + (f", {made} driver calls)" if made else ")")
    return f"RESULT:\n{scrub(str(shown)[:4000])}{footer}"


def scrub(text: str) -> str:
    try:
        from core import trace
        return trace.redact(text)
    except Exception:                                          # noqa: BLE001
        return text


TOOL = {
    "name": "app_script",
    "description": (
        "Run one JavaScript programme against an application window, in a single "
        "call. Prefer this over a sequence of separate actions whenever a task has "
        "more than one step. Inside the script `app` is already bound to the window "
        "you name, and the API is: app.query({role?, name?, text?}) to find elements "
        "(returns rows with role, label, value, element_token, frame); "
        "app.click(target), app.doubleClick(target), app.typeText(text, target), "
        "app.setValue(target, value), app.pressKey('return', target), "
        "app.hotkey(['ctrl','k']), app.scroll(target, 'down'), "
        "app.waitFor({role?, name?, text?, gone?, timeout_ms?}), app.verify(predicate), "
        "await app.getState(). Everything that reads the window is a Promise, so "
        "await it. A target is EITHER {role, name, nth?} (looked up fresh, waited for "
        "up to three seconds) OR a token string like row.element_token, never both. "
        "For Chromium surfaces, text delivery may need cua.call('type_text', "
        "{element_token, text, delivery_mode:'foreground'}), and it can still stall; "
        "if it does, report the step as blocked rather than claiming it worked. Return a "
        "JSON value: report what you observed, not what you did. Use cua.sleep(ms) "
        "inside the programme instead of splitting it into calls."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "window": {
                "type": "STRING",
                "description": "Part of the target window's title, e.g. 'Discord'",
            },
            "pid": {
                "type": "INTEGER",
                "description": "Target process id, as an alternative to window",
            },
            "script": {
                "type": "STRING",
                "description": (
                    "Async function body using `app`. Example: "
                    "const b = app.query({role:'textbox'})[0]; "
                    "if(!b) return {ok:false, why:'no textbox'}; "
                    "await app.click(b); await app.typeText('hi', b); "
                    "await app.pressKey('return', b); "
                    "return {ok: await app.waitFor({text:'hi', timeout_ms:3000})};"
                ),
            },
            "timeout_ms": {
                "type": "INTEGER",
                "description": "Maximum programme run time (default 60000)",
            },
        },
        "required": ["script"],
    },
    "handler": app_script,
}
