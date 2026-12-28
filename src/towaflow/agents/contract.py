"""The contract between the Chat/Job runtimes and an Agent type: one adapter runs one Agent turn.

A turn is one prompt sent to an Agent, in a new or an existing Agent session, up to the Agent's final answer. Command
Agents are completion-based (the process runs and its output is the answer); ACP Agents also report events while they
work. Both are driven the same way: `prepare` validates and builds a runnable `Prepared` handle, `prepared.run`
executes and returns a TurnResult, and a TurnObserver receives what happens on the way.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePath
from threading import Event
from typing import Any, Protocol

from ..infra.text_limits import (
    MAX_ACP_PROMPT_BYTES,
    MAX_COMMAND_PROMPT_BYTES,
    MAX_COMMAND_PROMPT_CHARS,
)


class AdapterError(RuntimeError):
    """The turn cannot be prepared: a bad option, a missing executable, a prompt that does not fit."""


#: Backwards-compatible alias for the Command Agent prompt limit (64 KiB).
MAX_PROMPT_BYTES = MAX_COMMAND_PROMPT_BYTES


@dataclass(frozen=True)
class AgentSpec:
    """What an adapter needs of an Agent definition."""

    name: str
    type: str
    command: str
    options: str
    #: Session settings of an ACP Agent (name -> value), applied in this order at the start of every turn.
    session_settings: dict[str, Any] = field(default_factory=dict)
    #: Named configs of an ACP Agent, in saved order: ``[{"name": ..., "session_settings": {...}}, ...]``.
    configs: tuple[dict[str, Any], ...] = ()
    disable_towaflow_mcp: bool = False

    def resolve_session_settings(self, config_name: str | None = None) -> dict[str, Any]:
        """Resolve session_settings for ``config_name`` (or the first config when omitted or not found)."""
        if self.configs:
            chosen = None
            if config_name:
                chosen = next((item for item in self.configs if item.get("name") == config_name), None)
            if chosen is None:
                chosen = self.configs[0]
            value = chosen.get("session_settings")
            return dict(value) if isinstance(value, dict) else {}
        return dict(self.session_settings)

    @classmethod
    def from_row(cls, row) -> AgentSpec:
        configs = tuple(dict(item) for item in (getattr(row, "configs", None) or ()))
        return cls(
            name=row.name,
            type=row.type,
            command=row.command,
            options=row.options,
            session_settings=row.session_settings or {},
            configs=configs,
            disable_towaflow_mcp=bool(getattr(row, "disable_towaflow_mcp", False)),
        )


@dataclass(frozen=True)
class ExecutionTarget:
    """Resolved execution target for an ACP Agent turn or probe (host subprocess vs Docker Compose container)."""

    mode: str = "host"  # "host" | "docker"
    container_profile_id: int | None = None
    container_profile_name: str | None = None
    service: str | None = None
    compose_yaml: str | None = None
    compose_yaml_sha256: str | None = None
    workspace_id: int | None = None
    workspace_name: str | None = None
    use_workspace_container: bool = False

    @property
    def is_docker(self) -> bool:
        return self.mode == "docker"

    @property
    def fingerprint_part(self) -> tuple[str, int | None, str | None, str | None, bool]:
        return (
            self.mode,
            self.container_profile_id,
            self.compose_yaml_sha256,
            self.service,
            self.use_workspace_container,
        )


DEFAULT_EXECUTION_TARGET = ExecutionTarget()


@dataclass(frozen=True)
class Turn:
    """One prompt for one Agent. `session_id` is the Agent session to continue (None for the first turn)."""

    agent: AgentSpec
    prompt: str
    cwd: Path | None
    session_id: str | None
    #: The part of `prompt` the person wrote (the Task, or the message).
    own_text: str | None = None
    #: Persistent owner identity for session pooling: ``("chat", chat_id)`` or ``("job", job_id)``.
    owner_key: tuple[str, int] | None = None
    #: The Workspace of the turn, and whether its Memory is on: an ACP Agent is given the Memory tools only then.
    workspace_name: str = ""
    #: Named ACP config to apply for this turn (None uses the Agent's first config).
    agent_config_name: str | None = None
    #: Execution target (host or Docker Compose container profile). Defaults to host mode when omitted.
    execution_target: ExecutionTarget | None = None

    def __post_init__(self) -> None:
        # Every Chat and Job turn is built here before any adapter starts; limits depend on the Agent adapter type.
        size = len(self.prompt.encode("utf-8"))
        chars = len(self.prompt)
        if self.agent.type == "acp":
            if size > MAX_ACP_PROMPT_BYTES:
                message = (
                    f"the ACP Agent input is too large: {size} bytes; "
                    f"the limit is {MAX_ACP_PROMPT_BYTES} bytes (256 KiB) in UTF-8"
                )
                self._append_own_text_hint(message, size)
        else:
            if size > MAX_COMMAND_PROMPT_BYTES:
                message = (
                    f"the Command Agent input is too large: {size} bytes; "
                    f"the limit is {MAX_COMMAND_PROMPT_BYTES} bytes (64 KiB) and "
                    f"{MAX_COMMAND_PROMPT_CHARS} characters (ACP Agents allow up to 256 KiB)"
                )
                self._append_own_text_hint(message, size)
            elif chars > MAX_COMMAND_PROMPT_CHARS:
                message = (
                    f"the Command Agent input is too large: {chars} characters; "
                    f"the limit is {MAX_COMMAND_PROMPT_CHARS} characters and "
                    f"{MAX_COMMAND_PROMPT_BYTES} bytes (64 KiB) (ACP Agents allow up to 256 KiB)"
                )
                self._append_own_text_hint(message, size)

    def _append_own_text_hint(self, message: str, size: int) -> None:
        own = len(self.own_text.encode("utf-8")) if self.own_text is not None else None
        if own is None:
            message += ". The Workspace instructions and the start or initial message count toward the limit"
        elif own < size:
            message += (
                f". The input is your text ({own} bytes) plus the Workspace instructions and the start or "
                f"initial message TowaFlow puts in front of it ({size - own} bytes); together they are over "
                "the limit"
            )
        raise AdapterError(message)


#: Added to a stored reply when the Agent wrote more than TowaFlow keeps (docs/design/agents.md).
OUTPUT_TRUNCATED_NOTICE = "\n\n_[Output truncated: TowaFlow keeps the first 5 MiB of an Agent's output.]_"


@dataclass(frozen=True)
class TurnResult:
    """How a turn ended. `status` is exited (`exit_code` says how), failed, timeout, cancelled or start_error;
    `stdout` is the Agent's final answer, `stderr` and `reason` say what went wrong. `session_id` is the Agent session
    the turn ran in."""

    status: str
    exit_code: int | None
    stdout: str
    stderr: str
    duration_sec: float
    reason: str | None = None
    session_id: str | None = None
    #: True when the Agent wrote more than was kept: `stdout` / `stderr` then hold only the start of it
    stdout_truncated: bool = False
    stderr_truncated: bool = False
    #: The last characters of stdout, kept even when `stdout` holds only the start of a longer output
    stdout_tail: str = ""
    #: True when the subturn's stdout was already persisted to the conversation before entering background wait
    stdout_persisted: bool = False

    @property
    def ok(self) -> bool:
        return self.status == "exited" and self.exit_code == 0


@dataclass(frozen=True)
class AgentEvent:
    """A normalized event of a running turn (docs/design/agents.md)."""

    type: str
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentProtocolRequest:
    """Protocol DTO for a permission or question an Agent asks the person. `external_id` is the Agent's own ID."""

    kind: str  # "permission" | "question"
    external_id: str
    session_id: str
    payload: dict[str, Any]
    #: The Agent's own `toolCall` of a permission, as it sent it. Not stored and not shown: only a decision about
    #: the request itself (`TurnObserver.auto_approve`) may read it; `payload` is the text made for the person.
    tool_call: dict[str, Any] | None = None


class TurnObserver:
    """Receives what happens during a turn. Every method does nothing; a runtime overrides what it needs."""

    def session(self, session_id: str) -> None:
        """The Agent session was created (called as soon as its ID is known; not called for Command Agents)."""

    def runtime_context(self, cwd: PurePath | str, *, container_mode: bool = False) -> None:
        """Called once the execution backend's live working directory is known (for example after ``runner.hello``)."""

    def event(self, event: AgentEvent) -> None:
        """A normalized event."""

    def title(self, title: str) -> None:
        """The Agent gave the session a title (ACP `session_info_update`): the first non-empty line, trimmed and free
        of control characters, not yet shortened or masked. May be called again with a new title."""

    def environment(self) -> dict[str, str]:
        """Extra environment for a Command Agent process: how its own tools reach this turn."""
        return {}

    def request_asked(self, request: AgentProtocolRequest) -> None:
        """The Agent waits for the person; the turn continues only after `AgentAdapter.deliver`."""

    def auto_approve(self, _request: AgentProtocolRequest) -> str | None:
        """The name of the rule that approves this permission request without asking the person (the Agent is then
        told "allow once"), or None to ask. Must not raise; the Agent is not asked about anything it does not need."""
        return None

    def request_resolved(self, kind: str, external_id: str, reply: Any) -> None:
        """The Agent was told the reply (or the request ended). `reply` is `once`, `always` or `reject` for a
        permission; for a question the answers, or None when it was dismissed."""


class Prepared(Protocol):
    """A validated turn ready to run: opaque to the runtimes except for `cwd`, `shown` (the command as written to the
    log), `session_id` (the session the turn will run in, when known before it starts), and `run` (which executes the
    turn through the adapter that prepared it)."""

    @property
    def cwd(self) -> Path | None: ...
    @property
    def shown(self) -> str: ...
    @property
    def session_id(self) -> str | None: ...

    def run(self, observer: TurnObserver, cancel: Event | None = None) -> TurnResult:
        """Run the prepared turn to its end."""
        ...


class AgentAdapter(Protocol):
    #: True when the Agent issues its own session ID (stored as soon as it exists); False when TowaFlow makes one up
    #: and the runtime stores it after the first successful turn.
    issues_session_id: bool
    #: What a permission or question the Agent raises itself records as its source (`acp`); a Command Agent raises none.
    request_source: str

    def ensure_runnable(self, agent: AgentSpec, execution_target: ExecutionTarget | None = None) -> None:
        """Raise AdapterError when the Agent's executable is not usable."""

    def prepare(self, turn: Turn) -> Prepared:
        """Validate the turn and build a runnable `Prepared` handle. Raise AdapterError."""

    def deliver(self, kind: str, external_id: str, reply: Any) -> None:
        """Tell the running turn the person's reply: `once`, `always` or `reject` for a permission, a list of answer
        lists for a question. Raise AdapterError."""

    def is_pending(self, kind: str, external_id: str) -> bool:
        """Whether the Agent still holds this request, unanswered. Raise AdapterError when unknown."""


EventSink = Callable[[AgentEvent], None]
