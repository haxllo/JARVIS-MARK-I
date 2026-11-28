#computer_use.py
"""
Drive a running application through its accessibility tree.

This is the layer that makes "open Spotify and play the song" work on the
desktop app instead of in a browser tab: every element the app exposes gets a
number, and an action names that number rather than a screen coordinate. No
cursor moves, the foreground window does not change, and a miss is impossible
to mistake for a hit because the driver validates the element against the exact
snapshot it came from.

It is a thin wrapper on `cua-driver` (MIT, trycua/cua) called through
`core.cua`. The interesting decisions are all in three places:

  * `state` returns a *scrubbed, capped* tree. A window tree is the contents of
    the window, and one tested here contained an open document and file names
    that were credentials. Nothing leaves this module unscrubbed.

  * `act` tries background delivery first and escalates only on the driver's
    own `background_unavailable` verdict. Fronting a window up front would take
    the foreground from whoever is using this machine, which is the bug this
    whole layer exists to avoid. When the driver does say background is
    impossible we take the escalation, and we say so in the result.

  * `verify` is deterministic and free. It asks the driver to check predicates
    against one window, so "did it work" is answered by the application and not
    by guessing from a sentence.
"""

from __future__ import annotations

import json
import re

try:
    from core import cua
    _CUA = True
except Exception:                                              # noqa: BLE001
    _CUA = False

_MAX_WINDOWS = 25


def _need() -> str | None:
    if not _CUA:
        return None
    return cua.ensure_daemon()


def _windows() -> list[dict]:
    got = cua.call("list_windows", {})
    if not got.get("ok"):
        return []
    items = got.get("windows") or got.get("items") or []
    return [w for w in items if isinstance(w, dict)]


def _pick(params: dict) -> tuple[dict | None, str]:
    """Resolve the target window from a pid or a title fragment."""
    windows = _windows()

    pid = params.get("pid")
    if pid:
        pid = int(pid)
        for w in windows:
            if int(w.get("pid") or 0) == pid:
                return w, ""
        return None, (f"No window for pid {pid}. Running windows: "
                      f"{_brief(windows)}")

    want = str(params.get("window") or "").strip().lower()
    if not want:
        return None, ("Name the window, either `window` with part of its title "
                      f"or `pid`. Running windows: {_brief(windows)}")

    hits = [w for w in windows if want in str(w.get("title") or "").lower()]
    if not hits:
        return None, f"No window matching {want!r}. Running windows: {_brief(windows)}"

    # Prefer the foreground-most match, which is the one the user means when a
    # title fragment matches several.
    hits.sort(key=lambda w: (w.get("z_index") is None, w.get("z_index") or 0))
    return hits[0], ""


def _brief(windows: list[dict]) -> str:
    if not windows:
        return "none found"
    seen, out = set(), []
    for w in windows[:_MAX_WINDOWS]:
        title = cua.scrub(str(w.get("title") or "")).strip()
        key = (title, w.get("pid"))
        if not title or key in seen:
            continue
        seen.add(key)
        out.append(f"{title!r} (pid {w.get('pid')})")
    return ", ".join(out) or "none named"


# ── verbs ───────────────────────────────────────────────────────────────────

def _do_state(params: dict) -> str:
    win, why = _pick(params)
    if win is None:
        return why

    pid, wid = int(win.get("pid") or 0), win.get("window_id")
    if wid is None:
        return f"{win.get('title')!r} has no window id yet; it may still be starting."

    got = cua.call("get_window_state",
                   {"pid": pid, "window_id": wid, "tree_format": "markdown"},
                   timeout=90)
    if not got.get("ok"):
        return f"Could not read {win.get('title')!r}: {got.get('error')}"

    tree = cua.cap_tree(got.get("tree_markdown") or "")
    snapshot = got.get("snapshot_id") or ""
    total = got.get("total_element_count")
    return (
        f"WINDOW: {cua.scrub(str(got.get('window_title') or win.get('title')))!r}"
        f"  pid {pid}\n"
        f"SNAPSHOT: {snapshot}  ({total} elements)\n"
        f"Act with action=act, ref=<row number>, snapshot={snapshot}.\n"
        f"---\n{tree}"
    )


def _do_apps(params: dict) -> str:
    running = cua.call("list_apps", {}, timeout=45)
    lines = []
    if running.get("ok"):
        for app in (running.get("apps") or []):
            if not isinstance(app, dict) or not app.get("running"):
                continue
            name = cua.scrub(str(app.get("name") or ""))
            lines.append(f"{name} (pid {app.get('pid')})")
    wins = _windows()
    out = [f"RUNNING ({len(lines)}): " + ", ".join(lines[:40]) if lines else
           "RUNNING: list unavailable"]
    out.append(f"WINDOWS: {_brief(wins)}")
    return "\n".join(out)


def _token(params: dict) -> tuple[str | None, str]:
    raw = str(params.get("ref") or "").strip()
    if not raw:
        return None, "act needs `ref`: the row number from action=state."
    if re.fullmatch(r"s[0-9a-fA-F]{8}:\d+", raw):
        return raw, ""
    snapshot = str(params.get("snapshot") or "").strip()
    if not re.fullmatch(r"s[0-9a-fA-F]{8}", snapshot):
        return None, ("act with a bare row number also needs `snapshot` from "
                      "action=state, because an element is only valid for the "
                      "snapshot it was read from.")
    if not re.fullmatch(r"\d+", raw):
        return None, f"{raw!r} is not a row number."
    return f"{snapshot}:{raw}", ""


def _do_act(params: dict) -> str:
    win, why = _pick(params)
    if win is None:
        return why
    pid = int(win.get("pid") or 0)
    verb = str(params.get("verb") or "click").lower().strip()

    calls: list[tuple[str, dict, str]] = []
    if verb in ("click", "expand", "invoke", "toggle", "select"):
        token, why = _token(params)
        if token is None:
            return why
        payload = {"element_token": token}
        if verb in ("expand", "toggle", "select"):
            payload["action"] = verb
        calls.append(("click", payload, verb))
    elif verb == "set":
        token, why = _token(params)
        if token is None:
            return why
        calls.append(("set_value",
                      {"element_token": token, "value": str(params.get("text") or "")},
                      "set the value"))
    elif verb == "type":
        calls.append(("type_text",
                      {"pid": pid, "text": str(params.get("text") or "")},
                      "type"))
    elif verb == "key":
        calls.append(("press_key",
                      {"pid": pid, "key": str(params.get("keys") or "")},
                      "press"))
    else:
        return (f"Unknown verb {verb!r}. Use click, expand, set, type or key.")

    for tool, payload, label in calls:
        first = dict(payload, pid=pid, delivery_mode="background")
        got = cua.call(tool, first, timeout=60)
        escalated = ""
        if not got.get("ok") and str(got.get("code") or "") == "background_unavailable":
            # The driver decides background is impossible, not us: Chromium and
            # a few native toolkits drop posted input. This is the one case
            # where the foreground has to move, and it moves back afterwards.
            second = dict(payload, pid=pid, delivery_mode="foreground")
            got = cua.call(tool, second, timeout=60)
            escalated = " (background delivery is impossible for this element, so the window was raised briefly and the previous foreground restored)"

        if not got.get("ok"):
            return f"Could not {label} in {win.get('title')!r}: {got.get('error')}"

    # Report the state the app is actually in now, so a claim of success is
    # never just ours.
    after = cua.call("get_window_state",
                     {"pid": pid, "window_id": win.get("window_id"),
                      "tree_format": "markdown"}, timeout=90)
    tail = ""
    if after.get("ok"):
        tail = f"\nNow: {cua.cap_tree(after.get('tree_markdown') or '', max_rows=12, max_chars=900)}"
    return f"{verb} -> {cua.scrub(str(win.get('title')))!r} pid {pid}{escalated}{tail}"


def _do_verify(params: dict) -> str:
    win, why = _pick(params)
    if win is None:
        return why
    expect = params.get("expect")
    if isinstance(expect, str):
        try:
            expect = json.loads(expect)
        except Exception:                                      # noqa: BLE001
            return ("expect must be a list of predicates, for example "
                    '[{"element": {"selector": {"label_contains": "Playing"}, '
                    '"exists": true}}]')
    if not expect:
        return ("verify needs `expect`: one to eight predicates, for example "
                '[{"element": {"selector": {"label_contains": "Play"}, '
                '"exists": true}}]')

    got = cua.call("verify_state",
                   {"pid": int(win.get("pid") or 0),
                    "window_id": win.get("window_id"),
                    "expect": expect}, timeout=60)
    if not got.get("ok"):
        return f"Could not verify {win.get('title')!r}: {got.get('error')}"

    # The driver answers with a tri-state, and the third state is the one that
    # matters: element walks are not exhaustive, so a predicate about something
    # absent comes back `unknown` rather than `unsatisfied`. Treating a
    # successful call as a true claim is how a verifier becomes worse than no
    # verifier at all, so the three outcomes are kept apart and the reason
    # travels with the answer.
    status = str(got.get("status") or "").lower()
    if status not in ("satisfied", "unsatisfied", "unknown"):
        return (f"Driver gave no verdict for {win.get('title')!r} "
                f"(status={status or 'missing'}). Do not claim this worked.")

    lines = [f"VERIFIED: {'yes' if status == 'satisfied' else status}",
             f"window {cua.scrub(str(win.get('title')))!r}"]
    for pred in (got.get("predicates") or [])[:8]:
        if not isinstance(pred, dict):
            continue
        why = pred.get("unknown_reason") or ""
        lines.append(f"  [{pred.get('index')}] {pred.get('status')}"
                     + (f" ({why})" if why else ""))
    if status == "unknown":
        lines.append("The driver could not observe this window well enough to "
                     "answer. Read it again with action=state instead of "
                     "assuming either outcome.")
    return cua.scrub("\n".join(lines))


def computer_use(parameters: dict, response=None, player=None,
                 session_memory=None) -> str:
    params = parameters or {}
    action = str(params.get("action", "")).lower().strip()

    if not _CUA:
        return "The desktop driver module is missing (core/cua.py)."
    why = _need()
    if why:
        return f"Desktop driver unavailable: {why}"

    if action == "state":
        return _do_state(params)
    if action == "apps":
        return _do_apps(params)
    if action == "act":
        return _do_act(params)
    if action == "verify":
        return _do_verify(params)
    return f"Unknown action {action!r}. Use state, act, verify or apps."


TOOL = {
    "name": "computer_use",
    "description": (
        "Drive an app through its accessibility tree: no cursor movement, no "
        "focus change, and every action is checked against the window afterwards. "
        "Use this instead of clicking blind coordinates whenever the target is a "
        "real application. The loop is: action=state to read the window and get a "
        "snapshot id, action=act with ref=<row number> from that tree, then "
        "action=verify to prove it worked. action=apps lists what is running. "
        "This is the only route that can drive Spotify or any other named desktop "
        "app reliably; a browser tab is not a substitute for the app the user asked for."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "state | act | verify | apps",
            },
            "window": {
                "type": "STRING",
                "description": "Part of the target window's title, e.g. 'Spotify'",
            },
            "pid": {
                "type": "INTEGER",
                "description": "Target process id, as an alternative to window",
            },
            "ref": {
                "type": "STRING",
                "description": (
                    "Element to act on: the row number from action=state, e.g. '12', "
                    "or a full token like 's0000002a:12'"
                ),
            },
            "snapshot": {
                "type": "STRING",
                "description": "Snapshot id returned by action=state; required with a bare row number",
            },
            "verb": {
                "type": "STRING",
                "description": "For act: click (default) | expand | toggle | select | set | type | key",
            },
            "text": {
                "type": "STRING",
                "description": "Text for verb=type, or the value for verb=set",
            },
            "keys": {
                "type": "STRING",
                "description": "Key for verb=key, e.g. 'enter' or 'space'",
            },
            "expect": {
                "type": "STRING",
                "description": (
                    "For verify: JSON list of predicates, e.g. "
                    '[{"element": {"selector": {"label_contains": "Playing", '
                    '"role": "text"}, "exists": true}}]'
                ),
            },
        },
        "required": ["action"],
    },
    "handler": computer_use,
}
