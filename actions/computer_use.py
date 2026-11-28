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

import difflib
import json
import re
import subprocess
import time

try:
    from core import cua
    _CUA = True
except Exception:                                              # noqa: BLE001
    _CUA = False

try:
    import psutil
    _PSUTIL = True
except Exception:                                              # noqa: BLE001
    _PSUTIL = False

_MAX_WINDOWS = 25

# The window resolved by the last successful call. A conversation about one app is
# a sequence of calls on the same window, and making the caller repeat the name
# every time produced this in a live session: a state on "Spotify", then a type
# with no window at all, then an error, then a fallback to clicking coordinates.
# Reusing it is safe because it is cleared when the window goes away or ages out.
_LAST_WINDOW: dict = {}

# Chromium and Electron only publish an accessibility tree when something asks
# for one, and by default nothing does. Spotify reports 5 elements and no names
# until this flag is passed, then 184 with its whole interface in it. The flag is
# rejected by some native applications, so it is only added for the family that
# needs it, or when the caller asks for it explicitly.
_FORCES_ACCESSIBILITY = ("spotify", "slack", "discord", "code", "cursor",
                         "notion", "obsidian", "figma", "teams", "postman",
                         "element", "signal", "todoist")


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
    if not pid and not str(params.get("window") or "").strip() and _LAST_WINDOW:
        # Still live? Then it is obviously what "it" refers to.
        if any(w.get("window_id") == _LAST_WINDOW.get("window_id") for w in windows):
            reused = dict(_LAST_WINDOW)
            reused["_reused"] = True
            return reused, ""
    if pid:
        pid = int(pid)
        for w in windows:
            if int(w.get("pid") or 0) == pid:
                _LAST_WINDOW.clear()
                _LAST_WINDOW.update(w)
                return w, ""
        return None, (f"No window for pid {pid}. Running windows: "
                      f"{_brief(windows)}")

    want = str(params.get("window") or "").strip().lower()
    if not want:
        return None, ("Name the window, either `window` with part of its title "
                      f"or `pid`. Running windows: {_brief(windows)}")

    hits = [w for w in windows if want in str(w.get("title") or "").lower()]

    # A window title is not a stable name. A player renames itself after the
    # track it is playing: ask for "Spotify" while it plays and the title is
    # "Drake - God's Plan". So fall back to the process name, which is what the
    # user means by the app they named.
    if not hits and _PSUTIL:
        for w in windows:
            try:
                proc = psutil.Process(int(w.get("pid") or 0))
                names = [proc.name()] + [a for a in (proc.cmdline()[:1] or [])]
            except Exception:                                  # noqa: BLE001
                continue
            if any(want in str(n).lower().replace(".exe", "") for n in names if n):
                hits.append(w)

    if not hits:
        return None, f"No window matching {want!r}. Running windows: {_brief(windows)}"

    # Prefer the foreground-most match, which is the one the user means when a
    # title fragment matches several.
    hits.sort(key=lambda w: (w.get("z_index") is None, w.get("z_index") or 0))
    chosen = dict(hits[0])
    if len(hits) > 1:
        # Two windows whose titles both match means the name was not specific
        # enough, and driving the wrong one looks exactly like a bug in the app.
        # Say which was chosen and what the others were.
        chosen["_others"] = [f"{cua.scrub(str(w.get('title')))!r} (pid {w.get('pid')})"
                             for w in hits[1:5]]
    _LAST_WINDOW.clear()
    _LAST_WINDOW.update(hits[0])
    return chosen, ""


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

def _do_launch(params: dict) -> str:
    name = str(params.get("window") or params.get("app") or params.get("path") or "").strip()
    if not name:
        return "launch needs an app name or a path."

    payload: dict = {}
    if name.lower().endswith(".exe") or "\\" in name or "/" in name:
        payload["path"] = name
    else:
        payload["name"] = name

    args = [str(a) for a in (params.get("arguments") or [])]
    wants_flag = str(params.get("force_accessibility", "")).lower() not in ("false", "0", "no")
    if (wants_flag and not any("accessibility" in a for a in args)
            and (any(k in name.lower() for k in _FORCES_ACCESSIBILITY)
                 or str(params.get("force_accessibility", "")).lower() in ("true", "1", "yes"))):
        args.append("--force-renderer-accessibility")
    if args:
        payload["additional_arguments"] = args

    got = cua.call("launch_app", payload, timeout=120)
    if not got.get("ok"):
        return f"Could not launch {name!r}: {got.get('error')}"

    note = " (accessibility forced on)" if args and any("accessibility" in a for a in args) else ""
    pid = got.get("pid")
    wins = got.get("windows") or []
    if not wins:
        # Single-instance applications accept the launch, signal the copy that is
        # already running and exit, leaving the caller with a pid and no window.
        # Rediscovering the real window here is the difference between "Spotify
        # did not show a window" and a usable target.
        for _ in range(10):
            for w in _windows():
                try:
                    proc_name = psutil.Process(int(w.get("pid") or 0)).name().lower()
                except Exception:                              # noqa: BLE001
                    continue
                if name.lower().replace(".exe", "") in proc_name.replace(".exe", ""):
                    if w.get("window_id"):
                        _LAST_WINDOW.clear()
                        _LAST_WINDOW.update(w)
                        return (f"{name} was already running, so the launch "
                                f"handed off and the accessibility flag was not "
                                f"applied to the running copy. Its window is "
                                f"{cua.scrub(str(w.get('title')))!r} (pid {w.get('pid')}). "
                                f"Read it with action=state and drive it; do not "
                                f"launch again.")
            time.sleep(0.6)
        return (f"Launched {name}{note}, pid {pid}, but no window appeared and none "
                f"was found for a process of that name. It may still be starting. "
                f"Call action=apps, then action=state on what you find.")
    for w in wins:
        if w.get("window_id"):
            return (f"Launched {name}{note}, pid {pid}, foreground did not move. "
                    f"Window {cua.scrub(str(w.get('title')))!r} is ready: "
                    f"action=state with window={cua.scrub(str(w.get('title')))!r}.")
    return f"Launched {name}{note}, pid {pid}."


def _pid_of(name: str) -> list[int]:
    """Process ids whose executable matches an app name."""
    if not _PSUTIL:
        return []
    want = name.lower().replace(".exe", "")
    out = []
    for proc in psutil.process_iter(["name"]):
        exe = str(proc.info.get("name") or "").lower().replace(".exe", "")
        if exe == want or (want in exe and len(want) > 3):
            out.append(proc.pid)
    return out


def _window_pids() -> dict:
    return {int(w.get("pid") or 0): w for w in _windows()}


def _element_count(win: dict) -> int:
    got = cua.call("get_window_state",
                   {"pid": int(win.get("pid") or 0),
                    "window_id": win.get("window_id"),
                    "tree_format": "markdown"}, timeout=90)
    return int(got.get("total_element_count") or 0) if got.get("ok") else 0


def _close_pid(pid: int) -> bool:
    """Ask a window to close, and insist only if it will not.

    `taskkill` without /F posts WM_CLOSE, the same thing clicking the X does, so
    the application saves its state. Force-killing a music player loses the queue,
    which makes it the fallback rather than the first move.
    """
    def gone() -> bool:
        if not _PSUTIL:
            return True
        try:
            return not psutil.Process(pid).is_running()
        except Exception:                                      # noqa: BLE001
            return True

    for force_after in (0, 12):
        try:
            subprocess.run(["taskkill", "/PID", str(pid),
                            *(["/F"] if force_after else [])],
                           capture_output=True, timeout=15,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:                                      # noqa: BLE001
            return False
        for _ in range(force_after or 12):
            time.sleep(0.5)
            if gone():
                return True
    return gone()


def _do_recover(params: dict) -> str:
    """Close and relaunch an application that is running without an interface.

    The reported experience was that Spotify works only after a restart, and the
    person using it is the one who works out that a restart is needed. The
    condition can be detected, the cure is known, so this does both and says which
    happened. It also refuses to restart an app that is already readable, because
    the first version did that and threw away a working window.
    """
    name = str(params.get("window") or params.get("app") or "").strip()
    if not name:
        return "recover needs the app name, e.g. app=Spotify."

    pids = _pid_of(name)
    if not pids:
        return f"{name} is not running. Use action=launch to start it."

    open_windows = [w for pid, w in _window_pids().items() if pid in pids]
    if open_windows:
        best = open_windows[0]
        count = _element_count(best)
        if count >= 8:
            return (f"{name} already publishes {count} elements, so nothing was "
                    f"restarted. Its window is "
                    f"{cua.scrub(str(best.get('title')))!r} (pid {best.get('pid')}). "
                    f"Read it with action=state.")

    closed = [pid for pid in pids if _close_pid(pid)]
    if not closed:
        return (f"Could not close {name} (pid {pids[0]}), so it cannot be restarted "
                f"and stays undriveable until it is restarted by hand.")

    # A closed Spotify can relaunch itself into the tray, so wait for the process
    # to actually be gone before starting a fresh one with the flag.
    for _ in range(20):
        if not _pid_of(name):
            break
        time.sleep(0.5)
    time.sleep(1.0)

    launched = _do_launch(dict(params, app=name, force_accessibility="true"))

    for _ in range(15):
        time.sleep(1.0)
        wins = [w for pid, w in _window_pids().items() if pid in _pid_of(name)]
        if wins and _element_count(wins[0]) >= 8:
            _LAST_WINDOW.clear()
            _LAST_WINDOW.update(wins[0])
            return (f"Restarted {name}. Window "
                    f"{cua.scrub(str(wins[0].get('title')))!r} "
                    f"(pid {wins[0].get('pid')}) now publishes "
                    f"{_element_count(wins[0])} elements and can be driven. {launched}")

    return (f"Restarted {name}, but no readable window appeared within 15s. "
            f"Report this as not working rather than guessing. {launched}")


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

    raw = got.get("tree_markdown") or ""
    snapshot = got.get("snapshot_id") or ""
    total = got.get("total_element_count")

    # Five elements means the application has not published its interface yet,
    # which happens for a second or two after a launch. Reading once and reporting
    # it wastes the turn and, worse, invites acting on a tree that cannot contain
    # the target. Wait for it to appear instead of passing the wait to the caller.
    for _ in range(3):
        if (total or 0) >= 8:
            break
        time.sleep(1.2)
        again = cua.call("get_window_state",
                         {"pid": pid, "window_id": win.get("window_id"),
                          "tree_format": "markdown"}, timeout=90)
        if not again.get("ok"):
            break
        raw = again.get("tree_markdown") or raw
        snapshot = again.get("snapshot_id") or snapshot
        total = again.get("total_element_count") or total

    # A full tree from a busy application runs to 200 elements and the thing being
    # looked for is four of them. Filtering here means the caller never has to
    # choose between reading everything and guessing which row to touch.
    needle = str(params.get("filter") or "").strip()
    if needle:
        rows = _rows(raw)
        want = _flat(needle)
        words = want.split()
        hits = [r for r in rows
                if want and (want in _flat(r[2])
                             or all(w in _flat(r[2]) for w in words))]
        head = (f"WINDOW: {cua.scrub(str(got.get('window_title') or win.get('title')))!r}"
                f"  pid {pid}\nSNAPSHOT: {snapshot}\n"
                f"MATCHING {needle!r}: {len(hits)} of {len(rows)} elements\n")
        if not hits:
            names = ", ".join(f"{name!r}" for _r, _role, name in rows[:14] if name)
            return head + f"Nothing matched. Names on screen: {cua.scrub(names)}"
        # The same song appears as a DataItem, a Hyperlink and a button labelled
        # "Play ...". Show one row per name, preferring the role that does
        # something when clicked, or the list is mostly repetition.
        seen: dict[str, tuple[int, str, str]] = {}
        for row, role, name in hits:
            key = _flat(name) or f"row{row}"
            if key not in seen or (
                    role.lower() in _ACTABLE and seen[key][1].lower() not in _ACTABLE):
                seen[key] = (row, role, name)
        ordered = sorted(seen.values(),
                         key=lambda r: 0 if r[1].lower() in _ACTABLE else 1)
        listing = "\n".join(f"  {role} {name!r}" for _row, role, name in ordered[:20])
        return (head + f"distinct names: {len(ordered)}\n" + listing
                + "\nAct on one of these by label.")

    if (total or 0) < 8:
        return (f"WINDOW: {cua.scrub(str(got.get('window_title') or win.get('title')))!r}"
                f"  pid {pid}\nSNAPSHOT: {snapshot}  ({total} elements)\n"
                f"This window publishes almost nothing, so it cannot be driven by "
                f"its interface, because it was started without accessibility "
                f"enabled. Call action=recover with the same app name: that closes "
                f"and relaunches it so the interface appears, and it is the only "
                f"thing that fixes this. Do not act on this window and do not claim "
                f"anything about what is in it.")

    tree = cua.cap_tree(raw)
    others = win.get("_others") or []
    note = ("\nOTHER MATCHING WINDOWS (not this one): " + ", ".join(others)
            + "\nName the exact title if you meant a different one.") if others else ""
    return (
        f"WINDOW: {cua.scrub(str(got.get('window_title') or win.get('title')))!r}"
        f"  pid {pid}\n"
        f"SNAPSHOT: {snapshot}  ({total} elements)\n"
        f"Act on an element by label (its name), or narrow this with filter=...\n"
        f"---\n{tree}{note}"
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


_ROW = re.compile(r'\s*(?:-\s*)?\[(\d+)\]\s+([A-Za-z]+)\s*(?:"([^"]*)")?')

# Roles that do something when clicked. A row of static text with the same words
# is not the thing to act on, it is the label beside it.
_ACTABLE = ("button", "hyperlink", "listitem", "dataitem", "tabitem", "menuitem",
            "treeitem", "checkbox", "radiobutton", "combobox", "edit", "link")


def _flat(text: str) -> str:
    """Lowercase words only, so "Play God's Plan ● Drake" matches "play gods plan drake".

    Renderers decorate labels with separators, apostrophe variants and status
    badges, and a byte comparison fails on all of them.
    """
    text = re.sub(r"['’`´]", "", str(text).lower())
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def _rows(markdown: str) -> list[tuple[int, str, str]]:
    out = []
    for line in (markdown or "").splitlines():
        m = _ROW.match(line)
        if m:
            out.append((int(m.group(1)), m.group(2), m.group(3) or ""))
    return out


_VALUE = re.compile(r'value="([^"]*)"')

# A name that arrives by voice arrives misspelled. "phono4000" for "Ferno4004" is
# what a person looks like after speech recognition, and refusing it because it is
# not byte-identical makes the assistant look like it cannot hear.
_LAST_MATCH_NOTE = ""


def _closest(want: str, rows: list[tuple[int, str, str]], limit: int = 5):
    """Names near enough to the one asked for, best first."""
    scored = []
    for row in rows:
        name = _flat(row[2])
        if not name:
            continue
        ratio = difflib.SequenceMatcher(None, want, name).ratio()
        scored.append((ratio, row))
    scored.sort(key=lambda pair: -pair[0])
    return [(ratio, row) for ratio, row in scored[:limit] if ratio >= 0.55]


def _value_of(line: str) -> str:
    m = _VALUE.search(line or "")
    return m.group(1) if m else ""


def _resolve_by_label(pid: int, window_id, label: str,
                      role: str = "") -> tuple[str, str, str]:
    """Turn a name into an element token, against a read taken right now.

    Acting on a row number assumes the view has not changed since it was read,
    and in a live application it always has: a search finishes, a list scrolls, a
    banner appears. Acting on a name and resolving it at the moment of use is the
    difference between clicking the song and clicking whatever now holds that row.
    The same read makes the token fresh, which is what the driver requires.
    """
    got = cua.call("get_window_state",
                   {"pid": pid, "window_id": window_id, "tree_format": "markdown"},
                   timeout=90)
    if not got.get("ok"):
        return "", f"Could not read the window to find {label!r}: {got.get('error')}", ""

    snapshot = got.get("snapshot_id") or ""
    rows = _rows(got.get("tree_markdown") or "")
    want = _flat(label)

    def rank(r):
        _row, row_role, name = r
        exact = 0 if _flat(name) == want else 1
        actable = 0 if row_role.lower() in _ACTABLE else 1
        shorter = len(name)
        return (exact, actable, shorter)

    # Prefer a name that contains the whole phrase, then one that contains all
    # of its words, which covers the orderings a grid of results likes to use.
    words = want.split()
    hits = [r for r in rows if want and want in _flat(r[2])]
    if not hits and words:
        hits = [r for r in rows if all(w in _flat(r[2]) for w in words)]
    if role:
        by_role = [r for r in hits if r[1].lower() == role.lower()]
        hits = by_role or hits

    if not hits:
        # Nothing matched exactly. A voice request rarely does.
        near = _closest(want, rows)
        if near and near[0][0] >= 0.62:
            ratio, (row, _role, name) = near[0]
            global _LAST_MATCH_NOTE
            _LAST_MATCH_NOTE = (f" (matched {name!r} for {label!r}; names arrive "
                                f"misspelled when they are spoken)")
            line = next((l for l in (got.get("tree_markdown") or "").splitlines()
                         if _ROW.match(l) and _ROW.match(l).group(1) == str(row)), "")
            return f"{snapshot}:{row}", "", line
        words = want.split()
        scored = sorted((r for r in rows if r[2]),
                        key=lambda r: -sum(w in _flat(r[2]) for w in words))[:8]
        near = ", ".join(f"{r[1]} {r[2]!r}" for r in scored if r[2])
        hint = (" If the thing you want is not listed, this window may not publish "
                "it: open it with the application's own quick switcher using "
                "verb=hotkey (Discord ctrl+k, Slack ctrl+k, Telegram ctrl+k), then "
                "confirm from the window title.")
        return "", (f"Nothing in the window matches {label!r}. "
                    f"Act on one of these by its exact name: {near}{hint}"), ""

    row, _role, name = sorted(hits, key=rank)[0]
    line = next((l for l in (got.get("tree_markdown") or "").splitlines()
                 if _ROW.match(l) and _ROW.match(l).group(1) == str(row)), "")
    return f"{snapshot}:{row}", "", line


def _do_act(params: dict) -> str:
    win, why = _pick(params)
    if win is None:
        return why
    pid = int(win.get("pid") or 0)
    verb = str(params.get("verb") or "click").lower().strip()

    calls: list[tuple[str, dict, str]] = []

    # Naming the element is better than numbering it. A row number is only true
    # for the read it came from, and the log shows what that costs: with numbers
    # alone the assistant clicked "55", then "7", then "8", hit a bookmarked
    # playlist twice, and finally invented a track URI because it could not tell
    # which of the things on screen was the song.
    label = str(params.get("label") or "").strip()
    field_label = ""
    if label:
        token, why, line = _resolve_by_label(pid, win.get("window_id"), label,
                                             str(params.get("role") or ""))
        if not token:
            return why
        params = dict(params, ref=token)

        # Naming a field and then adding to what is already in it produces a
        # compound query, and a search that guesses at the compound is why the
        # previous song was still in the box when the next one was asked for.
        # Typing into a named field replaces its content unless told otherwise.
        if verb == "type":
            field_label = label
            existing = _value_of(line)
            if (existing and not str(params.get("clear", "")).lower() in
                    ("true", "1", "yes", "false", "0", "no")):
                params = dict(params, clear="true")

    # Typing goes to whatever holds focus. Without a target, the characters are
    # posted to the focused element of that process, which may be the track list
    # rather than the search box, and the call still comes back successful. That
    # is a silent no-op, and it is exactly what happened the first time this was
    # used for real: "I have typed into the search bar" with nothing typed.
    typed = str(params.get("text") or "") if verb == "type" else ""
    if typed and params.get("ref"):
        token, why = _token(params)
        if token is None:
            return why
        # Foreground on purpose. A background click goes through UIA Invoke, which
        # does not give the element keyboard focus, and the keystrokes that follow
        # are posted to whatever held focus before. That is why typing appeared to
        # work and landed nowhere.
        calls.append(("click", {"element_token": token, "__foreground": True},
                      "focus the field"))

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
        # Typing appends to whatever is in the field. A search box that keeps the
        # previous query turns the next one into a compound that matches nothing,
        # and the empty result list looks like the app ignoring us.
        if str(params.get("clear", "")).lower() in ("true", "1", "yes"):
            # Empty the field through the value interface first. Select-all then
            # type is the textbook answer and it does not work here: a control+a
            # posted at the window leaves a React input's own selection alone, so
            # the next keystrokes append to the old query and the search runs on a
            # compound of both songs.
            token, _why = _token(params)
            if token:
                # Best effort. An app that refuses to be emptied is not a reason to
                # refuse to type: the previous query staying in the box is a worse
                # outcome than a compound one, but a dead end is worse than both.
                calls.append(("set_value", {"element_token": token, "value": "",
                                            "__optional": True}, "empty the field"))
            calls.append(("hotkey", {"pid": pid, "keys": ["ctrl", "a"]},
                          "select any remaining text"))
        calls.append(("type_text",
                      {"pid": pid, "text": str(params.get("text") or "")},
                      "type"))
    elif verb == "key":
        # A key goes to whatever the window considers focused. Naming the element
        # makes that explicit rather than assumed: pressing Return after typing
        # with no focus is how a query gets submitted to nothing.
        if params.get("ref"):
            token, why = _token(params)
            if token is None:
                return why
            calls.append(("click", {"element_token": token, "__foreground": True},
                          "focus the field"))
        calls.append(("press_key",
                      {"pid": pid, "key": str(params.get("keys") or "")},
                      "press"))
    elif verb == "hotkey":
        keys = [k.strip() for k in str(params.get("keys") or "").split("+") if k.strip()]
        if not keys:
            return "hotkey needs keys, e.g. 'ctrl+k'."
        calls.append(("hotkey", {"pid": pid, "keys": keys}, f"press {'+'.join(keys)}"))
    elif verb == "scroll":
        # Lists are longer than a window. Without this the only way to reach a
        # result further down was to give up and try something else.
        calls.append(("scroll",
                      {"pid": pid,
                       "direction": str(params.get("direction") or "down").lower(),
                       "amount": int(params.get("amount") or 3),
                       "by": str(params.get("by") or "line").lower()},
                      "scroll"))
    else:
        return (f"Unknown verb {verb!r}. Use click, expand, set, type, key or scroll.")

    for tool, payload, label_verb in calls:
        forced = bool(payload.pop("__foreground", False))
        optional = bool(payload.pop("__optional", False))
        first = dict(payload, pid=pid,
                     delivery_mode="foreground" if forced else "background")
        if tool == "type_text":
            # One key at a time: a search box that debounces or autocompletes
            # drops a batched string, and the failure looks like the field
            # ignoring the keystrokes entirely.
            first.setdefault("delay_ms", 25)
        got = cua.call(tool, first, timeout=60)
        escalated = ""
        if not got.get("ok") and (got.get("escalate")
                                  or str(got.get("code") or "") == "background_unavailable"):
            # The driver decides background is impossible, not us: Chromium and
            # a few native toolkits drop posted input. This is the one case
            # where the foreground has to move, and it moves back afterwards.
            second = dict(payload, pid=pid, delivery_mode="foreground")
            got = cua.call(tool, second, timeout=60)
            escalated = " (background delivery is impossible for this element, so the window was raised briefly and the previous foreground restored)"

        if not got.get("ok") and optional:
            continue                      # try the next step anyway
        if not got.get("ok"):
            error = str(got.get("error") or "")
            if label and "stale" in error.lower():
                # The view moved between resolving the name and using it, which
                # is normal in a live application. Resolve again and act once.
                token, why = _resolve_by_label(pid, win.get("window_id"), label,
                                               str(params.get("role") or ""))
                if token:
                    retry = dict(payload, element_token=token, pid=pid,
                                 delivery_mode="background")
                    got = cua.call(tool, retry, timeout=60)
                    escalated += " (the view changed, so the element was looked up again)"
            if not got.get("ok"):
                return f"Could not {label_verb} in {win.get('title')!r}: {error}"

    # Report the state the app is actually in now, so a claim of success is
    # never just ours. `await_text` turns that read into a wait: a search runs
    # after the keystrokes land, so reading immediately catches a list still
    # painted from the previous query. Polling for the text beats sleeping a
    # guessed interval, in both directions.
    want = str(params.get("await_text") or "").strip()
    # A write that lands nowhere must not be reported as a write. If the caller
    # did not say what to wait for, wait for the text it just set: it should be in
    # the window afterwards, and if it is not, the keystrokes went elsewhere.
    self_check = ""
    if not want and verb in ("type", "set"):
        self_check = str(params.get("text") or "").strip()[:40]
        want = self_check
    timeout = max(1.0, float(params.get("timeout") or 8))
    deadline = time.time() + timeout
    after, appeared, waited = {}, False, 0.0
    while True:
        after = cua.call("get_window_state",
                         {"pid": pid, "window_id": win.get("window_id"),
                          "tree_format": "markdown"}, timeout=90)
        tree = (after.get("tree_markdown") or "") if after.get("ok") else ""
        waited = timeout - max(0.0, deadline - time.time())
        if want and want.lower() in tree.lower():
            appeared = True
            break
        if not want or time.time() >= deadline:
            break
        time.sleep(0.5)

    tail = ""
    if after.get("ok"):
        tail = (f"\nNow: "
                f"{cua.cap_tree(after.get('tree_markdown') or '', max_rows=12, max_chars=900)}")
    settled = ""
    if want:
        settled = (f"\n{'saw' if appeared else 'did NOT see'} {want!r} "
                   f"after {waited:.1f}s")
    if self_check and appeared and field_label:
        rows_after = _rows(after.get("tree_markdown") or "")
        want_field = _flat(field_label)
        line = next((r for r in rows_after if _flat(r[2]) == want_field), None)
        line_text = next((l for l in (after.get("tree_markdown") or "").splitlines()
                          if _ROW.match(l) and line
                          and _ROW.match(l).group(1) == str(line[0])), "")
        actual = _value_of(line_text) if line_text else ""
        if actual and _flat(actual) != _flat(self_check):
            settled += (" The field now reads " + repr(actual) + " and not "
                        + repr(self_check) + ", so the query is not what was "
                        + "asked for. Clear it and retype.")
    if self_check and not appeared:
        settled += ("\nThe text never appeared in the window, so it did not land. "
                    "Do not report this as done. Point ref at the input field and "
                    "try again, or use verb=set for a native field.")
    return (f"{verb} -> {cua.scrub(str(win.get('title')))!r} pid {pid}"
            f"{escalated}{_LAST_MATCH_NOTE}{settled}{tail}")


def _do_verify(params: dict) -> str:
    win, why = _pick(params)
    if win is None:
        return why

    # A window title is a free, deterministic answer when the thing that changes
    # is the title itself: a media player names the track it is playing, an
    # editor names the file it saved. Checked here first, without a round trip,
    # and without asking the driver to trust content it will not vouch for.
    wanted = params.get("title_contains")
    if wanted:
        title = cua.scrub(str(win.get("title") or ""))
        hit = str(wanted).lower() in title.lower()
        verdict = "yes" if hit else "no"
        relation = "contains" if hit else "does not contain"
        return (f"VERIFIED: {verdict}\n"
                f"window title {title!r} {relation} {str(wanted)!r}")

    expect = params.get("expect")
    if isinstance(expect, str):
        try:
            expect = json.loads(expect)
        except Exception:                                      # noqa: BLE001
            return ("expect must be a list of predicates, for example "
                    '[{"element": {"selector": {"label_contains": "Playing"}, '
                    '"exists": true}}]')
    if not expect:
        return ("verify needs `expect` with element predicates, or "
                "`title_contains` to check the window title instead.")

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

    # The user needs to see which application is being touched. Without this the
    # HUD stays silent while a tool drives a window, which reads as the assistant
    # doing nothing at all.
    def _say(msg: str) -> None:
        try:
            if player:
                player.write_log(f"[App] {msg}")
        except Exception:                                      # noqa: BLE001
            pass

    _say(" ".join(str(x) for x in (action,
                                   params.get("window") or params.get("app")
                                   or params.get("pid") or "") if x))

    if not _CUA:
        return "The desktop driver module is missing (core/cua.py)."
    why = _need()
    if why:
        return f"Desktop driver unavailable: {why}"

    if action == "state":
        return _do_state(params)
    if action == "apps":
        return _do_apps(params)
    if action == "launch":
        return _do_launch(params)
    if action == "recover":
        return _do_recover(params)
    if action == "act":
        return _do_act(params)
    if action == "verify":
        return _do_verify(params)
    return (f"Unknown action {action!r}. Use state, act, verify, apps, launch "
            f"or recover.")


TOOL = {
    "name": "computer_use",
    "description": (
        "For Chromium apps (Spotify, Discord, Slack, VS Code, Teams, Notion) prefer "
        "app_dom instead: their accessibility tree is partial and their DOM is not. "
        "Use this tool for native applications and for Chromium apps when no "
        "debugging endpoint is available. "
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
                "description": "state | act | verify | apps | launch | recover",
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
                "description": "For act: click (default) | expand | toggle | select | set | type | key | hotkey | scroll",
            },
            "text": {
                "type": "STRING",
                "description": "Text for verb=type, or the value for verb=set",
            },
            "keys": {
                "type": "STRING",
                "description": ("For verb=key a single key, e.g. 'enter'. For verb=hotkey a "
                                "combination, e.g. 'ctrl+k'"),
            },
            "label": {
                "type": "STRING",
                "description": (
                    "Act on the element with this name, e.g. \"Play God's Plan\". "
                    "Preferred over ref: the name is resolved against a fresh read, "
                    "so it cannot click the wrong row after the view changes"
                ),
            },
            "role": {
                "type": "STRING",
                "description": "Optional role filter with label, e.g. 'Button' or 'ListItem'",
            },
            "filter": {
                "type": "STRING",
                "description": (
                    "For state: return only elements whose name contains this, e.g. "
                    "the song title. Use it instead of reading 200 rows"
                ),
            },
            "direction": {
                "type": "STRING",
                "description": "For verb=scroll: up | down | left | right",
            },
            "amount": {
                "type": "INTEGER",
                "description": "For verb=scroll: how many ticks (default 3)",
            },
            "clear": {
                "type": "STRING",
                "description": (
                    "For verb=type: 'true' selects the field's existing text first, "
                    "so the new text replaces it instead of appending"
                ),
            },
            "timeout": {
                "type": "NUMBER",
                "description": "For act with await_text: seconds to wait (default 8)",
            },
            "await_text": {
                "type": "STRING",
                "description": (
                    "For act: after acting, wait until this text appears in the window "
                    "before returning, e.g. the search results you expect"
                ),
            },
            "app": {
                "type": "STRING",
                "description": "For launch: the app name or a full path to its exe",
            },
            "arguments": {
                "type": "STRING",
                "description": "For launch: extra arguments, comma separated",
            },
            "force_accessibility": {
                "type": "STRING",
                "description": ("For launch: 'true' forces the Chromium accessibility "
                                "flag on. Default is on only for Electron apps."),
            },
            "title_contains": {
                "type": "STRING",
                "description": ("For verify: check the window title instead of an "
                                "element, e.g. the track now playing"),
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
