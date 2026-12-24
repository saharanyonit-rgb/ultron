"""Provider failover that keeps the conversation when it switches models.

``ULTRON_PROVIDER_FALLBACK`` lists backup providers, tried in order when the
main one fails (rate limit, outage, bad key, timeout)::

    ULTRON_PROVIDER_FALLBACK=nvidia:nvidia/nemotron-3.5-super-vl-120b-a12b,ollama:qwen3:1.7b

Each entry is ``provider:model``; the model may itself contain ``:``.

Why not ``ProviderRouter``: every provider keeps its own conversation buffer,
so a plain switch hands the backup model the next message with none of the
earlier turns (or, mid tool-loop, nothing at all). ``FailoverProvider``
records a plain-text transcript and gives a newly used (or recovered) model
the turns it missed before the new request.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from ultron.llm.base import LLMProvider, ProviderResult, ToolResult

logger = logging.getLogger("ultron.llm.failover")

_MAX_TRANSCRIPT_ENTRIES = 60
_MAX_REPLAY_CHARS = 6000


def parse_fallback_spec(spec: str) -> list[tuple[str, str]]:
    """``"nvidia:model-a, ollama:qwen3:1.7b"`` -> ``[("nvidia", "model-a"), ("ollama", "qwen3:1.7b")]``."""
    entries: list[tuple[str, str]] = []
    for raw in (spec or "").split(","):
        item = raw.strip()
        if not item or ":" not in item:
            continue
        provider, model = item.split(":", 1)
        provider, model = provider.strip().lower(), model.strip()
        if provider and model and (provider, model) not in entries:
            entries.append((provider, model))
    return entries


@dataclass
class _Slot:
    label: str
    factory: Callable[[], LLMProvider]
    instance: LLMProvider | None = None
    synced: int = 0  # transcript entries this instance has seen
    down_until: float = 0.0
    failures: int = field(default=0)


class FailoverProvider(LLMProvider):
    """Tries providers in order; replays missed turns to a model it switches to."""

    name = "failover"

    def __init__(
        self,
        slots: list[tuple[str, Callable[[], LLMProvider]]],
        cooldown_s: float = 300.0,
    ) -> None:
        if not slots:
            raise ValueError("FailoverProvider needs at least one provider")
        self._slots = [_Slot(label=label, factory=factory) for label, factory in slots]
        self._cooldown_s = cooldown_s
        self._transcript: list[str] = []
        self._active: _Slot | None = None

    # -- info ---------------------------------------------------------------

    @property
    def active_label(self) -> str:
        return (self._active or self._slots[0]).label

    def _instance(self, slot: _Slot) -> LLMProvider:
        if slot.instance is None:
            slot.instance = slot.factory()
            slot.synced = 0
        return slot.instance

    # -- LLMProvider --------------------------------------------------------

    def complete(self, text: str | None, tools: list[Any]) -> ProviderResult:
        now = time.monotonic()
        candidates = [s for s in self._slots if s.down_until <= now] or list(self._slots)
        last_error: Exception | None = None

        for slot in candidates:
            prompt = text
            missed = self._transcript[slot.synced :]
            if missed:
                history = "\n".join(missed)[-_MAX_REPLAY_CHARS:]
                prompt = (
                    "Earlier in this conversation (handled by another model):\n"
                    f"{history}\n\n"
                    + (
                        text
                        if text is not None
                        else "Continue the task from the tool results above and reply."
                    )
                )
            try:
                provider = self._instance(slot)
                result = provider.complete(prompt, tools)
            except Exception as exc:  # any failure: try the next provider
                last_error = exc
                slot.failures += 1
                slot.down_until = time.monotonic() + self._cooldown_s
                # Its buffer may now hold a half-finished exchange; rebuild it
                # from the transcript when it is used again.
                slot.instance = None
                logger.warning(
                    "Provider %s failed (%s); trying the next one", slot.label, str(exc)[:200]
                )
                continue

            if slot is not (self._active or self._slots[0]) or missed:
                logger.info("Now answering with %s", slot.label)
            if text is not None:
                self._record(f"user: {text}")
            self._record(_describe(result))
            slot.synced = len(self._transcript)
            self._active = slot
            return result

        assert last_error is not None
        raise last_error

    def feed_tool_results(self, results: list[ToolResult]) -> None:
        self._record(
            "tool results: " + "; ".join(f"{r.call.name} -> {str(r.output)[:800]}" for r in results)
        )
        slot = self._active or self._slots[0]
        if slot.instance is not None:
            slot.instance.feed_tool_results(results)
            slot.synced = len(self._transcript)

    def health_check(self) -> bool:
        for slot in self._slots:
            try:
                if self._instance(slot).health_check():
                    return True
            except Exception:
                continue
        return False

    def supports_vision(self) -> bool:
        try:
            return self._instance(self._active or self._slots[0]).supports_vision()
        except Exception:
            return False

    def analyze_image(self, image_path: str, prompt: str) -> str:
        last: Exception | None = None
        for slot in self._slots:
            try:
                provider = self._instance(slot)
                if provider.supports_vision():
                    return provider.analyze_image(image_path, prompt)
            except Exception as exc:
                last = exc
        if last:
            raise last
        raise NotImplementedError("No configured provider supports vision analysis")

    # -- internals ----------------------------------------------------------

    def _record(self, entry: str) -> None:
        self._transcript.append(entry)
        overflow = len(self._transcript) - _MAX_TRANSCRIPT_ENTRIES
        if overflow > 0:
            del self._transcript[:overflow]
            for slot in self._slots:
                slot.synced = max(0, slot.synced - overflow)


def _describe(result: ProviderResult) -> str:
    parts = []
    if result.text:
        parts.append(result.text)
    for call in result.tool_calls:
        parts.append(f"[called {call.name}({json.dumps(call.arguments, default=str)[:300]})]")
    return "assistant: " + (" ".join(parts) or "(no reply)")


__all__ = ["FailoverProvider", "parse_fallback_spec"]
