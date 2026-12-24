"""JARVIS Desktop Application - Main Entry Point.

This is the primary entry point for the JARVIS desktop application.
It starts the ULTRON backend in-process, hosts the UI in a native
WebView2 window, and manages the system tray.

No browser is required: on Windows the window is backed by the WebView2
runtime that ships with Windows 10 21H2+ / Windows 11.

Usage:
    python -m desktop                      # Native WebView2 window
    python -m desktop --browser            # Fall back to the system browser
    python -m desktop --no-window          # Backend + tray only, no UI
    python -m desktop --no-tray            # Start without system tray
    python -m desktop --start-minimized    # Start hidden in the tray
    python -m desktop --autostart          # Start with Windows logon (then exit)
    python -m desktop --no-autostart       # Stop starting with Windows (then exit)
    python -m desktop --autostart-status   # Show current autostart state (then exit)
    python -m desktop --port 8080          # Specify backend port
    python -m desktop --no-wake-word       # Skip always-on 'hi jarvis' listening
    python -m desktop --wake-word-test   # Self-test the wake word, then exit
"""

from __future__ import annotations

import argparse
import ctypes
import http.client
import logging
import os
import signal
import sys
import threading
import time
import webbrowser

from desktop.config import DesktopConfig, get_app_data_dir, get_logs_dir
from desktop.notifications import NotificationManager
from desktop.server import InProcessBackend
from desktop.startup import describe as startup_describe
from desktop.startup import is_registered as _autostart_is_registered
from desktop.startup import set_enabled as _set_autostart_enabled
from desktop.startup import startup_supported
from desktop.tray import SystemTray
from desktop.window import WINDOW_TITLE, NativeWindow, probe

logger = logging.getLogger("jarvis.desktop")

# Application metadata
APP_NAME = "JARVIS"
APP_VERSION = "0.1.0"
APP_DESCRIPTION = "Personal AI Desktop Assistant"

_AUTOSTART_HINT = "Startup folder entry; safe to remove with --no-autostart"


class JarvisDesktop:
    """Main JARVIS Desktop application."""

    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.config = DesktopConfig.load()
        self.backend: InProcessBackend = None  # type: ignore[assignment]
        self.tray: SystemTray = None  # type: ignore[assignment]
        self.notifications: NotificationManager = None  # type: ignore[assignment]
        self.window: NativeWindow | None = None
        self._shutdown_event = threading.Event()
        self._mutex = None
        self._ui_mode = "browser"

    def run(self) -> int:
        """Run the JARVIS desktop application."""
        # Setup logging
        self._setup_logging()

        logger.info(f"JARVIS Desktop v{APP_VERSION} starting...")

        self._sync_autostart_config()

        # Check for single instance
        if not self._acquire_instance_lock():
            logger.info("Another JARVIS instance is already running")
            self._focus_existing_instance()
            return 0

        # Setup signal handlers. In native-window mode pywebview installs its
        # own SIGINT handler once the GUI loop starts, which closes the window
        # and lets us fall through to _shutdown() the same way.
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

        try:
            # Start backend
            self._start_backend()

            # Decide how the UI is hosted before touching the tray, so the tray
            # callbacks below always have the right target.
            self._ui_mode = self._select_ui_mode()

            # Start system tray
            if not self.args.no_tray:
                self._start_tray()

            # Raise the window when the wake word is heard, so saying "hi jarvis"
            # surfaces JARVIS even when it booted minimized to the tray.
            self._wire_wake_word()

            # Start always-on wake-word listening if configured
            self._autostart_wake_word()

            # Load the local voice now so the first reply is not delayed by it
            self._warm_up_voice()

            # Send startup notification
            if self.config.show_notifications and self.notifications:
                self.notifications.notify(
                    "JARVIS Online",
                    "Personal AI Assistant is ready",
                    duration=3,
                )

            # Show startup info
            self._print_startup_info()

            if self._ui_mode == "window":
                # Blocks on the main thread until the window is really closed.
                self._host_window()
            else:
                if self._ui_mode == "browser" and self._should_open_ui():
                    self._open_browser()
                # Wait for shutdown
                self._wait_for_shutdown()

        except KeyboardInterrupt:
            logger.info("Interrupted by user")
        except SystemExit:
            raise
        except Exception as e:
            logger.error(f"Fatal error: {e}", exc_info=True)
            return 1
        finally:
            self._shutdown()

        return 0

    def _wire_wake_word(self) -> None:
        """Bring the UI up when the wake word is detected."""
        try:
            from ultron.tools.wake_word import get_wake_word_engine

            get_wake_word_engine().add_detection_listener(self._on_wake_detected)
        except Exception as exc:
            logger.debug("Could not wire wake-word listener: %s", exc)

    def _on_wake_detected(self, phrase: str, score: float) -> None:
        """Wake word heard: surface the UI and let the frontend start a turn."""
        logger.info("Wake word %r detected (score %.2f)", phrase, score)
        if self.notifications:
            self.notifications.notify("JARVIS", "I'm listening", duration=2)
        self._show_ui()

    def _autostart_wake_word(self) -> None:
        """Start always-on listening when configured to."""
        if self.args.no_wake_word:
            return
        try:
            from ultron.config import load_config
            from ultron.tools.wake_word import get_wake_word_engine

            if not load_config().wake_word.autostart:
                return
            if get_wake_word_engine().start():
                logger.info("Wake-word listener started")
            else:
                logger.warning("Wake-word listener did not start")
        except Exception as exc:
            logger.warning("Could not start the wake-word listener: %s", exc)

    def _warm_up_voice(self) -> None:
        """Load the local speech models in the background."""
        try:
            from ultron.tools.voice import get_voice_engine

            get_voice_engine().warm_up()
        except Exception as exc:
            logger.warning("Could not prepare the voice: %s", exc)

    def _sync_autostart_config(self) -> None:
        """Treat the real Startup folder as the source of truth.

        The stored config flag can drift from reality (artefact deleted by
        hand, interpreter moved, config edited by hand), so reconcile on every
        launch and warn when the user believes they are set up but are not.
        """
        if not startup_supported():
            self.config.start_with_windows = False
            return

        registered = _autostart_is_registered()
        if self.config.start_with_windows and not registered:
            logger.warning(
                "Config says start-with-Windows is on, but no Startup entry "
                "exists. Re-run with --autostart to repair."
            )
        self.config.start_with_windows = registered

    def _setup_logging(self) -> None:
        """Configure logging for the desktop application."""
        logs_dir = get_logs_dir()
        log_file = logs_dir / "jarvis_desktop.log"

        # Root logger
        root_logger = logging.getLogger()
        root_logger.setLevel(logging.DEBUG if self.args.debug else logging.INFO)

        # Console handler
        console = logging.StreamHandler(sys.stdout)
        console.setLevel(logging.DEBUG if self.args.debug else logging.INFO)
        console.setFormatter(
            logging.Formatter(
                "%(asctime)s [%(name)s] %(levelname)s: %(message)s",
                datefmt="%H:%M:%S",
            )
        )
        root_logger.addHandler(console)

        # File handler
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(
            logging.Formatter(
                "%(asctime)s [%(name)s] %(levelname)s: %(message)s",
                datefmt="%Y-%m-%d %H:%M:%S",
            )
        )
        root_logger.addHandler(file_handler)

        logger.info(f"Logging to: {log_file}")

    def _acquire_instance_lock(self) -> bool:
        """Ensure only one instance of JARVIS is running."""
        if sys.platform != "win32":
            return True

        try:
            mutex_name = "JARVIS_Desktop_SingleInstance"
            self._mutex = ctypes.windll.kernel32.CreateMutexW(None, False, mutex_name)
            if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
                logger.info("JARVIS already running (mutex exists)")
                return False
            return True
        except Exception as e:
            logger.warning(f"Could not create mutex: {e}")
            return True

    def _focus_existing_instance(self) -> None:
        """Focus an existing JARVIS window."""
        if sys.platform != "win32":
            return

        try:
            import ctypes.wintypes  # noqa: F401

            user32 = ctypes.windll.user32
            hwnd = user32.FindWindowW(None, WINDOW_TITLE)
            if hwnd:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                user32.SetForegroundWindow(hwnd)
                logger.info("Focused existing JARVIS window")
        except Exception as e:
            logger.debug(f"Could not focus existing window: {e}")

    def _start_backend(self) -> None:
        """Start the ULTRON backend server in-process."""
        port = self.args.port or self.config.backend_port
        host = self.args.host or self.config.backend_host

        # Set environment for the backend
        os.environ.setdefault("JARVIS_HOST", host)
        os.environ.setdefault("JARVIS_PORT", str(port))

        self.backend = InProcessBackend(host=host, port=port)
        self.notifications = NotificationManager(APP_NAME)

        if not self.backend.start():
            raise RuntimeError("Failed to start ULTRON backend")

        logger.info(f"Backend running at {self.backend.url}")
        self._wait_for_backend_ready()

    def _wait_for_backend_ready(self, timeout: int = 30) -> bool:
        """Wait for the backend to respond to health checks."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                conn = http.client.HTTPConnection(self.backend.host, self.backend.port, timeout=2)
                conn.request("GET", "/api/health")
                response = conn.getresponse()
                conn.close()
                if response.status == 200:
                    logger.info("Backend ready")
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        logger.warning("Backend health check timed out")
        return False

    def _start_tray(self) -> None:
        """Start the system tray icon."""
        self.tray = SystemTray(
            on_open=self._on_tray_open,
            on_hide=self._on_tray_hide,
            on_show=self._on_tray_show,
            on_exit=self._on_tray_exit,
            accent_color=self.config.accent_color,
            start_with_windows=self.config.start_with_windows,
            on_toggle_autostart=self._on_toggle_autostart,
            autostart_supported=startup_supported(),
        )

        if not self.tray.start():
            logger.warning("Failed to start system tray (pystray not available)")

    def _on_toggle_autostart(self, enabled: bool) -> None:
        """Handle the tray 'Start with Windows' checkbox."""
        logger.info("Startup with Windows toggled to %s", enabled)
        applied = _set_autostart_enabled(enabled)

        if applied:
            self.config.start_with_windows = enabled
            try:
                self.config.save()
            except Exception as exc:
                logger.warning("Could not save config: %s", exc)
        else:
            logger.error("Could not %s startup registration", "enable" if enabled else "disable")

        # Reflect what actually happened, not what was requested.
        if self.tray:
            self.tray.set_autostart_state(enabled and applied)

        if self.notifications:
            if applied:
                self.notifications.notify(
                    "Startup Updated",
                    f"JARVIS will {'start' if enabled else 'not start'} with Windows",
                    duration=3,
                )
            else:
                self.notifications.notify(
                    "Startup Update Failed",
                    "Could not modify the Windows Startup folder",
                    duration=5,
                )

    def _on_tray_open(self) -> None:
        """Handle tray 'Open' click."""
        self._show_ui()

    def _on_tray_show(self) -> None:
        """Handle tray 'Show' click."""
        self._show_ui()

    def _on_tray_hide(self) -> None:
        """Handle tray 'Hide' click."""
        logger.info("Hide requested")
        if self.window:
            self.window.hide()
        else:
            logger.debug("Nothing to hide: no native window")

    def _on_tray_exit(self) -> None:
        """Handle tray 'Exit' click."""
        logger.info("Exit requested from tray")
        self._shutdown_event.set()
        # Releases the GUI loop, which unblocks the main thread in
        # _host_window() and lets run() fall through to _shutdown().
        if self.window:
            self.window.close()

    def _select_ui_mode(self) -> str:
        """Decide between the native window and the legacy browser fallback."""
        if self.args.browser or self.config.ui_mode == "browser":
            logger.info("UI mode: system browser (requested)")
            return "browser"

        available, reason = probe(self.args.webview_backend)
        if not available:
            logger.warning("Native window unavailable (%s); falling back to browser", reason)
            return "browser"

        logger.info("UI mode: native window (%s)", reason)
        return "window"

    def _should_open_ui(self) -> bool:
        """Whether to open the UI immediately in browser mode."""
        return not (self.args.no_window or self.args.no_browser or self.args.start_minimized)

    def _host_window(self) -> None:
        """Run the native WebView2 window on the main thread.

        `webview.start()` requires the main thread but hands the actual GUI
        loop to its own STA thread, so this call blocks here while the tray,
        backend and shutdown signalling keep running normally.
        """
        assert self.backend is not None
        self.window = NativeWindow(
            self.backend.url,
            self.config,
            backend=self.args.webview_backend,
            hidden=self.args.start_minimized or self.args.no_window,
        )
        try:
            self.window.run()
        except Exception as e:
            logger.error("Native window failed to start: %s", e, exc_info=True)
            # Do not leave the user with a running backend and no way to reach
            # it: degrade to the browser and keep serving on the same port.
            self.window = None
            self._ui_mode = "browser"
            self._open_browser()
            self._wait_for_shutdown()

    def _show_ui(self) -> None:
        """Bring up whatever UI mode is active."""
        if self.window:
            if not self.window.show():
                logger.warning("Could not show native window")
            return
        if self._ui_mode == "browser" or self.window is None:
            self._open_browser()

    def _open_browser(self) -> None:
        """Open the JARVIS web UI in the default browser."""
        if self.backend and self.backend.is_running:
            url = self.backend.url
            logger.info(f"Opening browser: {url}")
            threading.Thread(
                target=webbrowser.open,
                args=(url,),
                daemon=True,
            ).start()
        else:
            logger.warning("Backend not running, cannot open browser")

    def _print_startup_info(self) -> None:
        """Print startup information."""
        print()
        print("=" * 60)
        print(f"  JARVIS v{APP_VERSION} - {APP_DESCRIPTION}")
        print("=" * 60)
        print()
        print(f"  Backend:  {self.backend.url}")
        print(f"  UI:       {self._ui_mode}")
        print(f"  Logs:     {get_logs_dir()}")
        print(f"  Config:   {get_app_data_dir()}")
        print()
        if self._ui_mode == "window":
            print("  Close the window to keep JARVIS in the tray.")
        else:
            print("  Press Ctrl+C to exit")
        if self.tray and self.tray.is_running:
            print("  System tray icon is active")
        if startup_supported():
            state = "enabled" if self.config.start_with_windows else "disabled"
            print(f"  Autostart: {state}")
        print()
        print("=" * 60)
        print()

    def _wait_for_shutdown(self) -> None:
        """Wait for shutdown signal."""
        self._shutdown_event.wait()

    def _shutdown(self) -> None:
        """Clean shutdown of all components."""
        logger.info("Shutting down JARVIS...")

        # Close the native window (releases the GUI loop if it is still up)
        if self.window:
            self.window.close()
            self.window = None

        # Stop tray
        if self.tray:
            self.tray.stop()

        # Release the microphone held by the wake-word listener
        try:
            from ultron.tools.wake_word import get_wake_word_engine

            get_wake_word_engine().stop()
        except Exception:
            pass

        # Stop backend
        if self.backend:
            self.backend.stop()

        # Release mutex
        if self._mutex and sys.platform == "win32":
            try:
                ctypes.windll.kernel32.ReleaseMutex(self._mutex)
            except Exception:
                pass

        # Save config
        try:
            self.config.save()
        except Exception as e:
            logger.warning(f"Could not save config: {e}")

        logger.info("JARVIS shutdown complete")

    def _signal_handler(self, signum, frame):
        """Handle system signals."""
        logger.info(f"Received signal {signum}")
        self._shutdown_event.set()


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description=f"{APP_NAME} - {APP_DESCRIPTION}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="Backend port (default: auto-detect)",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=None,
        help="Backend host (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        help="Disable system tray icon",
    )
    parser.add_argument(
        "--no-window",
        action="store_true",
        help="Don't show the UI on startup (backend and tray only)",
    )
    parser.add_argument(
        "--browser",
        action="store_true",
        help="Open the UI in the system browser instead of the native window",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help=argparse.SUPPRESS,  # deprecated alias for --no-window
    )
    parser.add_argument(
        "--webview-backend",
        type=str,
        default=None,
        choices=["auto", "edgechromium", "mshtml", "cef", "qt"],
        help="Force a pywebview backend (default: from config, else auto-detect)",
    )
    parser.add_argument(
        "--start-minimized",
        action="store_true",
        help="Start minimized to tray",
    )
    startup_group = parser.add_mutually_exclusive_group()
    startup_group.add_argument(
        "--autostart",
        action="store_true",
        help=f"Register JARVIS to start with Windows logon, then exit ({_AUTOSTART_HINT})",
    )
    startup_group.add_argument(
        "--no-autostart",
        action="store_true",
        help="Remove JARVIS from the Windows Startup folder, then exit",
    )
    parser.add_argument(
        "--autostart-status",
        action="store_true",
        help="Print the current startup-registration state, then exit",
    )
    parser.add_argument(
        "--no-wake-word",
        action="store_true",
        help="Do not start always-on 'hi jarvis' listening at launch",
    )
    parser.add_argument(
        "--wake-word-test",
        action="store_true",
        help="Self-test: listen for the wake word and report PASS/FAIL, then exit",
    )
    parser.add_argument(
        "--wake-word-test-seconds",
        type=int,
        default=20,
        help="How long --wake-word-test listens (default: 20)",
    )
    parser.add_argument(
        "--wake-word",
        type=str,
        default=None,
        help="Wake phrase for --wake-word-test (default: from .env, else 'hi jarvis')",
    )
    parser.add_argument(
        "--wake-word-threshold",
        type=float,
        default=0.5,
        help="Detection threshold 0..1 for --wake-word-test (default: 0.5)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )

    args = parser.parse_args()

    # Legacy alias kept so existing shortcuts and scripts keep working.
    if args.no_browser:
        args.no_window = True

    if args.webview_backend is None:
        args.webview_backend = DesktopConfig.load().webview_backend or "auto"

    return args


def _handle_wake_word_test(args: argparse.Namespace) -> int | None:
    """Run the wake-word self-test: listen and report whether the phrase fired.

    Verification requires a human voice, so this exists as a command rather
    than a test: it prints a live score meter and a PASS/FAIL verdict.
    """
    if not args.wake_word_test:
        return None

    from ultron.tools.wake_word import WakeWordEngine, WakeWordState

    if not args.wake_word:
        try:
            from ultron.config import load_config

            args.wake_word = load_config().wake_word.phrase
        except Exception:
            # A missing provider key must not block testing the microphone.
            args.wake_word = "hi jarvis"

    engine = WakeWordEngine(
        wake_word=args.wake_word,
        threshold=args.wake_word_threshold,
        cooldown=0.0,
    )
    hits: list[tuple[str, float]] = []
    peak = 0.0
    engine.add_detection_listener(lambda phrase, score: hits.append((phrase, score)))

    def _on_score(score: float) -> None:
        nonlocal peak
        peak = max(peak, score)

    engine.add_score_listener(_on_score)

    print(f'Wake-word self-test — say "{engine.wake_word}" out loud.')
    print("Unplug headphones first, or the mic will never hear the speakers.")
    print(f"Listening for {args.wake_word_test_seconds}s (threshold {engine.threshold})...\n")

    if not engine.start():
        print(f"\nFAILED to start the listener: {engine.last_error}", file=sys.stderr)
        return 1

    deadline = time.time() + args.wake_word_test_seconds
    width = 40
    try:
        while time.time() < deadline and not hits:
            if engine.state is WakeWordState.ERROR:
                print(f"\nFAILED: {engine.last_error}", file=sys.stderr)
                return 1
            filled = min(width, int((peak / engine.threshold) * width))
            bar = "#" * filled + "." * (width - filled)
            sys.stdout.write(f"\r  [{bar}] {peak:.3f}   ")
            sys.stdout.flush()
            time.sleep(0.1)
    finally:
        engine.stop()
        sys.stdout.write("\r" + " " * (width + 20) + "\r")

    print(f"  peak score : {peak:.4f}  (threshold {engine.threshold})")
    if hits:
        phrase, score = hits[0]
        print(f'  DETECTED   : "{phrase}" at {score:.3f}')
        print("\nPASS — the wake word works.")
        return 0

    print("  DETECTED   : nothing")
    print("\nFAIL — the phrase was not heard. Try speaking closer to the mic,")
    print("       or lower the threshold with --wake-word-threshold 0.35.")
    return 1


def _persist_autostart_config(enabled: bool) -> None:
    """Mirror a successful registration change into the stored desktop config.

    Not fatal on failure: the Startup folder is the source of truth and is
    reconciled again on the next launch.
    """
    config = DesktopConfig.load()
    if config.start_with_windows == enabled:
        return
    config.start_with_windows = enabled
    try:
        config.save()
    except Exception as exc:
        print(f"  Warning: could not update desktop config: {exc}", file=sys.stderr)


def _handle_autostart_cli(args: argparse.Namespace) -> int | None:
    """Handle the startup-registration flags.

    Returns an exit code when the flags were handled (and the GUI should not
    start), or None to continue into normal startup.
    """
    if not (args.autostart or args.no_autostart or args.autostart_status):
        return None

    if args.autostart_status:
        enabled = _autostart_is_registered()
        print(f"Autostart: {'ENABLED' if enabled else 'disabled'}")
        print(f"  Entry: {startup_describe()}")
        return 0

    if not startup_supported():
        print(
            "Startup registration is not supported on this system "
            "(no per-user Windows Startup folder).",
            file=sys.stderr,
        )
        return 1

    action = "Enabling" if args.autostart else "Disabling"
    print(f"{action} autostart...")

    if _set_autostart_enabled(args.autostart):
        if args.autostart:
            print(f"  JARVIS will now start with Windows ({startup_describe()}).")
            print("  It launches minimized to the tray.")
        else:
            print("  Removed JARVIS from Windows startup.")
        _persist_autostart_config(args.autostart)
        return 0

    print("  Failed to update the Windows Startup folder.", file=sys.stderr)
    return 1


def main() -> int:
    """Main entry point."""
    args = parse_args()

    exit_code = _handle_wake_word_test(args)
    if exit_code is not None:
        return exit_code

    exit_code = _handle_autostart_cli(args)
    if exit_code is not None:
        return exit_code

    app = JarvisDesktop(args)
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
