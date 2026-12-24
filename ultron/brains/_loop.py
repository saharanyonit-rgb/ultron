"""Shared tool-calling loop for the specialized brains.

Every brain that uses tools (research, coding, computer, fast) runs the same
loop: ask the model, run the tool calls it makes, feed the results back, and
stop when the model answers without calling a tool.

Two rules matter for honesty:
- The model's final text is kept and returned as the answer.
- A tool step only counts as successful when its output does not report a
  failure (an ``error`` field, ``launched/success/ok == False``, a denied
  permission). The old brains marked every step that did not raise as a
  success, so "Notepad is now open" could be reported for a launch that failed.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from ultron.llm.base import LLMProvider, ToolResult
from ultron.tools import Tool

logger = logging.getLogger("ultron.brains.loop")

_FAILURE_FLAGS = ("launched", "success", "ok", "opened_ok", "allowed")


def output_failed(output: Any) -> str | None:
    """Return a failure reason if a tool output reports failure, else None."""
    if isinstance(output, dict):
        err = output.get("error")
        if err:
            return str(err)
        for flag in _FAILURE_FLAGS:
            if flag in output and output[flag] is False:
                return f"{flag}=False"
        status = output.get("status")
        if isinstance(status, str) and status.lower() in ("error", "failed", "denied"):
            return f"status={status}"
    if isinstance(output, str) and output.lower().startswith(("error:", "tool not available")):
        return output[:300]
    return None


@dataclass
class ToolStep:
    """One tool call made by a brain, with its real outcome."""

    tool: str
    arguments: dict[str, Any]
    output: Any
    ok: bool
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "arguments": self.arguments,
            "output": _short(self.output, 1500),
            "ok": self.ok,
            "error": self.error,
        }

    def evidence(self) -> str:
        state = "OK" if self.ok else f"FAILED ({self.error})"
        return f"{self.tool}({_short(self.arguments, 200)}) -> {state}: {_short(self.output, 600)}"


@dataclass
class ToolLoopResult:
    answer: str = ""
    steps: list[ToolStep] = field(default_factory=list)
    iterations: int = 0
    hit_iteration_limit: bool = False

    @property
    def failed_steps(self) -> list[ToolStep]:
        return [s for s in self.steps if not s.ok]


def _short(value: Any, limit: int) -> str:
    try:
        text = value if isinstance(value, str) else json.dumps(value, default=str)
    except (TypeError, ValueError):
        text = str(value)
    return text if len(text) <= limit else text[:limit] + "…"


# Cap on what one tool result may add to the conversation. A full web page or
# file can be tens of thousands of characters; sent whole, it overflows small
# context windows and provider request limits (Groq rejected a research step
# with HTTP 413 after one fetch_webpage call).
MAX_TOOL_OUTPUT_CHARS = 6000


def _serialize(output: Any) -> str:
    if isinstance(output, str):
        text = output
    else:
        try:
            text = json.dumps(output, default=str, ensure_ascii=False)
        except (TypeError, ValueError):
            text = str(output)
    if len(text) > MAX_TOOL_OUTPUT_CHARS:
        text = (
            text[:MAX_TOOL_OUTPUT_CHARS]
            + f"... [truncated: {len(text) - MAX_TOOL_OUTPUT_CHARS} more characters]"
        )
    return text


def run_tool_loop(
    provider: LLMProvider,
    user_text: str,
    tools: list[Tool],
    tool_executor: Any | None = None,
    max_iterations: int = 8,
    time_budget_s: float = 180.0,
) -> ToolLoopResult:
    """Run the model ↔ tools loop until the model answers in plain text.

    Stops calling tools after ``max_iterations`` rounds or ``time_budget_s``
    seconds, whichever comes first, and asks the model for a plain report.
    """
    tool_specs = [t.spec for t in tools]
    tool_map = {t.name: t for t in tools}
    result = ToolLoopResult()
    deadline = time.monotonic() + time_budget_s

    for iteration in range(max_iterations):
        if iteration and time.monotonic() > deadline:
            logger.warning("Tool loop time budget (%.0fs) used up", time_budget_s)
            break
        result.iterations = iteration + 1
        reply = provider.complete(user_text if iteration == 0 else None, tool_specs)

        if not reply.tool_calls:
            result.answer = (reply.text or "").strip()
            return result

        fed: list[ToolResult] = []
        for call in reply.tool_calls:
            args = dict(call.arguments or {})
            if call.name not in tool_map:
                output: Any = {"error": f"Tool not available to this brain: {call.name}"}
            else:
                try:
                    if tool_executor is not None:
                        exec_result = tool_executor.execute(call.name, args)
                        output = exec_result.output
                        if exec_result.error:
                            output = {"error": exec_result.error}
                    else:
                        output = tool_map[call.name].run(**args)
                except Exception as exc:  # tool crashed: report, keep going
                    logger.error("Tool %s raised: %s", call.name, exc)
                    output = {"error": f"{type(exc).__name__}: {exc}"}
            reason = output_failed(output)
            result.steps.append(
                ToolStep(
                    tool=call.name, arguments=args, output=output, ok=reason is None, error=reason
                )
            )
            fed.append(ToolResult(call=call, output=_serialize(output)))

        provider.feed_tool_results(fed)

    # Ran out of iterations while the model still wanted tools.
    result.hit_iteration_limit = True
    try:
        final = provider.complete(
            "Stop calling tools now. In plain text, report exactly what was done, "
            "what failed, and what is still left.",
            [],
        )
        result.answer = (final.text or "").strip()
    except Exception as exc:  # pragma: no cover - provider failure on wrap-up
        logger.warning("Wrap-up call failed: %s", exc)
    return result


__all__ = ["ToolStep", "ToolLoopResult", "run_tool_loop", "output_failed"]
