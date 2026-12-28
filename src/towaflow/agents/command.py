"""The Command Agent: one process per turn, non-interactive. Its stdout and stderr are passed on while it runs; its
stdout is the answer and is stored when the process ends."""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event

from ..execution.command_runner import (
    CommandExecutionError,
    CommandExecutionSpec,
    CommandRunner,
    OutputPolicy,
    PreparedCommandExecution,
)
from ..execution.process_runner import ProcessRunner
from .contract import AdapterError, AgentAdapter, AgentEvent, AgentSpec, Turn, TurnObserver, TurnResult


COMMAND_TIMEOUT_SEC = 300.0


@dataclass(frozen=True)
class PreparedCommand:
    argv: tuple[str, ...]
    cwd: Path
    shown: str
    session_id: str | None
    execution: PreparedCommandExecution
    _adapter: CommandAdapter = field(repr=False, compare=False)

    def run(self, observer: TurnObserver, cancel: Event | None = None) -> TurnResult:
        return self._adapter.run(self, observer, cancel)


class CommandAdapter(AgentAdapter):
    issues_session_id = False
    request_source = ""  # a Command Agent raises no interactive requests

    def __init__(self, runner: ProcessRunner | None = None, *, timeout_sec: float = COMMAND_TIMEOUT_SEC):
        self.runner = runner or ProcessRunner()
        self.command_runner = CommandRunner(self.runner)
        self.timeout_sec = timeout_sec

    def ensure_runnable(self, agent: AgentSpec, execution_target=None) -> None:
        _ = execution_target
        try:
            self.command_runner.ensure_runnable(agent.command, f"Agent {agent.name!r}")
        except CommandExecutionError as exc:
            raise AdapterError(str(exc)) from exc

    def prepare(self, turn: Turn) -> PreparedCommand:
        if turn.cwd is None:
            raise AdapterError("workspace work directory is not configured")
        session_id = turn.session_id or str(uuid.uuid4())
        spec = CommandExecutionSpec(
            owner=f"Agent {turn.agent.name!r}",
            command=turn.agent.command,
            options=turn.agent.options,
            kind="command",
            variables={
                "prompt": turn.prompt,
                "session_id": session_id,
                "work_directory": str(turn.cwd),
            },
            cwd=turn.cwd,
            timeout_sec=self.timeout_sec,
            purpose="agent",
        )
        try:
            execution = self.command_runner.prepare(spec)
        except CommandExecutionError as exc:
            raise AdapterError(str(exc)) from exc
        return PreparedCommand(execution.argv, execution.cwd, execution.shown, session_id, execution, self)

    def run(self, prepared: PreparedCommand, observer: TurnObserver, cancel: Event | None = None) -> TurnResult:
        names = {"stdout": "agent.text.delta", "stderr": "agent.stderr.delta"}

        def notify(event: AgentEvent) -> None:
            with contextlib.suppress(Exception):  # a failing observer must not break the turn
                observer.event(event)

        def forward(stream: str, text: str) -> None:
            # stdout is the Agent's answer; stderr stays apart from it and is never presented as the answer
            notify(AgentEvent(names[stream], {"text": text}))

        notify(AgentEvent("agent.started"))
        notify(AgentEvent("agent.status", {"phase": "working"}))
        result = self.command_runner.execute(
            prepared.execution,
            output=OutputPolicy(retain_bytes=self.runner.max_retained_bytes, log_file=None, on_output=forward),
            cancel=cancel,
            extra_env=observer.environment(),
        )
        return TurnResult(
            result.status,
            result.exit_code,
            result.stdout,
            result.stderr,
            result.duration_sec,
            result.reason,
            prepared.session_id,
            result.stdout_truncated,
            result.stderr_truncated,
            result.stdout_tail,
        )

    def deliver(self, _kind: str, _external_id: str, _reply) -> None:
        raise AdapterError("a Command Agent's requests are not delivered through its adapter")

    def is_pending(self, _kind: str, _external_id: str) -> bool:
        return False
