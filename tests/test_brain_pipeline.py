"""Regression tests for the brain pipeline fixes (no network, no real tools).

Covers: honest tool-step outcomes, keeping the model's answer, verification
that cannot overrule failed tools, plan execution across brains, LLM routing,
tool selection limits, the Gemini history/role fix, and the volume and
notification tool fixes.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from ultron.brains._loop import MAX_TOOL_OUTPUT_CHARS, output_failed, run_tool_loop
from ultron.brains.orchestrator import BrainContext, BrainOrchestrator, _judge
from ultron.brains.verification import (
    VerificationRecommendation,
    VerificationResult,
    VerificationStatus,
)
from ultron.config import BrainConfig, Config, LLMConfig
from ultron.llm.base import LLMProvider, ProviderResult, ToolCall, ToolResult
from ultron.tools.base import Tool

# ---------------------------------------------------------------- fakes


class ScriptedProvider(LLMProvider):
    """Returns queued ProviderResults; records what it was fed."""

    name = "scripted"

    def __init__(self, replies: list[ProviderResult]) -> None:
        self.replies = list(replies)
        self.fed: list[ToolResult] = []
        self.prompts: list[str | None] = []

    def complete(self, text, tools):  # type: ignore[override]
        self.prompts.append(text)
        return self.replies.pop(0) if self.replies else ProviderResult(text="done")

    def feed_tool_results(self, results):  # type: ignore[override]
        self.fed.extend(results)


class FakeTool(Tool):
    def __init__(self, name: str, output: Any) -> None:
        self.name = name
        self.description = name
        self.parameters = {"type": "object", "properties": {}}
        self._output = output

    def run(self, **kwargs: Any) -> Any:
        if isinstance(self._output, Exception):
            raise self._output
        return self._output


def _call(name: str) -> ToolCall:
    return ToolCall(id=f"id-{name}", name=name, arguments={})


# ---------------------------------------------------------------- tool loop


@pytest.mark.parametrize(
    "output,failed",
    [
        ({"launched": False, "pid": None}, True),
        ({"error": "unknown app"}, True),
        ({"success": False}, True),
        ({"error": ""}, False),
        ({"launched": True, "pid": 5}, False),
        ("Error: boom", True),
        ("plain text", False),
    ],
)
def test_output_failed_detects_reported_failures(output, failed):
    assert (output_failed(output) is not None) is failed


def test_loop_marks_failed_launch_and_keeps_final_answer():
    provider = ScriptedProvider(
        [
            ProviderResult(tool_calls=[_call("open_app")]),
            ProviderResult(text="Notepad could not be opened."),
        ]
    )
    tool = FakeTool("open_app", {"launched": False, "pid": None})
    result = run_tool_loop(provider, "open notepad", [tool])
    assert result.answer == "Notepad could not be opened."
    assert len(result.steps) == 1 and result.steps[0].ok is False
    assert "launched" in (result.steps[0].error or "")


def test_loop_reports_tool_exceptions_and_unknown_tools():
    provider = ScriptedProvider(
        [
            ProviderResult(tool_calls=[_call("broken"), _call("not_offered")]),
            ProviderResult(text="ok"),
        ]
    )
    result = run_tool_loop(provider, "x", [FakeTool("broken", RuntimeError("kaput"))])
    assert [s.ok for s in result.steps] == [False, False]
    assert "kaput" in (result.steps[0].error or "")
    assert "not available" in (result.steps[1].error or "")


def test_loop_truncates_large_tool_output():
    provider = ScriptedProvider([ProviderResult(tool_calls=[_call("big")]), ProviderResult(text="k")])
    run_tool_loop(provider, "x", [FakeTool("big", "a" * (MAX_TOOL_OUTPUT_CHARS * 3))])
    assert len(provider.fed[0].output) < MAX_TOOL_OUTPUT_CHARS + 100


def test_loop_stops_at_iteration_limit_with_a_report():
    replies = [ProviderResult(tool_calls=[_call("t")]) for _ in range(3)]
    replies.append(ProviderResult(text="Stopped: did 3 calls."))
    provider = ScriptedProvider(replies)
    result = run_tool_loop(provider, "x", [FakeTool("t", {"ok": True})], max_iterations=3)
    assert result.hit_iteration_limit
    assert result.answer == "Stopped: did 3 calls."


# ---------------------------------------------------------------- judging


def _verification(status: VerificationStatus) -> VerificationResult:
    return VerificationResult(
        status=status, confidence=0.9, recommendation=VerificationRecommendation.COMPLETE
    )


def test_judge_uses_evidence_not_claims():
    ok_step = SimpleNamespace(ok=True)
    bad_step = SimpleNamespace(ok=False)
    assert _judge("answer", [], None) is True
    assert _judge("", [], None) is False
    assert _judge("x", [ok_step], _verification(VerificationStatus.PASSED)) is True
    assert _judge("x", [ok_step], _verification(VerificationStatus.FAILED)) is False
    assert _judge("x", [ok_step], _verification(VerificationStatus.INCONCLUSIVE)) is True
    assert _judge("x", [bad_step], _verification(VerificationStatus.INCONCLUSIVE)) is False


# ---------------------------------------------------------------- orchestrator


def _orchestrator(**kwargs: Any) -> BrainOrchestrator:
    config = MagicMock(spec=Config)
    config.llm = LLMConfig(groq_api_key="k", provider="groq", model="main-model")
    config.brain = BrainConfig()
    return BrainOrchestrator(config=config, tools=[], **kwargs)


def test_verifier_cannot_pass_a_task_whose_every_tool_failed(monkeypatch):
    orch = _orchestrator()
    failed_step = SimpleNamespace(ok=False, tool="open_app", error="launched=False", evidence=lambda: "e")
    monkeypatch.setattr(orch, "_call_brain", lambda b, p: ({}, "Notepad is open.", [failed_step]))
    monkeypatch.setattr(
        orch, "_verify_result", lambda *a, **k: _verification(VerificationStatus.PASSED)
    )
    result = orch._run_single("computer", "open notepad", BrainContext(goal="open notepad"))
    assert result.success is False
    assert "Verification FAILED" in result.answer


def test_failed_verification_retries_once_with_feedback(monkeypatch):
    orch = _orchestrator()
    prompts: list[str] = []
    step = SimpleNamespace(ok=True, tool="t", error=None, evidence=lambda: "e")

    def fake_call(brain, prompt):
        prompts.append(prompt)
        return {}, "answer", [step]

    verdicts = [
        VerificationResult(
            status=VerificationStatus.FAILED,
            confidence=0.9,
            failures=["file is empty"],
            recommendation=VerificationRecommendation.RETRY,
        ),
        _verification(VerificationStatus.PASSED),
    ]
    monkeypatch.setattr(orch, "_call_brain", fake_call)
    monkeypatch.setattr(orch, "_verify_result", lambda *a, **k: verdicts.pop(0))
    result = orch._run_single("coding", "write file", BrainContext(goal="write file"))
    assert result.success is True
    assert len(prompts) == 2 and "file is empty" in prompts[1]


def test_planned_goal_runs_each_step_on_its_brain_and_stops_on_failure(monkeypatch):
    from ultron.brains.planning import ExecutionPlan, PlannedTask

    orch = _orchestrator()
    plan = ExecutionPlan(
        goal="g",
        tasks=[
            PlannedTask(id="t1", agent="research", description="find"),
            PlannedTask(id="t2", agent="computer", description="save", dependencies=["t1"]),
            PlannedTask(id="t3", agent="fast", description="tell", dependencies=["t2"]),
        ],
    )
    planner = MagicMock()
    planner.plan.return_value = plan
    fast = MagicMock()
    fast.answer.return_value = SimpleNamespace(answer="Step 2 failed.")
    monkeypatch.setattr(
        orch, "_get_or_create_brain", lambda kind, use_fallback=False: planner if kind == "planning" else fast
    )
    ran: list[str] = []

    def fake_single(brain, prompt, context=None, max_attempts=2):
        ran.append(brain)
        from ultron.brains.orchestrator import BrainOrchestrationResult

        return BrainOrchestrationResult(
            success=brain != "computer", brain_type=brain, output={}, answer=f"{brain} done"
        )

    monkeypatch.setattr(orch, "_run_single", fake_single)
    result = orch._run_planned("g", None)
    assert ran == ["research", "computer"]  # t3 never ran after t2 failed
    assert result.success is False
    assert result.answer == "Step 2 failed."


def test_llm_routing_overrides_keyword_router_but_not_for_greetings(monkeypatch):
    orch = _orchestrator(llm_routing=True)
    calls: list[str] = []

    def fake_provider(kind, system_prompt=None, use_fallback=False):
        calls.append(kind)
        return ScriptedProvider([ProviderResult(text='{"brain": "computer", "reason": "volume"}')])

    monkeypatch.setattr(orch, "_get_brain_provider", fake_provider)
    assert orch.classify("set volume to 20")[0] == "computer"
    assert orch.classify("hello")[0] == "fast"
    assert calls == ["fast"]  # the greeting took the keyword fast path


def test_llm_routing_falls_back_to_keywords_on_bad_reply(monkeypatch):
    orch = _orchestrator(llm_routing=True)
    monkeypatch.setattr(
        orch,
        "_get_brain_provider",
        lambda *a, **k: ScriptedProvider([ProviderResult(text="no json here")]),
    )
    text = "Research competitors and compare pricing"
    keyword = orch._router.route(text).brain_type.value
    brain, _conf, reason = orch.classify(text)
    assert brain == keyword and not reason.startswith("LLM router")


def test_brain_provider_failure_falls_back_to_main_provider(monkeypatch):
    orch = _orchestrator()
    used: list[bool] = []

    def fake_once(brain, prompt, use_fallback):
        used.append(use_fallback)
        if not use_fallback:
            raise RuntimeError("503 UNAVAILABLE")
        return {}, "answer from main provider", []

    monkeypatch.setattr(orch, "_call_brain_once", fake_once)
    assert orch._call_brain("research", "q")[1] == "answer from main provider"
    assert used[0] is False
    assert (used[1].provider, used[1].model) == ("groq", "main-model")


def _orchestrator_with_fallbacks(spec: str, **llm: Any) -> BrainOrchestrator:
    config = MagicMock(spec=Config)
    config.llm = LLMConfig(
        groq_api_key="k", provider="groq", model="main-model", provider_fallback=spec, **llm
    )
    config.brain = BrainConfig()
    return BrainOrchestrator(config=config, tools=[])


def test_brain_fallback_chain_is_main_then_nvidia_then_ollama():
    orch = _orchestrator_with_fallbacks(
        "nvidia:nvidia/nemotron-x, ollama:qwen3:1.7b", nvidia_api_key="nk"
    )
    chain = orch._fallback_chain(orch._get_brain_config("research"))
    assert [(c.provider, c.model) for c in chain] == [
        ("groq", "main-model"),
        ("nvidia", "nvidia/nemotron-x"),
        ("ollama", "qwen3:1.7b"),
    ]


def test_brain_fallback_chain_skips_backups_without_a_key():
    orch = _orchestrator_with_fallbacks("nvidia:nvidia/nemotron-x,ollama:qwen3:1.7b")
    chain = orch._fallback_chain(orch._get_brain_config("research"))
    assert [c.provider for c in chain] == ["groq", "ollama"]


def test_brain_walks_the_whole_fallback_chain(monkeypatch):
    orch = _orchestrator_with_fallbacks(
        "nvidia:nvidia/nemotron-x,ollama:qwen3:1.7b", nvidia_api_key="nk"
    )
    tried: list[str] = []

    def fake_once(brain, prompt, use_fallback):
        name = "primary" if use_fallback is False else use_fallback.provider
        tried.append(name)
        if name != "ollama":
            raise RuntimeError(f"{name} down")
        return {}, "local answer", []

    monkeypatch.setattr(orch, "_call_brain_once", fake_once)
    assert orch._call_brain("research", "q")[1] == "local answer"
    assert tried == ["primary", "groq", "nvidia", "ollama"]


def test_brain_raises_the_last_error_when_every_provider_fails(monkeypatch):
    orch = _orchestrator_with_fallbacks("ollama:qwen3:1.7b")

    def fake_once(brain, prompt, use_fallback):
        raise RuntimeError("down" if use_fallback is False else f"{use_fallback.provider} down")

    monkeypatch.setattr(orch, "_call_brain_once", fake_once)
    with pytest.raises(RuntimeError, match="ollama down"):
        orch._call_brain("research", "q")


# ---------------------------------------------------------------- computer tool selection


def test_computer_brain_offers_relevant_tools_only():
    from ultron.brains.computer import COMPUTER_MAX_TOOLS, ComputerBrain
    from ultron.tools import ToolRegistry

    brain = ComputerBrain(MagicMock(), ToolRegistry().all())
    noisy = (
        "Recent conversation (context only):\nuser: say something\n\n"
        "Current request: set the volume to 26 percent"
    )
    names = [t.name for t in brain.select_tools(noisy)]
    assert "set_system_volume" in names
    assert len(names) <= COMPUTER_MAX_TOOLS
    for sensitive in ("speak", "vision_analyze", "listen", "system_shutdown"):
        assert sensitive not in names


# ---------------------------------------------------------------- orchestrator routing


def test_should_use_brain_follows_brain_classifier():
    from ultron.orchestrator import Orchestrator

    bo = MagicMock()
    bo.classify.side_effect = lambda text: ("fast" if text == "hi" else "computer", 0.9, "")
    orch = Orchestrator(tool_executor=MagicMock(), brain_orchestrator=bo)
    assert orch._should_use_brain("open notepad") is True
    assert orch._should_use_brain("hi") is False


# ---------------------------------------------------------------- gemini


def test_gemini_sends_tool_results_as_user_and_keeps_model_turn():
    gemini = pytest.importorskip("ultron.llm.gemini")
    provider = gemini.GeminiProvider.__new__(gemini.GeminiProvider)
    gt = MagicMock()
    gt.Content.side_effect = lambda role, parts: SimpleNamespace(role=role, parts=parts)
    provider._gt = gt
    provider._contents = []
    model_turn = SimpleNamespace(
        role="model",
        parts=[SimpleNamespace(function_call=SimpleNamespace(id="c1", name="t", args={}), text=None)],
    )
    result = provider._parse_response(SimpleNamespace(candidates=[SimpleNamespace(content=model_turn)]))
    assert result.tool_calls[0].name == "t"
    assert provider._contents == [model_turn]  # model turn kept in history
    provider.feed_tool_results([ToolResult(call=result.tool_calls[0], output='{"a": 1}')])
    assert provider._contents[-1].role == "user"  # Gemini rejects role "tool"


# ---------------------------------------------------------------- windows tools


win = pytest.mark.skipif(
    not __import__("ultron.platform", fromlist=["is_windows"]).is_windows(),
    reason="Windows-only tool",
)


def _proc(stdout: str = "", stderr: str = "", returncode: int = 0):
    return SimpleNamespace(stdout=stdout, stderr=stderr, returncode=returncode)


@win
def test_volume_reports_failure_when_level_did_not_change(monkeypatch):
    import ultron.tools.windows_desktop as wd

    monkeypatch.setattr(
        wd,
        "run_powershell",
        lambda *a, **k: _proc('{"before":40,"before_muted":false,"level":40,"muted":false}'),
    )
    tool = next(t for t in wd.get_tools() if t.name == "set_system_volume")
    result = tool.run(level=10)
    assert "error" in result and result["level"] == 40


@win
def test_volume_reads_back_the_new_level(monkeypatch):
    import ultron.tools.windows_desktop as wd

    scripts: list[str] = []

    def fake(script, timeout=30, **k):
        scripts.append(script)
        return _proc('{"before":40,"before_muted":false,"level":10,"muted":false}')

    monkeypatch.setattr(wd, "run_powershell", fake)
    tool = next(t for t in wd.get_tools() if t.name == "set_system_volume")
    assert tool.run(level=10) == {
        "level": 10,
        "muted": False,
        "previous_level": 40,
        "previous_muted": False,
    }
    assert "SetMasterVolumeLevelScalar" in scripts[0] and "user32" not in scripts[0]


@win
def test_notification_timeout_is_an_error_not_a_crash(monkeypatch):
    import ultron.tools.windows_desktop as wd

    def hang(*a, **k):
        raise subprocess.TimeoutExpired(cmd="powershell", timeout=20)

    monkeypatch.setattr(wd, "run_powershell", hang)
    tool = next(t for t in wd.get_tools() if t.name == "show_desktop_notification")
    assert "error" in tool.run(title="t", message="m")


@win
def test_notification_uses_non_blocking_toast(monkeypatch):
    import ultron.tools.windows_desktop as wd

    scripts: list[str] = []
    monkeypatch.setattr(wd, "run_powershell", lambda s, **k: scripts.append(s) or _proc("toast"))
    tool = next(t for t in wd.get_tools() if t.name == "show_desktop_notification")
    assert tool.run(title="<t>", message="a & b") == {"shown": True, "method": "toast"}
    assert "MessageBox" not in scripts[0] and "&amp;" in scripts[0] and "&lt;t&gt;" in scripts[0]


def test_planner_and_verifier_use_the_fallback_chain(monkeypatch):
    orch = _orchestrator_with_fallbacks("ollama:qwen3:1.7b")
    built: list[Any] = []

    class _Brain:
        def __init__(self, fb):
            self.fb = fb

        def verify(self, **kwargs):
            if self.fb is False:
                raise RuntimeError("401 Invalid API Key")
            return _verification(VerificationStatus.PASSED)

    def fake_get(kind, use_fallback=False):
        built.append((kind, use_fallback if use_fallback is False else use_fallback.provider))
        return _Brain(use_fallback)

    monkeypatch.setattr(orch, "_get_or_create_brain", fake_get)
    assert orch._verify_result("t", "e", "r", []).status == VerificationStatus.PASSED
    assert built == [("verification", False), ("verification", "groq")]
