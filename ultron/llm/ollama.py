"""Ollama provider: local models served by ``ollama serve``.

Talks to Ollama's native HTTP API (https://github.com/ollama/ollama/blob/main/docs/api.md):

* ``GET  /api/tags``  lists installed models (discovery, health check);
* ``POST /api/chat``  non-streaming chat with optional tool calling.

No API key is needed. Nothing here fabricates output: if the server is down or
the model is missing, a typed ``ProviderError`` explains what to do.

The ``LLMProvider`` interface is request/response (``complete`` returns one
``ProviderResult``), so responses are requested with ``stream=false``.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from typing import TYPE_CHECKING, Any

import httpx

from ultron.errors import (
    MalformedResponseError,
    ProviderError,
    ProviderServerError,
    ProviderUnavailableError,
    TimeoutError,
)
from ultron.llm.base import LLMProvider, ProviderResult, ToolCall, ToolResult

if TYPE_CHECKING:
    from ultron.tools.base import ToolSpec

logger = logging.getLogger("ultron.llm.ollama")

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "llama3.1"
BASE_URL_ENV = "OLLAMA_HOST"


def resolve_base_url(explicit: str | None = None) -> str:
    """Pick the server URL: explicit value, then ``OLLAMA_HOST``, then the default.

    ``OLLAMA_HOST`` may be a bare ``host:port`` (Ollama's own convention).
    """
    value = (explicit or os.environ.get(BASE_URL_ENV, "")).strip() or DEFAULT_BASE_URL
    if "://" not in value:
        value = f"http://{value}"
    # 0.0.0.0 is a bind address, not something a client can connect to.
    value = value.replace("//0.0.0.0", "//127.0.0.1")
    return value.rstrip("/")


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return default
    return value not in ("0", "false", "no", "off")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


class OllamaProvider(LLMProvider):
    """Provider for a local (or LAN) Ollama server."""

    name = "ollama"

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        system_prompt: str | None = None,
        temperature: float = 0.3,
        base_url: str | None = None,
        timeout: float = 300.0,
        client: httpx.Client | None = None,
        think: bool | None = None,
        num_ctx: int | None = None,
    ) -> None:
        self._model = model
        # Reasoning models (qwen3, deepseek-r1, ...) think before answering by
        # default. On a CPU-only PC that took 214 s for one short answer
        # (qwen3:1.7b, i5-6400T) versus 2-8 s with thinking off, so it is off
        # unless ULTRON_OLLAMA_THINK=true.
        self._think = _env_bool("ULTRON_OLLAMA_THINK", False) if think is None else think
        self._think_supported = True
        # Ollama's default context (2-4k tokens) cuts off a prompt that carries
        # 15-30 tool definitions plus the conversation.
        self._num_ctx = num_ctx or _env_int("ULTRON_OLLAMA_NUM_CTX", 8192)
        self._system_prompt = system_prompt
        self._temperature = temperature
        self._base_url = resolve_base_url(base_url)
        # Generous: the first request after idle loads the model into memory.
        self._timeout = timeout
        self._client = client or httpx.Client(
            base_url=self._base_url,
            headers={"Content-Type": "application/json"},
            timeout=httpx.Timeout(timeout, connect=5.0),
        )
        self._messages: list[dict[str, Any]] = []

    # ── Discovery & health ─────────────────────────────────────────

    @property
    def base_url(self) -> str:
        return self._base_url

    def list_models(self) -> list[str]:
        """Names of the models installed on the server (``/api/tags``).

        Raises ``ProviderUnavailableError`` if the server cannot be reached.
        """
        data = self._get_json("/api/tags")
        models = data.get("models")
        if not isinstance(models, list):
            raise MalformedResponseError(
                "Ollama /api/tags returned no 'models' list", provider=self.name
            )
        return [m["name"] for m in models if isinstance(m, dict) and m.get("name")]

    def health_check(self) -> bool:
        """True only if the server answers *and* the configured model is installed."""
        try:
            installed = self.list_models()
        except ProviderError:
            return False
        return self._model_installed(installed)

    def _model_installed(self, installed: list[str]) -> bool:
        wanted = self._model
        if wanted in installed:
            return True
        # "llama3.1" means "llama3.1:latest" to Ollama.
        return ":" not in wanted and f"{wanted}:latest" in installed

    # ── Conversation ───────────────────────────────────────────────

    def complete(self, text: str | None, tools: list[ToolSpec]) -> ProviderResult:
        if self._system_prompt and not self._messages:
            self._messages.append({"role": "system", "content": self._system_prompt})
        if text is not None:
            self._messages.append({"role": "user", "content": text})

        payload: dict[str, Any] = {
            "model": self._model,
            "messages": self._messages,
            "stream": False,
            "options": {"temperature": self._temperature, "num_ctx": self._num_ctx},
        }
        if self._think_supported:
            payload["think"] = self._think
        if tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": spec.parameters,
                    },
                }
                for spec in tools
            ]

        try:
            data = self._post_json("/api/chat", payload)
        except ProviderError as exc:
            # Models without a thinking mode can reject the "think" field.
            if "think" in payload and "think" in str(exc).lower():
                self._think_supported = False
                payload.pop("think")
                data = self._post_json("/api/chat", payload)
            else:
                raise
        return self._parse_response(data)

    def feed_tool_results(self, results: list[ToolResult]) -> None:
        for result in results:
            self._messages.append(
                {
                    "role": "tool",
                    "tool_name": result.call.name,
                    "content": result.output,
                }
            )

    def _parse_response(self, data: dict[str, Any]) -> ProviderResult:
        message = data.get("message")
        if not isinstance(message, dict):
            raise MalformedResponseError(
                "Ollama /api/chat response had no 'message' object",
                provider=self.name,
                model=self._model,
            )

        content = message.get("content")
        text = content if isinstance(content, str) and content else None
        raw_calls = message.get("tool_calls") or []

        # Keep the assistant turn verbatim so the model sees its own tool calls.
        assistant_turn: dict[str, Any] = {"role": "assistant", "content": content or ""}
        if raw_calls:
            assistant_turn["tool_calls"] = raw_calls
        self._messages.append(assistant_turn)

        tool_calls: list[ToolCall] = []
        for raw in raw_calls:
            fn = raw.get("function", {}) if isinstance(raw, dict) else {}
            name = fn.get("name")
            if not isinstance(name, str) or not name:
                logger.warning("Ignoring Ollama tool call without a name: %r", raw)
                continue
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    logger.warning("Ollama tool call %s had unparsable arguments", name)
                    args = {}
            if not isinstance(args, dict):
                args = {}
            # Ollama does not issue call ids; the agent loop needs a stable one.
            tool_calls.append(
                ToolCall(
                    id=str(raw.get("id") or f"call_{uuid.uuid4().hex[:12]}"),
                    name=name,
                    arguments=args,
                )
            )

        return ProviderResult(text=text, tool_calls=tool_calls)

    # ── HTTP plumbing ──────────────────────────────────────────────

    def _get_json(self, path: str) -> dict[str, Any]:
        return self._request("GET", path, None)

    def _post_json(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", path, payload)

    def _request(self, method: str, path: str, payload: dict[str, Any] | None) -> dict[str, Any]:
        try:
            if method == "GET":
                response = self._client.get(path)
            else:
                response = self._client.post(path, json=payload)
        except httpx.ConnectError as exc:
            raise ProviderUnavailableError(
                f"Ollama is not reachable at {self._base_url}. "
                "Start it with `ollama serve` (or set OLLAMA_HOST).",
                provider=self.name,
                model=self._model,
                retryable=True,
            ) from exc
        except httpx.TimeoutException as exc:
            raise TimeoutError(
                f"Ollama did not answer within {self._timeout:.0f}s "
                f"(model {self._model!r} may still be loading).",
                provider=self.name,
                model=self._model,
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError(
                f"Ollama request failed: {type(exc).__name__}",
                provider=self.name,
                model=self._model,
                retryable=True,
            ) from exc

        if response.status_code == 404:
            # Only a chat request names a model; a 404 elsewhere is a wrong endpoint.
            message = (
                self._not_found_message()
                if method == "POST"
                else f"Ollama endpoint {path} not found; is this an Ollama server?"
            )
            raise ProviderError(
                message,
                provider=self.name,
                model=self._model,
                retryable=False,
            )
        if response.status_code >= 500:
            raise ProviderServerError(
                f"Ollama server error (HTTP {response.status_code}): {self._error_text(response)}",
                provider=self.name,
                model=self._model,
                retryable=True,
            )
        if response.status_code >= 400:
            raise ProviderError(
                f"Ollama rejected the request (HTTP {response.status_code}): "
                f"{self._error_text(response)}",
                provider=self.name,
                model=self._model,
                retryable=False,
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise MalformedResponseError(
                "Ollama returned a non-JSON response", provider=self.name, model=self._model
            ) from exc
        if not isinstance(data, dict):
            raise MalformedResponseError(
                "Ollama returned an unexpected JSON shape", provider=self.name, model=self._model
            )
        return data

    def _not_found_message(self) -> str:
        """Explain a 404 using the real list of installed models when available."""
        try:
            installed = self.list_models()
        except ProviderError:
            installed = []
        hint = (
            f" Installed models: {', '.join(installed)}."
            if installed
            else " No models are installed."
        )
        return (
            f"Ollama has no model named {self._model!r}. "
            f"Install it with `ollama pull {self._model}`, or set ULTRON_MODEL.{hint}"
        )

    @staticmethod
    def _error_text(response: httpx.Response) -> str:
        try:
            body = response.json()
            error = body.get("error") if isinstance(body, dict) else None
            if isinstance(error, str):
                return error[:300]
        except ValueError:
            pass
        return response.text[:300]


__all__ = ["DEFAULT_BASE_URL", "OllamaProvider", "resolve_base_url"]
