"""Computer Brain for JARVIS Phase 7 - Multi-Model Specialized Brain Architecture.

The Computer Brain is responsible for:
- Understanding computer-control goals
- Determining required actions
- Using existing browser/keyboard/mouse/application tools
- Inspecting results
- Recovering from expected failures
- Requesting verification

The Computer Brain respects all existing risk classification and permission
requirements. It does NOT have unrestricted OS access.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, cast

from ultron.agents import AgentCapability, AgentSpec, BaseAgent
from ultron.brains._loop import ToolStep, run_tool_loop
from ultron.llm.base import LLMProvider
from ultron.tools import Tool

logger = logging.getLogger("ultron.brains.computer")

COMPUTER_SYSTEM_PROMPT = """You are the Computer Brain for JARVIS. Your role is to control the computer to accomplish user tasks.

You can control apps, windows, the browser, mouse and keyboard, files, clipboard, volume, notifications, reminders, notes, calendar and scheduled automations.

Rules:
- Use the tools to actually perform the action; never claim an action happened unless a tool result shows it
- After acting, check the result (for example list_windows, list_processes, read_page, take_screenshot) when it is cheap to do so
- If a tool result contains an error or launched/success = false, say clearly that it failed and why
- Risky actions ask the user for approval; if approval is denied, stop and say so
- Finish with a short plain-text report of what was done"""

# Empty list = every registered tool except the ones excluded below.
COMPUTER_TOOLS: list[str] = []
# Tools that need external services that are not part of this install.
COMPUTER_EXCLUDED_TOOLS = {"agenticseek_task", "vane_search"}

# Always offered: enough to act and to check the result of an action.
COMPUTER_BASE_TOOLS = (
    "open_app",
    "close_app",
    "open_url",
    "list_windows",
    "get_active_window",
    "list_processes",
    "take_screenshot",
    "type_text",
    "press_key",
    "navigate_url",
    "read_page",
    "show_desktop_notification",
)
# Sending all ~100 tool definitions on every call is rejected as too large by
# some providers (Groq: HTTP 413) and worsens tool choice. The request picks
# the relevant ones on top of the base set.
COMPUTER_MAX_TOOLS = 30
# Offered only when the request names them (phrase match), never from loose
# word overlap: they make sound, use the microphone, send the screen to an
# outside AI service, or are disruptive.
COMPUTER_EXPLICIT_ONLY = {
    "speak",
    "listen",
    "enable_wake_word",
    "vision_analyze",
    "play_song",
    "system_shutdown",
    "lock_workstation",
    "empty_recycle_bin",
}


@dataclass
class ComputerAction:
    """A computer control action."""

    action_type: str
    target: str
    result: str = ""
    success: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_type": self.action_type,
            "target": self.target,
            "result": self.result,
            "success": self.success,
            "error": self.error,
        }


@dataclass
class ComputerResult:
    """Result of a computer control task."""

    task: str
    actions: list[ComputerAction]
    summary: str = ""
    answer: str = ""
    steps: list[ToolStep] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "actions": [a.to_dict() for a in self.actions],
            "summary": self.summary,
            "answer": self.answer,
            "steps": [s.to_dict() for s in self.steps],
        }


class ComputerBrain(BaseAgent):
    """Specialized agent for computer control tasks."""

    system_prompt = COMPUTER_SYSTEM_PROMPT

    def __init__(
        self,
        provider: LLMProvider,
        tools: list[Tool],
        max_iterations: int = 12,
        tool_executor: Any | None = None,
    ) -> None:
        spec = AgentSpec(
            name="computer",
            description="Computer control, browser automation, application management",
            capabilities=[AgentCapability.GENERAL],
            allowed_tools=COMPUTER_TOOLS,
            max_iterations=max_iterations,
        )
        super().__init__(provider, tools, spec)
        self._tool_executor = tool_executor

    def _get_tools(self) -> list[Tool]:
        return [t for t in super()._get_tools() if t.name not in COMPUTER_EXCLUDED_TOOLS]

    def select_tools(self, user_text: str) -> list[Tool]:
        """The base set plus the tools whose metadata matches the request."""
        from ultron.tools.catalog import default_catalog

        # Score only the request itself, not the conversation context or the
        # earlier-step results the orchestrator prepends (that noise pulled in
        # speak and vision_analyze for "set the volume to 26 percent").
        for marker in ("Current request:", "Your step:"):
            if marker in user_text:
                user_text = user_text.split(marker, 1)[1].split("\nResults of earlier steps", 1)[0]
        available = {t.name: t for t in self._get_tools()}
        chosen: list[str] = [n for n in COMPUTER_BASE_TOOLS if n in available]
        catalog = default_catalog()
        for name, _phrase in catalog.match_phrases(user_text):
            if name in available and name not in chosen:
                chosen.append(name)
        scored = [
            (n, sc)
            for n, sc, _ov in catalog.score_tokens(user_text)
            if n in available and n not in COMPUTER_EXPLICIT_ONLY
        ]
        if scored:
            best = scored[0][1]
            for name, score in scored:
                if score >= best * 0.4 and name not in chosen:
                    chosen.append(name)
        return [available[n] for n in chosen[:COMPUTER_MAX_TOOLS]]

    def execute(self, user_text: str, context: dict[str, Any] | None = None) -> ComputerResult:
        """Perform a computer task with tools; each action carries its real outcome."""
        loop = run_tool_loop(
            self._provider,
            user_text,
            self.select_tools(user_text),
            tool_executor=self._tool_executor,
            max_iterations=self._spec.max_iterations,
        )
        actions = [
            ComputerAction(
                action_type=self._infer_action_type(step.tool),
                target=self._get_target(step.tool, step.arguments),
                result=str(step.output)[:500],
                success=step.ok,
                error=step.error,
            )
            for step in loop.steps
        ]
        if loop.answer:
            actions.append(
                ComputerAction(action_type="response", target="", result=loop.answer, success=True)
            )
        return ComputerResult(
            task=user_text,
            actions=actions,
            summary=self._generate_summary([a for a in actions if a.action_type != "response"]),
            answer=loop.answer,
            steps=loop.steps,
        )

    def _infer_action_type(self, tool_name: str) -> str:
        if "open" in tool_name:
            return "open"
        if "close" in tool_name:
            return "close"
        if "screenshot" in tool_name:
            return "screenshot"
        if "url" in tool_name or "browse" in tool_name:
            return "navigate"
        if "clipboard" in tool_name:
            return "clipboard"
        if "system" in tool_name or "info" in tool_name:
            return "info"
        return "unknown"

    def _get_target(self, tool_name: str, arguments: dict[str, Any]) -> str:
        # Model-supplied tool arguments: path/url/app are strings by contract.
        if "path" in arguments:
            return cast(str, arguments["path"])
        if "url" in arguments:
            return cast(str, arguments["url"])
        if "app" in arguments:
            return cast(str, arguments["app"])
        if "app_name" in arguments:
            return cast(str, arguments["app_name"])
        return tool_name

    def _generate_summary(self, actions: list[ComputerAction]) -> str:
        successful = [a for a in actions if a.success]
        failed = [a for a in actions if not a.success]

        parts = []
        if successful:
            parts.append(f"{len(successful)} actions succeeded")
        if failed:
            parts.append(f"{len(failed)} actions failed")

        return "; ".join(parts) if parts else "No actions performed"

    def run(self, user_text: str, context: dict[str, Any] | None = None) -> str:
        """Execute computer control task - returns JSON result as string."""
        result = self.execute(user_text, context)
        return json.dumps(result.to_dict(), ensure_ascii=False, default=str)


__all__ = ["ComputerBrain", "ComputerAction", "ComputerResult"]
