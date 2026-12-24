"""Provider failover (ULTRON_PROVIDER_FALLBACK) and Ollama's thinking switch."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from ultron.config import Config, LLMConfig
from ultron.llm import available_fallbacks, build_provider
from ultron.llm.base import LLMProvider, ProviderResult, ToolCall, ToolResult
from ultron.llm.failover import FailoverProvider, parse_fallback_spec
from ultron.llm.ollama import OllamaProvider


class _Scripted(LLMProvider):
    name = "scripted"

    def __init__(self, label: str, fail: bool = False, calls: list | None = None) -> None:
        self.label = label
        self.fail = fail
        self.prompts: list[str | None] = []
        self.fed: list[list[ToolResult]] = []
        self.calls = calls or []

    def complete(self, text, tools):
        self.prompts.append(text)
        if self.fail:
            raise RuntimeError(f"{self.label} is down")
        if self.calls:
            return ProviderResult(text=None, tool_calls=[self.calls.pop(0)])
        return ProviderResult(text=f"{self.label} reply", tool_calls=[])

    def feed_tool_results(self, results):
        self.fed.append(results)

    def health_check(self):
        return not self.fail


def test_parse_fallback_spec_keeps_colons_in_model_names():
    assert parse_fallback_spec(" nvidia:a/b , ollama:qwen3:1.7b,,bad, nvidia:a/b") == [
        ("nvidia", "a/b"),
        ("ollama", "qwen3:1.7b"),
    ]


def test_available_fallbacks_drops_missing_keys_unknown_and_self():
    config = Config(
        llm=LLMConfig(
            provider="groq",
            model="m",
            groq_api_key="g",
            provider_fallback="groq:m,nvidia:n,nope:x,ollama:qwen3:1.7b",
        )
    )
    assert available_fallbacks(config) == [("ollama", "qwen3:1.7b")]


def test_build_provider_without_fallback_returns_the_plain_provider():
    config = Config(llm=LLMConfig(provider="groq", model="m", groq_api_key="g"))
    assert not isinstance(build_provider(config), FailoverProvider)


def test_build_provider_wraps_when_fallbacks_are_set():
    config = Config(
        llm=LLMConfig(
            provider="groq",
            model="m",
            groq_api_key="g",
            nvidia_api_key="n",
            provider_fallback="nvidia:nvidia/x,ollama:qwen3:1.7b",
        )
    )
    provider = build_provider(config)
    assert isinstance(provider, FailoverProvider)
    assert [s.label for s in provider._slots] == ["groq:m", "nvidia:nvidia/x", "ollama:qwen3:1.7b"]


def test_nvidia_uses_the_openai_compatible_client():
    from ultron.llm.openai_ import OpenAIProvider

    config = Config(llm=LLMConfig(provider="nvidia", model="nvidia/x", nvidia_api_key="n"))
    provider = build_provider(config)
    assert isinstance(provider, OpenAIProvider)


def test_failover_moves_on_and_replays_the_conversation():
    main = _Scripted("main")
    backup = _Scripted("backup")
    fo = FailoverProvider([("main", lambda: main), ("backup", lambda: backup)])

    assert fo.complete("my name is Vik", []).text == "main reply"
    main.fail = True
    assert fo.complete("what is my name?", []).text == "backup reply"
    assert fo.active_label == "backup"
    replayed = backup.prompts[-1]
    assert "my name is Vik" in replayed and "main reply" in replayed
    assert replayed.rstrip().endswith("what is my name?")

    # Next turn stays on the backup without replaying again.
    fo.complete("thanks", [])
    assert backup.prompts[-1] == "thanks"


def test_failover_mid_tool_loop_gives_the_backup_the_tool_results():
    call = ToolCall(id="1", name="get_time", arguments={})
    main = _Scripted("main", calls=[call])
    backup = _Scripted("backup")
    fo = FailoverProvider([("main", lambda: main), ("backup", lambda: backup)])

    first = fo.complete("what time is it?", [])
    assert first.tool_calls[0].name == "get_time"
    fo.feed_tool_results([ToolResult(call=call, output={"time": "10:00"})])
    assert main.fed  # the active provider got the results

    main.fail = True
    final = fo.complete(None, [])
    assert final.text == "backup reply"
    prompt = backup.prompts[-1]
    assert "what time is it?" in prompt and "10:00" in prompt and "get_time" in prompt


def test_failed_provider_is_skipped_during_cooldown_then_retried():
    main = _Scripted("main", fail=True)
    backup = _Scripted("backup")
    fo = FailoverProvider([("main", lambda: main), ("backup", lambda: backup)], cooldown_s=0)
    fo.complete("hi", [])
    main.fail = False
    # Cooldown 0: main is tried first again and catches up on the missed turns.
    assert fo.complete("again", []).text == "main reply"
    assert "hi" in main.prompts[-1] and "backup reply" in main.prompts[-1]


def test_all_providers_failing_raises_the_last_error():
    fo = FailoverProvider(
        [("a", lambda: _Scripted("a", fail=True)), ("b", lambda: _Scripted("b", fail=True))]
    )
    with pytest.raises(RuntimeError, match="b is down"):
        fo.complete("hi", [])


# ---------------------------------------------------------------- Ollama think


def _ollama(handler: Any, **kwargs: Any) -> OllamaProvider:
    client = httpx.Client(base_url="http://ollama.test", transport=httpx.MockTransport(handler))
    return OllamaProvider(model="qwen3:1.7b", client=client, **kwargs)


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"message": {"role": "assistant", "content": "hi"}})


def test_ollama_turns_thinking_off_by_default(monkeypatch):
    monkeypatch.delenv("ULTRON_OLLAMA_THINK", raising=False)
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.append(json.loads(request.content))
        return _ok(request)

    _ollama(handler).complete("hello", [])
    assert seen[0]["think"] is False
    assert seen[0]["options"]["num_ctx"] == 8192


def test_ollama_thinking_can_be_turned_on(monkeypatch):
    monkeypatch.setenv("ULTRON_OLLAMA_THINK", "true")
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        seen.append(json.loads(request.content))
        return _ok(request)

    _ollama(handler).complete("hello", [])
    assert seen[0]["think"] is True


def test_ollama_drops_think_for_models_that_reject_it():
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content)
        bodies.append(body)
        if "think" in body:
            return httpx.Response(400, json={"error": "\"llama3\" does not support thinking"})
        return _ok(request)

    provider = _ollama(handler, think=False)
    assert provider.complete("hello", []).text == "hi"
    assert "think" in bodies[0] and "think" not in bodies[1]
    provider.complete("again", [])
    assert "think" not in bodies[2]
