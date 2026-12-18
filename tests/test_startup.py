"""Tests for JARVIS startup (autostart) integration.

These tests never touch the real Windows Startup folder: every test redirects
%APPDATA% into a temporary tree, and the PowerShell shortcut writer is stubbed
so the suite runs identically on and off Windows.

Covers:
  - Startup folder discovery and support detection
  - register() / unregister() / set_enabled() round trips
  - The .bat fallback contents (windowless interpreter, correct cwd, args)
  - The CLI entry point for --autostart / --no-autostart / --autostart-status
  - Tray checkbox wiring
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from desktop import startup
from desktop.main import _handle_autostart_cli
from desktop.tray import SystemTray

_STARTUP_SUBPATH = Path("Microsoft/Windows/Start Menu/Programs/Startup")


@pytest.fixture
def startup_folder(tmp_path, monkeypatch):
    """Redirect %APPDATA% at a throwaway Startup folder."""
    folder = tmp_path / _STARTUP_SUBPATH
    folder.mkdir(parents=True)
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(startup, "_IS_WINDOWS", True)
    return folder


@pytest.fixture
def no_shortcut(monkeypatch):
    """Force the .lnk writer to fail so the .bat fallback is exercised."""

    def _fail(*_args, **_kwargs):
        return False

    monkeypatch.setattr(startup, "_create_shortcut", _fail)


@pytest.fixture
def fake_shortcut(monkeypatch):
    """Stub PowerShell away, but still create the .lnk file it would create."""

    def _create(path, target, workdir, args):
        path.write_text(f"target={target}\nargs={args}\n", encoding="utf-8")
        return True

    monkeypatch.setattr(startup, "_create_shortcut", _create)


# ═══════════════════════════════════════════════════════════════════
# Startup folder discovery
# ═══════════════════════════════════════════════════════════════════


class TestStartupFolderDiscovery:
    def test_supported_when_startup_folder_exists(self, startup_folder):
        assert startup.startup_supported() is True

    def test_unsupported_when_startup_folder_missing(self, tmp_path, monkeypatch):
        monkeypatch.setenv("APPDATA", str(tmp_path / "nowhere"))
        monkeypatch.setattr(startup, "_IS_WINDOWS", True)
        assert startup._get_startup_folder() is None
        assert startup.startup_supported() is False

    def test_unsupported_when_appdata_unset(self, monkeypatch):
        monkeypatch.delenv("APPDATA", raising=False)
        assert startup.startup_supported() is False

    def test_unsupported_on_non_windows(self, startup_folder, monkeypatch):
        monkeypatch.setattr(startup, "_IS_WINDOWS", False)
        assert startup.startup_supported() is False

    def test_register_fails_without_startup_folder(self, tmp_path, monkeypatch):
        monkeypatch.setenv("APPDATA", str(tmp_path / "nowhere"))
        assert startup.register() is False
        assert startup.unregister() is False


# ═══════════════════════════════════════════════════════════════════
# Registration state
# ═══════════════════════════════════════════════════════════════════


class TestRegistrationState:
    def test_not_registered_initially(self, startup_folder):
        assert startup.is_registered() is False
        assert startup.existing_artefact() is None

    def test_registered_after_register(self, startup_folder, fake_shortcut):
        assert startup.register() is True
        assert startup.is_registered() is True
        assert (startup_folder / startup.SHORTCUT_NAME).exists()

    def test_unregister_clears_state(self, startup_folder, fake_shortcut):
        startup.register()
        assert startup.unregister() is True
        assert startup.is_registered() is False

    def test_unregister_is_idempotent(self, startup_folder):
        assert startup.unregister() is True
        assert startup.unregister() is True

    def test_falls_back_to_batch(self, startup_folder, no_shortcut):
        assert startup.register() is True
        assert (startup_folder / startup.FALLBACK_NAME).exists()
        assert (startup_folder / startup.SHORTCUT_NAME).exists() is False
        assert startup.is_registered() is True

    def test_register_replaces_previous_artefact(self, startup_folder, monkeypatch):
        """A stale .bat must not survive alongside a fresh .lnk."""
        (startup_folder / startup.FALLBACK_NAME).write_text("stale", encoding="utf-8")

        def _create(path, *_args):
            path.write_text("fresh", encoding="utf-8")
            return True

        monkeypatch.setattr(startup, "_create_shortcut", _create)

        assert startup.register() is True
        assert (startup_folder / startup.SHORTCUT_NAME).exists()
        assert (startup_folder / startup.FALLBACK_NAME).exists() is False

    def test_existing_artefact_prefers_shortcut(self, startup_folder):
        (startup_folder / startup.FALLBACK_NAME).write_text("b", encoding="utf-8")
        (startup_folder / startup.SHORTCUT_NAME).write_text("l", encoding="utf-8")
        assert startup.existing_artefact() == startup_folder / startup.SHORTCUT_NAME

    def test_set_enabled_toggles_both_ways(self, startup_folder, fake_shortcut):
        assert startup.set_enabled(True) is True
        assert startup.is_registered() is True
        assert startup.set_enabled(False) is True
        assert startup.is_registered() is False


# ═══════════════════════════════════════════════════════════════════
# Batch fallback contents
# ═══════════════════════════════════════════════════════════════════


class TestBatchFallback:
    def _batch(self, startup_folder):
        return (startup_folder / startup.FALLBACK_NAME).read_text(encoding="utf-8")

    def test_launches_minimized(self, startup_folder, no_shortcut):
        startup.register()
        assert "--start-minimized" in self._batch(startup_folder)

    def test_sets_project_root_as_cwd(self, startup_folder, no_shortcut):
        startup.register()
        batch = self._batch(startup_folder)
        assert "cd /d" in batch
        assert str(Path(startup.__file__).resolve().parent.parent) in batch

    def test_launches_desktop_module_in_dev(self, startup_folder, no_shortcut):
        startup.register()
        batch = self._batch(startup_folder)
        assert "-m desktop" in batch
        assert str(Path(startup.sys.executable).with_name("pythonw.exe")) in batch

    def test_batch_is_hidden(self, startup_folder, no_shortcut):
        startup.register()
        assert self._batch(startup_folder).startswith("@echo off")


class TestLaunchSpec:
    def test_dev_mode_uses_windowless_interpreter_when_present(self, monkeypatch, tmp_path):
        monkeypatch.delattr(startup.sys, "frozen", raising=False)
        fake_exe = tmp_path / "python.exe"
        fake_exe.write_text("", encoding="utf-8")
        (tmp_path / "pythonw.exe").write_text("", encoding="utf-8")
        monkeypatch.setattr(startup.sys, "executable", str(fake_exe))

        target, workdir, args = startup._launch_spec()
        assert target.name == "pythonw.exe"
        assert args == ("-m", "desktop", "--start-minimized")
        assert workdir == Path(startup.__file__).resolve().parent.parent

    def test_dev_mode_falls_back_to_console_interpreter(self, monkeypatch, tmp_path):
        monkeypatch.delattr(startup.sys, "frozen", raising=False)
        fake_exe = tmp_path / "python.exe"
        fake_exe.write_text("", encoding="utf-8")
        monkeypatch.setattr(startup.sys, "executable", str(fake_exe))

        target, _, _ = startup._launch_spec()
        assert target.name == "python.exe"

    def test_frozen_mode_targets_the_exe(self, monkeypatch, tmp_path):
        exe = tmp_path / "JARVIS.exe"
        monkeypatch.setattr(startup.sys, "frozen", True, raising=False)
        monkeypatch.setattr(startup.sys, "executable", str(exe))

        target, workdir, args = startup._launch_spec()
        assert target == exe
        assert workdir == tmp_path
        assert args == ("--start-minimized",)


class TestPowerShellQuoting:
    def test_wraps_in_single_quotes(self):
        assert startup._ps_quote("C:/plain/path") == "'C:/plain/path'"

    def test_escapes_embedded_single_quotes(self):
        assert startup._ps_quote("it's") == "'it''s'"

    def test_shortcut_script_embeds_escaped_paths(self, monkeypatch, tmp_path):
        """A path containing a quote must not break the generated script."""
        captured = {}

        class _Result:
            returncode = 0
            stdout = ""
            stderr = ""

        def _run(cmd, **_kwargs):
            captured["script"] = cmd[-1]
            return _Result()

        monkeypatch.setattr(startup.subprocess, "run", _run)
        weird = tmp_path / "it's here"
        assert (
            startup._create_shortcut(
                weird / "JARVIS.lnk", weird / "JARVIS.exe", weird, ("--start-minimized",)
            )
            is True
        )
        assert "it''s here" in captured["script"]
        assert "--start-minimized" in captured["script"]


# ═══════════════════════════════════════════════════════════════════
# CLI wiring
# ═══════════════════════════════════════════════════════════════════


def _ns(**overrides) -> argparse.Namespace:
    base = {"autostart": False, "no_autostart": False, "autostart_status": False}
    base.update(overrides)
    return argparse.Namespace(**base)


class TestAutostartCli:
    def test_no_flags_falls_through_to_gui(self):
        assert _handle_autostart_cli(_ns()) is None

    def test_autostart_registers(self, startup_folder, fake_shortcut, capsys):
        assert _handle_autostart_cli(_ns(autostart=True)) == 0
        assert startup.is_registered() is True
        assert "start with Windows" in capsys.readouterr().out

    def test_no_autostart_unregisters(self, startup_folder, fake_shortcut, capsys):
        startup.register()
        assert _handle_autostart_cli(_ns(no_autostart=True)) == 0
        assert startup.is_registered() is False

    def test_autostart_status_reports_enabled(self, startup_folder, fake_shortcut, capsys):
        startup.register()
        assert _handle_autostart_cli(_ns(autostart_status=True)) == 0
        out = capsys.readouterr().out
        assert "ENABLED" in out
        assert startup.SHORTCUT_NAME in out

    def test_autostart_status_reports_disabled(self, startup_folder, capsys):
        assert _handle_autostart_cli(_ns(autostart_status=True)) == 0
        out = capsys.readouterr().out
        assert "disabled" in out
        assert "not registered" in out

    def test_unsupported_platform_fails_cleanly(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setenv("APPDATA", str(tmp_path / "nowhere"))
        assert _handle_autostart_cli(_ns(autostart=True)) == 1
        assert "not supported" in capsys.readouterr().err


class TestArgparseFlags:
    @pytest.mark.parametrize(
        ("flag", "attr"),
        [
            ("--autostart", "autostart"),
            ("--no-autostart", "no_autostart"),
            ("--autostart-status", "autostart_status"),
        ],
    )
    def test_flag_parses(self, monkeypatch, flag, attr):
        from desktop.main import parse_args

        monkeypatch.setattr("sys.argv", ["jarvis", flag])
        assert getattr(parse_args(), attr) is True

    def test_autostart_flags_are_mutually_exclusive(self, monkeypatch):
        from desktop.main import parse_args

        monkeypatch.setattr("sys.argv", ["jarvis", "--autostart", "--no-autostart"])
        with pytest.raises(SystemExit):
            parse_args()


# ═══════════════════════════════════════════════════════════════════
# Tray wiring
# ═══════════════════════════════════════════════════════════════════


class TestTrayAutostartToggle:
    def _tray(self, enabled=False, supported=True):
        seen = []
        tray = SystemTray(
            on_toggle_autostart=seen.append,
            start_with_windows=enabled,
            autostart_supported=supported,
        )
        return tray, seen

    def test_initial_state_reflected(self):
        tray, _ = self._tray(enabled=True)
        assert tray.start_with_windows is True

    def test_toggle_flips_state_and_reports_intent(self):
        tray, seen = self._tray(enabled=False)
        tray._on_toggle_autostart()
        assert tray.start_with_windows is True
        assert seen == [True]

        tray._on_toggle_autostart()
        assert tray.start_with_windows is False
        assert seen == [True, False]

    def test_app_can_correct_a_failed_toggle(self):
        tray, seen = self._tray(enabled=False)
        tray._on_toggle_autostart()
        tray.set_autostart_state(False)
        assert tray.start_with_windows is False
        assert seen == [True]

    def test_callback_failure_does_not_crash_tray(self):
        def _boom(_enabled):
            raise RuntimeError("nope")

        tray = SystemTray(on_toggle_autostart=_boom, start_with_windows=False)
        tray._on_toggle_autostart()
        assert tray.start_with_windows is True
