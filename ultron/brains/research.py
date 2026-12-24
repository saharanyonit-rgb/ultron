"""Research Brain for JARVIS Phase 7 - Multi-Model Specialized Brain Architecture.

The Research Brain is responsible for:
- Understanding research questions
- Formulating searches
- Collecting sources
- Extracting facts
- Comparing sources
- Synthesizing results
- Returning structured findings

The Research Brain uses the existing ToolRegistry for web/search tools.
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

logger = logging.getLogger("ultron.brains.research")

RESEARCH_SYSTEM_PROMPT = """You are the Research Brain for JARVIS. Your role is to gather information, analyze sources, and provide structured findings.

Given a question, you should:
1. Use the tools to gather real information (fetch_webpage reads a web page; files, notes and memory tools read local data)
2. Compare what the sources say
3. Answer in clear plain text, citing the sources (URL or file) you actually read

Rules:
- Never invent sources, numbers or quotes. If a tool failed, say so.
- If you can answer reliably from general knowledge, you may answer directly and say it is from general knowledge."""


@dataclass
class ResearchFinding:
    """A single research finding with source."""

    content: str
    source: str = ""
    source_type: str = "unknown"
    confidence: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "source": self.source,
            "source_type": self.source_type,
            "confidence": self.confidence,
        }


@dataclass
class ResearchReport:
    """Complete research report with findings."""

    question: str
    findings: list[ResearchFinding]
    summary: str = ""
    sources: list[str] = field(default_factory=list)
    answer: str = ""
    steps: list[ToolStep] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "findings": [f.to_dict() for f in self.findings],
            "summary": self.summary,
            "sources": self.sources,
            "answer": self.answer,
            "steps": [s.to_dict() for s in self.steps],
        }


RESEARCH_TOOLS = [
    "fetch_webpage",
    "navigate_url",
    "read_page",
    "get_page_links",
    "fetch_json",
    "parse_html",
    "extract_tables",
    "read_file",
    "search_files",
    "read_file_full",
    "list_directory_full",
    "search_files_full",
    "parse_csv",
    "summarize_csv",
    "query_json",
    "recall",
    "list_memories",
    "search_notes",
    "list_notes",
    "github_search",
    "get_system_info",
    "get_current_time",
]


class ResearchBrain(BaseAgent):
    """Specialized agent for research and information gathering."""

    system_prompt = RESEARCH_SYSTEM_PROMPT

    def __init__(
        self,
        provider: LLMProvider,
        tools: list[Tool],
        max_iterations: int = 12,
        tool_executor: Any | None = None,
    ) -> None:
        spec = AgentSpec(
            name="research",
            description="Information gathering, source analysis, evidence collection",
            capabilities=[AgentCapability.RESEARCH],
            allowed_tools=RESEARCH_TOOLS,
            max_iterations=max_iterations,
        )
        super().__init__(provider, tools, spec)
        self._tool_executor = tool_executor

    def research(self, user_text: str, context: dict[str, Any] | None = None) -> ResearchReport:
        """Gather information with tools and return the model's answer plus evidence."""
        loop = run_tool_loop(
            self._provider,
            user_text,
            self._get_tools(),
            tool_executor=self._tool_executor,
            max_iterations=self._spec.max_iterations,
        )
        findings = [
            ResearchFinding(
                content=str(step.output)[:2000] if step.ok else f"Error: {step.error}",
                source=step.tool,
                source_type=self._infer_source_type(step.tool, step.output) if step.ok else "error",
                confidence=0.8 if step.ok else 0.0,
            )
            for step in loop.steps
        ]
        sources = sorted({f.source for f in findings if f.source_type != "error"})
        return ResearchReport(
            question=user_text,
            findings=findings,
            summary=self._generate_summary(findings),
            sources=sources,
            answer=loop.answer,
            steps=loop.steps,
        )

    def _infer_source_type(self, tool_name: str, output: Any) -> str:
        if "file" in tool_name or "directory" in tool_name or "csv" in tool_name:
            return "file"
        if any(k in tool_name for k in ("search", "url", "web", "page", "fetch", "html", "links")):
            return "web"
        if "system" in tool_name or "time" in tool_name:
            return "system"
        return "unknown"

    def _generate_summary(self, findings: list[ResearchFinding]) -> str:
        if not findings:
            return "No findings collected."

        successful = [f for f in findings if f.confidence > 0.3]
        if not successful:
            return "Research completed but no reliable findings."

        return f"Research completed. Found {len(successful)} reliable findings."

    def run(self, user_text: str, context: dict[str, Any] | None = None) -> str:
        """Execute research task - returns JSON report as string."""
        report = self.research(user_text, context)
        return json.dumps(report.to_dict(), ensure_ascii=False, default=str)


__all__ = ["ResearchBrain", "ResearchFinding", "ResearchReport"]
