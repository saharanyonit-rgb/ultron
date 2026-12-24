"""Voice Engine for JARVIS — cross-platform speech recognition and TTS.

Supports:
  - Local: Kokoro TTS + Whisper STT from the faceless-shorts skill (preferred)
  - Windows: pyttsx3 / Windows SAPI / Google TTS / ElevenLabs
  - Linux/Android: espeak / pico2wave / Google TTS / ElevenLabs
  - Browser-based: Web Speech API (via frontend)
"""

from __future__ import annotations

import logging
import os
import queue
import subprocess
import tempfile
import threading
import wave
from collections.abc import Callable
from enum import StrEnum
from typing import Any

from ultron.platform import is_windows
from ultron.risk import RiskLevel
from ultron.tools.base import Tool

# only ever calls `run(**validated_kwargs)` — hence the `override` ignores.

logger = logging.getLogger("ultron.tools.voice")

DEFAULT_VOICE = "am_michael"


def _setting(name: str, default: str = "") -> str:
    """Read a voice setting from the environment, then .env."""
    from ultron.config import load_dotenv

    return (os.environ.get(name) or load_dotenv().get(name) or default).strip()


def _voice_mode() -> str:
    """`auto` (local, then cloud), `local` (never cloud) or `cloud` (skip local)."""
    mode = _setting("JARVIS_VOICE_ENGINE", "auto").lower()
    if mode not in ("auto", "local", "cloud"):
        logger.warning("Unknown JARVIS_VOICE_ENGINE %r; using auto", mode)
        return "auto"
    return mode


def _remove(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


class VoiceState(StrEnum):
    IDLE = "idle"
    LISTENING = "listening"
    PROCESSING = "processing"
    SPEAKING = "speaking"
    ERROR = "error"


class VoiceEngine:
    """Voice engine for speech recognition and text-to-speech."""

    def __init__(self) -> None:
        self._state = VoiceState.IDLE
        # pyttsx3 engine handle; `Any` because pyttsx3 is imported lazily and
        # ships no type information.
        self._tts_engine: Any = None
        self._lock = threading.Lock()
        self._on_state_change: Callable[[VoiceState], None] | None = None
        self._interrupt_event = threading.Event()
        self._active_playback: subprocess.Popen | None = None
        # One utterance at a time: overlapping replies queue instead of talking
        # over each other.
        self._speak_lock = threading.Lock()

    @property
    def state(self) -> VoiceState:
        return self._state

    def set_state_callback(self, callback: Callable[[VoiceState], None]) -> None:
        self._on_state_change = callback

    def _set_state(self, state: VoiceState) -> None:
        with self._lock:
            self._state = state
        if self._on_state_change:
            try:
                self._on_state_change(state)
            except Exception:
                pass

    def interrupt(self) -> None:
        self._interrupt_event.set()
        with self._lock:
            self._state = VoiceState.IDLE
        if self._on_state_change:
            try:
                self._on_state_change(VoiceState.IDLE)
            except Exception:
                pass

    def _clear_interrupt(self) -> None:
        self._interrupt_event.clear()

    def speak(self, text: str) -> dict[str, Any]:
        """Speak text aloud — tries platform-appropriate TTS engines."""
        with self._speak_lock:
            return self._speak(text)

    def warm_up(self) -> None:
        """Load the local voice models in the background, if they are in use."""
        from ultron.local_voice import get_local_voice

        local = get_local_voice()
        if _voice_mode() == "cloud" or not local.available:
            return

        def _warm() -> None:
            try:
                local.warm_up()
                logger.info("Local voice ready")
            except Exception as exc:
                logger.warning("Local voice could not start: %s", exc)

        threading.Thread(target=_warm, daemon=True, name="jarvis-voice-warmup").start()

    def _speak_local_ai(self, text: str) -> dict[str, Any]:
        """Kokoro TTS. Plays each piece while the next one is being made."""
        from ultron.local_voice import clean_for_speech, get_local_voice, split_for_speech

        local = get_local_voice()
        if not local.available:
            return {"spoken": False, "error": "Local voice is not installed"}
        pieces = split_for_speech(clean_for_speech(text))
        if not pieces:
            return {"spoken": False, "error": "Nothing to say"}

        voice = _setting("JARVIS_VOICE", DEFAULT_VOICE)
        try:
            speed = min(2.0, max(0.5, float(_setting("JARVIS_VOICE_SPEED", "1.0"))))
        except ValueError:
            speed = 1.0

        ready: queue.Queue[str | Exception | None] = queue.Queue()
        done = threading.Event()

        with tempfile.TemporaryDirectory(prefix="jarvis_tts_", ignore_cleanup_errors=True) as tmp:

            def _produce() -> None:
                try:
                    for i, piece in enumerate(pieces):
                        if done.is_set() or self._interrupt_event.is_set():
                            break
                        path = os.path.join(tmp, f"{i}.wav")
                        local.synthesize(piece, path, voice, speed)
                        ready.put(path)
                    ready.put(None)
                except Exception as exc:
                    ready.put(exc)

            producer = threading.Thread(target=_produce, daemon=True, name="jarvis-tts")
            producer.start()
            played = 0
            result: dict[str, Any] = {
                "spoken": True,
                "text": text,
                "engine": "kokoro",
                "voice": voice,
            }
            while True:
                if self._interrupt_event.is_set():
                    result = {"spoken": False, "interrupted": True}
                    break
                try:
                    item = ready.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    break
                if isinstance(item, Exception):
                    logger.warning("Local voice failed: %s", item)
                    if played:  # Do not start over in another voice.
                        result["incomplete"] = True
                    else:
                        result = {"spoken": False, "error": str(item)}
                    break
                if not self._play_audio(item):
                    if self._interrupt_event.is_set():
                        continue
                    result = {"spoken": False, "error": "Audio playback failed"}
                    break
                played += 1
            done.set()
        return result

    def _transcribe_local(self, audio: Any) -> str:
        """Whisper transcription of a `speech_recognition` recording."""
        from ultron.local_voice import get_local_voice

        fd, path = tempfile.mkstemp(suffix=".wav", prefix="jarvis_stt_")
        os.close(fd)
        try:
            with open(path, "wb") as f:
                f.write(audio.get_wav_data(convert_rate=16000, convert_width=2))
            return get_local_voice().transcribe(path)
        finally:
            _remove(path)

    def _speak(self, text: str) -> dict[str, Any]:
        self._clear_interrupt()
        self._set_state(VoiceState.SPEAKING)
        try:
            from ultron.config import load_dotenv

            dotenv = load_dotenv()
            mode = _voice_mode()

            # 0. Local AI voice (free, private, natural)
            if mode != "cloud":
                result = self._speak_local_ai(text)
                if result.get("spoken") or self._interrupt_event.is_set():
                    self._set_state(VoiceState.IDLE)
                    return result
                logger.debug("Local voice not used: %s", result.get("error"))

            # 1. Try Google AI Studio TTS (free, high quality, cross-platform)
            google_key = os.environ.get("GEMINI_API_KEY", "").strip()
            if not google_key:
                google_key = dotenv.get("GEMINI_API_KEY", "").strip()
            if google_key and mode != "local":
                result = self._speak_google_tts(text, google_key)
                if result.get("spoken") or self._interrupt_event.is_set():
                    self._set_state(VoiceState.IDLE)
                    return result

            # 2. Try ElevenLabs (requires paid plan for library voices)
            eleven_key = os.environ.get("ELEVENLABS_API_KEY", "").strip()
            if not eleven_key:
                eleven_key = dotenv.get("ELEVENLABS_API_KEY", "").strip()
            if eleven_key and mode != "local":
                result = self._speak_elevenlabs(text, eleven_key)
                if result.get("spoken") or self._interrupt_event.is_set():
                    self._set_state(VoiceState.IDLE)
                    return result

            # 3. Platform-specific local TTS
            if is_windows():
                return self._speak_windows_local(text)
            return self._speak_posix_local(text)
        except Exception as e:
            self._set_state(VoiceState.ERROR)
            return {"error": str(e), "spoken": False}

    def _init_tts(self) -> bool:
        """Initialize the pyttsx3 TTS engine. Returns True on success."""
        try:
            import pyttsx3

            if self._tts_engine is None:
                engine = pyttsx3.init()
                self._tts_engine = engine
                engine.setProperty("rate", 175)
                engine.setProperty("volume", 1.0)
            return True
        except ImportError:
            self._tts_engine = None
            return False
        except Exception as e:
            logger.warning("TTS init failed: %s", e)
            self._tts_engine = None
            return False

    def _speak_windows_local(self, text: str) -> dict[str, Any]:
        """Windows local TTS: pyttsx3 then SAPI fallback."""
        # Try pyttsx3
        if self._init_tts():
            engine = self._tts_engine
            if engine is None:
                # Engine handle vanished (init raced/failed) — go straight to SAPI.
                return self._speak_sapi(text)
            try:
                engine.say(text)
                engine.runAndWait()
                self._set_state(VoiceState.IDLE)
                return {"spoken": True, "text": text, "engine": "pyttsx3"}
            except Exception as e:
                logger.warning("pyttsx3 failed: %s", e)
                self._tts_engine = None

        # Windows SAPI fallback
        return self._speak_sapi(text)

    def _speak_sapi(self, text: str) -> dict[str, Any]:
        """Fallback TTS using Windows SAPI via PowerShell."""
        try:
            escaped = text.replace("'", "''")
            script = f"$voice = New-Object -ComObject SAPI.SpVoice; $voice.Speak('{escaped}')"
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._active_playback = proc
            while proc.poll() is None:
                if self._interrupt_event.is_set():
                    proc.kill()
                    self._active_playback = None
                    self._set_state(VoiceState.IDLE)
                    return {"spoken": False, "interrupted": True}
                try:
                    proc.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
            self._active_playback = None
            self._set_state(VoiceState.IDLE)
            return {"spoken": True, "text": text, "engine": "windows_sapi"}
        except Exception as e:
            self._active_playback = None
            self._set_state(VoiceState.ERROR)
            return {"error": str(e), "spoken": False}

    def _speak_posix_local(self, text: str) -> dict[str, Any]:
        """Linux/Android local TTS: espeak, pico2wave, or termux-tts-speak."""
        # pico2wave needs an output file; /tmp does not exist on Termux, and a
        # fixed name collides between concurrent calls, so use a fresh temp file.
        fd, wav_path = tempfile.mkstemp(suffix=".wav", prefix="ultron_tts_")
        os.close(fd)
        try:
            engines = [
                (["termux-tts-speak", text], "termux_tts"),
                (["espeak", text], "espeak"),
                (["pico2wave", "-w", wav_path, text], "pico2wave"),
                (["festival", "--tts"], "festival"),
            ]

            for cmd, engine_name in engines:
                try:
                    if engine_name == "pico2wave":
                        # pico2wave writes to a file, then we play it
                        result = subprocess.run(
                            cmd,
                            capture_output=True,
                            text=True,
                            timeout=10,
                        )
                        if result.returncode == 0 and os.path.getsize(wav_path) > 0:
                            self._play_audio_posix(wav_path)
                            self._set_state(VoiceState.IDLE)
                            return {"spoken": True, "text": text, "engine": engine_name}
                    elif engine_name == "festival":
                        proc = subprocess.Popen(
                            cmd,
                            stdin=subprocess.PIPE,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        proc.communicate(input=text.encode(), timeout=10)
                        self._set_state(VoiceState.IDLE)
                        return {"spoken": True, "text": text, "engine": engine_name}
                    else:
                        proc = subprocess.Popen(
                            cmd,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                        self._active_playback = proc
                        while proc.poll() is None:
                            if self._interrupt_event.is_set():
                                proc.kill()
                                self._active_playback = None
                                self._set_state(VoiceState.IDLE)
                                return {"spoken": False, "interrupted": True}
                            try:
                                proc.wait(timeout=0.1)
                            except subprocess.TimeoutExpired:
                                continue
                        self._active_playback = None
                        self._set_state(VoiceState.IDLE)
                        return {"spoken": True, "text": text, "engine": engine_name}
                except FileNotFoundError:
                    continue
                except Exception as e:
                    logger.debug("%s failed: %s", engine_name, e)
                    continue

            self._set_state(VoiceState.IDLE)
            return {
                "spoken": False,
                "error": "No TTS engine available. Install espeak or termux-api.",
            }
        finally:
            try:
                os.unlink(wav_path)
            except OSError:
                pass

    def _play_audio_posix(self, path: str) -> None:
        """Play audio file on Linux/Android."""
        for cmd in [
            ["termux-media-player", "play", path],
            ["mpv", "--no-video", path],
            ["aplay", path],
            ["ffplay", "-nodisp", "-autoexit", path],
        ]:
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self._active_playback = proc
                while proc.poll() is None:
                    if self._interrupt_event.is_set():
                        proc.kill()
                        self._active_playback = None
                        return
                    try:
                        proc.wait(timeout=0.1)
                    except subprocess.TimeoutExpired:
                        continue
                self._active_playback = None
                return
            except FileNotFoundError:
                continue

    def _play_audio(self, tmp_path: str, interrupt_check: Callable[[], bool] | None = None) -> bool:
        """Play an audio file. Returns True only if it played to the end."""
        if self._interrupt_event.is_set():
            return False
        if not is_windows():
            self._play_audio_posix(tmp_path)
            return not self._interrupt_event.is_set()

        if tmp_path.lower().endswith(".wav"):
            return self._play_wav_windows(tmp_path)

        escaped = tmp_path.replace("'", "''")
        script = (
            f"$ErrorActionPreference = 'Stop'; "
            f"Add-Type -AssemblyName PresentationCore; "
            f"$player = New-Object System.Windows.Media.MediaPlayer; "
            f"$player.Open([Uri]::new('{escaped}')); "
            f"$opened = (Get-Date).AddSeconds(10); "
            f"while (-not $player.NaturalDuration.HasTimeSpan) "
            f"{{ if ((Get-Date) -gt $opened) {{ exit 1 }}; Start-Sleep -Milliseconds 50 }}; "
            f"$player.Play(); "
            f"Start-Sleep -Milliseconds 500; "
            f"$deadline = (Get-Date).AddMinutes(5); "
            f"while ($player.Position -lt $player.NaturalDuration.TimeSpan -and (Get-Date) -lt $deadline) "
            f"{{ Start-Sleep -Milliseconds 200 }}; "
            f"$player.Close()"
        )
        try:
            proc = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            self._active_playback = proc
            while proc.poll() is None:
                if self._interrupt_event.is_set():
                    proc.kill()
                    with self._lock:
                        self._state = VoiceState.IDLE
                    self._active_playback = None
                    return False
                try:
                    proc.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    continue
            self._active_playback = None
            return proc.returncode == 0
        except Exception as e:
            self._active_playback = None
            logger.warning("MediaPlayer playback failed: %s", e)
            return False

    def _play_wav_windows(self, path: str) -> bool:
        """Play a WAV in-process, which starts instantly and stops on interrupt."""
        import winsound

        try:
            with wave.open(path, "rb") as f:
                duration = f.getnframes() / f.getframerate()
            winsound.PlaySound(
                path, winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
            )
        except (OSError, EOFError, RuntimeError, wave.Error) as e:
            logger.warning("WAV playback failed: %s", e)
            return False
        # Slack for the device to open and drain, so the last word is not cut.
        finished = not self._interrupt_event.wait(duration + 0.15)
        winsound.PlaySound(None, 0)
        return finished

    def _speak_google_tts(self, text: str, api_key: str) -> dict[str, Any]:
        """Text-to-speech via Google AI Studio Gemini TTS (free tier)."""
        try:
            import httpx

            model = os.environ.get("GOOGLE_TTS_MODEL", "gemini-2.5-flash-preview-tts")
            voice = os.environ.get("GOOGLE_TTS_VOICE", "Kore")

            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            headers = {"Content-Type": "application/json"}
            params = {"key": api_key}

            styled_text = f"Say in a calm, professional, British-accented tone: {text}"

            payload = {
                "contents": [{"parts": [{"text": styled_text}]}],
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}},
                },
            }

            response = httpx.post(url, json=payload, headers=headers, params=params, timeout=30.0)
            if response.status_code != 200:
                return {"spoken": False, "error": f"Google TTS error {response.status_code}"}

            data = response.json()
            audio_data = None
            candidates = data.get("candidates", [])
            if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                for part in parts:
                    if "inlineData" in part:
                        import base64

                        audio_data = base64.b64decode(part["inlineData"]["data"])
                        break

            if not audio_data:
                return {"spoken": False, "error": "No audio data in Google TTS response"}

            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
                tmp_path = f.name
                if audio_data.startswith(b"RIFF"):
                    f.write(audio_data)
                else:  # Gemini returns bare 24 kHz mono 16-bit PCM, without a header.
                    with wave.open(f, "wb") as wav:
                        wav.setnchannels(1)
                        wav.setsampwidth(2)
                        wav.setframerate(24000)
                        wav.writeframes(audio_data)

            if not self._play_audio(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                return {"spoken": False, "interrupted": True}

            try:
                os.unlink(tmp_path)
            except OSError:
                pass

            return {"spoken": True, "text": text, "engine": "google_tts", "voice": voice}
        except ImportError:
            return {"spoken": False, "error": "httpx not installed for Google TTS"}
        except Exception as e:
            logger.warning("Google TTS failed: %s", e)
            return {"spoken": False, "error": str(e)}

    def _speak_elevenlabs(self, text: str, api_key: str) -> dict[str, Any]:
        """Text-to-speech via ElevenLabs API."""
        try:
            import httpx

            voice_id = os.environ.get("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM")
            model_id = os.environ.get("ELEVENLABS_MODEL", "eleven_multilingual_v2")

            url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}"
            headers = {"xi-api-key": api_key, "Content-Type": "application/json"}
            payload = {
                "text": text,
                "model_id": model_id,
                "voice_settings": {"stability": 0.5, "similarity_boost": 0.75},
            }

            response = httpx.post(url, json=payload, headers=headers, timeout=30.0)
            if response.status_code != 200:
                return {"spoken": False, "error": f"ElevenLabs API error {response.status_code}"}

            audio_data = response.content
            with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as f:
                f.write(audio_data)
                tmp_path = f.name

            if not self._play_audio(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                return {"spoken": False, "interrupted": True}

            try:
                os.unlink(tmp_path)
            except OSError:
                pass

            return {"spoken": True, "text": text, "engine": "elevenlabs", "voice_id": voice_id}
        except ImportError:
            return {"spoken": False, "error": "httpx not installed for ElevenLabs"}
        except Exception as e:
            return {"spoken": False, "error": str(e)}

    def listen(self, timeout: int = 10) -> dict[str, Any]:
        """Listen for speech and return recognized text."""
        self._set_state(VoiceState.LISTENING)
        try:
            import speech_recognition as sr

            recognizer = sr.Recognizer()

            try:
                with sr.Microphone() as source:
                    recognizer.adjust_for_ambient_noise(source, duration=0.3)
                    audio = recognizer.listen(source, timeout=timeout, phrase_time_limit=10)
            except sr.WaitTimeoutError:
                self._set_state(VoiceState.IDLE)
                return {
                    "text": "",
                    "success": False,
                    "no_speech": True,
                    "error": "No speech detected — speak within the timeout and try again.",
                }
            except OSError as e:
                self._set_state(VoiceState.ERROR)
                return {"text": "", "success": False, "error": f"No microphone available: {e}"}

            self._set_state(VoiceState.PROCESSING)

            mode = _voice_mode()
            if mode != "cloud":
                from ultron.local_voice import get_local_voice

                error = "Local speech recognition is not installed"
                if get_local_voice().available:
                    try:
                        text = self._transcribe_local(audio)
                        self._set_state(VoiceState.IDLE)
                        if text:
                            return {"text": text, "engine": "whisper", "success": True}
                        return {
                            "text": "",
                            "success": False,
                            "no_speech": True,
                            "local_only": mode == "local",
                            "error": "I didn't catch that — try again a little closer to the mic.",
                        }
                    except Exception as e:
                        logger.warning("Local speech recognition failed: %s", e)
                        error = f"Local speech recognition failed: {e}"
                if mode == "local":  # Never send the recording to a cloud service.
                    self._set_state(VoiceState.IDLE)
                    return {"text": "", "success": False, "local_only": True, "error": error}

            try:
                text = recognizer.recognize_google(audio)
                self._set_state(VoiceState.IDLE)
                return {"text": text, "engine": "google", "success": True}
            except sr.UnknownValueError:
                pass
            except sr.RequestError as e:
                self._set_state(VoiceState.IDLE)
                return {
                    "text": "",
                    "success": False,
                    "error": f"Speech recognition service unavailable: {e}",
                }

            self._set_state(VoiceState.IDLE)
            return {
                "text": "",
                "success": False,
                "error": "Could not understand audio — try speaking clearly and closer to the microphone",
            }

        except ImportError as e:
            self._set_state(VoiceState.ERROR)
            return {"text": "", "success": False, "error": f"speech_recognition not installed: {e}"}
        except Exception as e:
            self._set_state(VoiceState.ERROR)
            return {"text": "", "success": False, "error": str(e) or "Unknown voice error"}


# Global voice engine instance
_voice_engine: VoiceEngine | None = None


def get_voice_engine() -> VoiceEngine:
    global _voice_engine
    if _voice_engine is None:
        _voice_engine = VoiceEngine()
    return _voice_engine


class Speak(Tool):
    """Speak text aloud using TTS."""

    name = "speak"
    keywords = (
        "speak",
        "say out loud",
        "read aloud",
        "voice output",
    )
    risk = RiskLevel.LOW
    description = "Speak the given text aloud using text-to-speech."
    parameters = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "description": "Text to speak aloud."},
        },
        "required": ["text"],
    }
    output_schema = {
        "type": "object",
        "properties": {
            "spoken": {"type": "boolean"},
            "text": {"type": "string"},
            "engine": {"type": "string"},
        },
    }
    mutates = True

    def run(self, text: str, **_: Any) -> dict[str, Any]:
        engine = get_voice_engine()
        return engine.speak(text)


class Listen(Tool):
    """Listen for voice input and return recognized text."""

    name = "listen"
    keywords = (
        "listen",
        "hear me",
        "start listening",
        "microphone on",
    )
    risk = RiskLevel.MEDIUM
    description = "Listen for voice input from the microphone and return the recognized text."
    parameters = {
        "type": "object",
        "properties": {
            "timeout": {
                "type": "integer",
                "description": "Max seconds to wait for speech.",
                "default": 10,
            },
        },
        "required": [],
    }
    output_schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string"},
            "success": {"type": "boolean"},
            "engine": {"type": "string"},
        },
    }

    def run(self, timeout: int = 10, **_: Any) -> dict[str, Any]:
        engine = get_voice_engine()
        return engine.listen(timeout=timeout)


class GetVoiceState(Tool):
    """Get current voice engine state."""

    name = "get_voice_state"
    risk = RiskLevel.READ
    description = (
        "Get the current state of the voice engine (idle, listening, processing, speaking)."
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
        },
    }

    def run(self, **_: Any) -> dict[str, Any]:
        engine = get_voice_engine()
        return {"state": engine.state.value}


__all__ = [
    "VoiceState",
    "VoiceEngine",
    "get_voice_engine",
    "Speak",
    "Listen",
    "GetVoiceState",
]
