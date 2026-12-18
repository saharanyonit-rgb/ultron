"""OllamaProvider: protocol handling, discovery, tool calling and failure modes.

Most tests drive the provider through ``httpx.MockTransport`` so they exercise the
real request building and response parsing without needing a live Ollama. One
class talks to a genuine local HTTP server, and one proves "server down" really
raises. Nothing here proves the behaviour of an actual Ollama install; that
is covered by the opt-in live test at the bottom, which skips when none runs.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest

from ultron.config import SUPPORTED_PROVIDERS, load_config
from ultron.errors import (
    MalformedResponseError,
    ProviderError,
    ProviderServerError,
    ProviderUnavailableError,
    TimeoutError,
)
from ultron.llm import build_provider
from ultron.llm.base import ToolResult
from ultron.llm.ollama import DEFAULT_BASE_URL, OllamaProvider, resolve_base_url
from ultron.tools.base import ToolSpec


def _spec() -> ToolSpec:
    return ToolSpec(
        name="get_current_time",
        description="Current time",
        parameters={"type": "object", "properties": {"tz": {"type": "string"}}},
        output_schema={"type": "object"},
    )


def _provider(handler, **kw) -> tuple[OllamaProvider, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def wrapped(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = httpx.Client(
        base_url="http://ollama.test", transport=httpx.MockTransport(wrapped), timeout=5
    )
    return OllamaProvider(client=client, base_url="http://ollama.test", **kw), seen


def _chat_ok(message: dict) -> httpx.Response:
    return httpx.Response(200, json={"model": "m", "message": message, "done": True})


class TestChat:
    def test_text_reply_and_request_shape(self):
        p, seen = _provider(
            lambda r: _chat_ok({"role": "assistant", "content": "Hello!"}),
            model="llama3.1",
            system_prompt="be brief",
            temperature=0.7,
        )
        result = p.complete("hi", [])
        assert result.text == "Hello!"
        assert result.tool_calls == []
        body = json.loads(seen[0].content)
        assert seen[0].url.path == "/api/chat"
        assert body["model"] == "llama3.1"
        assert body["stream"] is False
        assert body["options"]["temperature"] == 0.7
        assert body["messages"][0] == {"role": "system", "content": "be brief"}
        assert body["messages"][-1] == {"role": "user", "content": "hi"}
        assert "tools" not in body

    def test_history_accumulates_across_turns(self):
        replies = iter(["one", "two"])
        p, seen = _provider(lambda r: _chat_ok({"role": "assistant", "content": next(replies)}))
        p.complete("a", [])
        p.complete("b", [])
        roles = [m["role"] for m in json.loads(seen[1].content)["messages"]]
        assert roles == ["user", "assistant", "user"]

    def test_tool_declarations_are_sent(self):
        p, seen = _provider(lambda r: _chat_ok({"role": "assistant", "content": "ok"}))
        p.complete("time?", [_spec()])
        tools = json.loads(seen[0].content)["tools"]
        assert tools[0]["type"] == "function"
        assert tools[0]["function"]["name"] == "get_current_time"

    def test_tool_call_round_trip(self):
        calls = {"n": 0}

        def handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return _chat_ok(
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {"function": {"name": "get_current_time", "arguments": {"tz": "UTC"}}}
                        ],
                    }
                )
            return _chat_ok({"role": "assistant", "content": "It is noon."})

        p, seen = _provider(handler)
        first = p.complete("time?", [_spec()])
        assert first.text is None
        assert len(first.tool_calls) == 1
        call = first.tool_calls[0]
        assert call.name == "get_current_time"
        assert call.arguments == {"tz": "UTC"}
        assert call.id  # synthesised: Ollama sends none

        p.feed_tool_results([ToolResult(call=call, output='{"time": "12:00"}')])
        second = p.complete(None, [_spec()])
        assert second.text == "It is noon."

        msgs = json.loads(seen[1].content)["messages"]
        assert msgs[-1] == {
            "role": "tool",
            "tool_name": "get_current_time",
            "content": '{"time": "12:00"}',
        }
        assert msgs[-2]["role"] == "assistant"
        assert msgs[-2]["tool_calls"]

    def test_string_arguments_are_parsed_and_garbage_tolerated(self):
        p, _ = _provider(
            lambda r: _chat_ok(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "a", "arguments": '{"x": 1}'}},
                        {"function": {"name": "b", "arguments": "not json"}},
                        {"function": {"arguments": {"x": 1}}},  # no name: dropped
                    ],
                }
            )
        )
        calls = p.complete("go", []).tool_calls
        assert [(c.name, c.arguments) for c in calls] == [("a", {"x": 1}), ("b", {})]
        assert len({c.id for c in calls}) == 2

    def test_missing_message_is_malformed(self):
        p, _ = _provider(lambda r: httpx.Response(200, json={"done": True}))
        with pytest.raises(MalformedResponseError):
            p.complete("hi", [])

    def test_non_json_body_is_malformed(self):
        p, _ = _provider(lambda r: httpx.Response(200, text="<html>nope</html>"))
        with pytest.raises(MalformedResponseError):
            p.complete("hi", [])


class TestDiscoveryAndHealth:
    TAGS = {"models": [{"name": "llama3.1:latest"}, {"name": "qwen2.5:7b"}]}

    def test_list_models(self):
        p, seen = _provider(lambda r: httpx.Response(200, json=self.TAGS))
        assert p.list_models() == ["llama3.1:latest", "qwen2.5:7b"]
        assert seen[0].url.path == "/api/tags"

    def test_health_true_when_model_installed_with_implicit_latest(self):
        p, _ = _provider(lambda r: httpx.Response(200, json=self.TAGS), model="llama3.1")
        assert p.health_check() is True

    def test_health_true_for_exact_tag(self):
        p, _ = _provider(lambda r: httpx.Response(200, json=self.TAGS), model="qwen2.5:7b")
        assert p.health_check() is True

    def test_health_false_when_model_missing(self):
        p, _ = _provider(lambda r: httpx.Response(200, json=self.TAGS), model="mistral")
        assert p.health_check() is False

    def test_health_false_when_server_down(self):
        def boom(request):
            raise httpx.ConnectError("refused")

        p, _ = _provider(boom)
        assert p.health_check() is False

    def test_malformed_tags(self):
        p, _ = _provider(lambda r: httpx.Response(200, json={"oops": 1}))
        with pytest.raises(MalformedResponseError):
            p.list_models()


class TestFailureModes:
    def test_connection_refused_is_unavailable_with_guidance(self):
        def boom(request):
            raise httpx.ConnectError("refused")

        p, _ = _provider(boom)
        with pytest.raises(ProviderUnavailableError) as info:
            p.complete("hi", [])
        assert "ollama serve" in str(info.value)
        assert info.value.retryable is True

    def test_timeout_maps_to_timeout_error(self):
        def slow(request):
            raise httpx.ReadTimeout("slow")

        p, _ = _provider(slow)
        with pytest.raises(TimeoutError):
            p.complete("hi", [])

    def test_missing_model_lists_installed_models(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": [{"name": "qwen2.5:7b"}]})
            return httpx.Response(404, json={"error": "model 'nope' not found"})

        p, _ = _provider(handler, model="nope")
        with pytest.raises(ProviderError) as info:
            p.complete("hi", [])
        msg = str(info.value)
        assert "ollama pull nope" in msg
        assert "qwen2.5:7b" in msg
        assert info.value.retryable is False

    def test_missing_model_with_no_models_installed(self):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/tags":
                return httpx.Response(200, json={"models": []})
            return httpx.Response(404, json={"error": "not found"})

        p, _ = _provider(handler, model="nope")
        with pytest.raises(ProviderError, match="No models are installed"):
            p.complete("hi", [])

    def test_not_found_on_tags_does_not_recurse(self):
        p, _ = _provider(lambda r: httpx.Response(404, text="nope"))
        with pytest.raises(ProviderError, match="is this an Ollama server"):
            p.list_models()

    def test_server_error_is_retryable_server_error(self):
        p, _ = _provider(lambda r: httpx.Response(500, json={"error": "out of memory"}))
        with pytest.raises(ProviderServerError, match="out of memory") as info:
            p.complete("hi", [])
        assert info.value.retryable is True

    def test_client_error_is_not_retryable(self):
        p, _ = _provider(lambda r: httpx.Response(400, json={"error": "bad request"}))
        with pytest.raises(ProviderError) as info:
            p.complete("hi", [])
        assert info.value.retryable is False


class TestBaseUrl:
    def test_default(self, monkeypatch):
        monkeypatch.delenv("OLLAMA_HOST", raising=False)
        assert resolve_base_url() == DEFAULT_BASE_URL

    @pytest.mark.parametrize(
        ("value", "expected"),
        [
            ("127.0.0.1:11434", "http://127.0.0.1:11434"),
            ("http://gpu-box:11434/", "http://gpu-box:11434"),
            ("0.0.0.0:11434", "http://127.0.0.1:11434"),
        ],
    )
    def test_env_forms(self, monkeypatch, value, expected):
        monkeypatch.setenv("OLLAMA_HOST", value)
        assert resolve_base_url() == expected

    def test_explicit_beats_env(self, monkeypatch):
        monkeypatch.setenv("OLLAMA_HOST", "other:1")
        assert resolve_base_url("http://x:2") == "http://x:2"


class TestFactoryAndConfig:
    def test_ollama_is_supported_and_needs_no_key(self, monkeypatch, tmp_path):
        assert "ollama" in SUPPORTED_PROVIDERS
        for key in ("ULTRON_MODEL", "ULTRON_API_BASE_URL"):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("ULTRON_PROVIDER", "ollama")
        cfg = load_config(env_file=tmp_path / "missing.env")
        assert cfg.provider == "ollama"
        assert cfg.model == "llama3.1"
        provider = build_provider(cfg)
        assert isinstance(provider, OllamaProvider)

    def test_factory_honours_model_and_base_url(self, monkeypatch, tmp_path):
        monkeypatch.setenv("ULTRON_PROVIDER", "ollama")
        monkeypatch.setenv("ULTRON_MODEL", "qwen2.5:7b")
        monkeypatch.setenv("ULTRON_API_BASE_URL", "http://gpu-box:11434")
        provider = build_provider(load_config(env_file=tmp_path / "missing.env"))
        assert isinstance(provider, OllamaProvider)
        assert provider.base_url == "http://gpu-box:11434"
        assert provider._model == "qwen2.5:7b"


class _FakeOllama(BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence
        pass

    def _send(self, body: dict, status: int = 200):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/api/tags":
            self._send({"models": [{"name": "tiny:latest"}]})
        else:
            self._send({"error": "nope"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        req = json.loads(self.rfile.read(length))
        if req["model"] != "tiny":
            self._send({"error": "model not found"}, 404)
            return
        last = req["messages"][-1]["content"]
        self._send({"message": {"role": "assistant", "content": f"echo:{last}"}, "done": True})


class TestOverRealHttp:
    @pytest.fixture
    def server(self):
        srv = HTTPServer(("127.0.0.1", 0), _FakeOllama)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            yield f"http://127.0.0.1:{srv.server_address[1]}"
        finally:
            srv.shutdown()
            srv.server_close()

    def test_full_chat_over_a_real_socket(self, server):
        p = OllamaProvider(model="tiny", base_url=server)
        assert p.health_check() is True
        assert p.complete("ping", []).text == "echo:ping"

    def test_unknown_model_over_a_real_socket(self, server):
        p = OllamaProvider(model="ghost", base_url=server)
        assert p.health_check() is False
        with pytest.raises(ProviderError, match="ollama pull ghost"):
            p.complete("ping", [])

    def test_nothing_listening_raises_unavailable(self):
        srv = HTTPServer(("127.0.0.1", 0), _FakeOllama)
        port = srv.server_address[1]
        srv.server_close()  # free the port so nothing answers
        p = OllamaProvider(model="tiny", base_url=f"http://127.0.0.1:{port}")
        with pytest.raises(ProviderUnavailableError):
            p.complete("ping", [])


@pytest.mark.real_e2e
def test_live_ollama_if_running():
    """Opt-in (`-m real_e2e`): talks to a real local Ollama and uses its first model."""
    probe = OllamaProvider()
    try:
        models = probe.list_models()
    except ProviderUnavailableError:
        pytest.skip("no Ollama server running")
    if not models:
        pytest.skip("Ollama is running but has no models installed")
    live = OllamaProvider(model=models[0])
    result = live.complete("Reply with the single word: ready", [])
    assert result.text
