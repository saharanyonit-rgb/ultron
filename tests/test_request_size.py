"""Requests must stay small: no-match turns get a bounded tool set, and a 413 is explained."""

from __future__ import annotations

import json

import httpx
import pytest

from ultron.core.agent import CORE_TOOL_NAMES, Agent
from ultron.errors import ProviderError
from ultron.llm.base import LLMProvider
from ultron.llm.openai_ import OpenAIProvider
from ultron.tools import ToolRegistry


class _NullProvider(LLMProvider):
    name = "null"

    def complete(self, text, tools):  # pragma: no cover - never called here
        raise AssertionError

    def feed_tool_results(self, results):  # pragma: no cover
        raise AssertionError


@pytest.fixture(scope="module")
def agent() -> Agent:
    return Agent(provider=_NullProvider(), tools=ToolRegistry().all(), audit_log=None)  # type: ignore[arg-type]


def _chars(tools) -> int:
    return len(
        json.dumps(
            [
                {
                    "name": t.spec.name,
                    "description": t.spec.description,
                    "parameters": t.spec.parameters,
                }
                for t in tools
            ]
        )
    )


@pytest.mark.parametrize("text", ["hi", "What can you do?", "xyzzy plugh", "tell me a joke"])
def test_unmatched_requests_get_the_small_core_set(agent, text):
    tools = agent.relevant_tools(text)
    total = len(agent.registry.all())
    assert 0 < len(tools) < total / 4
    assert {t.name for t in tools} <= set(CORE_TOOL_NAMES)


def test_core_tools_exist_in_the_registry(agent):
    registered = {t.name for t in agent.registry.all()}
    assert set(CORE_TOOL_NAMES) <= registered, set(CORE_TOOL_NAMES) - registered


def test_no_turn_offers_anywhere_near_the_whole_catalog(agent):
    full = _chars(agent.registry.all())
    for text in ["hi", "take a screenshot", "write a python file", "weather and news", "xyzzy"]:
        assert _chars(agent.relevant_tools(text)) < full / 4, text


def test_explicit_tool_request_still_gets_that_tool(agent):
    assert "take_screenshot" in [t.name for t in agent.relevant_tools("take a screenshot")]


def test_registry_without_core_tools_is_still_bounded():
    registry = ToolRegistry()
    others = [t for t in registry.all() if t.name not in CORE_TOOL_NAMES]
    small = Agent(provider=_NullProvider(), tools=others, audit_log=None)  # type: ignore[arg-type]
    assert len(small.relevant_tools("zzz qqq", max_tools=10)) <= 10


def test_413_becomes_an_explained_provider_error():
    transport = httpx.MockTransport(lambda r: httpx.Response(413, text="too big"))
    provider = OpenAIProvider(api_key="k", model="m", base_url="http://x.test/v1")
    provider._client = httpx.Client(base_url="http://x.test/v1", transport=transport)
    with pytest.raises(ProviderError, match="too large") as info:
        provider.complete("hi", [])
    assert info.value.retryable is False


def test_optional_params_accept_null_in_the_declared_schema():
    from ultron.llm.openai_ import _nullable_optionals

    out = _nullable_optionals(
        {
            "type": "object",
            "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
            "required": ["a"],
        }
    )
    assert out["properties"]["a"]["type"] == "string"
    assert out["properties"]["b"]["type"] == ["string", "null"]


def test_null_optional_argument_is_ignored_by_the_executor():
    from ultron.tools import ToolExecutor

    registry = ToolRegistry()
    result = ToolExecutor(registry=registry).execute("get_current_time", {"timezone": None})
    assert result.error is None, result.error
