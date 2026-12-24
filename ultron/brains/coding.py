"""Coding Brain for JARVIS Phase 7 - Multi-Model Specialized Brain Architecture.

The Coding Brain is responsible for:
- Inspecting repositories
- Understanding existing code
- Identifying bugs
- Creating implementation plans
- Modifying code through approved tools
- Running tests
- Inspecting failures
- Fixing problems
- Reporting evidence

The Coding Brain uses the existing ToolRegistry and must NOT
use unrestricted subprocess/system calls outside the tool architecture.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from ultron.agents import AgentCapability, AgentSpec, BaseAgent
from ultron.brains._loop import ToolStep, run_tool_loop
from ultron.llm.base import LLMProvider
from ultron.tools import Tool

logger = logging.getLogger("ultron.brains.coding")

CODING_SYSTEM_PROMPT = """You are the Coding Brain for JARVIS. Your role is to analyze code, implement features, and fix bugs.

You can read, search and write files, inspect git, and run commands (commands always need the user's approval).

Rules:
- Always read existing code before modifying it
- Use search to find relevant code
- Read the original before overwriting a file
- Prefer the lowest-risk tool that does the job (create_file / read_file before the *_full tools,
  file tools before shell commands); risky tools make the user approve the action
- When asked only to write or explain code, answer directly with the code; do not create files unless asked
- Report what you found and what you changed, including anything that failed
- All changes must go through the tools"""

CODING_TOOLS = [
    "read_file",
    "create_file",
    "search_files",
    "read_file_full",
    "write_file_full",
    "list_directory_full",
    "search_files_full",
    "copy_file_full",
    "move_file_full",
    "git_status",
    "git_log",
    "git_diff",
    "git_branch",
    "git_commit",
    "github_search",
    "github_clone",
    "execute_command",
    "execute_powershell",
    "parse_json",
    "query_json",
    "parse_csv",
    "query_database",
    "list_tables",
    "create_table",
    "generate_ui",
    "search_ui_design",
    "get_current_time",
]

_WRITE_TOOLS = {"create_file", "write_file_full", "copy_file_full", "move_file_full"}
_READ_TOOLS = {"read_file", "read_file_full"}


@dataclass
class CodeChange:
    """A code modification."""

    file_path: str
    change_type: str
    description: str
    success: bool = False
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_path": self.file_path,
            "change_type": self.change_type,
            "description": self.description,
            "success": self.success,
            "error": self.error,
        }


@dataclass
class CodingResult:
    """Result of a coding task."""

    task: str
    changes: list[CodeChange]
    findings: list[str] = field(default_factory=list)
    summary: str = ""
    answer: str = ""
    steps: list[ToolStep] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "changes": [c.to_dict() for c in self.changes],
            "findings": self.findings,
            "summary": self.summary,
            "answer": self.answer,
            "steps": [s.to_dict() for s in self.steps],
        }


class CodingBrain(BaseAgent):
    """Specialized agent for coding tasks."""

    system_prompt = CODING_SYSTEM_PROMPT

    def __init__(
        self,
        provider: LLMProvider,
        tools: list[Tool],
        max_iterations: int = 10,
        tool_executor: Any | None = None,
    ) -> None:
        spec = AgentSpec(
            name="coding",
            description="Code analysis, implementation planning, test generation",
            capabilities=[AgentCapability.CODING],
            allowed_tools=CODING_TOOLS,
            max_iterations=max_iterations,
        )
        super().__init__(provider, tools, spec)
        self._tool_executor = tool_executor

    def execute(self, user_text: str, context: dict[str, Any] | None = None) -> CodingResult:
        """Run a coding task with tools; return the answer and real per-step outcomes."""
        loop = run_tool_loop(
            self._provider,
            user_text,
            self._get_tools(),
            tool_executor=self._tool_executor,
            max_iterations=self._spec.max_iterations,
        )
        changes: list[CodeChange] = []
        findings: list[str] = []
        for step in loop.steps:
            findings.append(f"[{step.tool}] {'OK' if step.ok else 'FAILED: ' + str(step.error)}")
            if step.tool in _WRITE_TOOLS or step.tool in _READ_TOOLS:
                path = str(
                    step.arguments.get("path")
                    or step.arguments.get("destination")
                    or step.arguments.get("file_path")
                    or "unknown"
                )
                kind = "create" if step.tool in _WRITE_TOOLS else "read"
                changes.append(
                    CodeChange(
                        file_path=path,
                        change_type=kind if step.ok else "error",
                        description=f"{step.tool}: {path}",
                        success=step.ok,
                        error=step.error,
                    )
                )
        if loop.answer:
            findings.append(loop.answer)
        return CodingResult(
            task=user_text,
            changes=changes,
            findings=findings,
            summary=self._generate_summary(changes, findings),
            answer=loop.answer,
            steps=loop.steps,
        )

    def _generate_summary(self, changes: list[CodeChange], findings: list[str]) -> str:
        successful = [c for c in changes if c.success]
        failed = [c for c in changes if not c.success]

        parts = []
        if successful:
            parts.append(f"{len(successful)} successful operations")
        if failed:
            parts.append(f"{len(failed)} failed operations")
        if findings:
            parts.append(f"{len(findings)} findings")

        return "; ".join(parts) if parts else "No changes made"

    def run(self, user_text: str, context: dict[str, Any] | None = None) -> str:
        """Execute coding task - returns JSON result as string."""
        result = self.execute(user_text, context)
        return json.dumps(result.to_dict(), ensure_ascii=False, default=str)


__all__ = ["CodingBrain", "CodeChange", "CodingResult"]
