"""Local voice for JARVIS: the Kokoro + Whisper pipeline of the faceless-shorts skill.

Reuses the environment and models that skill already installed under
~/.faceless-shorts (override with FACELESS_HOME). The models run in a separate
long-lived process, so JARVIS gains no heavy dependencies and a packaged build
can use them too. No audio or text leaves the machine.
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import re
import subprocess
import threading
from pathlib import Path
from typing import Any

STT_MODEL = "small.en"
#: Covers a cold model load on a busy CPU plus the work itself.
REQUEST_TIMEOUT = 120.0

_WORKER = Path(__file__).with_name("voice_worker.py")


class LocalVoiceError(RuntimeError):
    """The local voice process could not complete a request."""


class LocalVoice:
    """Client for the speech worker process, started on first use."""

    def __init__(self, home: Path | None = None) -> None:
        self.home = home or Path(
            os.environ.get("FACELESS_HOME") or Path.home() / ".faceless-shorts"
        )
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._replies: queue.Queue[str | None] = queue.Queue()

    @property
    def python(self) -> Path | None:
        for candidate in ("Scripts/python.exe", "bin/python"):
            path = self.home / "venv" / candidate
            if path.is_file():
                return path
        return None

    @property
    def available(self) -> bool:
        kokoro = self.home / "kokoro"
        return (
            self.python is not None
            and _WORKER.is_file()
            and (kokoro / "kokoro-v1.0.onnx").is_file()
            and (kokoro / "voices-v1.0.bin").is_file()
        )

    def synthesize(self, text: str, path: str, voice: str, speed: float) -> float:
        """Write `text` as a WAV file. Returns its length in seconds."""
        reply = self._request("speak", text=text, path=path, voice=voice, speed=speed)
        return float(reply["duration"])

    def transcribe(self, path: str) -> str:
        """Text of a 16 kHz mono 16-bit WAV; empty when it holds no speech."""
        return str(self._request("transcribe", path=path)["text"])

    def warm_up(self) -> None:
        """Load both models now, so the first command does not wait for them."""
        self._request("warm")

    def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    def _start(self) -> subprocess.Popen[str]:
        python = self.python
        if python is None:
            raise LocalVoiceError(f"No Python environment in {self.home}")
        proc = subprocess.Popen(
            # -I: ignore PYTHON* variables, which a packaged JARVIS may set.
            [str(python), "-I", str(_WORKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        # A fresh queue per process: a killed worker's late output is never
        # mistaken for the answer to a newer request.
        replies: queue.Queue[str | None] = queue.Queue()

        def _read() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                replies.put(line)
            replies.put(None)

        threading.Thread(target=_read, daemon=True, name="jarvis-local-voice").start()
        self._replies = replies
        self._proc = proc
        return proc

    def _request(self, op: str, **fields: Any) -> dict[str, Any]:
        kokoro = self.home / "kokoro"
        request = {
            "op": op,
            "model": str(kokoro / "kokoro-v1.0.onnx"),
            "voices": str(kokoro / "voices-v1.0.bin"),
            "stt_model": STT_MODEL,
            **fields,
        }
        with self._lock:
            proc = self._proc
            if proc is None or proc.poll() is not None:
                proc = self._start()
            assert proc.stdin is not None
            try:
                proc.stdin.write(json.dumps(request) + "\n")
                proc.stdin.flush()
                line = self._replies.get(timeout=REQUEST_TIMEOUT)
            except queue.Empty:
                self.close()
                raise LocalVoiceError(f"Local voice timed out during {op}") from None
            except OSError as exc:
                self.close()
                raise LocalVoiceError(f"Local voice process failed: {exc}") from exc
            if line is None:
                self.close()
                raise LocalVoiceError("Local voice process exited unexpectedly")
        reply: dict[str, Any] = json.loads(line)
        if not reply.get("ok"):
            raise LocalVoiceError(str(reply.get("error", "unknown error")))
        return reply


def clean_for_speech(text: str) -> str:
    """Turn a chat reply into something a person would say out loud."""
    text = re.sub(r"```.*?(```|\Z)", " ", text, flags=re.S)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://(?:www\.)?([^/\s)>\]]+)[^\s)>\]]*", r"\1", text)
    text = re.sub(r"^\s*[-:| ]{3,}\s*$", "", text, flags=re.M)  # rules, table dividers
    text = re.sub(r"^\s*(?:#{1,6}|>|[-*+•])\s+", "", text, flags=re.M)
    text = re.sub(r"\*\*|__|`|(?<!\w)[*_]|[*_](?!\w)", "", text)
    text = re.sub(r"[ \t]*\|[ \t]*", ", ", text)
    text = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]", "", text)
    # A line break is a pause even where the writer left out the full stop.
    lines = [line.strip(" ,") for line in text.splitlines()]
    return " ".join(
        line if line[-1] in ".!?:;," else line + "." for line in lines if re.search(r"\w", line)
    )


def split_for_speech(text: str, first: int = 60, rest: int = 200) -> list[str]:
    """Split text at natural pauses, so playback can start before all of it is made.

    The first piece is kept short because it is what the user waits for.
    """
    pieces: list[str] = []
    current = ""
    for sentence in re.split(r"(?<=[.!?])\s+", text.strip()):
        limit = rest if pieces else first
        parts = [sentence] if len(sentence) <= limit else re.split(r"(?<=[,;:])\s+", sentence)
        for part in parts:
            limit = rest if pieces else first
            if current and len(current) + len(part) + 1 > limit:
                pieces.append(current)
                current = part
            else:
                current = f"{current} {part}".strip()
        if not pieces and current:  # Say the opening sentence as soon as it is ready.
            pieces.append(current)
            current = ""
    if current:
        pieces.append(current)
    return pieces


_local_voice: LocalVoice | None = None


def get_local_voice() -> LocalVoice:
    """Process-wide local voice, created on first use."""
    global _local_voice
    if _local_voice is None:
        _local_voice = LocalVoice()
        atexit.register(_local_voice.close)
    return _local_voice


__all__ = [
    "LocalVoice",
    "LocalVoiceError",
    "clean_for_speech",
    "get_local_voice",
    "split_for_speech",
]
