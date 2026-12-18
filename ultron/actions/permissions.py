"""Secure permission gate — V2 permissioned tool execution.

Extends the Phase 1 PermissionGate with confirmation for mutating tools.
Uses a callback-based confirmation so the CLI can use input() and other
frontends can use their own mechanisms.

Phase 1 PermissionGate is preserved and used as the base class.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from typing import Any

from ultron.actions import PermissionDecision, PermissionGate
from ultron.permission_manager import PermissionManager
from ultron.risk import RiskLevel

if False:  # TYPE_CHECKING — avoids circular import
    from ultron.tools.base import Tool

logger = logging.getLogger("ultron.actions.permissions")

# Callback signature: (tool_name, arguments) -> bool (True = allow)
ConfirmCallback = Callable[[str, dict[str, Any]], bool]


class SecurePermissionGate(PermissionGate):
    """V2 permission gate that requires confirmation for mutating tools.

    Read-only tools pass through automatically.
    Mutating tools invoke the confirmation callback.
    """

    def __init__(self, confirm: ConfirmCallback | None = None) -> None:
        self._confirm = confirm or self._default_confirm

    def check(self, tool: Tool, arguments: dict[str, Any]) -> PermissionDecision:
        """Check permissions with confirmation for mutating tools."""
        if not getattr(tool, "mutates", False):
            return PermissionDecision(allowed=True, reason="read-only action")

        # Mutating tool — ask for confirmation
        tool_name = getattr(tool, "name", "unknown")
        logger.info("Permission requested for mutating tool: %s", tool_name)

        try:
            allowed = self._confirm(tool_name, arguments)
        except Exception as exc:
            logger.error("Confirmation callback failed: %s", exc)
            return PermissionDecision(
                allowed=False,
                reason=f"Confirmation failed: {type(exc).__name__}",
            )

        if allowed:
            logger.info("Permission GRANTED for %s", tool_name)
            return PermissionDecision(allowed=True, reason="user confirmed mutating action")
        else:
            logger.info("Permission DENIED for %s", tool_name)
            return PermissionDecision(allowed=False, reason="user denied mutating action")

    @staticmethod
    def _default_confirm(tool_name: str, arguments: dict[str, Any]) -> bool:
        """Default confirmation: always deny (safe default)."""
        return False


class CLIPermissionGate(SecurePermissionGate):
    """Permission gate that uses terminal input() for confirmation."""

    def __init__(self) -> None:
        super().__init__(confirm=self._cli_confirm)

    @staticmethod
    def _cli_confirm(tool_name: str, arguments: dict[str, Any]) -> bool:
        """Ask the user via terminal input."""
        args_str = (
            ", ".join(f"{k}={v!r}" for k, v in arguments.items()) if arguments else "(no args)"
        )
        prompt = f"\n  [permission] Allow '{tool_name}' ({args_str})? [y/N]: "
        try:
            response = input(prompt).strip().lower()
            return response in ("y", "yes")
        except (EOFError, KeyboardInterrupt):
            return False


CONFIRM_ENABLED_ENV = "ULTRON_WEB_CONFIRMATIONS"
CONFIRM_MIN_RISK_ENV = "ULTRON_CONFIRM_MIN_RISK"
DEFAULT_CONFIRM_MIN_RISK = RiskLevel.HIGH

_RISK_ORDER = {
    RiskLevel.READ: 0,
    RiskLevel.LOW: 1,
    RiskLevel.MEDIUM: 2,
    RiskLevel.HIGH: 3,
    RiskLevel.CRITICAL: 4,
}


def web_confirmations_enabled() -> bool:
    """On by default; ``ULTRON_WEB_CONFIRMATIONS=false`` turns the prompts off."""
    return os.environ.get(CONFIRM_ENABLED_ENV, "").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def confirm_min_risk() -> RiskLevel:
    """Lowest risk level that needs confirmation (``ULTRON_CONFIRM_MIN_RISK``)."""
    raw = os.environ.get(CONFIRM_MIN_RISK_ENV, "").strip().lower()
    try:
        level = RiskLevel(raw) if raw else DEFAULT_CONFIRM_MIN_RISK
    except ValueError:
        logger.warning("Ignoring invalid %s=%r", CONFIRM_MIN_RISK_ENV, raw)
        return DEFAULT_CONFIRM_MIN_RISK
    # Read-only tools never prompt, whatever the setting.
    return level if level != RiskLevel.READ else RiskLevel.LOW


class WebConfirmGate(PermissionGate):
    """Asks the user in the web/desktop UI before risky mutating tools run.

    * read-only tools, and mutating tools below ``ULTRON_CONFIRM_MIN_RISK``
      (default ``high``), run without a prompt;
    * everything else raises a ``permission_required`` event and blocks until
      the user answers (or five minutes pass, which counts as a denial);
    * it fails closed: no bound permission manager, or no UI connected to
      answer, means the action is denied, never silently allowed.
    """

    def __init__(
        self,
        manager: PermissionManager | None = None,
        min_risk: RiskLevel | None = None,
        fallback_confirm: ConfirmCallback | None = None,
    ) -> None:
        self._manager = manager
        self._min_risk = min_risk or confirm_min_risk()
        # Used only when no UI is connected (e.g. the terminal REPL asks on stdin).
        self._fallback_confirm = fallback_confirm

    def bind(self, manager: PermissionManager) -> None:
        """Attach the web server's permission manager (done by ``JarvisAPI``)."""
        self._manager = manager

    @property
    def min_risk(self) -> RiskLevel:
        return self._min_risk

    def needs_confirmation(self, tool: Tool) -> bool:
        if not getattr(tool, "mutates", False):
            return False
        risk = getattr(tool, "effective_risk", None) or getattr(tool, "risk", None)
        if not isinstance(risk, RiskLevel):
            risk = RiskLevel.HIGH  # unknown risk is treated conservatively
        return _RISK_ORDER[risk] >= _RISK_ORDER[self._min_risk]

    def check(self, tool: Tool, arguments: dict[str, Any]) -> PermissionDecision:
        name = getattr(tool, "name", "unknown")
        if not self.needs_confirmation(tool):
            return PermissionDecision(allowed=True, reason="no confirmation required")

        manager = self._manager
        if manager is None:
            logger.error("Denied %s: no permission manager is bound", name)
            return PermissionDecision(
                allowed=False, reason="Confirmation unavailable (no UI bound); action denied"
            )
        risk = getattr(tool, "effective_risk", RiskLevel.HIGH)
        if manager.is_granted(name, risk):
            return PermissionDecision(allowed=True, reason="approved earlier this session")
        if not manager.can_prompt():
            if self._fallback_confirm is not None:
                try:
                    ok = self._fallback_confirm(name, arguments)
                except Exception as exc:
                    logger.error("Fallback confirmation failed for %s: %s", name, exc)
                    ok = False
                return PermissionDecision(
                    allowed=ok,
                    reason="user confirmed in the terminal"
                    if ok
                    else "user denied in the terminal",
                )
            logger.warning("Denied %s: no UI connected to confirm it", name)
            return PermissionDecision(
                allowed=False,
                reason="No JARVIS window is connected to confirm this action; action denied",
            )

        try:
            allowed = manager.request_permission(name, risk, arguments)
        except Exception as exc:
            logger.error("Confirmation failed for %s: %s", name, exc)
            return PermissionDecision(
                allowed=False, reason=f"Confirmation failed: {type(exc).__name__}"
            )
        if allowed:
            return PermissionDecision(allowed=True, reason="user confirmed in the UI")
        return PermissionDecision(allowed=False, reason="user denied (or did not answer) in the UI")


__all__ = [
    "SecurePermissionGate",
    "CLIPermissionGate",
    "WebConfirmGate",
    "ConfirmCallback",
    "web_confirmations_enabled",
    "confirm_min_risk",
]
