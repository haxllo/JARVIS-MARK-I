"""
Rebuild dist/JARVIS without destroying what the running app wrote there.

Why this exists
---------------
The build is a plain PyInstaller invocation with `--clean`, and `--clean` wipes
`dist/JARVIS/` before copying a fresh tree out of the repository. That is
correct for a release build on a machine that has never run the app, and wrong
for every rebuild after it: the app stores its API key, its OAuth tokens, its
certificates and its long-term memory *next to the executable*, none of which is
in git (it must not be), so a rebuild silently deletes the user's key and rolls
their memory back to whatever the repository happened to contain.

That is exactly what happened once already.

So this script snapshots the runtime state out of `dist/` first, runs the same
PyInstaller command the workflow uses, and puts the files back afterwards. A
fresh checkout has nothing to restore and behaves identically to the workflow.

Usage:
    python build.py             # rebuild and restore
    python build.py --no-clean   # faster rebuild, keep the existing work dir
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist" / "JARVIS"
BACKUP = ROOT / ".build-backup"

# Everything the app creates at runtime and a rebuild must not eat.
# Relative to dist/JARVIS/.
RUNTIME_FILES = [
    "config/api_keys.json",
    "config/certs",
    "config/whatsapp_web",
    "memory/long_term.json",
    "memory/jarvis_memory.db",
]
# OAuth token/client-secret files can appear anywhere under these.
RUNTIME_GLOBS = [
    ("config", "token*.json"),
    ("config", "client_secret*.json"),
]

# The desktop driver is a compiled binary inside a wheel, so PyInstaller neither
# finds it by import nor collects it as data. Without this the frozen app has the
# accessibility layer and no driver to drive, which is exactly the failure that
# looks like a missing feature. Only the main binary travels: the uiAccess worker
# beside it is a default-off internal surface, and the 26 MB SDK dll is for the
# Python SDK, which this app does not use.
DRIVER_REL = Path("cua_driver") / "bin" / "cua-driver.exe"
DRIVER_DEST = "backend"


def driver_args() -> list[str]:
    """Locate the driver in the environment being built from."""
    candidates = [
        Path(sys.prefix) / "Lib" / "site-packages" / DRIVER_REL,
        Path(sys.prefix) / "lib" / "site-packages" / DRIVER_REL,
        Path(sys.prefix) / "Scripts" / "cua-driver.exe",
    ]
    for candidate in candidates:
        if candidate.exists():
            return ["--add-binary", f"{candidate};{DRIVER_DEST}"]
    print("  ! cua-driver not found; the build will not be able to control "
          "apps (see X-008 in docs/findings-log.md)")
    return []


DRIVER_ARGS = driver_args()

ARGS = [
    "--noconfirm",
    "--windowed",
    "--onedir",
    "--contents-directory", ".",
    "--name", "JARVIS",
    "--icon", "config/jarvis.ico",
    "--collect-submodules", "actions",
    "--collect-submodules", "core",
    "--collect-submodules", "memory",
    "--collect-submodules", "plugins",
    "--collect-submodules", "dashboard",
    "--collect-submodules", "config",
    "--collect-all", "google.genai",
    "--collect-all", "sounddevice",
    "--add-data", "actions;actions",
    "--add-data", "core;core",
    "--add-data", "memory;memory",
    "--add-data", "plugins;plugins",
    "--add-data", "config;config",
    "--add-data", "dashboard/static;dashboard/static",
    *DRIVER_ARGS,
    "main.py",
]

def snapshot() -> list[str]:
    """Copy runtime state out of dist/ and return what was saved."""
    if not DIST.exists():
        return []
    if BACKUP.exists():
        shutil.rmtree(BACKUP, ignore_errors=True)
    BACKUP.mkdir(parents=True, exist_ok=True)

    saved = []
    for rel in RUNTIME_FILES:
        src = DIST / rel
        if not src.exists():
            continue
        dst = BACKUP / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            if src.is_dir():
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
            saved.append(rel)
        except OSError as e:
            print(f"  ! could not back up {rel}: {e}")

    for folder, pattern in RUNTIME_GLOBS:
        base = DIST / folder
        if not base.exists():
            continue
        for src in base.glob(pattern):
            rel = f"{folder}/{src.name}"
            dst = BACKUP / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(src, dst)
                saved.append(rel)
            except OSError as e:
                print(f"  ! could not back up {rel}: {e}")
    return saved


def restore(saved: list[str]) -> None:
    """Put the snapshotted files back into the freshly built dist/."""
    for rel in saved:
        src = BACKUP / rel
        dst = DIST / rel
        if not src.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            if src.is_dir():
                if dst.exists():
                    shutil.rmtree(dst)
                shutil.copytree(src, dst)
            else:
                shutil.copy2(src, dst)
            print(f"  restored {rel}")
        except OSError as e:
            print(f"  ! could not restore {rel}: {e}")


def _utf8_console() -> None:
    """A cp1252 console cannot encode the arrows in this file's own messages.

    The first run of this script died on its progress line, after it had already
    snapshotted the user's runtime state — which is the worst possible moment to
    stop. The streams are forced to UTF-8 so a decorative character can never
    again be the thing that breaks a build.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def main() -> int:
    _utf8_console()
    args = list(ARGS)
    if "--no-clean" not in sys.argv:
        args.insert(1, "--clean")

    print("[*] backing up runtime state from dist/")
    saved = snapshot()
    if saved:
        for rel in saved:
            print(f"  saved {rel}")
    else:
        print("  nothing to save (fresh build)")

    print("\n► running pyinstaller")
    cmd = [sys.executable, "-m", "PyInstaller"] + args
    try:
        code = subprocess.call(cmd, cwd=str(ROOT))
    except KeyboardInterrupt:
        print("\n! build interrupted — restoring what was saved")
        restore(saved)
        return 130
    if code != 0:
        print(f"\n! pyinstaller failed ({code}) — restoring what was saved")
        restore(saved)
        return code

    if saved:
        print("\n► restoring runtime state")
        restore(saved)
    shutil.rmtree(BACKUP, ignore_errors=True)

    print("\nBuild complete:", DIST)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
