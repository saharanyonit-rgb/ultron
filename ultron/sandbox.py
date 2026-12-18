"""Sandbox abstraction for JARVIS Phase 4.

Provides isolated execution environments for risky operations.

Sandbox features:
  - Isolated working directory
  - Controlled environment variables
  - Execution timeout
  - Resource limits where supported
  - Process cleanup
  - Captured output
  - Structured result

Architecture allows different sandbox implementations:
  Sandbox
   ├── LocalSandbox (default)
   ├── RestrictedSandbox
   └── FutureContainerSandbox
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

logger = logging.getLogger("ultron.sandbox")


class SandboxStatus(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CLEANED = "cleaned"


@dataclass
class SandboxResult:
    """Result of a sandboxed execution."""

    status: SandboxStatus
    stdout: str = ""
    stderr: str = ""
    exit_code: int = -1
    duration_ms: float = 0.0
    working_directory: str = ""
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "working_directory": self.working_directory,
            "error": self.error,
        }


_SECRET_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "AUTH")

# What a restricted command genuinely needs to start on Windows and POSIX.
_RESTRICTED_ENV_ALLOW = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "TMPDIR",
        "HOME",
        "USERPROFILE",
        "LANG",
        "LC_ALL",
        "TERM",
        "OS",
        "PROCESSOR_ARCHITECTURE",
    }
)


def _without_secrets(environ: dict[str, str]) -> dict[str, str]:
    """Copy of `environ` minus variables that look like credentials.

    Provider API keys, GitHub tokens and similar live in the process
    environment; a command run for the model must not inherit them.
    """
    return {k: v for k, v in environ.items() if not any(m in k.upper() for m in _SECRET_MARKERS)}


def _restricted_env(environ: dict[str, str]) -> dict[str, str]:
    """Only the allow-listed variables needed to run a program."""
    return {k: v for k, v in environ.items() if k.upper() in _RESTRICTED_ENV_ALLOW}


class Sandbox(ABC):
    """Abstract base class for sandbox implementations."""

    @abstractmethod
    def create(self) -> None:
        """Create the sandbox environment."""
        ...

    @abstractmethod
    def execute(
        self,
        command: str,
        timeout: int = 30,
        env: dict[str, str] | None = None,
    ) -> SandboxResult:
        """Execute a command in the sandbox."""
        ...

    @abstractmethod
    def cleanup(self) -> None:
        """Clean up the sandbox environment."""
        ...

    @abstractmethod
    def get_workspace(self) -> Path:
        """Get the sandbox workspace path."""
        ...


class LocalSandbox(Sandbox):
    """Local sandbox: a throw-away working directory and a credential-free environment.

    Commands run as the current user; this is not an isolation boundary.
    """

    def __init__(
        self,
        base_dir: str | Path | None = None,
        prefix: str = "jarvis_sandbox_",
        auto_cleanup: bool = True,
    ) -> None:
        self._base_dir = Path(base_dir) if base_dir else Path(tempfile.gettempdir())
        self._prefix = prefix
        self._auto_cleanup = auto_cleanup
        self._workspace: Path | None = None
        self._status = SandboxStatus.CREATED

    @property
    def status(self) -> SandboxStatus:
        return self._status

    def create(self) -> None:
        """Create an isolated temporary directory."""
        self._workspace = Path(tempfile.mkdtemp(prefix=self._prefix, dir=self._base_dir))
        self._status = SandboxStatus.CREATED
        logger.info("Sandbox created: %s", self._workspace)

    def _base_env(self) -> dict[str, str]:
        return _without_secrets(dict(os.environ))

    def execute(
        self,
        command: str,
        timeout: int = 30,
        env: dict[str, str] | None = None,
    ) -> SandboxResult:
        """Execute a command in the sandbox."""
        if self._workspace is None:
            self.create()

        self._status = SandboxStatus.RUNNING
        import time

        start_time = time.time()

        # Inherit the environment, minus anything that looks like a credential.
        exec_env = self._base_env()
        if env:
            exec_env.update(env)
        exec_env["JARVIS_SANDBOX"] = "1"
        exec_env["JARVIS_WORKSPACE"] = str(self._workspace)

        use_shell = sys.platform == "win32"

        try:
            process = subprocess.Popen(
                command,
                shell=use_shell,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(self._workspace),
                env=exec_env,
                text=True,
                encoding="utf-8",
                errors="replace",
            )

            try:
                stdout, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                self._status = SandboxStatus.TIMEOUT
                duration = (time.time() - start_time) * 1000
                return SandboxResult(
                    status=SandboxStatus.TIMEOUT,
                    exit_code=-1,
                    duration_ms=duration,
                    working_directory=str(self._workspace),
                    error=f"Command timed out after {timeout}s",
                )

            duration = (time.time() - start_time) * 1000
            self._status = (
                SandboxStatus.COMPLETED if process.returncode == 0 else SandboxStatus.FAILED
            )

            return SandboxResult(
                status=self._status,
                stdout=stdout,
                stderr=stderr,
                exit_code=process.returncode,
                duration_ms=duration,
                working_directory=str(self._workspace),
            )

        except Exception as exc:
            self._status = SandboxStatus.FAILED
            duration = (time.time() - start_time) * 1000
            return SandboxResult(
                status=SandboxStatus.FAILED,
                exit_code=-1,
                duration_ms=duration,
                working_directory=str(self._workspace),
                error=f"Sandbox execution error: {exc}",
            )

    def cleanup(self) -> None:
        """Remove the sandbox directory."""
        if self._workspace and self._workspace.exists():
            try:
                shutil.rmtree(self._workspace)
                self._status = SandboxStatus.CLEANED
                logger.info("Sandbox cleaned: %s", self._workspace)
            except OSError as exc:
                logger.error("Sandbox cleanup failed: %s", exc)

    def get_workspace(self) -> Path:
        if self._workspace is None:
            self.create()
        workspace = self._workspace
        if workspace is None:
            # create() either assigns a workspace or raises, so this is
            # unreachable; keep the declared Path return type honest.
            raise RuntimeError("Sandbox workspace was not created")
        return workspace

    def __enter__(self) -> LocalSandbox:
        self.create()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        if self._auto_cleanup:
            self.cleanup()


class RestrictedSandbox(LocalSandbox):
    """LocalSandbox that starts commands with a minimal, allow-listed environment.

    Not an isolation boundary: commands still run as the current user with
    normal file and network access. What it guarantees is that nothing from
    the parent environment other than the allow-list (`_RESTRICTED_ENV_ALLOW`)
    reaches the command unless the caller passes it explicitly via `env`.
    """

    def __init__(self, base_dir: str | Path | None = None) -> None:
        super().__init__(base_dir, prefix="jarvis_restricted_")

    def _base_env(self) -> dict[str, str]:
        return _restricted_env(dict(os.environ))


__all__ = ["Sandbox", "LocalSandbox", "RestrictedSandbox", "SandboxResult", "SandboxStatus"]
