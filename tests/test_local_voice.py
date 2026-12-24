"""Tests for the local voice pipeline and the single-threaded browser access."""

from __future__ import annotations

import sys
import threading
import wave
from unittest.mock import MagicMock, patch

import pytest

from ultron import local_voice
from ultron.browser import PlaywrightBrowserSession
from ultron.local_voice import LocalVoice, LocalVoiceError, clean_for_speech, split_for_speech
from ultron.tools.browser_tools import ReadPage
from ultron.tools.voice import VoiceEngine, VoiceState


class FakeLocal:
    """Stands in for the worker process."""

    def __init__(self, text: str = "", fail_at: int | None = None) -> None:
        self.available = True
        self.said: list[str] = []
        self.text = text
        self.fail_at = fail_at

    def synthesize(self, text, path, voice, speed):
        if self.fail_at == len(self.said):
            raise LocalVoiceError("boom")
        self.said.append(text)
        return 1.0

    def transcribe(self, path):
        if self.fail_at is not None:
            raise LocalVoiceError("boom")
        return self.text


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_ENGINE", "local")
    return VoiceEngine()


def _use(fake):
    return patch.object(local_voice, "get_local_voice", return_value=fake)


class TestText:
    def test_markdown_is_not_read_aloud(self):
        said = clean_for_speech(
            "## Done\n- **Opened** [the page](https://a.com/x?y=1)\n"
            "See https://www.example.com/long/path\n```py\nx = 1\n```\n| a | b |\n|---|---|"
        )
        assert said == "Done. Opened the page. See example.com. a, b."

    def test_identifiers_survive(self):
        assert clean_for_speech("Saved my_file_name.txt") == "Saved my_file_name.txt."

    def test_split_keeps_every_word_and_starts_short(self):
        text = "I checked your calendar, and you have two meetings tomorrow. " * 8
        pieces = split_for_speech(text)
        assert " ".join(pieces).split() == text.split()
        assert len(pieces[0]) <= 60
        assert all(len(p) <= 200 for p in pieces)

    def test_split_empty(self):
        assert split_for_speech("") == []


class TestSpeak:
    def test_pieces_play_in_order(self, engine):
        fake, played = FakeLocal(), []
        with _use(fake), patch.object(
            engine, "_play_audio", side_effect=lambda p: played.append(p) or True
        ):
            result = engine.speak("First sentence is right here for you now. " * 6)
        assert result["spoken"] is True
        assert result["engine"] == "kokoro"
        assert len(played) == len(fake.said) > 1
        assert engine.state == VoiceState.IDLE

    def test_local_mode_never_uses_the_cloud(self, engine, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "k")
        monkeypatch.setenv("ELEVENLABS_API_KEY", "k")
        with (
            _use(FakeLocal(fail_at=0)),
            patch.object(engine, "_speak_google_tts") as google,
            patch.object(engine, "_speak_elevenlabs") as eleven,
            patch.object(engine, "_speak_windows_local", return_value={"spoken": True}),
            patch.object(engine, "_speak_posix_local", return_value={"spoken": True}),
        ):
            assert engine.speak("hello")["spoken"] is True
        google.assert_not_called()
        eleven.assert_not_called()

    def test_failure_midway_does_not_restart_in_another_voice(self, engine):
        with (
            _use(FakeLocal(fail_at=1)),
            patch.object(engine, "_play_audio", return_value=True),
            patch.object(engine, "_speak_windows_local") as fallback,
        ):
            result = engine.speak("First sentence is right here for you now. " * 6)
        assert result["incomplete"] is True
        fallback.assert_not_called()

    def test_interrupt_stops_every_engine(self, engine, monkeypatch):
        monkeypatch.setenv("JARVIS_VOICE_ENGINE", "auto")

        def play(_path):
            engine.interrupt()
            return False

        with (
            _use(FakeLocal()),
            patch.object(engine, "_play_audio", side_effect=play),
            patch.object(engine, "_speak_google_tts") as google,
            patch.object(engine, "_speak_windows_local") as windows,
        ):
            assert engine.speak("hello there")["interrupted"] is True
        google.assert_not_called()
        windows.assert_not_called()


class TestListen:
    def _listen(self, engine, fake):
        pytest.importorskip("speech_recognition")
        recognizer = MagicMock()
        recognizer.listen.return_value.get_wav_data.return_value = b"RIFF"
        recognizer.recognize_google.return_value = "from the cloud"
        with (
            _use(fake),
            patch("speech_recognition.Recognizer", return_value=recognizer),
            patch("speech_recognition.Microphone"),
        ):
            return engine.listen(timeout=1), recognizer

    def test_uses_whisper(self, engine):
        result, recognizer = self._listen(engine, FakeLocal(text="open youtube"))
        assert (result["text"], result["engine"]) == ("open youtube", "whisper")
        recognizer.recognize_google.assert_not_called()

    def test_local_mode_never_uploads_audio(self, engine):
        result, recognizer = self._listen(engine, FakeLocal(fail_at=0))
        assert result["success"] is False
        assert result["local_only"] is True
        recognizer.recognize_google.assert_not_called()

    def test_auto_mode_falls_back(self, engine, monkeypatch):
        monkeypatch.setenv("JARVIS_VOICE_ENGINE", "auto")
        result, _ = self._listen(engine, FakeLocal(fail_at=0))
        assert result["text"] == "from the cloud"


class TestWorkerProcess:
    """Talks to a real child process; only the models are replaced."""

    @pytest.fixture
    def local(self, tmp_path, monkeypatch):
        script = tmp_path / "worker.py"
        script.write_text(
            "import json, os, sys\n"
            "for line in sys.stdin:\n"
            "    r = json.loads(line)\n"
            "    if r['op'] == 'warm': os._exit(1)\n"
            "    ok = r['path'] != 'bad'\n"
            "    print(json.dumps({'ok': ok, 'text': r['path'], 'error': 'nope'}), flush=True)\n"
        )
        monkeypatch.setattr(local_voice, "_WORKER", script)
        monkeypatch.setattr(LocalVoice, "python", sys.executable)
        client = LocalVoice(tmp_path)
        yield client
        client.close()

    def test_reports_errors_and_keeps_going(self, local):
        with pytest.raises(LocalVoiceError, match="nope"):
            local.transcribe("bad")
        assert local.transcribe("héllo") == "héllo"

    def test_restarts_after_a_crash(self, local):
        with pytest.raises(LocalVoiceError):
            local.warm_up()
        assert local.transcribe("ok") == "ok"

    def test_not_available_without_the_skill(self, tmp_path):
        assert LocalVoice(tmp_path).available is False


@pytest.mark.skipif(sys.platform != "win32", reason="winsound is Windows-only")
def test_wav_playback_reports_a_bad_file(tmp_path):
    bad = tmp_path / "bad.wav"
    bad.write_bytes(b"nope")
    assert VoiceEngine()._play_audio(str(bad)) is False


def test_gemini_pcm_gets_a_wav_header():
    import base64

    engine, seen = VoiceEngine(), {}
    response = MagicMock(status_code=200)
    data = base64.b64encode(b"\x00\x00" * 2400).decode()
    response.json.return_value = {
        "candidates": [{"content": {"parts": [{"inlineData": {"data": data}}]}}]
    }

    def play(path):
        with wave.open(path, "rb") as f:
            seen["rate"], seen["frames"] = f.getframerate(), f.getnframes()
        return True

    with patch("httpx.post", return_value=response), patch.object(engine, "_play_audio", play):
        assert engine._speak_google_tts("hi", "key")["spoken"] is True
    assert seen == {"rate": 24000, "frames": 2400}


class TestBrowserThread:
    def test_all_callers_share_one_thread(self):
        used = []
        browser = MagicMock()
        browser.read_page.side_effect = lambda: (
            used.append(threading.get_ident()) or MagicMock(to_dict=dict)
        )
        threads = [threading.Thread(target=ReadPage(browser).run) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(used) == 4
        assert len(set(used)) == 1

    def test_closed_window_is_not_running(self):
        session = PlaywrightBrowserSession()
        session._running = True
        session._browser = MagicMock()
        session._page = MagicMock()
        session._page._page.is_closed.return_value = False
        assert session.is_running() is True
        session._page._page.is_closed.return_value = True
        assert session.is_running() is False
        assert session.get_page() is None
