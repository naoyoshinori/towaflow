"""Shared shell-free command execution layer for Command Agents and Workflows."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from typing import Protocol

from ..infra import executables
from ..infra.command_contract import CommandContractError, build_command_argv
from ..infra.job_artifacts import ConsoleLog
from ..infra.logs import command_text, duration_text
from .process_runner import MAX_RETAINED_BYTES, ProcessResult, ProcessRunner


class CommandExecutionError(RuntimeError):
    """Raised when a configured command cannot be prepared or verified before launch."""


class CommandBackend(Protocol):
    """Execution backend interface (local process runner today, container runner in the future)."""

    def run(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        timeout_sec: float | None = None,
        cancel: Event | None = None,
        environ: Mapping[str, str] | None = None,
        extra_env: Mapping[str, str] | None = None,
        on_output: Callable[[str, str], None] | None = None,
        purpose: str = "process",
        max_retained_bytes: int | None = None,
    ) -> ProcessResult:
        """Run ``argv`` inside ``cwd`` and return the normalized ``ProcessResult``."""


@dataclass(frozen=True)
class OutputPolicy:
    """Controls how stdout/stderr are retained in RAM, written to log files, and streamed to listeners."""

    retain_bytes: int = MAX_RETAINED_BYTES
    log_file: ConsoleLog | None = None
    on_output: Callable[[str, str], None] | None = None


@dataclass(frozen=True)
class CommandExecutionSpec:
    """Unprepared command configuration and substitution variables for one run."""

    owner: str
    command: str
    options: str
    kind: str
    variables: Mapping[str, str]
    cwd: Path
    timeout_sec: float | None
    purpose: str


@dataclass(frozen=True)
class PreparedCommandExecution:
    """Validated command ready for execution."""

    command: str
    argv: tuple[str, ...]
    cwd: Path
    shown: str
    owner: str
    timeout_sec: float | None
    purpose: str


def _closing_line(result: ProcessResult) -> str:
    took = duration_text(result.duration_sec)
    if result.status == "exited":
        return f"[exit code {result.exit_code} after {took}]"
    reason = f": {result.reason}" if result.reason else ""
    return f"[{result.status} after {took}{reason}]"


class CommandRunner:
    """Shared validation, preparation, I/O routing, and lifecycle execution over a ``CommandBackend``."""

    def __init__(self, backend: CommandBackend | None = None) -> None:
        self.backend: CommandBackend = backend or ProcessRunner()

    def ensure_runnable(self, command: str, owner: str) -> None:
        """Raise ``CommandExecutionError`` if ``command`` cannot be located or executed."""
        try:
            executables.check(command, owner)
        except executables.ExecutableError as exc:
            raise CommandExecutionError(str(exc)) from exc

    def prepare(self, spec: CommandExecutionSpec) -> PreparedCommandExecution:
        """Validate template options and build the redacted display command and argument vector."""
        try:
            argv = build_command_argv(spec.command, spec.options, kind=spec.kind, values=spec.variables)
        except CommandContractError as exc:
            raise CommandExecutionError(str(exc)) from exc
        return PreparedCommandExecution(
            command=spec.command,
            argv=argv,
            cwd=spec.cwd,
            shown=command_text(spec.options, argv),
            owner=spec.owner,
            timeout_sec=spec.timeout_sec,
            purpose=spec.purpose,
        )

    def execute(
        self,
        prepared: PreparedCommandExecution,
        *,
        output: OutputPolicy,
        cancel: Event | None = None,
        environ: Mapping[str, str] | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> ProcessResult:
        """Run ``prepared`` through the backend with unified log-file and stream output handling."""
        log_file = output.log_file
        listener = output.on_output

        def sink(stream: str, text: str) -> None:
            if log_file is not None:
                log_file.write(text)
            if listener is not None:
                listener(stream, text)

        combined_sink = sink if (log_file is not None or listener is not None) else None
        if log_file is None:
            return self.backend.run(
                prepared.argv,
                cwd=prepared.cwd,
                timeout_sec=prepared.timeout_sec,
                cancel=cancel,
                environ=environ,
                extra_env=extra_env,
                on_output=combined_sink,
                purpose=prepared.purpose,
                max_retained_bytes=output.retain_bytes,
            )

        log_file.line(f"$ {prepared.shown}")
        try:
            result = self.backend.run(
                prepared.argv,
                cwd=prepared.cwd,
                timeout_sec=prepared.timeout_sec,
                cancel=cancel,
                environ=environ,
                extra_env=extra_env,
                on_output=combined_sink,
                purpose=prepared.purpose,
                max_retained_bytes=output.retain_bytes,
            )
            log_file.line(_closing_line(result), force=True)
            return result
        except BaseException as exc:
            log_file.line(f"[failed: {type(exc).__name__}]", force=True)
            raise
        finally:
            log_file.close()
