"""Tests for JARVIS wake-word detection ("hi jarvis").

Covers:
  - Wake-word resolution and configuration parsing
  - Engine state machine, listener lifecycle, ducking and cooldown
  - Detection fan-out to multiple listeners
  - HTTP endpoints and SSE broadcast wiring
  - Desktop-shell reaction to a detection

No test opens a real microphone or loads the ONNX model: the model, the audio
device and the clock are all injected or patched.
"""

from __future__ import annotations

import threading
from unittest.mock import MagicMock, patch

import pytest

from ultron.config import Config, ConfigError, WakeWordConfig, load_config
from ultron.tools.wake_word import (
    DEFAULT_WAKE_WORD,
    FRAME_SIZE,
    WAKE_WORD_MODELS,
    DisableWakeWord,
    EnableWakeWord,
    GetWakeWordState,
    WakeWordEngine,
    WakeWordState,
    resolve_model_name,
)


def _model(scores: list[float]):
    """A stand-in openWakeWord model returning the given scores in sequence."""
    model = MagicMock()
    pending = list(scores)

    def _predict(_samples):
        score = pending.pop(0) if pending else 0.0
        return {"hey_jarvis_v0.1": score}

    model.predict.side_effect = _predict
    model.models = {"hey_jarvis_v0.1": object()}
    return model


def _engine(**kwargs) -> WakeWordEngine:
    """An engine whose model, stream and thread are all controllable."""
    engine = WakeWordEngine(**kwargs)
    engine._model = _model(kwargs.pop("scores", []) or [])
    return engine


def _stub_stream(engine: WakeWordEngine, once: bool = False) -> MagicMock:
    """Point `_open_stream` at a fake microphone returning 80 ms of silence.

    With `once=True` the first read ends the listener loop, so a single
    inference step is exercised without a real-time wait.
    """
    stream = MagicMock()
    frame = b"\x00\x00" * FRAME_SIZE

    def _read(*_args, **_kwargs):
        if once:
            engine._stop_event.set()
        return frame

    stream.read.side_effect = _read
    engine._open_stream = lambda: setattr(engine, "_stream", stream)
    return stream


# ═══════════════════════════════════════════════════════════════════
# Phrase → model resolution
# ═══════════════════════════════════════════════════════════════════


class TestResolveModelName:
    @pytest.mark.parametrize("phrase", ["hi jarvis", "Hi Jarvis", "  HI   JARVIS  "])
    def test_resolves_default_phrase(self, phrase):
        assert resolve_model_name(phrase) == "hey_jarvis_v0.1"

    def test_resolves_alternates(self):
        assert resolve_model_name("hey jarvis") == "hey_jarvis_v0.1"
        assert resolve_model_name("jarvis") == "hey_jarvis_v0.1"

    @pytest.mark.parametrize("phrase", ["hi ultron", "computer", "", "hey computer"])
    def test_unknown_phrase_returns_none(self, phrase):
        """An unknown phrase must not silently fall back to a different model."""
        assert resolve_model_name(phrase) is None

    def test_every_supported_phrase_is_normalised(self):
        for phrase in WAKE_WORD_MODELS:
            assert resolve_model_name(phrase) == WAKE_WORD_MODELS[phrase]

    def test_default_phrase_is_supported(self):
        assert resolve_model_name(DEFAULT_WAKE_WORD) is not None


# ═══════════════════════════════════════════════════════════════════
# Configuration
# ═══════════════════════════════════════════════════════════════════


class TestWakeWordConfig:
    # load_config() validates the provider, so every fixture needs a key.
    _KEY = "GEMINI_API_KEY=test-key\n"

    def test_defaults_are_off(self):
        assert WakeWordConfig().enabled is False
        assert WakeWordConfig().autostart is False
        assert WakeWordConfig().phrase == "hi jarvis"

    def test_flat_properties(self):
        config = Config(wake_word=WakeWordConfig(enabled=True, autostart=True))
        assert config.wake_word_enabled is True
        assert config.wake_word_autostart is True

    def test_parsed_from_env(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text(
            self._KEY + "WAKE_WORD_ENABLED=true\n"
            "WAKE_WORD=hi jarvis\n"
            "WAKE_WORD_AUTOSTART=true\n"
            "WAKE_WORD_THRESHOLD=0.35\n"
            "WAKE_WORD_COOLDOWN=4.5\n"
            "WAKE_WORD_DEVICE_INDEX=6\n",
            encoding="utf-8",
        )
        cfg = load_config(env_file=env).wake_word
        assert cfg.enabled is True
        assert cfg.autostart is True
        assert cfg.phrase == "hi jarvis"
        assert cfg.threshold == pytest.approx(0.35)
        assert cfg.cooldown == pytest.approx(4.5)
        assert cfg.device_index == 6

    def test_blank_device_index_is_none(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text(self._KEY + "WAKE_WORD_DEVICE_INDEX=\n", encoding="utf-8")
        assert load_config(env_file=env).wake_word.device_index is None

    def test_real_environment_wins_over_env_file(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text(self._KEY + "WAKE_WORD_THRESHOLD=0.1\n", encoding="utf-8")
        cfg = load_config(
            env_file=env, environ={"GEMINI_API_KEY": "test", "WAKE_WORD_THRESHOLD": "0.9"}
        ).wake_word
        assert cfg.threshold == pytest.approx(0.9)

    def test_invalid_threshold_raises(self, tmp_path):
        env = tmp_path / ".env"
        env.write_text(self._KEY + "WAKE_WORD_THRESHOLD=not-a-number\n", encoding="utf-8")
        with pytest.raises(ConfigError):
            load_config(env_file=env)


# ═══════════════════════════════════════════════════════════════════
# Engine state machine
# ═══════════════════════════════════════════════════════════════════


class TestWakeWordState:
    def test_starts_disabled(self):
        assert WakeWordEngine().state is WakeWordState.DISABLED
        assert WakeWordEngine().is_running is False

    def test_rejects_unsupported_phrase(self):
        engine = WakeWordEngine(wake_word="hi ultron")
        assert engine.start() is False
        assert engine.state is WakeWordState.ERROR
        assert "Unsupported wake word" in engine.last_error
        assert "hi jarvis" in engine.last_error

    def test_reports_model_load_failure(self):
        engine = WakeWordEngine()
        with patch.object(WakeWordEngine, "_build_model", side_effect=RuntimeError("no model")):
            assert engine.start() is False
        assert engine.state is WakeWordState.ERROR
        assert "no model" in engine.last_error

    def test_status_is_serialisable(self):
        status = WakeWordEngine().status()
        assert status["state"] == "disabled"
        assert status["wake_word"] == "hi jarvis"
        assert status["running"] is False

    def test_start_is_idempotent(self):
        engine = WakeWordEngine()
        with (
            patch.object(WakeWordEngine, "_build_model", return_value=_model([])),
            patch.object(WakeWordEngine, "_run"),
        ):
            assert engine.start() is True
            assert engine.start() is True
            engine.stop()

    def test_stop_returns_to_disabled(self):
        engine = WakeWordEngine()
        with (
            patch.object(WakeWordEngine, "_build_model", return_value=_model([])),
            patch.object(WakeWordEngine, "_run"),
        ):
            engine.start()
            engine.stop()
        assert engine.state is WakeWordState.DISABLED

    def test_mic_failure_sets_error(self):
        engine = WakeWordEngine()
        with (
            patch.object(WakeWordEngine, "_build_model", return_value=_model([])),
            patch.object(WakeWordEngine, "_open_stream", side_effect=OSError("no mic")),
        ):
            engine.start()
            engine._thread.join(timeout=5)
        assert engine.state is WakeWordState.ERROR
        assert "no mic" in engine.last_error

    def test_run_enters_listening(self):
        engine = WakeWordEngine()
        engine._model = _model([])
        _stub_stream(engine)
        with patch.object(WakeWordEngine, "_build_model", return_value=engine._model):
            engine.start()
            for _ in range(100):
                if engine.state is WakeWordState.LISTENING:
                    break
                threading.Event().wait(0.02)
            assert engine.state is WakeWordState.LISTENING
            engine.stop()


# ═══════════════════════════════════════════════════════════════════
# Detection
# ═══════════════════════════════════════════════════════════════════


class TestDetection:
    def _frame(self) -> bytes:
        return b"\x00\x00" * FRAME_SIZE

    def test_below_threshold_is_ignored(self):
        engine = WakeWordEngine()
        engine._model = _model([0.2])
        fired = []
        engine.add_detection_listener(lambda p, s: fired.append(p))
        engine._score("hey_jarvis_v0.1", self._frame())
        assert fired == []

    def test_above_threshold_fires(self):
        engine = WakeWordEngine()
        engine._model = _model([0.9])
        fired = []
        engine.add_detection_listener(lambda p, s: fired.append((p, s)))
        engine._score("hey_jarvis_v0.1", self._frame())
        assert fired == [("hi jarvis", pytest.approx(0.9))]

    def test_exact_threshold_fires(self):
        engine = WakeWordEngine(threshold=0.5)
        engine._model = _model([0.5])
        fired = []
        engine.add_detection_listener(lambda p, s: fired.append(p))
        engine._score("hey_jarvis_v0.1", self._frame())
        assert fired == ["hi jarvis"]

    def test_cooldown_suppresses_immediate_repeat(self):
        engine = WakeWordEngine(cooldown=5.0)
        engine._model = _model([0.9, 0.9, 0.9])
        fired = []
        engine.add_detection_listener(lambda p, s: fired.append(p))
        for _ in range(3):
            engine._score("hey_jarvis_v0.1", self._frame())
        assert fired == ["hi jarvis"]

    def test_cooldown_expiry_allows_new_detection(self):
        engine = WakeWordEngine(cooldown=0.0)
        engine._model = _model([0.9, 0.9])
        fired = []
        engine.add_detection_listener(lambda p, s: fired.append(p))
        engine._score("hey_jarvis_v0.1", self._frame())
        engine._score("hey_jarvis_v0.1", self._frame())
        assert len(fired) == 2

    def test_detected_state_is_transient_while_running(self):
        """A running listener returns to LISTENING so the UI stays live."""
        engine = WakeWordEngine()
        engine._model = _model([0.9])
        engine._state = WakeWordState.LISTENING
        states = []
        engine.add_state_listener(states.append)
        engine._score("hey_jarvis_v0.1", self._frame())
        assert states == [WakeWordState.DETECTED, WakeWordState.LISTENING]

    def test_detected_state_holds_when_not_running(self):
        engine = WakeWordEngine()
        engine._model = _model([0.9])
        states = []
        engine.add_state_listener(states.append)
        engine._score("hey_jarvis_v0.1", self._frame())
        assert states == [WakeWordState.DETECTED]

    def test_multiple_listeners_all_fire(self):
        """The SSE broadcaster and the desktop shell both subscribe."""
        engine = WakeWordEngine()
        engine._model = _model([0.9])
        first, second = [], []
        engine.add_detection_listener(lambda p, s: first.append(p))
        engine.add_detection_listener(lambda p, s: second.append(p))
        engine._score("hey_jarvis_v0.1", self._frame())
        assert first == ["hi jarvis"]
        assert second == ["hi jarvis"]

    def test_removing_a_listener_stops_it(self):
        engine = WakeWordEngine()
        engine._model = _model([0.9, 0.9])
        fired = []

        def _listener(phrase, score):
            fired.append(phrase)

        engine.add_detection_listener(_listener)
        engine._score("hey_jarvis_v0.1", self._frame())
        engine.remove_detection_listener(_listener)
        engine._score("hey_jarvis_v0.1", self._frame())
        assert fired == ["hi jarvis"]

    def test_listener_exception_does_not_break_others(self):
        engine = WakeWordEngine()
        engine._model = _model([0.9])
        fired = []
        engine.add_detection_listener(lambda p, s: (_ for _ in ()).throw(RuntimeError("boom")))
        engine.add_detection_listener(lambda p, s: fired.append(p))
        engine._score("hey_jarvis_v0.1", self._frame())
        assert fired == ["hi jarvis"]

    def test_score_listener_receives_every_inference(self):
        engine = WakeWordEngine()
        engine._model = _model([0.1, 0.2, 0.3])
        scores = []
        engine.add_score_listener(scores.append)
        for _ in range(3):
            engine._score("hey_jarvis_v0.1", self._frame())
        assert scores == pytest.approx([0.1, 0.2, 0.3])

    def test_score_listener_exception_is_contained(self):
        engine = WakeWordEngine()
        engine._model = _model([0.1])
        seen = []
        engine.add_score_listener(lambda s: (_ for _ in ()).throw(RuntimeError("boom")))
        engine.add_score_listener(seen.append)
        engine._score("hey_jarvis_v0.1", self._frame())
        assert seen == pytest.approx([0.1])

    def test_removed_score_listener_stops_receiving(self):
        engine = WakeWordEngine()
        engine._model = _model([0.1, 0.2])
        scores = []

        def _listener(score):
            scores.append(score)

        engine.add_score_listener(_listener)
        engine._score("hey_jarvis_v0.1", self._frame())
        engine.remove_score_listener(_listener)
        engine._score("hey_jarvis_v0.1", self._frame())
        assert scores == pytest.approx([0.1])

    def test_duplicate_listener_registered_once(self):
        engine = WakeWordEngine()
        engine._model = _model([0.9])
        fired = []

        def _listener(phrase, score):
            fired.append(phrase)

        engine.add_detection_listener(_listener)
        engine.add_detection_listener(_listener)
        engine._score("hey_jarvis_v0.1", self._frame())
        assert fired == ["hi jarvis"]

    def test_state_listener_exception_is_contained(self):
        engine = WakeWordEngine()
        engine._model = _model([0.9])
        fired = []
        engine.add_state_listener(lambda s: (_ for _ in ()).throw(RuntimeError("boom")))
        engine.add_detection_listener(lambda p, s: fired.append(p))
        engine._score("hey_jarvis_v0.1", self._frame())
        assert fired == ["hi jarvis"]


# ═══════════════════════════════════════════════════════════════════
# Ducking
# ═══════════════════════════════════════════════════════════════════


class TestDucking:
    @pytest.mark.parametrize("state", ["speaking", "listening", "processing"])
    def test_ducked_while_voice_engine_busy(self, state):
        from ultron.tools.voice import VoiceState, get_voice_engine

        engine = get_voice_engine()
        old = engine._state
        engine._state = VoiceState(state)
        try:
            from ultron.tools.wake_word import _voice_busy

            assert _voice_busy() is True
        finally:
            engine._state = old

    @pytest.mark.parametrize("state", ["idle", "error"])
    def test_not_ducked_while_voice_engine_idle(self, state):
        from ultron.tools.voice import VoiceState, get_voice_engine

        engine = get_voice_engine()
        old = engine._state
        engine._state = VoiceState(state)
        try:
            from ultron.tools.wake_word import _voice_busy

            assert _voice_busy() is False
        finally:
            engine._state = old

    def test_run_skips_inference_while_ducked(self):
        """Frames are still drained so the OS buffer cannot overflow."""
        wake = WakeWordEngine()
        wake._model = _model([0.9])
        fired = []
        wake.add_detection_listener(lambda p, s: fired.append(p))
        stream = _stub_stream(wake, once=True)

        with patch("ultron.tools.wake_word._voice_busy", return_value=True):
            wake._run("hey_jarvis_v0.1")
        stream.read.assert_called_once()
        wake._model.predict.assert_not_called()
        assert fired == []

    def test_run_scores_frame_when_not_ducked(self):
        wake = WakeWordEngine()
        wake._model = _model([0.9])
        fired = []
        wake.add_detection_listener(lambda p, s: fired.append(p))
        stream = _stub_stream(wake, once=True)

        with patch("ultron.tools.wake_word._voice_busy", return_value=False):
            wake._run("hey_jarvis_v0.1")
        stream.read.assert_called_once()
        assert fired == ["hi jarvis"]


# ═══════════════════════════════════════════════════════════════════
# Tools
# ═══════════════════════════════════════════════════════════════════


class TestWakeWordTools:
    def test_declared_for_catalog(self):
        from ultron.risk import RiskLevel

        assert EnableWakeWord.risk is RiskLevel.LOW
        assert DisableWakeWord.risk is RiskLevel.LOW
        assert GetWakeWordState.risk is RiskLevel.READ
        assert GetWakeWordState.mutates is False

    def test_enable_starts_engine(self):
        engine = WakeWordEngine()
        # `start()` loads the openWakeWord ONNX model on the calling thread, so
        # this test must inject one: without the package installed the load
        # fails by design and the tool correctly reports `listening: False`.
        # The model is stubbed here rather than skipped so the tool's wiring is
        # still exercised on every machine.
        with (
            patch.object(engine, "_build_model", return_value=_model([])),
            patch("ultron.tools.wake_word.get_wake_word_engine", return_value=engine),
        ):
            result = EnableWakeWord().run()
            try:
                assert result["listening"] is True
                assert result["wake_word"] == "hi jarvis"
            finally:
                engine.stop()

    def test_enable_reports_failure(self):
        engine = WakeWordEngine(wake_word="hi ultron")
        with patch("ultron.tools.wake_word.get_wake_word_engine", return_value=engine):
            result = EnableWakeWord().run()
        assert result["listening"] is False
        assert "Unsupported" in result["error"]

    def test_disable_stops_engine(self):
        engine = WakeWordEngine()
        stopped = []
        engine.stop = lambda: stopped.append(True)
        with patch("ultron.tools.wake_word.get_wake_word_engine", return_value=engine):
            result = DisableWakeWord().run()
        assert result["listening"] is False
        assert stopped == [True]

    def test_state_reports_snapshot(self):
        engine = WakeWordEngine()
        with patch("ultron.tools.wake_word.get_wake_word_engine", return_value=engine):
            result = GetWakeWordState().run()
        assert result["state"] == "disabled"
        assert result["wake_word"] == "hi jarvis"

    def test_tools_are_discovered(self):
        from ultron.tools.catalog import discover_tools

        names = {t.name for t in discover_tools()}
        assert {"enable_wake_word", "disable_wake_word", "get_wake_word_state"} <= names


# ═══════════════════════════════════════════════════════════════════
# Singleton
# ═══════════════════════════════════════════════════════════════════


class TestSingleton:
    def test_engine_is_reused(self):
        import ultron.tools.wake_word as mod

        old = mod._wake_word_engine
        mod._wake_word_engine = None
        try:
            assert mod.get_wake_word_engine() is mod.get_wake_word_engine()
        finally:
            mod._wake_word_engine = old

    def test_singleton_uses_configured_phrase(self):
        import ultron.tools.wake_word as mod

        old = mod._wake_word_engine
        mod._wake_word_engine = None
        try:
            with patch(
                "ultron.config.load_config",
                return_value=Config(
                    wake_word=WakeWordConfig(phrase="hey jarvis", threshold=0.25, cooldown=9.0)
                ),
            ):
                engine = mod.get_wake_word_engine()
            assert engine.wake_word == "hey jarvis"
            assert engine.threshold == pytest.approx(0.25)
            assert engine._cooldown == pytest.approx(9.0)
        finally:
            mod._wake_word_engine = old


# ═══════════════════════════════════════════════════════════════════
# HTTP endpoints
# ═══════════════════════════════════════════════════════════════════


def _start_server():
    import time

    from ultron.web import JarvisAPI

    server = JarvisAPI(host="127.0.0.1", port=0)
    server._start_time = time.time()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.1)
    return server


def _AUTH(server) -> dict[str, str]:
    return {"Authorization": f"Bearer {server.auth_token}"}


def _port(server) -> int:
    return server.server_address[1]


@pytest.fixture
def fake_engine():
    """Replace the process-wide wake-word engine for the duration of a test."""
    import ultron.tools.wake_word as mod

    old = mod._wake_word_engine
    engine = WakeWordEngine()
    mod._wake_word_engine = engine
    try:
        yield engine
    finally:
        mod._wake_word_engine = old


class TestWakeWordHTTPEndpoints:
    def test_get_state_endpoint(self, fake_engine):
        import httpx

        server = _start_server()
        try:
            r = httpx.get(f"http://127.0.0.1:{_port(server)}/api/voice/wake", headers=_AUTH(server))
            assert r.status_code == 200
            data = r.json()
            assert data["state"] == "disabled"
            assert data["wake_word"] == "hi jarvis"
            assert data["running"] is False
        finally:
            server.shutdown()

    def test_start_endpoint_starts_listener(self, fake_engine):
        import httpx

        server = _start_server()
        try:
            with patch.object(WakeWordEngine, "_build_model", return_value=_model([])):
                r = httpx.post(f"http://127.0.0.1:{_port(server)}/api/voice/wake/start", headers=_AUTH(server))
            assert r.status_code == 200
            assert r.json()["running"] is True
        finally:
            fake_engine.stop()
            server.shutdown()

    def test_start_endpoint_reports_failure(self, fake_engine):
        import httpx

        fake_engine._wake_word = "hi ultron"
        server = _start_server()
        try:
            r = httpx.post(f"http://127.0.0.1:{_port(server)}/api/voice/wake/start", headers=_AUTH(server))
            assert r.status_code == 500
            assert "Unsupported" in r.json()["error"]
        finally:
            server.shutdown()

    def test_stop_endpoint(self, fake_engine):
        import httpx

        server = _start_server()
        try:
            r = httpx.post(f"http://127.0.0.1:{_port(server)}/api/voice/wake/stop", headers=_AUTH(server))
            assert r.status_code == 200
            assert r.json()["running"] is False
        finally:
            server.shutdown()


class TestWakeWordBroadcastWiring:
    def test_start_wires_sse_listeners(self, fake_engine):
        from ultron.web import JarvisAPI

        server = JarvisAPI(host="127.0.0.1", port=0)
        server._wire_wake_word_broadcast()
        assert len(fake_engine._on_detects) == 1
        assert len(fake_engine._on_state_changes) == 1

    def test_wiring_is_not_repeated(self, fake_engine):
        """A second call must not double-broadcast every detection."""
        from ultron.web import JarvisAPI

        server = JarvisAPI(host="127.0.0.1", port=0)
        server._wire_wake_word_broadcast()
        server._wire_wake_word_broadcast()
        assert len(fake_engine._on_detects) == 1

    def test_detection_broadcasts_event(self, fake_engine):
        from ultron.web import JarvisAPI

        server = JarvisAPI(host="127.0.0.1", port=0)
        server._event_broadcaster = MagicMock()
        server._wire_wake_word_broadcast()

        fake_engine._fire_detected("hi jarvis", 0.87)
        names = [c.args[0] for c in server._event_broadcaster.broadcast.call_args_list]
        assert "wake_word_detected" in names

    def test_state_change_broadcasts_event(self, fake_engine):
        from ultron.web import JarvisAPI

        server = JarvisAPI(host="127.0.0.1", port=0)
        server._event_broadcaster = MagicMock()
        server._wire_wake_word_broadcast()

        fake_engine._set_state(WakeWordState.LISTENING)
        calls = server._event_broadcaster.broadcast.call_args_list
        assert calls[-1].args[0] == "wake_word"
        assert calls[-1].args[1]["state"] == "listening"
        assert calls[-1].args[1]["wake_word"] == "hi jarvis"


# ═══════════════════════════════════════════════════════════════════
# Desktop shell reaction
# ═══════════════════════════════════════════════════════════════════


class TestDesktopWakeReaction:
    def _app(self):
        import argparse

        from desktop.main import JarvisDesktop

        args = argparse.Namespace(
            port=0,
            host=None,
            no_tray=True,
            no_window=True,
            no_browser=False,
            browser=False,
            webview_backend="auto",
            start_minimized=True,
            autostart=False,
            no_autostart=False,
            autostart_status=False,
            no_wake_word=False,
            debug=False,
        )
        return JarvisDesktop(args)

    def test_detection_raises_the_window(self):
        app = self._app()
        shown = []
        app._show_ui = lambda: shown.append(True)
        app._on_wake_detected("hi jarvis", 0.91)
        assert shown == [True]

    def test_wiring_registers_the_desktop_listener(self, fake_engine):
        app = self._app()
        app._wire_wake_word()
        assert app._on_wake_detected in fake_engine._on_detects

    def test_autostart_respects_disabled_config(self, fake_engine):
        app = self._app()
        started = []
        fake_engine.start = lambda: started.append(True) or True
        with patch("ultron.config.load_config", return_value=Config()):
            app._autostart_wake_word()
        assert started == []

    def test_autostart_respects_no_wake_word_flag(self, fake_engine):
        app = self._app()
        app.args.no_wake_word = True
        started = []
        fake_engine.start = lambda: started.append(True) or True
        with patch(
            "ultron.config.load_config",
            return_value=Config(wake_word=WakeWordConfig(autostart=True)),
        ):
            app._autostart_wake_word()
        assert started == []

    def test_autostart_starts_when_configured(self, fake_engine):
        app = self._app()
        started = []
        fake_engine.start = lambda: started.append(True) or True
        with patch(
            "ultron.config.load_config",
            return_value=Config(wake_word=WakeWordConfig(autostart=True)),
        ):
            app._autostart_wake_word()
        assert started == [True]

    def test_autostart_failure_does_not_raise(self, fake_engine):
        app = self._app()
        fake_engine.start = lambda: False
        with patch(
            "ultron.config.load_config",
            return_value=Config(wake_word=WakeWordConfig(autostart=True)),
        ):
            app._autostart_wake_word()  # must not raise
