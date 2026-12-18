"""Always-on wake-word detection for JARVIS ("hi jarvis").

This is the gate that was missing: `VoiceEngine.listen()` only ever ran when
the user clicked the mic or pressed `V`, so the assistant could not be reached
by voice. This module adds a background listener that runs the openWakeWord
`hey_jarvis` model over the microphone continuously and fires a callback when
the phrase is heard. Speech recognition itself still runs through
`VoiceEngine`, so a wake never competes with an in-flight turn or with TTS.

Design notes:
  - openWakeWord and pyaudio are imported lazily. This module is discovered by
    `ultron.tools.catalog`, so importing it must never fail on a machine where
    the optional audio extras are absent; the failure surfaces as ERROR state
    with an actionable message instead of an ImportError at discovery time.
  - Detection is ducked while the voice engine is busy (speaking, listening or
    processing). Without this, JARVIS hears its own TTS output and wakes itself.
  - A post-detection cooldown stops the tail of the same utterance, and the
    user's command, from re-triggering the listener.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from enum import StrEnum
from typing import Any

from ultron.risk import RiskLevel
from ultron.tools.base import Tool

logger = logging.getLogger("ultron.tools.wake_word")

#: Audio format openWakeWord expects. 16 kHz mono int16 is fixed by the model.
SAMPLE_RATE = 16000
CHANNELS = 1
#: 80 ms per inference step, the frame size openWakeWord was trained on.
FRAME_SIZE = 1280

#: Phrases the user may configure, mapped to an openWakeWord model name.
WAKE_WORD_MODELS: dict[str, str] = {
    "hi jarvis": "hey_jarvis_v0.1",
    "hey jarvis": "hey_jarvis_v0.1",
    "jarvis": "hey_jarvis_v0.1",
}

DEFAULT_WAKE_WORD = "hi jarvis"
DEFAULT_THRESHOLD = 0.5
DEFAULT_COOLDOWN = 2.0


class WakeWordState(StrEnum):
    DISABLED = "disabled"
    STARTING = "starting"
    LISTENING = "listening"
    DETECTED = "detected"
    ERROR = "error"


def resolve_model_name(phrase: str) -> str | None:
    """Map a configured wake phrase to an openWakeWord model name.

    Unknown phrases return None rather than guessing: silently substituting a
    different model would make the assistant wake on the wrong words.
    """
    return WAKE_WORD_MODELS.get(" ".join(phrase.lower().split()))


class WakeWordEngine:
    """Background wake-word listener.

    Call `start()` to spawn the listener thread, `stop()` to tear it down. A
    detection invokes the callback registered with `set_callback`.
    """

    def __init__(
        self,
        wake_word: str = DEFAULT_WAKE_WORD,
        threshold: float = DEFAULT_THRESHOLD,
        cooldown: float = DEFAULT_COOLDOWN,
        device_index: int | None = None,
    ) -> None:
        self._state = WakeWordState.DISABLED
        self._wake_word = wake_word
        self._threshold = threshold
        self._cooldown = cooldown
        self._device_index = device_index
        self._error: str = ""

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._stream: Any = None
        self._pa: Any = None
        self._model: Any = None

        self._on_detects: list[Callable[[str, float], None]] = []
        self._on_state_changes: list[Callable[[WakeWordState], None]] = []
        self._on_scores: list[Callable[[float], None]] = []
        self._last_detected_at: float = 0.0

    # ── introspection ────────────────────────────────────────

    @property
    def state(self) -> WakeWordState:
        return self._state

    @property
    def wake_word(self) -> str:
        return self._wake_word

    @property
    def threshold(self) -> float:
        return self._threshold

    @property
    def is_running(self) -> bool:
        return self._state in (WakeWordState.STARTING, WakeWordState.LISTENING)

    @property
    def last_error(self) -> str:
        return self._error

    def status(self) -> dict[str, Any]:
        """Serializable snapshot for the API and the tray."""
        return {
            "state": self._state.value,
            "wake_word": self._wake_word,
            "threshold": self._threshold,
            "running": self.is_running,
            "error": self._error,
        }

    def add_detection_listener(self, callback: Callable[[str, float], None]) -> None:
        """Register a detection listener.

        Listeners are additive rather than single-slot: the SSE broadcaster and
        the desktop shell both need the same detection, and a single callback
        would mean whichever registered last silently disables the other.
        """
        if callback not in self._on_detects:
            self._on_detects.append(callback)

    def remove_detection_listener(self, callback: Callable[[str, float], None]) -> None:
        if callback in self._on_detects:
            self._on_detects.remove(callback)

    def add_state_listener(self, callback: Callable[[WakeWordState], None]) -> None:
        if callback not in self._on_state_changes:
            self._on_state_changes.append(callback)

    def remove_state_listener(self, callback: Callable[[WakeWordState], None]) -> None:
        if callback in self._on_state_changes:
            self._on_state_changes.remove(callback)

    def add_score_listener(self, callback: Callable[[float], None]) -> None:
        """Register a per-inference score listener.

        Used by the wake-word self-test to render a live sensitivity meter.
        Scores are only dispatched when a listener is attached, so the hot
        inference path stays allocation-free in normal operation.
        """
        if callback not in self._on_scores:
            self._on_scores.append(callback)

    def remove_score_listener(self, callback: Callable[[float], None]) -> None:
        if callback in self._on_scores:
            self._on_scores.remove(callback)

    # ── state ────────────────────────────────────────────────

    def _set_state(self, state: WakeWordState, error: str = "") -> None:
        with self._lock:
            self._state = state
            self._error = error
        logger.debug("Wake word state: %s%s", state, f" ({error})" if error else "")
        for listener in list(self._on_state_changes):
            try:
                listener(state)
            except Exception:
                logger.debug("Wake word state listener failed", exc_info=True)

    def _fire_detected(self, phrase: str, score: float) -> None:
        for listener in list(self._on_detects):
            try:
                listener(phrase, score)
            except Exception:
                logger.error("Wake-word listener failed", exc_info=True)

    # ── lifecycle ────────────────────────────────────────────

    def start(self) -> bool:
        """Start listening. Returns True if the listener thread is running.

        Model construction happens on the calling thread so a bad configuration
        is reported synchronously, but the (potentially slow) first inference
        and the microphone open both happen on the listener thread.
        """
        with self._lock:
            if self.is_running:
                logger.debug("Wake word listener already running")
                return True
            self._stop_event.clear()

        model_name = resolve_model_name(self._wake_word)
        if model_name is None:
            supported = ", ".join(sorted(WAKE_WORD_MODELS))
            self._set_state(
                WakeWordState.ERROR,
                f"Unsupported wake word {self._wake_word!r}. Supported: {supported}",
            )
            return False

        try:
            self._model = self._build_model(model_name)
        except Exception as exc:
            self._set_state(WakeWordState.ERROR, f"Could not load the wake-word model: {exc}")
            return False

        self._set_state(WakeWordState.STARTING)
        self._thread = threading.Thread(
            target=self._run, args=(model_name,), daemon=True, name="jarvis-wake-word"
        )
        self._thread.start()
        return True

    def stop(self) -> None:
        """Stop listening and release the microphone."""
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            # The read loop exits within one frame (~80 ms).
            thread.join(timeout=3.0)
        self._thread = None
        self._close_stream()
        self._set_state(WakeWordState.DISABLED)

    def _build_model(self, model_name: str) -> Any:
        """Construct the openWakeWord model, downloading weights if needed."""
        from openwakeword.model import Model

        if not _models_present(model_name):
            logger.info("Downloading openWakeWord models (one-time, needs network)")
            from openwakeword.utils import download_models

            download_models([model_name])

        model = Model(wakeword_models=[model_name], inference_framework="onnx")
        if model_name not in model.models:
            raise RuntimeError(f"openWakeWord did not load the model {model_name!r}")
        return model

    # ── audio plumbing ───────────────────────────────────────

    def _open_stream(self) -> None:
        import pyaudio

        self._pa = pyaudio.PyAudio()
        self._stream = self._pa.open(
            format=pyaudio.paInt16,
            channels=CHANNELS,
            rate=SAMPLE_RATE,
            input=True,
            frames_per_buffer=FRAME_SIZE,
            input_device_index=self._device_index,
        )

    def _close_stream(self) -> None:
        stream, pa = self._stream, self._pa
        self._stream = None
        self._pa = None
        for closeable in (stream, pa):
            if closeable is None:
                continue
            try:
                closeable.close() if hasattr(closeable, "close") else closeable.terminate()
            except Exception:
                logger.debug("Error closing wake-word audio handle", exc_info=True)

    def _run(self, model_name: str) -> None:
        try:
            self._open_stream()
        except Exception as exc:
            self._set_state(WakeWordState.ERROR, f"Could not open the microphone: {exc}")
            return

        self._set_state(WakeWordState.LISTENING)
        logger.info("Listening for wake word %r", self._wake_word)

        try:
            while not self._stop_event.is_set():
                # Frames are always drained so the OS buffer cannot overflow, but
                # inference is skipped while the voice engine is busy.
                frame = self._stream.read(FRAME_SIZE, exception_on_overflow=False)
                if _voice_busy():
                    continue
                self._score(model_name, frame)
        except Exception as exc:
            if not self._stop_event.is_set():
                self._set_state(WakeWordState.ERROR, f"Wake-word listener failed: {exc}")
                logger.error("Wake-word listener crashed", exc_info=True)
        finally:
            self._close_stream()
            logger.info("Wake-word listener stopped")

    def _score(self, model_name: str, frame: Any) -> None:
        """Run one inference step and fire the callback on a hit."""
        import numpy as np

        samples = np.frombuffer(frame, dtype=np.int16)
        prediction = self._model.predict(samples)
        score = float(prediction.get(model_name, 0.0))
        if self._on_scores:
            for listener in list(self._on_scores):
                try:
                    listener(score)
                except Exception:
                    logger.debug("Wake-word score listener failed", exc_info=True)
        if score < self._threshold:
            return
        if time.monotonic() - self._last_detected_at < self._cooldown:
            return

        self._last_detected_at = time.monotonic()
        logger.info("Wake word %r detected (score %.2f)", self._wake_word, score)
        # Capture liveness before DETECTED: `is_running` is false in that state,
        # so checking it afterwards would never restore LISTENING.
        was_running = self.is_running
        self._set_state(WakeWordState.DETECTED)
        self._fire_detected(self._wake_word, score)
        # DETECTED is transient: fall back to LISTENING once listeners have run.
        if was_running:
            self._set_state(WakeWordState.LISTENING)


def _models_present(model_name: str) -> bool:
    """Whether the wake-word model weights are already on disk."""
    import pathlib

    import openwakeword

    models_dir = pathlib.Path(openwakeword.__file__).parent / "resources" / "models"
    return (models_dir / f"{model_name}.onnx").exists()


def _voice_busy() -> bool:
    """True while the voice engine is mid-turn, so we do not wake on our own audio."""
    try:
        from ultron.tools.voice import VoiceEngine, VoiceState, get_voice_engine

        engine = get_voice_engine()
        if not isinstance(engine, VoiceEngine):  # pragma: no cover - defensive
            return False
        return engine.state in (
            VoiceState.SPEAKING,
            VoiceState.LISTENING,
            VoiceState.PROCESSING,
        )
    except Exception:
        return False


# Global wake-word engine instance
_wake_word_engine: WakeWordEngine | None = None


def get_wake_word_engine() -> WakeWordEngine:
    """Process-wide wake-word engine, created on first use."""
    global _wake_word_engine
    if _wake_word_engine is None:
        from ultron.config import load_config

        config = load_config().wake_word
        _wake_word_engine = WakeWordEngine(
            wake_word=config.phrase,
            threshold=config.threshold,
            cooldown=config.cooldown,
            device_index=config.device_index,
        )
    return _wake_word_engine


class EnableWakeWord(Tool):
    """Start always-on wake-word listening."""

    name = "enable_wake_word"
    keywords = (
        "wake word",
        "wake up listening",
        "listen for my name",
        "always listen",
        "enable wake word",
    )
    risk = RiskLevel.LOW
    description = (
        "Start always-on listening for the wake word (default 'hi jarvis'). "
        "Once the wake word is heard, the microphone opens and a voice command "
        "is captured automatically."
    )
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
    }
    output_schema = {
        "type": "object",
        "properties": {
            "listening": {"type": "boolean"},
            "wake_word": {"type": "string"},
            "error": {"type": "string"},
        },
    }
    mutates = True

    def run(self, **_: Any) -> dict[str, Any]:
        engine = get_wake_word_engine()
        started = engine.start()
        result: dict[str, Any] = {
            "listening": engine.is_running,
            "wake_word": engine.wake_word,
        }
        if not started:
            result["error"] = engine.last_error or "Could not start the wake-word listener"
        return result


class DisableWakeWord(Tool):
    """Stop always-on wake-word listening."""

    name = "disable_wake_word"
    keywords = (
        "stop listening",
        "disable wake word",
        "stop wake word",
        "go to sleep",
    )
    risk = RiskLevel.LOW
    description = "Stop always-on wake-word listening and release the microphone."
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
    }
    output_schema = {
        "type": "object",
        "properties": {
            "listening": {"type": "boolean"},
        },
    }
    mutates = True

    def run(self, **_: Any) -> dict[str, Any]:
        engine = get_wake_word_engine()
        engine.stop()
        return {"listening": False}


class GetWakeWordState(Tool):
    """Report wake-word listener state."""

    name = "get_wake_word_state"
    keywords = (
        "wake word status",
        "are you listening",
        "wake word state",
    )
    risk = RiskLevel.READ
    description = (
        "Get the current state of the always-on wake-word listener "
        "(disabled, starting, listening or error) and the phrase it listens for."
    )
    parameters = {
        "type": "object",
        "properties": {},
        "required": [],
    }
    output_schema = {
        "type": "object",
        "properties": {
            "state": {"type": "string"},
            "wake_word": {"type": "string"},
            "running": {"type": "boolean"},
            "error": {"type": "string"},
        },
    }

    def run(self, **_: Any) -> dict[str, Any]:
        return get_wake_word_engine().status()


__all__ = [
    "DEFAULT_COOLDOWN",
    "DEFAULT_THRESHOLD",
    "DEFAULT_WAKE_WORD",
    "DisableWakeWord",
    "EnableWakeWord",
    "GetWakeWordState",
    "WAKE_WORD_MODELS",
    "WakeWordEngine",
    "WakeWordState",
    "get_wake_word_engine",
    "resolve_model_name",
]
