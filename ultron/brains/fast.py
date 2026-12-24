"""Fast Brain: conversation and quick answers.

Handles greetings, small talk, general-knowledge questions and quick lookups
(time, system info, memory, notes, reminders). It writes the final summary
for multi-step plans too. Before this brain existed, "fast" requests were sent
to the Research Brain, which discarded the model's text and replied
"No findings collected." to a plain "hi".
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from ultron.agents import AgentCapability, AgentSpec, BaseAgent
from ultron.brains._loop import ToolStep, run_tool_loop
from ultron.llm.base import LLMProvider
from ultron.tools import Tool

FAST_SYSTEM_PROMPT = """You are JARVIS, a precise personal AI assistant running on the user's computer.
Answer clearly and briefly. Use a tool only when the answer depends on live data
(current time, system state, the user's memory, notes, reminders or calendar).
Never claim you performed an action on the computer; you only answer and look things up."""

FAST_TOOLS = [
    "get_current_time",
    "get_system_info",
    "get_battery_status",
    "recall",
    "list_memories",
    "remember",
    "list_notes",
    "search_notes",
    "list_reminders",
    "list_calendar_events",
]


@dataclass
class FastResult:
    request: str
    answer: str
    steps: list[ToolStep] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "request": self.request,
            "answer": self.answer,
            "steps": [s.to_dict() for s in self.steps],
        }


class FastBrain(BaseAgent):
    """Conversational brain with a small set of read-mostly tools."""

    system_prompt = FAST_SYSTEM_PROMPT

    def __init__(
        self,
        provider: LLMProvider,
        tools: list[Tool],
        max_iterations: int = 4,
        tool_executor: Any | None = None,
    ) -> None:
        spec = AgentSpec(
            name="fast",
            description="Conversation, quick answers and lookups",
            capabilities=[AgentCapability.GENERAL],
            allowed_tools=FAST_TOOLS,
            max_iterations=max_iterations,
        )
        super().__init__(provider, tools, spec)
        self._tool_executor = tool_executor

    def answer(self, user_text: str, use_tools: bool = True) -> FastResult:
        loop = run_tool_loop(
            self._provider,
            user_text,
            self._get_tools() if use_tools else [],
            tool_executor=self._tool_executor,
            max_iterations=self._spec.max_iterations,
        )
        return FastResult(request=user_text, answer=loop.answer, steps=loop.steps)

    def run(self, user_text: str, context: dict[str, Any] | None = None) -> str:
        return json.dumps(self.answer(user_text).to_dict(), ensure_ascii=False, default=str)


__all__ = ["FastBrain", "FastResult", "FAST_SYSTEM_PROMPT"]
