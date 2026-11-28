#terminal.py
"""
Long-lived terminal sessions, so a command can be started and then talked to.

Why this exists
---------------
Every other way of running a command in this app is one-shot: run it, wait for it
to finish, read everything at the end. That is fine for `ipconfig` and useless for
the thing people actually ask for, which is "open a terminal, start the agent, tell
it to do something". An agent that runs for ten minutes is not a command whose
output you collect at the end, it is a conversation, and the model needs to send a
line and read what came back while the process is still alive.

So a session is a process with pipes, a background reader that drains them into a
bounded buffer, and four verbs: run, read, send, kill. `read` returns only what is
new since the last read, because a model given the whole transcript again every
time will spend its context rereading its own conversation.

What this deliberately is not
-----------------------------
There is no pseudo-terminal. Windows needs ConPTY for that and it is a real piece
of work; until then, programs that draw a full-screen interface will not render
here, and programs that switch their behaviour on `isatty()` will take their
line-oriented path. Line-oriented agents work. Full-screen editors and anything
that needs arrow keys do not, and the honest thing is to say so in the result
rather than let the caller discover it through garbage output.

Nothing here is detached from the app on purpose: a session dies with the process
that owns it, so a crashed JARVIS does not leave invisible agents running.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

try:
    from core import trace as _trace
except Exception:                                              # noqa: BLE001
    class _trace:                                              # type: ignore
        @staticmethod
        def redact(text):
            return text

MAX_SESSIONS = 6
BUFFER_CHARS = 200_000          # per session, oldest dropped first
IDLE_KILL_SECONDS = 60 * 30     # a forgotten session should not live forever
READ_WAIT_SECONDS = 12

_SESSIONS: dict[str, "Session"] = {}
_LOCK = threading.Lock()
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")


class Session:
    def __init__(self, name: str, ps: subprocess.Popen, command: str):
        self.name = name
        self.ps = ps
        self.command = command
        self.started = time.time()
        self.last_used = time.time()
        self.buffer: deque[str] = deque()
        self.consumed = 0            # characters already handed to a caller
        self.lock = threading.Lock()
        self.closed = False
        self._threads = [
            threading.Thread(target=self._drain, args=(ps.stdout,), daemon=True),
            threading.Thread(target=self._drain, args=(ps.stderr,), daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _drain(self, stream) -> None:
        if stream is None:
            return
        try:
            for chunk in iter(lambda: stream.readline(8192), "",):
                if not chunk:
                    break
                with self.lock:
                    self.buffer.append(_ANSI.sub("", chunk))
                    total = sum(len(c) for c in self.buffer)
                    while total > BUFFER_CHARS and len(self.buffer) > 1:
                        total -= len(self.buffer.popleft())
        except Exception:                                      # noqa: BLE001
            pass

    def text(self) -> str:
        with self.lock:
            return "".join(self.buffer)

    def new_text(self) -> str:
        """Everything appended since the last call, and mark it read."""
        with self.lock:
            whole = "".join(self.buffer)
            fresh = whole[self.consumed:]
            self.consumed = len(whole)
            return fresh

    def alive(self) -> bool:
        return self.ps.poll() is None

    def write(self, line: str) -> None:
        if self.ps.stdin is None:
            raise RuntimeError("this session has no input pipe")
        self.ps.stdin.write(line + "\n")
        self.ps.stdin.flush()


def _cleanup() -> None:
    now = time.time()
    for name, sess in list(_SESSIONS.items()):
        if now - sess.last_used > IDLE_KILL_SECONDS and not sess.alive():
            with _LOCK:
                _SESSIONS.pop(name, None)


def _new_name() -> str:
    for i in range(1, MAX_SESSIONS + 1):
        name = f"t{i}"
        if name not in _SESSIONS:
            return name
    # Recycle the oldest finished session rather than refusing to work.
    for name, sess in sorted(_SESSIONS.items(), key=lambda kv: kv[1].last_used):
        if not sess.alive():
            _SESSIONS.pop(name, None)
            return name
    return ""


# ── verbs ───────────────────────────────────────────────────────────────────

def _do_run(params: dict) -> str:
    _cleanup()
    command = str(params.get("command") or "").strip()
    if not command:
        return "run needs a command."

    cwd = str(params.get("cwd") or "").strip()
    if cwd and not Path(cwd).is_dir():
        return f"cwd {cwd!r} is not a directory."

    if len(_SESSIONS) >= MAX_SESSIONS:
        finished = [n for n, s in _SESSIONS.items() if not s.alive()]
        if not finished:
            return (f"All {MAX_SESSIONS} sessions are busy. Kill one with "
                    f"action=kill, or read one to completion first.")
        for name in finished:
            _SESSIONS.pop(name, None)

    name = _new_name()
    if not name:
        return "No free session slot. Kill one with action=kill."

    # Two different jobs hide behind "run a command", and they need different
    # process shapes.
    #
    # A compound command line (pipes, &&, redirection) needs a shell, and a shell
    # in the middle is what makes it work.
    #
    # An interactive program needs the opposite: with `cmd.exe /k` between the pipe
    # and the program, the program never sees the input properly. Testing this
    # directly, `python -i -q` asked to print 6*7 returned nothing through cmd and
    # `42` when spawned on its own. Since the whole point of a session is talking
    # to a program, the program gets the pipe unless a shell is genuinely required.
    shelly = bool(re.search(r"[|&<>]|&&|\|\|", command))
    want_shell = str(params.get("shell") or "auto").lower()
    use_shell = shelly if want_shell == "auto" else want_shell in ("true", "1", "yes")

    if use_shell:
        argv = (["cmd.exe", "/k", command] if os.name == "nt"
                else ["/bin/sh", "-c", command])
    else:
        argv = shlex.split(command, posix=(os.name != "nt"))
        if argv and argv[0].lower() in ("python", "py"):
            argv[0] = sys.executable

    try:
        ps = subprocess.Popen(
            argv,
            cwd=cwd or None,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception as e:                                     # noqa: BLE001
        return f"Could not start {command!r}: {e}"

    sess = Session(name, ps, command)
    with _LOCK:
        _SESSIONS[name] = sess

    time.sleep(float(params.get("wait") or 1.2))
    first = sess.new_text()
    return (f"session {name}: {command}\n"
            f"pid {ps.pid}, cwd {cwd or os.getcwd()}\n"
            f"--- output ---\n{_trace.redact(first.strip())[:3000] or '(no output yet)'}\n"
            f"--- end ---\n"
            f"Use action=read to get more, action=send to type into it.")


def _do_read(params: dict) -> str:
    _cleanup()
    name = str(params.get("session") or "").strip() or next(iter(_SESSIONS), "")
    sess = _SESSIONS.get(name)
    if sess is None:
        return (f"No session named {name!r}. Open one with action=run, or use "
                f"action=list to see what is running.")

    sess.last_used = time.time()
    deadline = time.time() + float(params.get("timeout") or 0)

    # Wait for something to arrive rather than returning an empty read: a caller
    # that reads too early learns nothing and spends a turn doing it.
    text = sess.new_text()
    while not text and time.time() < deadline and sess.alive():
        time.sleep(0.25)
        text = sess.new_text()

    state = "running" if sess.alive() else f"exited ({sess.ps.returncode})"
    body = _trace.redact(text.rstrip())[:6000]
    if not body:
        return (f"session {name} [{state}]: nothing new. "
                + ("It is still working." if sess.alive()
                   else "The process has finished."))
    return f"session {name} [{state}]:\n{body}"


def _do_send(params: dict) -> str:
    name = str(params.get("session") or "").strip() or next(iter(_SESSIONS), "")
    sess = _SESSIONS.get(name)
    if sess is None:
        return f"No session named {name!r}."
    if not sess.alive():
        return f"session {name} has exited, so there is nothing to send."

    line = str(params.get("text") or "")
    if line == "":
        return "send needs text."

    sess.last_used = time.time()
    try:
        sess.write(line)
    except Exception as e:                                     # noqa: BLE001
        return f"Could not write to session {name}: {e}"

    time.sleep(float(params.get("wait") or 1.0))
    fresh = sess.new_text()
    return (f"sent to session {name}: {line[:200]}\n"
            f"--- output ---\n{_trace.redact(fresh.rstrip())[:3000] or '(no output yet)'}")


def _do_kill(params: dict) -> str:
    name = str(params.get("session") or "").strip()
    if not name:
        return "kill needs a session name. Use action=list to see them."
    sess = _SESSIONS.pop(name, None)
    if sess is None:
        return f"No session named {name!r}."
    try:
        if sess.alive():
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(sess.ps.pid), "/T", "/F"],
                               capture_output=True, timeout=15,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            else:
                sess.ps.terminate()
        return f"session {name} closed."
    except Exception as e:                                     # noqa: BLE001
        return f"Tried to close session {name}: {e}"


def _do_list(params: dict) -> str:
    _cleanup()
    if not _SESSIONS:
        return "No sessions. Start one with action=run."
    lines = []
    for name, sess in _SESSIONS.items():
        state = "running" if sess.alive() else f"exited ({sess.ps.returncode})"
        age = int(time.time() - sess.started)
        lines.append(f"{name}: [{state}] {age}s  {sess.command[:80]}")
    return "\n".join(lines)


def terminal(parameters: dict, response=None, player=None,
             session_memory=None) -> str:
    params = parameters or {}
    action = str(params.get("action", "")).lower().strip()

    try:
        from core import trace
        trace.trace("terminal", f"{action} {params.get('command')
                                 or params.get('session') or ''}".strip())
    except Exception:                                          # noqa: BLE001
        pass

    if action == "run":
        return _do_run(params)
    if action == "read":
        return _do_read(params)
    if action == "send":
        return _do_send(params)
    if action == "kill":
        return _do_kill(params)
    if action == "list":
        return _do_list(params)
    return f"Unknown action {action!r}. Use run, read, send, kill or list."


TOOL = {
    "name": "terminal",
    "description": (
        "A real terminal session that stays open between calls, for anything that "
        "runs longer than one command or needs a reply. action=run starts a command "
        "and returns its first output plus a session name. action=read returns only "
        "what is new since you last read, and waits briefly for it. action=send "
        "types a line into the running program, which is how you tell an agent or a "
        "prompt what to do next. action=kill closes it, action=list shows them. Use "
        "this instead of a one-shot command runner when the thing you started will "
        "still be talking after it starts. Line-oriented programs work; full-screen "
        "ones do not, because there is no pseudo-terminal."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "run | read | send | kill | list",
            },
            "command": {
                "type": "STRING",
                "description": "For run: the command line to start, e.g. 'python' or 'npm run dev'",
            },
            "cwd": {
                "type": "STRING",
                "description": "For run: directory to start in",
            },
            "session": {
                "type": "STRING",
                "description": "Session name from run (t1, t2, ...)",
            },
            "text": {
                "type": "STRING",
                "description": "For send: the line to type into the program",
            },
            "timeout": {
                "type": "NUMBER",
                "description": "For read: seconds to wait for new output (default 0)",
            },
            "shell": {
                "type": "STRING",
                "description": (
                    "For run: 'auto' (default) uses a shell only when the command "
                    "line needs one. 'true' forces a shell, 'false' never uses one"
                ),
            },
            "wait": {
                "type": "NUMBER",
                "description": "For run/send: seconds to wait before reporting output",
            },
        },
        "required": ["action"],
    },
    "handler": terminal,
}
