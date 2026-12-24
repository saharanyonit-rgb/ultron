"""Brain Orchestrator for JARVIS Phase 7 - Multi-Model Specialized Brain Architecture.

Integrates specialized brains with the existing JARVIS orchestrator.
The BrainOrchestrator:
1. Uses BrainRouter to select the appropriate brain
2. Creates brain-specific providers using BrainProviderFactory
3. Routes tasks through the selected brain
4. Integrates with existing verification
5. Emits SSE events for agent activity
6. Handles agent failures with recovery
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, TypeVar, cast

from ultron.config import BrainConfig, BrainModelConfig, Config
from ultron.context import ContextManager
from ultron.llm.base import LLMProvider
from ultron.recovery import RecoveryEngine

_T = TypeVar("_T")

logger = logging.getLogger("ultron.brains.orchestrator")


class BrainOrchestrationEvent(StrEnum):
    AGENT_SELECTED = "agent.selected"
    AGENT_STARTED = "agent.started"
    AGENT_PROGRESS = "agent.progress"
    AGENT_COMPLETED = "agent.completed"
    AGENT_FAILED = "agent.failed"
    VERIFICATION_STARTED = "verification.started"
    VERIFICATION_COMPLETED = "verification.completed"
    REPLAN_STARTED = "replan.started"
    REPLAN_COMPLETED = "replan.completed"


@dataclass
class BrainOrchestrationResult:
    """Result of brain orchestration."""

    success: bool
    brain_type: str
    output: Any
    verification: Any = None
    error: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)
    # Plain-text reply for the user (never a raw dict).
    answer: str = ""


@dataclass
class BrainContext:
    """Context for brain execution."""

    goal: str
    task: str | None = None
    expected_outcome: str | None = None
    evidence: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)


class BrainOrchestrator:
    """Orchestrates specialized brain execution.

    The BrainOrchestrator does NOT replace the existing Orchestrator.
    It provides a specialized path for brain-based execution that
    integrates with the existing architecture.
    """

    def __init__(
        self,
        config: Config,
        tools: list[Any],
        tool_executor: Any | None = None,
        event_handler: Callable[[str, dict[str, Any]], None] | None = None,
        max_agent_transitions: int = 10,
        max_retries: int = 3,
        llm_routing: bool = False,
    ) -> None:
        self._config = config
        self._tools = tools
        self._tool_executor = tool_executor
        self._event_handler = event_handler
        self._max_agent_transitions = max_agent_transitions
        self._max_retries = max_retries

        from ultron.brains.provider import BrainProviderFactory
        from ultron.brains.router import BrainRouter

        self._provider_factory = BrainProviderFactory(config.llm)
        self._router = BrainRouter()
        self._recovery_engine = RecoveryEngine(max_retries=max_retries)
        self._context_manager = ContextManager()

        self._brains: dict[str, Any] = {}
        # LLM classification of requests (on in the app, off in unit tests).
        self._llm_routing = llm_routing
        self._route_cache: dict[str, tuple[str, float, str]] = {}
        self._execution_id = str(uuid.uuid4())[:12]

    def _get_brain_type_enum(self, brain_type_str: str) -> Any:
        from ultron.brains.router import BrainType

        return BrainType

    def _get_brain_provider(
        self,
        brain_type_str: str,
        system_prompt: str | None = None,
        use_fallback: bool | BrainModelConfig = False,
    ) -> LLMProvider:
        """``use_fallback``: True for the first backup, or the backup config to use."""
        model_config = self._get_brain_config(brain_type_str)
        if isinstance(use_fallback, BrainModelConfig):
            model_config = use_fallback
        elif use_fallback:
            chain = self._fallback_chain(model_config)
            model_config = chain[0] if chain else model_config
        return self._provider_factory.create_provider(model_config, system_prompt=system_prompt)

    def _fallback_config(self, primary: BrainModelConfig) -> BrainModelConfig | None:
        """The first backup for a brain, or None."""
        chain = self._fallback_chain(primary)
        return chain[0] if chain else None

    def _fallback_chain(self, primary: BrainModelConfig) -> list[BrainModelConfig]:
        """Backups for a brain, in order: the main provider/model, then each
        usable entry of ULTRON_PROVIDER_FALLBACK (e.g. NVIDIA, then local Ollama)."""
        llm = self._config.llm
        candidates: list[tuple[str, str]] = []
        provider = str(getattr(llm, "provider", "") or "").strip().lower()
        model = str(getattr(llm, "model", "") or "").strip()
        if provider and model:
            candidates.append((provider, model))
        try:
            from ultron.llm import available_fallbacks

            candidates.extend(available_fallbacks(self._config))
        except Exception:  # a malformed spec must not break the primary path
            logger.debug("ULTRON_PROVIDER_FALLBACK could not be read", exc_info=True)

        chain: list[BrainModelConfig] = []
        seen = {(primary.provider.lower(), primary.model)}
        for prov, mod in candidates:
            if (prov, mod) in seen:
                continue
            seen.add((prov, mod))
            chain.append(
                BrainModelConfig(
                    provider=prov,
                    model=mod,
                    temperature=primary.temperature,
                    max_tokens=primary.max_tokens,
                )
            )
        return chain

    def _get_brain_config(self, brain_type_str: str) -> BrainModelConfig:
        # Config.brain is always materialised as a BrainConfig by Config.__init__.
        brain = cast(BrainConfig, self._config.brain)
        brain_map = {
            "planning": brain.planning,
            "research": brain.research,
            "coding": brain.coding,
            "computer": brain.computer,
            "verification": brain.verification,
            "fast": brain.fast,
            "general": brain.fast,
        }
        return brain_map.get(brain_type_str, brain.fast)

    def _get_or_create_brain(
        self, brain_type_str: str, use_fallback: bool | BrainModelConfig = False
    ) -> Any:
        """Build a brain with a fresh provider and its own system prompt.

        A new provider per call means no conversation history leaks from one
        task into the next (the cached providers used to keep growing).
        """
        from ultron.brains.coding import CodingBrain
        from ultron.brains.computer import ComputerBrain
        from ultron.brains.fast import FastBrain
        from ultron.brains.planning import PlanningBrain
        from ultron.brains.research import ResearchBrain
        from ultron.brains.verification import VerificationBrain

        kind = _canonical_brain(brain_type_str)
        brain: Any
        if kind == "planning":
            # Plans only; its prompt is embedded in each request.
            brain = PlanningBrain(
                self._get_brain_provider(kind, use_fallback=use_fallback), self._tools
            )
        elif kind == "verification":
            brain = VerificationBrain(
                self._get_brain_provider(kind, use_fallback=use_fallback), self._tools
            )
        elif kind == "research":
            brain = ResearchBrain(
                self._get_brain_provider(kind, ResearchBrain.system_prompt, use_fallback),
                self._tools,
                tool_executor=self._tool_executor,
            )
        elif kind == "coding":
            brain = CodingBrain(
                self._get_brain_provider(kind, CodingBrain.system_prompt, use_fallback),
                self._tools,
                tool_executor=self._tool_executor,
            )
        elif kind == "computer":
            brain = ComputerBrain(
                self._get_brain_provider(kind, ComputerBrain.system_prompt, use_fallback),
                self._tools,
                tool_executor=self._tool_executor,
            )
        else:
            brain = FastBrain(
                self._get_brain_provider("fast", FastBrain.system_prompt, use_fallback),
                self._tools,
                tool_executor=self._tool_executor,
            )
        self._brains[brain_type_str] = brain
        return brain

    # -- main entry point -------------------------------------------------

    def execute(
        self,
        goal: str,
        context: BrainContext | None = None,
    ) -> BrainOrchestrationResult:
        """Route a request to the right brain(s), act, verify, and answer.

        - fast: answered directly.
        - research / coding / computer: one brain does the work; if it used
          tools, the Verification Brain checks the real tool results; one
          retry with the verifier's feedback if it failed.
        - planning: the Planning Brain splits the goal into steps, each step
          runs on its own brain (with verification), and the Fast Brain
          writes the final report from the step results.
        """
        self._emit(BrainOrchestrationEvent.AGENT_STARTED, {"goal": goal[:100]})

        brain_type, confidence, reasoning = self.classify(goal)

        self._emit(
            BrainOrchestrationEvent.AGENT_SELECTED,
            {
                "brain_type": brain_type,
                "confidence": confidence,
                "reasoning": reasoning,
            },
        )

        conversation = str((context.metadata or {}).get("conversation", "")) if context else ""
        work_goal = (
            f"Recent conversation (context only):\n{conversation[-3000:]}\n\nCurrent request: {goal}"
            if conversation.strip()
            else goal
        )
        try:
            if brain_type == "planning":
                result = self._run_planned(work_goal, context)
            elif brain_type == "verification":
                result = self._execute_verification(goal, context)
            else:
                result = self._run_single(brain_type, work_goal, context)
        except Exception as exc:
            logger.error("Brain orchestration failed: %s", exc)
            self._emit(
                BrainOrchestrationEvent.AGENT_FAILED,
                {"brain_type": brain_type, "error": str(exc)},
            )
            return BrainOrchestrationResult(
                success=False,
                brain_type=brain_type,
                output=None,
                error=str(exc),
                answer=f"I could not complete this: {exc}",
            )

        self._emit(
            BrainOrchestrationEvent.AGENT_COMPLETED
            if result.success
            else BrainOrchestrationEvent.AGENT_FAILED,
            {
                "brain_type": result.brain_type,
                "success": result.success,
                "verification_status": _status_value(result.verification),
            },
        )
        return result

    # -- routing ----------------------------------------------------------

    def classify(self, goal: str) -> tuple[str, float, str]:
        """Pick the brain for a request: (brain, confidence, reason).

        Greetings and other trivial messages take the keyword fast path. With
        llm_routing on, everything else is classified by the fast model, since
        the keyword router alone sends most action requests ("set volume to
        20", "take a screenshot") to the conversation brain. The keyword
        router is the fallback when the model call fails.
        """
        key = goal.strip().lower()[:500]
        cached = self._route_cache.get(key)
        if cached:
            return cached
        decision = self._router.route(goal)
        keyword = (
            _canonical_brain(decision.brain_type.value),
            float(decision.confidence),
            str(decision.reasoning),
        )
        result = keyword
        trivial = str(decision.reasoning).lower().startswith("trivial")
        if self._llm_routing and not trivial:
            llm = self._llm_classify(goal)
            if llm is not None:
                result = llm
        if len(self._route_cache) > 256:
            self._route_cache.clear()
        self._route_cache[key] = result
        return result

    def _llm_classify(self, goal: str) -> tuple[str, float, str] | None:
        try:
            provider = self._get_brain_provider("fast", _ROUTER_SYSTEM_PROMPT)
            reply = provider.complete(f"Request: {goal[:2000]}", [])
        except Exception as exc:
            logger.warning("LLM routing failed, using keyword router: %s", exc)
            return None
        text = reply.text or ""
        text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
        match = re.search(r"\{.*?\}", text, flags=re.DOTALL)
        if not match:
            return None
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
        brain = str(data.get("brain", "")).strip().lower()
        if brain not in ("fast", "research", "coding", "computer", "planning"):
            return None
        return brain, 0.85, f"LLM router: {str(data.get('reason', ''))[:200]}"

    # -- single brain -----------------------------------------------------

    def _call_brain(self, brain_type: str, prompt: str) -> tuple[dict[str, Any], str, list[Any]]:
        """Run a brain; if its provider fails, rerun it on each backup in turn."""
        return self._with_fallback(
            brain_type, lambda fb: self._call_brain_once(brain_type, prompt, use_fallback=fb)
        )

    def _with_fallback(
        self, brain_type: str, action: Callable[[bool | BrainModelConfig], _T]
    ) -> _T:
        """Run ``action`` on the brain's own provider, then on each backup.

        ``action`` gets the ``use_fallback`` value to build its brain with.
        Each rerun starts the step from scratch with a fresh provider, so no
        half-finished tool conversation is carried between models.
        """
        try:
            return action(False)
        except Exception as exc:
            # Provider SDKs raise their own types (e.g. google-genai ServerError
            # for a 503), so any failure here is treated as a provider failure.
            chain = self._fallback_chain(self._get_brain_config(_canonical_brain(brain_type)))
            if not chain:
                raise
            last_exc: Exception = exc
            for fallback in chain:
                logger.warning(
                    "%s brain provider failed (%s); retrying on %s/%s",
                    brain_type,
                    str(last_exc)[:200],
                    fallback.provider,
                    fallback.model,
                )
                self._emit(
                    BrainOrchestrationEvent.AGENT_PROGRESS,
                    {
                        "brain_type": brain_type,
                        "fallback_provider": f"{fallback.provider}/{fallback.model}",
                        "reason": str(last_exc)[:200],
                    },
                )
                try:
                    return action(fallback)
                except Exception as next_exc:
                    last_exc = next_exc
            raise last_exc from exc

    def _call_brain_once(
        self, brain_type: str, prompt: str, use_fallback: bool | BrainModelConfig
    ) -> tuple[dict[str, Any], str, list[Any]]:
        brain = self._get_or_create_brain(brain_type, use_fallback=use_fallback)
        if brain_type == "research":
            report = brain.research(prompt)
            return report.to_dict(), report.answer or report.summary, report.steps
        if brain_type in ("coding", "computer"):
            res = brain.execute(prompt)
            return res.to_dict(), res.answer or res.summary, res.steps
        fast = brain.answer(prompt)
        return fast.to_dict(), fast.answer, fast.steps

    def _run_single(
        self,
        brain_type: str,
        goal: str,
        context: BrainContext | None,
        max_attempts: int = 2,
    ) -> BrainOrchestrationResult:
        from ultron.brains.verification import (
            VerificationRecommendation,
            VerificationStatus,
        )

        expected = (context.expected_outcome if context else None) or (
            f"The request is fully carried out: {goal}"
        )
        prompt = goal
        output: dict[str, Any] = {}
        answer = ""
        steps: list[Any] = []
        verification = None

        for attempt in range(1, max_attempts + 1):
            self._emit(
                BrainOrchestrationEvent.AGENT_PROGRESS,
                {"brain_type": brain_type, "attempt": attempt, "task": goal[:100]},
            )
            output, answer, steps = self._call_brain(brain_type, prompt)
            if not steps:
                # Nothing was done on the machine: a direct answer, no evidence to check.
                verification = None
                break

            evidence = [s.evidence() for s in steps] + list(context.evidence if context else [])
            verification = self._verify_result(goal, expected, answer, evidence)
            if all(not s.ok for s in steps) and verification.status == VerificationStatus.PASSED:
                # The verifier may not overrule the tools: every action failed.
                verification.status = VerificationStatus.FAILED
                verification.failures.append("Every tool call reported a failure.")

            rec = verification.recommendation
            retryable = rec in (
                VerificationRecommendation.RETRY,
                VerificationRecommendation.SWITCH_AGENT,
                VerificationRecommendation.REPLAN,
            )
            if verification.status != VerificationStatus.FAILED or not retryable:
                break
            if attempt < max_attempts:
                self._emit(
                    BrainOrchestrationEvent.REPLAN_STARTED,
                    {"brain_type": brain_type, "failures": verification.failures[:5]},
                )
                prompt = (
                    f"{goal}\n\nA previous attempt did not succeed. Verifier findings:\n"
                    + "\n".join(f"- {f}" for f in verification.failures[:5])
                    + "\nTry a different approach, and report honestly if it still fails."
                )

        success = _judge(answer, steps, verification)
        final_answer = _with_verification_note(answer, steps, verification)
        output = {**output, "verification": verification.to_dict() if verification else None}
        return BrainOrchestrationResult(
            success=success,
            brain_type=brain_type,
            output=output,
            verification=verification,
            error=None if success else _failure_text(steps, verification),
            answer=final_answer,
        )

    # -- planned, multi-brain ---------------------------------------------

    def _run_planned(self, goal: str, context: BrainContext | None) -> BrainOrchestrationResult:
        plan_context = {
            "available_agents": ["research", "coding", "computer", "fast"],
            "constraints": (
                "research = read web pages, files, notes, memory; "
                "coding = code, files, git, commands; "
                "computer = control apps, windows, browser, mouse/keyboard, files, "
                "reminders, calendar, automations; "
                "fast = short answers and summaries. "
                "Do not add a separate verification task: every step is verified "
                "automatically. Use the fewest tasks that do the job (at most 6); "
                "do not add preparation steps that need no action, such as checking "
                "that a folder exists (tools create missing folders)."
            ),
        }
        plan = self._with_fallback(
            "planning",
            lambda fb: self._get_or_create_brain("planning", use_fallback=fb).plan(
                goal, plan_context
            ),
        )
        tasks = [t for t in plan.tasks if _canonical_brain(t.agent) != "verification"]
        self._emit(
            BrainOrchestrationEvent.AGENT_PROGRESS,
            {"brain_type": "planning", "plan": plan.to_dict()},
        )
        if not tasks:
            # The planner gave nothing usable: let the general operator try directly.
            single = self._run_single("computer", goal, context)
            single.output = {**(single.output or {}), "plan": plan.to_dict()}
            return single

        step_results: list[dict[str, Any]] = []
        all_ok = True
        transitions = 0
        for group in plan.get_parallel_groups():
            for task in group:
                if _canonical_brain(task.agent) == "verification":
                    continue
                if transitions >= self._max_agent_transitions:
                    all_ok = False
                    step_results.append(
                        {"task": task.description, "ok": False, "answer": "Skipped: step limit"}
                    )
                    continue
                transitions += 1
                agent = _canonical_brain(task.agent)
                if agent == "planning":
                    agent = "computer"
                earlier = "\n".join(
                    f"- {r['task']}: {'OK' if r['ok'] else 'FAILED'} - {str(r['answer'])[:600]}"
                    for r in step_results
                )
                prompt = (
                    f"Overall goal: {goal}\nYour step: {task.description}"
                    + (f"\nResults of earlier steps:\n{earlier}" if earlier else "")
                    + "\nDo only your step."
                )
                self._emit(
                    BrainOrchestrationEvent.AGENT_STARTED,
                    {"task_id": task.id, "agent": agent, "description": task.description},
                )
                res = self._run_single(
                    agent,
                    prompt,
                    BrainContext(
                        goal=prompt, task=task.description, expected_outcome=task.description
                    ),
                )
                step_results.append(
                    {
                        "id": task.id,
                        "task": task.description,
                        "brain": agent,
                        "ok": res.success,
                        "answer": res.answer,
                        "verification": _status_value(res.verification),
                    }
                )
                self._emit(
                    BrainOrchestrationEvent.AGENT_COMPLETED
                    if res.success
                    else BrainOrchestrationEvent.AGENT_FAILED,
                    {"task_id": task.id, "brain_type": agent, "success": res.success},
                )
                if not res.success:
                    all_ok = False
                    break
            if not all_ok:
                break

        summary_prompt = (
            f"Write the final reply to the user for this request: {goal}\n"
            "Here is what each step actually did (OK = verified, FAILED = did not work):\n"
            + "\n".join(
                f"{i}. [{r['brain']}] {r['task']} -> {'OK' if r['ok'] else 'FAILED'}: "
                f"{str(r['answer'])[:1200]}"
                for i, r in enumerate(step_results, 1)
                if "brain" in r
            )
            + "\nBe concise and honest. Do not claim anything that is not shown above."
            + ("" if all_ok else " Say clearly which step failed and that later steps did not run.")
        )
        try:
            final = self._with_fallback(
                "fast",
                lambda fb: (
                    self._get_or_create_brain("fast", use_fallback=fb)
                    .answer(summary_prompt, use_tools=False)
                    .answer
                ),
            )
        except Exception as exc:  # summary is a nicety; never lose the step results
            logger.warning("Final summary failed: %s", exc)
            final = ""
        if not final:
            final = "\n".join(
                f"{'✔' if r['ok'] else '✘'} {r['task']}: {str(r['answer'])[:300]}"
                for r in step_results
            )
        return BrainOrchestrationResult(
            success=all_ok,
            brain_type="planning",
            output={"plan": plan.to_dict(), "steps": step_results},
            error=None if all_ok else "One or more plan steps failed",
            answer=final,
        )

    def _execute_verification(
        self,
        goal: str,
        context: BrainContext | None,
    ) -> BrainOrchestrationResult:
        """Verify a stated result (needs context), else answer as a normal request."""
        if not context or not context.expected_outcome:
            return self._run_single("fast", goal, context)
        result = self._with_fallback(
            "verification",
            lambda fb: self._get_or_create_brain("verification", use_fallback=fb).verify(
                task_description=context.task or goal,
                expected_outcome=context.expected_outcome,
                actual_result=context.goal,
                evidence=context.evidence,
            ),
        )
        return BrainOrchestrationResult(
            success=True,
            brain_type="verification",
            output=result.to_dict(),
            verification=result,
            answer=result.reasoning,
        )

    def _verify_result(
        self,
        task_description: str,
        expected_outcome: str,
        actual_result: Any,
        evidence: list[str],
    ) -> Any:
        """Verify a result using the verification brain."""

        self._emit(
            BrainOrchestrationEvent.VERIFICATION_STARTED,
            {
                "task": task_description[:100],
            },
        )

        result = self._with_fallback(
            "verification",
            lambda fb: self._get_or_create_brain("verification", use_fallback=fb).verify(
                task_description=task_description,
                expected_outcome=expected_outcome,
                actual_result=actual_result,
                evidence=evidence,
            ),
        )

        self._emit(
            BrainOrchestrationEvent.VERIFICATION_COMPLETED,
            {
                "status": result.status.value if hasattr(result.status, "value") else result.status,
                "confidence": result.confidence,
                "recommendation": result.recommendation.value
                if hasattr(result.recommendation, "value")
                else result.recommendation,
            },
        )

        return result

    def execute_plan(
        self,
        plan: Any,
        context: BrainContext | None = None,
    ) -> dict[str, BrainOrchestrationResult]:
        """Run each task of an existing plan on its brain (no final summary)."""
        results: dict[str, BrainOrchestrationResult] = {}
        transitions = 0
        for group in plan.get_parallel_groups():
            for task in group:
                if transitions >= self._max_agent_transitions:
                    logger.warning("Max agent transitions reached")
                    return results
                transitions += 1
                agent = _canonical_brain(task.agent)
                if agent in ("planning", "verification"):
                    agent = "computer" if agent == "planning" else "fast"
                try:
                    results[task.id] = self._run_single(
                        agent,
                        task.description,
                        BrainContext(goal=task.description, task=task.description),
                    )
                except Exception as exc:
                    logger.error("Task %s failed: %s", task.id, exc)
                    results[task.id] = BrainOrchestrationResult(
                        success=False, brain_type=agent, output=None, error=str(exc)
                    )
        return results

    def _emit(self, event: BrainOrchestrationEvent, data: dict[str, Any]) -> None:
        """Emit an orchestration event."""
        event_data = {
            "event_type": event.value,
            "timestamp": datetime.now(UTC).isoformat(),
            "execution_id": self._execution_id,
            **data,
        }

        if self._event_handler:
            self._event_handler(event.value, event_data)

        logger.info("Brain event: %s - %s", event.value, data)


_ROUTER_SYSTEM_PROMPT = """You route requests for a desktop AI assistant to one specialist.
Choose exactly one:
- fast: greetings, chit-chat, general-knowledge questions that need no action, quick lookups (time, system info, battery, saved memories, listing notes or reminders)
- research: find or gather information from the web or from local files and report it
- coding: write, explain, review or debug code; repositories, git, scripts
- computer: do something on the computer: open or close apps, create/move/delete files, windows, browser control, mouse/keyboard, volume, screenshots, create reminders/notes/calendar events, automations
- planning: needs several different steps or kinds of work (for example: research something, then save it to a file, then notify me)
Reply with JSON only: {"brain": "<one of the five>", "reason": "<few words>"}"""

_BRAIN_ALIASES = {
    "general": "fast",
    "chat": "fast",
    "conversation": "fast",
    "task": "computer",
    "vision": "computer",
    "browser": "computer",
    "web": "research",
}
_KNOWN_BRAINS = {"planning", "research", "coding", "computer", "verification", "fast"}


def _canonical_brain(name: str | None) -> str:
    key = (name or "").strip().lower()
    key = _BRAIN_ALIASES.get(key, key)
    return key if key in _KNOWN_BRAINS else "fast"


def _status_value(verification: Any) -> str | None:
    if verification is None:
        return None
    status = verification.status
    return str(status.value if hasattr(status, "value") else status)


def _judge(answer: str, steps: list[Any], verification: Any) -> bool:
    """Success is decided by evidence, not by the model's own claim."""
    if verification is None:
        return bool(answer)  # direct answer, no action taken
    status = _status_value(verification)
    if status == "passed":
        return True
    if status == "failed":
        return False
    # inconclusive: trust it only when no tool call reported a failure
    return all(s.ok for s in steps)


def _failure_text(steps: list[Any], verification: Any) -> str:
    parts = [f"{s.tool}: {s.error}" for s in steps if not s.ok]
    if verification is not None:
        parts += [str(f) for f in verification.failures]
    return "; ".join(parts[:6]) or "The task did not complete."


def _with_verification_note(answer: str, steps: list[Any], verification: Any) -> str:
    text = answer.strip() or "(The brain returned no text.)"
    if verification is None:
        return text
    status = _status_value(verification)
    if status == "passed":
        return text
    failed = [f"{s.tool}: {s.error}" for s in steps if not s.ok]
    note = "Verification " + ("FAILED" if status == "failed" else "was inconclusive")
    details = failed + [str(f) for f in verification.failures]
    if details:
        note += ": " + "; ".join(details[:4])
    return f"{text}\n\n[{note}]"


__all__ = [
    "BrainOrchestrator",
    "BrainOrchestrationResult",
    "BrainOrchestrationEvent",
    "BrainContext",
]
