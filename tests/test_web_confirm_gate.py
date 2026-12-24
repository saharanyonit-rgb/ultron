"""Confirmation prompts for the web/desktop app (WebConfirmGate)."""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from ultron.actions.permissions import (
    WebConfirmGate,
    confirm_min_risk,
    web_confirmations_enabled,
)
from ultron.permission_manager import PermissionManager
from ultron.risk import RiskLevel
from ultron.tools.base import Tool
from ultron.tools.execution import ToolExecutionStatus, ToolExecutor
from ultron.web import JarvisAPI
from ultron.web_broadcaster import EventBroadcaster


class _FakeTool(Tool):
    name = "fake_tool"
    description = "test"
    parameters = {"type": "object", "properties": {}}
    output_schema = {"type": "object"}

    def __init__(self, name: str, risk: RiskLevel, mutates: bool = True) -> None:
        self.name = name
        self.risk = risk
        self.mutates = mutates
        self.ran = False

    def run(self, **_):
        self.ran = True
        return {"ok": True}


def _manager(with_ui: bool = True) -> tuple[PermissionManager, EventBroadcaster]:
    broadcaster = EventBroadcaster()
    if with_ui:
        broadcaster.subscribe()
    return PermissionManager(broadcaster=broadcaster), broadcaster


class TestPolicy:
    @pytest.mark.parametrize(
        ("risk", "mutates", "expected"),
        [
            (RiskLevel.READ, False, False),
            (RiskLevel.HIGH, False, False),  # read-only never prompts
            (RiskLevel.LOW, True, False),
            (RiskLevel.MEDIUM, True, False),
            (RiskLevel.HIGH, True, True),
            (RiskLevel.CRITICAL, True, True),
        ],
    )
    def test_default_threshold_is_high(self, risk, mutates, expected):
        gate = WebConfirmGate(min_risk=RiskLevel.HIGH)
        assert gate.needs_confirmation(_FakeTool("t", risk, mutates)) is expected

    def test_lower_threshold_prompts_for_medium(self):
        gate = WebConfirmGate(min_risk=RiskLevel.MEDIUM)
        assert gate.needs_confirmation(_FakeTool("t", RiskLevel.MEDIUM))
        assert not gate.needs_confirmation(_FakeTool("t", RiskLevel.LOW))

    def test_env_threshold_and_invalid_value(self, monkeypatch):
        monkeypatch.setenv("ULTRON_CONFIRM_MIN_RISK", "medium")
        assert confirm_min_risk() is RiskLevel.MEDIUM
        monkeypatch.setenv("ULTRON_CONFIRM_MIN_RISK", "banana")
        assert confirm_min_risk() is RiskLevel.HIGH
        monkeypatch.setenv("ULTRON_CONFIRM_MIN_RISK", "read")
        assert confirm_min_risk() is RiskLevel.LOW  # read-only is never gated

    def test_enabled_by_default_and_switchable(self, monkeypatch):
        monkeypatch.delenv("ULTRON_WEB_CONFIRMATIONS", raising=False)
        assert web_confirmations_enabled() is True
        for off in ("false", "0", "no", "off"):
            monkeypatch.setenv("ULTRON_WEB_CONFIRMATIONS", off)
            assert web_confirmations_enabled() is False


class TestFailClosed:
    def test_no_manager_denies_risky_tool(self):
        gate = WebConfirmGate(min_risk=RiskLevel.HIGH)
        decision = gate.check(_FakeTool("danger", RiskLevel.CRITICAL), {})
        assert decision.allowed is False
        assert "denied" in decision.reason

    def test_no_connected_ui_denies_immediately(self):
        manager, _ = _manager(with_ui=False)
        gate = WebConfirmGate(manager, RiskLevel.HIGH)
        start = time.time()
        decision = gate.check(_FakeTool("danger", RiskLevel.CRITICAL), {})
        assert decision.allowed is False
        assert time.time() - start < 2  # did not wait out the 5 minute timeout

    def test_low_risk_passes_even_without_ui(self):
        gate = WebConfirmGate(None, RiskLevel.HIGH)
        assert gate.check(_FakeTool("speak", RiskLevel.LOW), {}).allowed is True

    def test_terminal_fallback_used_when_no_ui(self):
        manager, _ = _manager(with_ui=False)
        asked = []
        gate = WebConfirmGate(
            manager, RiskLevel.HIGH, fallback_confirm=lambda n, a: asked.append(n) or True
        )
        decision = gate.check(_FakeTool("danger", RiskLevel.HIGH), {"x": 1})
        assert decision.allowed is True
        assert asked == ["danger"]

    def test_fallback_error_denies(self):
        manager, _ = _manager(with_ui=False)

        def boom(name, args):
            raise RuntimeError("no tty")

        gate = WebConfirmGate(manager, RiskLevel.HIGH, fallback_confirm=boom)
        assert gate.check(_FakeTool("danger", RiskLevel.HIGH), {}).allowed is False


def _answer_when_prompted(
    manager: PermissionManager, allow: bool, results: list
) -> threading.Thread:
    """Play the UI: wait for the pending prompt, then decide."""

    def run():
        for _ in range(100):
            pending = manager.list_pending()
            if pending:
                results.append(pending[0])
                manager.decide(pending[0]["permission_id"], allow)
                return
            time.sleep(0.02)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


class TestPromptFlow:
    def test_allow(self):
        manager, _ = _manager()
        gate = WebConfirmGate(manager, RiskLevel.HIGH)
        seen: list = []
        t = _answer_when_prompted(manager, True, seen)
        decision = gate.check(_FakeTool("danger", RiskLevel.CRITICAL), {"command": "dir"})
        t.join(2)
        assert decision.allowed is True
        assert seen[0]["tool"] == "danger"
        assert seen[0]["risk"] == "critical"

    def test_deny(self):
        manager, _ = _manager()
        gate = WebConfirmGate(manager, RiskLevel.HIGH)
        t = _answer_when_prompted(manager, False, [])
        decision = gate.check(_FakeTool("danger", RiskLevel.HIGH), {})
        t.join(2)
        assert decision.allowed is False

    def test_timeout_counts_as_denial(self):
        manager, _ = _manager()
        manager._timeout_seconds = 0.1
        gate = WebConfirmGate(manager, RiskLevel.HIGH)
        assert gate.check(_FakeTool("danger", RiskLevel.HIGH), {}).allowed is False

    def test_prompt_event_redacts_secrets(self):
        broadcaster = EventBroadcaster()
        q = broadcaster.subscribe()
        manager = PermissionManager(broadcaster=broadcaster)
        manager._timeout_seconds = 0.1
        WebConfirmGate(manager, RiskLevel.HIGH).check(
            _FakeTool("danger", RiskLevel.HIGH), {"password": "hunter2", "path": "C:/x"}
        )
        payload = q.get_nowait()
        assert "permission_required" in payload
        assert "hunter2" not in payload
        assert "C:/x" in payload

    def test_executor_blocks_tool_until_allowed(self):
        manager, _ = _manager()
        gate = WebConfirmGate(manager, RiskLevel.HIGH)
        tool = _FakeTool("danger", RiskLevel.CRITICAL)
        registry = SimpleNamespace(get=lambda name: tool if name == "danger" else None)
        executor = ToolExecutor(registry, gate=gate)  # type: ignore[arg-type]

        t = _answer_when_prompted(manager, False, [])
        result = executor.execute("danger", {})
        t.join(2)
        assert result.status == ToolExecutionStatus.PERMISSION_DENIED
        assert tool.ran is False

        t = _answer_when_prompted(manager, True, [])
        result = executor.execute("danger", {})
        t.join(2)
        assert result.status == ToolExecutionStatus.SUCCESS
        assert tool.ran is True


class TestOverHttp:
    """The real UI path: SSE subscriber + authenticated allow/deny endpoints."""

    @pytest.fixture
    def server(self):
        gate = WebConfirmGate(min_risk=RiskLevel.HIGH)
        brain = SimpleNamespace(agent=SimpleNamespace(_gate=gate))
        srv = JarvisAPI(host="127.0.0.1", port=0, brain=brain, auth_token="tok")
        srv._start_time = time.time()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        srv.test_gate = gate  # type: ignore[attr-defined]
        try:
            yield srv
        finally:
            srv.shutdown()
            srv.server_close()

    def _url(self, srv, path):
        return f"http://127.0.0.1:{srv.server_address[1]}{path}"

    def test_server_binds_gate_to_its_permission_manager(self, server):
        assert server.test_gate._manager is server._permission_manager

    @pytest.mark.parametrize(("action", "expected"), [("allow", True), ("deny", False)])
    def test_decision_roundtrip(self, server, action, expected):
        events = server.subscribe_events()  # a connected UI
        result: dict = {}

        def agent_side():
            result["decision"] = server.test_gate.check(
                _FakeTool("danger", RiskLevel.CRITICAL), {"command": "format c:"}
            )

        t = threading.Thread(target=agent_side, daemon=True)
        t.start()

        prompt = None
        for _ in range(100):
            try:
                raw = events.get(timeout=0.1)
            except Exception:
                continue
            if "permission_required" in raw:
                prompt = json.loads(raw.split("data: ", 1)[1])
                break
        assert prompt is not None
        assert prompt["tool"] == "danger"

        # No token: the UI cannot be impersonated by an unauthenticated caller.
        pid = prompt["permission_id"]
        r = httpx.post(self._url(server, f"/api/permissions/{pid}/allow"), json={})
        assert r.status_code == 401

        r = httpx.post(
            self._url(server, f"/api/permissions/{pid}/{action}"),
            json={},
            headers={"Authorization": "Bearer tok"},
        )
        assert r.status_code == 200
        t.join(3)
        assert result["decision"].allowed is expected


class TestSessionGrants:
    def _prompt_and_decide(self, manager, tool, risk, allow, remember):
        out: dict = {}

        def asker():
            out["allowed"] = manager.request_permission(tool, risk, {})

        t = threading.Thread(target=asker, daemon=True)
        t.start()
        for _ in range(100):
            pending = manager.list_pending()
            if pending:
                manager.decide(pending[0]["permission_id"], allow, remember=remember)
                break
            time.sleep(0.02)
        t.join(3)
        return out["allowed"]

    def test_remembered_tool_is_not_asked_again(self):
        manager, _ = _manager()
        assert self._prompt_and_decide(manager, "write_it", RiskLevel.HIGH, True, True) is True
        assert manager.granted_tools() == ["write_it"]
        # Second call returns at once: nothing becomes pending.
        assert manager.request_permission("write_it", RiskLevel.HIGH, {}) is True
        assert manager.list_pending() == []

    def test_plain_allow_does_not_remember(self):
        manager, _ = _manager()
        self._prompt_and_decide(manager, "write_it", RiskLevel.HIGH, True, False)
        assert manager.granted_tools() == []

    def test_deny_with_remember_flag_remembers_nothing(self):
        manager, _ = _manager()
        assert self._prompt_and_decide(manager, "write_it", RiskLevel.HIGH, False, True) is False
        assert manager.granted_tools() == []

    def test_critical_tools_are_never_remembered(self):
        manager, _ = _manager()
        self._prompt_and_decide(manager, "execute_command", RiskLevel.CRITICAL, True, True)
        assert manager.granted_tools() == []
        assert manager.is_granted("execute_command", RiskLevel.CRITICAL) is False

    def test_prompt_tells_ui_whether_remembering_is_offered(self):
        broadcaster = EventBroadcaster()
        q = broadcaster.subscribe()
        manager = PermissionManager(broadcaster=broadcaster)
        manager._timeout_seconds = 0.05
        manager.request_permission("a", RiskLevel.HIGH, {})
        manager.request_permission("b", RiskLevel.CRITICAL, {})
        first = json.loads(q.get_nowait().split("data: ", 1)[1])
        second = json.loads(q.get_nowait().split("data: ", 1)[1])
        assert first["can_remember"] is True
        assert second["can_remember"] is False

    def test_revoke_all(self):
        manager, _ = _manager()
        self._prompt_and_decide(manager, "write_it", RiskLevel.HIGH, True, True)
        assert manager.revoke_all() == 1
        assert manager.granted_tools() == []

    def test_gate_honours_grant_even_with_no_ui_connected(self):
        manager, broadcaster = _manager(with_ui=False)
        manager._session_grants.add("write_it")
        gate = WebConfirmGate(manager, RiskLevel.HIGH)
        decision = gate.check(_FakeTool("write_it", RiskLevel.HIGH), {})
        assert decision.allowed is True
        assert "earlier this session" in decision.reason
        # ...but an ungranted risky tool is still denied.
        assert gate.check(_FakeTool("other", RiskLevel.HIGH), {}).allowed is False


class TestApiExecutePrompt:
    """/api/execute is CRITICAL: it must be approved in the UI. Only `echo` is ever run."""

    @pytest.fixture
    def server(self):
        srv = JarvisAPI(host="127.0.0.1", port=0, auth_token="tok")
        srv._start_time = time.time()
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            yield srv
        finally:
            srv.shutdown()
            srv.server_close()

    def _post(self, srv, command="echo prompt_probe"):
        return httpx.post(
            f"http://127.0.0.1:{srv.server_address[1]}/api/execute",
            json={"command": command},
            headers={"Authorization": "Bearer tok"},
            timeout=15,
        )

    def _answer(self, srv, allow: bool, remember: bool = False):
        def run():
            # Poll for as long as the client waits (15s): on a slow machine the
            # request can take several seconds to reach the gate, and giving up
            # early leaves the prompt unanswered until the client times out.
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                pending = srv._permission_manager.list_pending()
                if pending:
                    srv._permission_manager.decide(
                        pending[0]["permission_id"], allow, remember=remember
                    )
                    return
                time.sleep(0.02)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t

    def test_denied_without_a_connected_window(self, server):
        r = self._post(server)
        assert r.status_code == 403
        assert "not approved" in r.json()["error"]

    def test_denied_by_user_does_not_run(self, server):
        server.subscribe_events()
        t = self._answer(server, False)
        r = self._post(server)
        t.join(3)
        assert r.status_code == 403
        assert "prompt_probe" not in r.text

    def test_approved_by_user_runs(self, server):
        server.subscribe_events()
        t = self._answer(server, True)
        r = self._post(server)
        t.join(3)
        assert r.status_code == 200
        assert "prompt_probe" in r.json()["stdout"]

    def test_remember_does_not_bypass_the_prompt_for_execute(self, server):
        server.subscribe_events()
        t = self._answer(server, True, remember=True)
        assert self._post(server).status_code == 200
        t.join(3)
        assert server._permission_manager.granted_tools() == []
        # The next command must ask again; with nobody answering it is denied.
        server._permission_manager._timeout_seconds = 0.2
        assert self._post(server).status_code == 403

    def test_prompt_can_be_switched_off(self, server, monkeypatch):
        monkeypatch.setenv("ULTRON_WEB_CONFIRMATIONS", "false")
        r = self._post(server)
        assert r.status_code == 200
        assert "prompt_probe" in r.json()["stdout"]

    def test_remember_and_revoke_over_http(self, server):
        manager = server._permission_manager
        server.subscribe_events()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        auth = {"Authorization": "Bearer tok"}
        done = threading.Thread(
            target=lambda: manager.request_permission("write_it", RiskLevel.HIGH, {}), daemon=True
        )
        done.start()
        for _ in range(100):
            pending = manager.list_pending()
            if pending:
                break
            time.sleep(0.02)
        pid = pending[0]["permission_id"]
        r = httpx.post(f"{base}/api/permissions/{pid}/allow", json={"remember": True}, headers=auth)
        assert r.status_code == 200
        done.join(3)

        listed = httpx.get(f"{base}/api/permissions", headers=auth).json()
        assert listed["granted_for_session"] == ["write_it"]
        assert httpx.post(f"{base}/api/permissions/revoke-all", json={}).status_code == 401
        revoked = httpx.post(f"{base}/api/permissions/revoke-all", json={}, headers=auth)
        assert revoked.json() == {"revoked": 1}
        assert (
            httpx.get(f"{base}/api/permissions", headers=auth).json()["granted_for_session"] == []
        )
