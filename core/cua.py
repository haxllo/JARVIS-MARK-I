"""
Thin client for `cua-driver`, plus the filter its output has to pass through.

Why a driver and not our own accessibility layer
------------------------------------------------
Windows UI Automation is the right API and a poor thing to reimplement: it
behaves differently across Win32, WPF, WinUI, UWP, Electron and a long tail of
custom canvases, and the interesting part is knowing which of those silently
drops synthesised input. `cua-driver` (MIT, `trycua/cua`) has already paid that
cost, runs as a local daemon, and exposes 62 tools over a simple call
interface. So this module does three small things and no automation of its own:

  * find the binary and keep the daemon alive,
  * call one tool and parse the answer,
  * make the answer safe to hand to a language model.

That third part is the reason this file exists at all
-----------------------------------------------------
An accessibility tree is the *contents* of a window. A dump of one here
contained the text of the open document and several file names that were
credentials. Everything returned by `get_window_state` is destined for a model,
so `scrub()` and `cap_tree()` sit between the driver and every caller. They are
not optional formatting; a window tree without them is a credential leak with a
helpful summary attached.

The driver's own safety model is left alone. It refuses to terminate a process
it did not launch, it defaults input delivery to a background route that never
raises a window, and it reports `background_unavailable` instead of quietly
stealing the foreground. Those are good defaults and this module does not work
around them.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

_BIN_NAMES = ("cua-driver.exe", "cua-driver")

# How much tree a caller may see. A 189 element window is 50 KB of markdown and
# most of it is chrome the model cannot act on. Sixty rows is enough for any
# real dialog, list or menu, and it keeps a request inside a sane token budget.
MAX_ROWS = 60
MAX_CHARS = 6000

# Credential-shaped strings. Deliberately broad: a false positive costs a row of
# context, a false negative puts a live key in a prompt and in a log.
_SECRETS = (
    re.compile(r"\b(?:sk|rk|pk)[-_](?:live|test|proj)?[-_]?[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]*"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}"),
    re.compile(r"(?i)\b(?:password|passwd|pwd|api[_-]?key|secret|token)\s*[:=]\s*\S{6,}"),
    re.compile(r"\b[0-9a-f]{32,}\b"),
    re.compile(r"\b[A-Za-z0-9+/]{40,}={0,2}\b"),
)

_daemon_checked_at = 0.0
_daemon_ok = False

# Element handles are scoped to a snapshot, and a snapshot belongs to a session
# that ends with the CLI call that made it. Without a label of our own, every
# `call` is a new session and every element token from the previous call is
# stale by the time we act on it. One label per process keeps a read and the
# click that follows it in the same session.
SESSION = f"jarvis-{os.getpid()}"


# ── locating and talking to the driver ──────────────────────────────────────

def binary() -> str | None:
    """The driver executable, or None if it is not installed.

    Search order matters, and it is app-first on purpose. A packaged copy is the
    one the build was tested against: a different version found later on PATH
    would answer the same calls with a different tool surface. The environment
    variable comes first so the choice can be overridden without editing code.
    """
    override = os.environ.get("CUA_DRIVER_BIN")
    if override and Path(override).exists():
        return override

    here = Path(sys.executable).parent
    # `backend/` is where build.py puts the driver in a frozen build. The bare
    # names beside the exe cover a hand-assembled layout.
    for name in _BIN_NAMES:
        for candidate in (here / "backend" / name, here / name):
            if candidate.exists():
                return str(candidate)

    for name in _BIN_NAMES:
        found = shutil.which(name)
        if found:
            return found

    # pip installs the entry point beside the interpreter, which is not always
    # on PATH when the app is started from a shortcut.
    for name in _BIN_NAMES:
        candidate = Path(sys.prefix) / "Scripts" / name
        if candidate.exists():
            return str(candidate)
    return None


def available() -> bool:
    return binary() is not None


def _run(args, timeout: float) -> tuple[int, str]:
    exe = binary()
    if exe is None:
        return 127, "cua-driver is not installed"
    try:
        done = subprocess.run(
            [exe, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
        return done.returncode, (done.stdout or "") + (done.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"cua-driver {args[0] if args else ''} timed out after {timeout}s"
    except Exception as e:                                    # noqa: BLE001
        return 1, f"cua-driver failed: {e}"


def ensure_daemon(restart_after: float = 0.0) -> str | None:
    """Make sure the daemon is up. Returns an error sentence, or None if fine.

    Started detached: the driver outlives this process, which is what makes a
    second call cheap and lets a later call re-attach to the same state.
    """
    global _daemon_checked_at, _daemon_ok
    now = time.time()
    if _daemon_ok and (now - _daemon_checked_at) < 30 and not restart_after:
        return None

    code, out = _run(["status"], timeout=15)
    if code == 0 and "not running" not in out.lower():
        _daemon_ok, _daemon_checked_at = True, now
        return None

    exe = binary()
    if exe is None:
        return "cua-driver is not installed"
    try:
        subprocess.Popen([exe, "serve"],
                         stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         close_fds=True)
    except Exception as e:                                    # noqa: BLE001
        return f"could not start the cua-driver daemon: {e}"

    for _ in range(20):
        time.sleep(0.25)
        code, out = _run(["status"], timeout=10)
        if code == 0 and "not running" not in out.lower():
            _daemon_ok, _daemon_checked_at = True, now
            return None
    _daemon_ok = False
    return "the cua-driver daemon did not come up"


def call(tool: str, payload: dict | None = None, timeout: float = 60.0) -> dict:
    """Invoke one driver tool and return its parsed answer.

    Always returns a dict, with `ok` set, so a caller never has to tell a
    refusal, a crash and an empty answer apart by accident.
    """
    why = ensure_daemon()
    if why:
        return {"ok": False, "error": why}

    args = ["call", tool]
    if payload is not None:
        body = dict(payload)
        body.setdefault("session", SESSION)
        args.append(json.dumps(body))

    code, out = _run(args, timeout)
    text = (out or "").strip()
    if not text:
        return {"ok": False, "error": f"{tool} returned nothing (exit {code})"}

    start = text.find("{")
    if start < 0:
        return {"ok": False, "error": scrub(text)[:400]}

    try:
        data = json.loads(text[start:])
    except Exception:                                          # noqa: BLE001
        return {"ok": False, "error": scrub(text)[:400]}

    # A refusal is not always spelled `status: refused`. Key and text delivery on
    # Chromium and Electron surfaces comes back as `ok` with
    # `effect: "refused"` and `code: "background_unavailable"`, plus an explicit
    # instruction to retry with foreground. Treating that as success is how an
    # assistant ends up reporting that it typed into a search box it never
    # touched, so it is normalised here rather than at each call site.
    if isinstance(data, dict) and (
            data.get("effect") == "refused"
            or data.get("code") == "background_unavailable"):
        data["ok"] = False
        data["escalate"] = True
        data["error"] = (data.get("suggestion")
                         or (data.get("escalation") or {}).get("reason")
                         or "this surface drops background input")
        return data

    if isinstance(data, dict) and data.get("status") == "refused":
        refusal = data.get("refusal") or {}
        return {"ok": False,
                "error": refusal.get("message") or "the driver refused the call",
                "code": refusal.get("code"),
                "refusal": True}
    data["ok"] = True
    return data


# ── making the answer safe ──────────────────────────────────────────────────

def scrub(text: str) -> str:
    """Replace credential-shaped strings with a marker of the same length class."""
    if not text:
        return ""
    out = text
    for pattern in _SECRETS:
        out = pattern.sub("[redacted]", out)
    return out


def cap_tree(markdown: str, max_rows: int = MAX_ROWS,
             max_chars: int = MAX_CHARS) -> str:
    """Trim a window tree to what a model can use, and say what was dropped.

    Rows are the numbered accessibility elements, which is what a caller acts
    on. Everything past the cap is chrome: toolbars, scrollbars, the title bar.
    Dropping it silently would be worse than dropping it, so the count travels
    with the text.
    """
    if not markdown:
        return ""
    lines = markdown.splitlines()
    kept, rows = [], 0
    for line in lines:
        if re.search(r"\[\d+\]", line):
            rows += 1
            if rows > max_rows:
                continue
        kept.append(line)

    text = "\n".join(kept)
    if len(text) > max_chars:
        text = text[:max_chars].rsplit("\n", 1)[0]
        text += "\n… trimmed at the size limit"
    if rows > max_rows:
        total = len(re.findall(r"\[\d+\]", markdown))
        text += (f"\n… showing {max_rows} of about {total} elements. "
                 f"Ask for a narrower window or use verify/act on a known ref.")
    return scrub(text)
