"""Windows startup integration for the JARVIS desktop app.

Registers a launcher in the per-user Windows Startup folder so JARVIS comes up
automatically at logon. Two artefacts are possible:

* ``JARVIS.lnk`` - a shell shortcut, used for packaged (frozen) builds and
  for development runs whenever PowerShell is available. Preferred, because it
  produces no console window at logon.
* ``JARVIS.bat`` - a batch fallback for environments where the shortcut could
  not be created.

Both launch with ``--start-minimized`` so logging in never pops a window in the
user's face; the tray icon is the visible entry point.

Only the current user's Startup folder is touched, so no elevation is needed
and nothing outside ``%APPDATA%`` is modified.
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger("jarvis.desktop.startup")

STARTUP_FOLDER_ENV = "APPDATA"
STARTUP_RELATIVE = r"Microsoft\Windows\Start Menu\Programs\Startup"
SHORTCUT_NAME = "JARVIS.lnk"
FALLBACK_NAME = "JARVIS.bat"

#: Arguments every startup artefact is launched with.
LAUNCH_ARGS = ("--start-minimized",)

#: Both artefacts are probed so a stale fallback never masks a live shortcut.
ARTEFACTS = (SHORTCUT_NAME, FALLBACK_NAME)

_IS_WINDOWS = sys.platform == "win32"


def _get_startup_folder() -> Path | None:
    """Get the current user's Windows Startup folder."""
    appdata = os.environ.get(STARTUP_FOLDER_ENV)
    if not appdata:
        return None
    startup = Path(appdata) / STARTUP_RELATIVE
    if startup.is_dir():
        return startup
    return None


def describe() -> str:
    """Human-readable location of the startup artefact, for logs and the CLI."""
    startup = _get_startup_folder()
    if startup is None:
        return "unavailable (no %APPDATA% Startup folder)"
    for name in ARTEFACTS:
        if (startup / name).exists():
            return str(startup / name)
    return f"not registered ({startup})"


def existing_artefact() -> Path | None:
    """Path of the currently installed startup artefact, if any."""
    startup = _get_startup_folder()
    if startup is None:
        return None
    for name in ARTEFACTS:
        candidate = startup / name
        if candidate.exists():
            return candidate
    return None


def is_registered() -> bool:
    """Check if JARVIS is registered to start with Windows."""
    return existing_artefact() is not None


def startup_supported() -> bool:
    """Whether startup registration is possible on this machine at all."""
    return _IS_WINDOWS and _get_startup_folder() is not None


def _launch_spec() -> tuple[Path, Path, tuple[str, ...]]:
    """Resolve what to launch, from where, and with which arguments.

    Returns ``(target, workdir, args)``.
    """
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        return exe, exe.parent, LAUNCH_ARGS

    # Development: prefer the windowless interpreter so a console window never
    # flashes at logon, and pin the working directory to the repo root so
    # `-m desktop` can import the package.
    python_exe = Path(sys.executable)
    pythonw = python_exe.with_name("pythonw.exe")
    target = pythonw if pythonw.exists() else python_exe
    project_root = Path(__file__).resolve().parent.parent
    return target, project_root, ("-m", "desktop", *LAUNCH_ARGS)


def _ps_quote(value: str | Path) -> str:
    """Single-quote a value for embedding in a PowerShell single-quoted string."""
    return "'" + str(value).replace("'", "''") + "'"


def _create_shortcut(path: Path, target: Path, workdir: Path, args: tuple[str, ...]) -> bool:
    """Create a .lnk shortcut via PowerShell + WScript.Shell."""
    script = "\n".join(
        [
            "$ErrorActionPreference = 'Stop'",
            "$shell = New-Object -ComObject WScript.Shell",
            f"$shortcut = $shell.CreateShortcut({_ps_quote(path)})",
            f"$shortcut.TargetPath = {_ps_quote(target)}",
            f"$shortcut.Arguments = {_ps_quote(' '.join(args))}",
            f"$shortcut.WorkingDirectory = {_ps_quote(workdir)}",
            "$shortcut.Save()",
        ]
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW if _IS_WINDOWS else 0,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Could not run PowerShell to create startup shortcut: %s", exc)
        return False

    if result.returncode != 0:
        logger.warning("Startup shortcut creation failed: %s", result.stderr.strip())
        return False
    return True


def _create_batch(path: Path, target: Path, workdir: Path, args: tuple[str, ...]) -> bool:
    """Create the .bat fallback launcher."""
    lines = [
        "@echo off",
        f'cd /d "{workdir}"',
        # `start` detaches so the shell window closes immediately, which matters
        # when target is a console interpreter rather than pythonw.exe.
        f'start "" "{target}" {" ".join(args)}',
    ]
    try:
        path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    except OSError as exc:
        logger.error("Failed to write startup batch %s: %s", path, exc)
        return False
    return True


def register() -> bool:
    """Register JARVIS to start with Windows logon.

    Returns True on success. Re-registering overwrites any existing artefact,
    so it doubles as "repair" after the interpreter or install path moved.
    """
    startup = _get_startup_folder()
    if startup is None:
        logger.error("Cannot locate the Windows Startup folder")
        return False

    target, workdir, args = _launch_spec()

    # Remove the other artefact first so the two never both fire at logon.
    unregister()

    if _create_shortcut(startup / SHORTCUT_NAME, target, workdir, args):
        logger.info("Registered JARVIS for startup: %s", startup / SHORTCUT_NAME)
        return True

    if _create_batch(startup / FALLBACK_NAME, target, workdir, args):
        logger.info("Registered JARVIS for startup (batch fallback): %s", startup / FALLBACK_NAME)
        return True

    logger.error("Could not register JARVIS for startup")
    return False


def unregister() -> bool:
    """Unregister JARVIS from Windows startup."""
    startup = _get_startup_folder()
    if startup is None:
        logger.error("Cannot locate the Windows Startup folder")
        return False

    removed = False
    for name in ARTEFACTS:
        path = startup / name
        if not path.exists():
            continue
        try:
            path.unlink()
            logger.info("Removed startup entry: %s", path)
            removed = True
        except OSError as exc:
            logger.error("Failed to remove startup entry %s: %s", path, exc)
            return False

    if not removed:
        logger.debug("No startup entry to remove")
    return True


def set_enabled(enabled: bool) -> bool:
    """Enable or disable startup registration.

    Returns True when the requested state is in effect afterwards.
    """
    if enabled:
        return register()
    return unregister()
