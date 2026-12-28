"""The ACP adapter: drives a persistent ``AcpSession`` from ``AcpSessionPool`` (with standalone fallback)."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from contextlib import nullcontext
from pathlib import Path
from threading import Event, Lock
from typing import Any

from ...infra import executables
from ...infra.command_contract import CommandContractError, split_options
from ...infra.logs import command_text, duration_text, event as log
from ...execution.process_runner import EnvPolicy
from ..contract import (
    DEFAULT_EXECUTION_TARGET,
    AdapterError,
    AgentAdapter,
    AgentEvent,
    AgentSpec,
    ExecutionTarget,
    Turn,
    TurnObserver,
    TurnResult,
)
from .backend import AcpBackendFactory, AcpTransportBackend
from .client import AcpCancelledError, AcpError, AcpStartError
from .mapper import AcpTurnState
from .pool import AcpSessionPool, OwnerKey
from .turn_runner import give_title
from .session import (
    AUTH_REQUIRED_CODE,
    AcpSession,
    apply_session_config,
    handle_agent_request,
    towaflow_mcp_server,
    with_sign_in_hint,
)

__all__ = [
    "AUTH_REQUIRED_CODE",
    "AcpAdapter",
    "PreparedAcp",
    "apply_session_config",
    "towaflow_mcp_server",
    "with_sign_in_hint",
]

DEFAULT_BACKGROUND_WAIT_TIMEOUT_SEC = 3600.0
DEFAULT_BACKGROUND_POLL_INTERVAL_SEC = 0.25
DEFAULT_BACKGROUND_SETTLE_SEC = 0.5
BACKGROUND_SETTLE_POLL_SEC = 0.05


@dataclass(frozen=True)
class PreparedAcp:
    command: str
    options: tuple[str, ...]
    prompt: str
    cwd: Path | None
    session_id: str | None
    shown: str
    session_settings: dict = field(default_factory=dict)
    owner: str = ""  # how the Agent is named in an error
    agent_name: str = ""
    owner_key: OwnerKey | None = None
    workspace_name: str = ""
    mcp_enabled: bool = True
    execution_target: ExecutionTarget = DEFAULT_EXECUTION_TARGET
    _adapter: AcpAdapter | None = field(default=None, repr=False, compare=False)

    @property
    def container_mode(self) -> bool:
        return self.execution_target.is_docker

    def run(self, observer: TurnObserver, cancel: Event | None = None) -> TurnResult:
        if self._adapter is None:
            raise RuntimeError("PreparedAcp is not bound to an AcpAdapter; use adapter.prepare() or adapter.run()")
        return self._adapter.run(self, observer, cancel)


MAX_BACKGROUND_FOLLOWUPS = 5
BACKGROUND_FOLLOWUP_PROMPT = "Background process finished. Check the output/results and continue."


class AcpAdapter(AgentAdapter):
    issues_session_id = True
    request_source = "acp"  # what a request this adapter raises records as its source
    uses_session_credentials = True

    def __init__(
        self,
        *,
        startup_timeout_sec: float = 30.0,
        abort_wait_sec: float = 5.0,
        registry=None,
        pool: AcpSessionPool | None = None,
        env_policy: EnvPolicy | None = None,
        background_wait_timeout_sec: float = DEFAULT_BACKGROUND_WAIT_TIMEOUT_SEC,
        background_poll_interval_sec: float = DEFAULT_BACKGROUND_POLL_INTERVAL_SEC,
        background_settle_sec: float = DEFAULT_BACKGROUND_SETTLE_SEC,
        max_background_followups: int = MAX_BACKGROUND_FOLLOWUPS,
        backend_factory: AcpBackendFactory | None = None,
    ) -> None:
        self.registry = registry
        self.pool = pool
        self.env_policy = env_policy if env_policy is not None else (pool.env_policy if pool is not None else None)
        self.backend_factory = (
            backend_factory if backend_factory is not None else (pool.backend_factory if pool is not None else None)
        )
        self.startup_timeout_sec = startup_timeout_sec
        self.abort_wait_sec = abort_wait_sec
        self.background_wait_timeout_sec = background_wait_timeout_sec
        self.background_poll_interval_sec = background_poll_interval_sec
        self.background_settle_sec = max(0.0, background_settle_sec)
        self.max_background_followups = max(0, max_background_followups)
        self._lock = Lock()
        self._session: AcpSession | None = None

    # --- validation -------------------------------------------------------------------------------------

    def ensure_runnable(self, agent: AgentSpec, execution_target: ExecutionTarget | None = None) -> None:
        if execution_target is not None and execution_target.is_docker:
            command = agent.command.strip()
            if not command or "\x00" in command:
                raise AdapterError(f"Agent {agent.name!r}: command must not be empty")
            return
        try:
            executables.check(agent.command, f"Agent {agent.name!r}")
        except executables.ExecutableError as exc:
            raise AdapterError(str(exc)) from exc

    def prepare(self, turn: Turn) -> PreparedAcp:
        agent = turn.agent
        try:
            if "{{" in agent.options:
                raise ValueError("options of an ACP Agent cannot use template variables")
            options = split_options(agent.options)
        except (ValueError, CommandContractError) as exc:
            raise AdapterError(f"Agent {agent.name!r}: {exc}") from exc
        shown = command_text(agent.options, (agent.command, *options))
        return PreparedAcp(
            agent.command,
            options,
            turn.prompt,
            turn.cwd,
            turn.session_id,
            shown,
            agent.resolve_session_settings(turn.agent_config_name),
            f"Agent {agent.name!r}",
            agent.name,
            turn.owner_key,
            turn.workspace_name,
            not agent.disable_towaflow_mcp,
            turn.execution_target or DEFAULT_EXECUTION_TARGET,
            _adapter=self,
        )

    # --- requests ----------------------------------------------------------------------------------------

    def deliver(self, kind: str, external_id: str, reply: Any) -> None:
        with self._lock:
            session = self._session
        if session is None:
            raise AdapterError("this ACP permission request is no longer pending")
        session.deliver(kind, external_id, reply)

    def is_pending(self, kind: str, external_id: str) -> bool:
        if kind not in ("permission", "question"):
            return False
        with self._lock:
            session = self._session
        if session is None:
            raise AdapterError("the ACP Agent of this turn is no longer running")
        return session.is_pending(kind, external_id)

    def _handle_agent_request(
        self,
        client: AcpTransportBackend,
        state: AcpTurnState,
        msg: dict,
        observer: TurnObserver,
        cancel: Event | None = None,
    ) -> None:
        """Retained for unit tests verifying unrecordable request fallback directly."""
        handle_agent_request(client, self._lock, state, msg, observer, cancel)

    @staticmethod
    def _take_late_titles(client: AcpTransportBackend, state: AcpTurnState, observer: TurnObserver) -> None:
        """Read any title notification already buffered in ``client`` without waiting for more."""
        while (item := client.poll_message(0)) is not None:
            kind, msg = item
            if kind == "msg" and isinstance(msg, dict) and "method" in msg and "id" not in msg:
                title = state.feed_title(msg)
                if title is not None:
                    give_title(title, observer)

    # --- the turn ---------------------------------------------------------------------------------------

    def run(self, prepared: PreparedAcp, observer: TurnObserver, cancel: Event | None = None) -> TurnResult:
        started = time.monotonic()
        argv = (prepared.command, *prepared.options)
        pooled = self.pool is not None and prepared.owner_key is not None
        is_job = prepared.owner_key is not None and prepared.owner_key[0] == "job"
        on_idle_title = getattr(observer, "on_title", None)
        on_idle_tool_update = getattr(observer, "on_idle_tool_update", None)

        def fail_result(status: str, reason: str, session_id: str | None = None) -> TurnResult:
            return TurnResult(
                status, None, "", "", time.monotonic() - started, reason, session_id or prepared.session_id
            )

        session: AcpSession | None = None
        leased = False
        try:
            try:
                if pooled:
                    if self.pool is None or prepared.owner_key is None:
                        raise RuntimeError("pooled session requires pool and owner key")
                    session = self.pool.acquire(
                        prepared.owner_key,
                        argv=argv,
                        cwd=prepared.cwd,
                        session_id=prepared.session_id,
                        session_settings=prepared.session_settings,
                        agent_name=prepared.agent_name,
                        owner_label=prepared.owner,
                        observer=observer,
                        on_idle_title=on_idle_title,
                        on_idle_tool_update=on_idle_tool_update,
                        workspace_name=prepared.workspace_name,
                        mcp_enabled=prepared.mcp_enabled,
                        execution_target=prepared.execution_target,
                        cancel=cancel,
                        lease=True,
                    )
                    leased = True
                else:
                    session = AcpSession(
                        owner_key=prepared.owner_key,
                        argv=argv,
                        cwd=prepared.cwd,
                        agent_name=prepared.agent_name,
                        owner_label=prepared.owner,
                        registry=self.registry,
                        credentials=getattr(observer, "_credentials", None),
                        env_policy=self.env_policy,
                        startup_timeout_sec=self.startup_timeout_sec,
                        abort_wait_sec=self.abort_wait_sec,
                        workspace_name=prepared.workspace_name,
                        mcp_enabled=prepared.mcp_enabled,
                        execution_target=prepared.execution_target,
                        backend_factory=self.backend_factory,
                    )
                    session.start(
                        session_id=prepared.session_id,
                        session_settings=prepared.session_settings,
                        observer=observer,
                        cancel=cancel,
                    )
            except AcpCancelledError:
                self._emit_terminal(observer, AgentEvent("agent.cancelled"))
                return fail_result("cancelled", "turn cancelled")
            except AcpStartError as exc:
                return fail_result("start_error", str(exc))
            except (AcpError, KeyError, TypeError, RuntimeError) as exc:
                auth_methods = getattr(exc, "auth_methods", None) or (
                    session.auth_methods if session is not None else []
                )
                message = with_sign_in_hint(
                    str(exc),
                    getattr(exc, "code", None),
                    auth_methods,
                    container=prepared.execution_target.is_docker,
                )
                self._emit_terminal(observer, AgentEvent("agent.failed", {"message": message}))
                return fail_result("failed", message)

            with self._lock:
                self._session = session

            # Sync live runtime_cwd (including for reused pooled Docker sessions) before running the turn.
            observer.runtime_context(session.runtime_cwd, container_mode=session.is_container)

            try:
                result = self._run_turns(
                    session,
                    prepared.prompt,
                    observer,
                    cancel,
                    started,
                    wait_for_background=True,
                    already_leased=leased,
                )
            finally:
                if leased:
                    session.runner.end_lease()
                    leased = False
            # For Chats, keep a healthy session resident across logical executions; evict if cancelled/timed out/dead.
            if not is_job and (result.status in ("cancelled", "timeout") or not session.alive()):
                self._evict(prepared.owner_key, session, close_session=False)
            return result
        finally:
            if leased and session is not None:
                session.runner.end_lease()
            with self._lock:
                self._session = None
            if session is not None:
                if is_job:
                    self._evict(prepared.owner_key, session, close_session=session.alive())
                elif not pooled:
                    session.stop()

    def _run_turns(
        self,
        session: AcpSession,
        initial_prompt: str,
        observer: TurnObserver,
        cancel: Event | None,
        started: float,
        *,
        wait_for_background: bool = True,
        already_leased: bool = False,
    ) -> TurnResult:
        """Execute an ACP ``session/prompt`` turn; when background children remain, wait for them and send a
        transparent follow-up prompt up to ``max_background_followups`` times (shared by Chat and Job)."""
        with nullcontext() if already_leased else session.execution_lease(observer):
            followup_count = 0
            prompt = initial_prompt
            while True:
                interim_persisted = False
                self._emit_event(observer, AgentEvent("agent.status", {"phase": "working"}))
                result = session.run_turn(
                    prompt,
                    observer,
                    cancel,
                    emit_started=(followup_count == 0),
                    emit_completed=False,
                    part_id=f"acp_text:{followup_count}",
                )
                if not result.ok:
                    return result

                if not (wait_for_background and session.has_external_children()):
                    break

                if cancel is not None and cancel.is_set():
                    self._emit_terminal(observer, AgentEvent("agent.cancelled"))
                    return TurnResult(
                        "cancelled",
                        None,
                        result.stdout,
                        result.stderr,
                        time.monotonic() - started,
                        "turn cancelled",
                        result.session_id,
                        stdout_truncated=result.stdout_truncated,
                    )

                # When no ACP tool call stayed non-terminal at end_turn, give synchronous child processes a brief
                # settle window to finish tearing down before treating them as genuine background work.
                wait_started = time.monotonic()
                settle_sec = (
                    0.0
                    if session.open_background_tools()
                    else min(self.background_settle_sec, self.background_wait_timeout_sec)
                )
                if settle_sec > 0.0:
                    settle_outcome = session.wait_for_background(
                        cancel,
                        timeout_sec=settle_sec,
                        poll_interval_sec=min(BACKGROUND_SETTLE_POLL_SEC, self.background_poll_interval_sec),
                    )
                    if settle_outcome == "done":
                        break
                    if settle_outcome == "cancelled":
                        self._emit_terminal(observer, AgentEvent("agent.cancelled"))
                        return TurnResult(
                            "cancelled",
                            None,
                            result.stdout,
                            result.stderr,
                            time.monotonic() - started,
                            "turn cancelled",
                            result.session_id,
                            stdout_truncated=result.stdout_truncated,
                        )
                    if settle_outcome == "dead":
                        reason = "the ACP Agent exited while waiting for background work"
                        self._emit_terminal(observer, AgentEvent("agent.failed", {"message": reason}))
                        return TurnResult(
                            "failed",
                            None,
                            result.stdout,
                            result.stderr,
                            time.monotonic() - started,
                            reason,
                            result.session_id,
                            stdout_truncated=result.stdout_truncated,
                        )

                on_background_wait = getattr(observer, "on_background_wait", None)
                if callable(on_background_wait):
                    on_background_wait(stdout=result.stdout, truncated=result.stdout_truncated)
                    interim_persisted = True

                self._emit_event(observer, AgentEvent("agent.status", {"phase": "waiting_background"}))
                log(
                    "agent",
                    "ACP waiting for background process",
                    workspace=session.workspace_name or None,
                    owner=session.owner_label,
                    agent=session.agent_name,
                    pid=session.client.pid,
                )
                remaining_timeout = max(0.0, self.background_wait_timeout_sec - (time.monotonic() - wait_started))
                outcome = session.wait_for_background(
                    cancel,
                    timeout_sec=remaining_timeout,
                    poll_interval_sec=self.background_poll_interval_sec,
                )
                log(
                    "agent",
                    "ACP background wait finished",
                    level=logging.WARNING if outcome in ("timeout", "dead") else logging.INFO,
                    workspace=session.workspace_name or None,
                    owner=session.owner_label,
                    agent=session.agent_name,
                    pid=session.client.pid,
                    outcome=outcome,
                    duration=duration_text(time.monotonic() - wait_started),
                )
                unpersisted_stdout = "" if interim_persisted else result.stdout
                if outcome == "cancelled":
                    self._emit_terminal(observer, AgentEvent("agent.cancelled"))
                    return TurnResult(
                        "cancelled",
                        None,
                        unpersisted_stdout,
                        result.stderr,
                        time.monotonic() - started,
                        "turn cancelled",
                        result.session_id,
                        stdout_truncated=result.stdout_truncated,
                        stdout_persisted=interim_persisted,
                    )
                if outcome == "dead":
                    reason = "the ACP Agent exited while waiting for background work"
                    self._emit_terminal(observer, AgentEvent("agent.failed", {"message": reason}))
                    return TurnResult(
                        "failed",
                        None,
                        unpersisted_stdout,
                        result.stderr,
                        time.monotonic() - started,
                        reason,
                        result.session_id,
                        stdout_truncated=result.stdout_truncated,
                        stdout_persisted=interim_persisted,
                    )
                if outcome == "timeout":
                    reason = (
                        f"timed out after {int(self.background_wait_timeout_sec)}s "
                        "waiting for background work to finish"
                    )
                    log("agent", "ACP background wait timed out", reason=reason, level=logging.WARNING)
                    self._emit_terminal(observer, AgentEvent("agent.failed", {"message": reason}))
                    return TurnResult(
                        "timeout",
                        None,
                        unpersisted_stdout,
                        result.stderr,
                        time.monotonic() - started,
                        reason,
                        result.session_id,
                        stdout_truncated=result.stdout_truncated,
                        stdout_persisted=interim_persisted,
                    )

                if followup_count >= self.max_background_followups:
                    log(
                        "agent",
                        "ACP background follow-up limit reached",
                        limit=self.max_background_followups,
                        level=logging.INFO,
                    )
                    break

                followup_count += 1
                prompt = BACKGROUND_FOLLOWUP_PROMPT
                on_followup = getattr(observer, "on_followup", None)
                if callable(on_followup):
                    on_followup(
                        previous_stdout=unpersisted_stdout,
                        previous_truncated=result.stdout_truncated,
                        prompt=prompt,
                        attempt=followup_count,
                        max_attempts=self.max_background_followups,
                    )

            self._emit_terminal(observer, AgentEvent("agent.completed"))
            return TurnResult(
                "exited",
                0,
                "" if interim_persisted else result.stdout,
                result.stderr,
                time.monotonic() - started,
                None,
                result.session_id,
                stdout_truncated=result.stdout_truncated,
                stdout_persisted=interim_persisted,
            )

    def _evict(self, owner_key: OwnerKey | None, session: AcpSession, *, close_session: bool) -> None:
        if self.pool is not None and owner_key is not None:
            self.pool.release_and_stop(owner_key, close_session=close_session, expected=session)
        else:
            session.stop(close_session=close_session)

    @staticmethod
    def _emit_event(observer: TurnObserver, event: AgentEvent) -> None:
        try:
            observer.event(event)
        except Exception:
            logging.getLogger("towaflow.agent").exception("an Agent turn observer failed")

    @staticmethod
    def _emit_terminal(observer: TurnObserver, event: AgentEvent) -> None:
        AcpAdapter._emit_event(observer, event)
