"""
A trace of what the assistant is actually doing, written where it can be watched.

Debugging this by asking "what happened?" after the fact does not work: the HUD
log is transient, the model's account of its own actions is unreliable by nature,
and the interesting failures are the ones where a tool returned success and
nothing moved. The person using the app is talking and testing live, so the trace
has to be readable in another window while that happens.

One line per event, oldest first, appended. Nothing here raises, and nothing here
is load-bearing: if the log cannot be written, the assistant still works and the
only thing lost is the visibility.

Deliberately a plain file and not the logging module: it has to be `tail -f`-able
from a shell with no setup, and it must not change behaviour through filter
plumbing nobody remembers exists.
"""

from __future__ import annotations

import re
import sys
import time
from pathlib import Path

_MAX_LINE = 400
_MAX_BYTES = 2 * 1024 * 1024

# Same reasoning as core/cua.py: a tool result can contain a document or a list of
# file names, and a log on disk is not a good place for a credential.
_SECRETS = (
    re.compile(r"\b(?:sk|rk|pk)[-_](?:live|test|proj)?[-_]?[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{16,}"),
    re.compile(r"(?i)\b(?:password|passwd|api[_-]?key|secret|token)\s*[:=]\s*\S{6,}"),
)

_enabled = True
_path: Path | None = None


def redact(text: str) -> str:
    for pattern in _SECRETS:
        text = pattern.sub("[redacted]", text)
    return text


def log_path() -> Path:
    """`logs/jarvis.log` beside the app, created on first write."""
    global _path
    if _path is not None:
        return _path
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
    folder = base / "logs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        _path = folder / "jarvis.log"
    except Exception:                                          # noqa: BLE001
        _path = Path("jarvis.log")
    return _path


def _rotate(path: Path) -> None:
    try:
        if path.exists() and path.stat().st_size > _MAX_BYTES:
            backup = path.with_suffix(".log.1")
            if backup.exists():
                backup.unlink()
            path.rename(backup)
    except Exception:                                          # noqa: BLE001
        pass


def trace(kind: str, text: str) -> None:
    """Append one line: `HH:MM:SS kind text`."""
    if not _enabled:
        return
    try:
        line = " ".join(str(text).split())[:_MAX_LINE]
        path = log_path()
        _rotate(path)
        with path.open("a", encoding="utf-8", errors="replace") as fh:
            fh.write(f"{time.strftime('%H:%M:%S')} {kind:<8} {redact(line)}\n")
    except Exception:                                          # noqa: BLE001
        _disable()


def _disable() -> None:
    """One failure is enough: never let the trace slow the assistant down."""
    global _enabled
    _enabled = False


def tool_call(name: str, args: dict | str, result: str = "", seconds: float = 0.0) -> None:
    """Record one tool call and what it returned."""
    if isinstance(args, dict):
        shown = ", ".join(f"{k}={v}" for k, v in args.items()
                          if v not in (None, "", [], {}))
    else:
        shown = str(args)
    took = f" ({seconds:.1f}s)" if seconds else ""
    head = f"{name}({shown}){took}"
    if result:
        trace("tool", f"{head} -> {result}")
    else:
        trace("tool", head)
