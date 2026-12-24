"""Local speech worker: Kokoro text-to-speech and Whisper speech-to-text.

Runs as a child process of `ultron.local_voice`, under the Python environment
the faceless-shorts skill sets up (~/.faceless-shorts/venv), so it may import
only the standard library and what that environment provides. JARVIS itself
never imports this module.

Protocol: one JSON request per stdin line, one JSON reply per stdout line.
The process exits when stdin closes, so it cannot outlive JARVIS.
"""

import json
import sys
import wave
from typing import Any

SAMPLE_RATE_STT = 16000

_models: dict[str, Any] = {}


def _tts(req):
    if "tts" not in _models:
        from kokoro_onnx import Kokoro

        _models["tts"] = Kokoro(req["model"], req["voices"])
    return _models["tts"]


def _stt(req):
    if "stt" not in _models:
        from faster_whisper import WhisperModel

        # local_files_only: never reach the network from the voice path.
        _models["stt"] = WhisperModel(
            req["stt_model"], device="cpu", compute_type="int8", local_files_only=True
        )
    return _models["stt"]


def speak(req):
    import numpy as np

    voice = req["voice"]
    samples, rate = _tts(req).create(
        req["text"],
        voice=voice,
        speed=req["speed"],
        lang="en-gb" if voice.startswith("b") else "en-us",
    )
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(req["path"], "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(pcm.tobytes())
    return {"duration": len(pcm) / rate}


def transcribe(req):
    import numpy as np

    with wave.open(req["path"], "rb") as f:
        if (f.getnchannels(), f.getsampwidth(), f.getframerate()) != (1, 2, SAMPLE_RATE_STT):
            raise ValueError("expected 16 kHz mono 16-bit audio")
        pcm = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2")
    segments, _ = _stt(req).transcribe(
        pcm.astype(np.float32) / 32768.0,
        beam_size=1,
        vad_filter=True,  # Whisper invents words for silence; drop it first.
        condition_on_previous_text=False,
    )
    return {"text": " ".join(s.text.strip() for s in segments).strip()}


def warm(req):
    _tts(req)
    _stt(req)
    return {}


OPS = {"speak": speak, "transcribe": transcribe, "warm": warm}


def main():
    # Keep the reply channel private: library chatter goes to stderr.
    replies = sys.stdout
    sys.stdout = sys.stderr
    for line in sys.stdin:
        req = json.loads(line)
        try:
            reply = {"ok": True, **OPS[req["op"]](req)}
        except Exception as exc:
            reply = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        replies.write(json.dumps(reply) + "\n")
        replies.flush()


if __name__ == "__main__":
    main()
