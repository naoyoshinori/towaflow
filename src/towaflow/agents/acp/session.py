"""A persistent ACP subprocess and session shared across turns of one Chat or Job.

Keeping the ACP subprocess alive across turns avoids tearing down background commands (such as long-running tests)
when a turn finishes with ``end_turn``, preserves the CLI's live MCP helper (``towaflow mcp``) through a
session-scoped ``SessionGrant``, and dispatches idle ``session/update`` notifications cleanly between turns.

``AcpSession`` owns the lifecycle (start, settings, stop, lease, matching) and works through two collaborators:
``AcpRpcTransport`` (requests and the dispatcher thread, ``transport.py``) and ``AcpTurnRunner`` (turns, background
tools and idle messages, ``turn_runner.py``). Answers to the Agent's own requests are in ``permissions.py``.

Lock order (one direction only; taking them in the opposite order is forbidden)::

    AcpSession._stop_lock  ->  AcpSession._lock  ->  AcpRpcTransport._lock

``stop`` is the only place that holds all three: it takes ``_stop_lock``, then ``_lock``, and closes the transport
inside it. The turn runner shares ``_lock`` and has none of its own; the transport calls back into the session and
the runner only with no lock held.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path, PurePath
from typing import Any

from ..._version import __version__
from ...infra.logs import event as log
from ...execution.turn_credentials import SessionGrant, TurnCredentials
from ..contract import DEFAULT_EXECUTION_TARGET, ExecutionTarget, TurnObserver, TurnResult
from .backend import AcpBackendFactory, AcpTransportBackend
from .client import AcpCancelledError, AcpClient, AcpError, AcpStartError
from .mapper import AcpTurnState
from .permissions import handle_agent_request
from .session_setup import (
    AUTH_REQUIRED_CODE,
    apply_session_config,
    towaflow_mcp_server,
    supports_close,
    supports_load,
    supports_resume,
    with_sign_in_hint,
)
from .transport import AcpRpcTransport
from .turn_runner import AcpTurnRunner, guard

__all__ = [
    "AUTH_REQUIRED_CODE",
    "AcpSession",
    "apply_session_config",
    "handle_agent_request",
    "towaflow_mcp_server",
    "with_sign_in_hint",
]


class AcpSession:
    """One live ACP subprocess + initialized ACP session that survives across turns."""

    def __init__(
        self,
        *,
        owner_key: tuple[str, int] | None,
        argv: tuple[str, ...],
        cwd: Path | None,
        agent_name: str,
        owner_label: str,
        registry=None,
        credentials: TurnCredentials | None = None,
        env_policy=None,
        startup_timeout_sec: float = 30.0,
        abort_wait_sec: float = 5.0,
        on_idle_title: Callable[[str], None] | None = None,
        on_idle_tool_update: Callable[[dict[str, Any]], None] | None = None,
        on_dead: Callable[[AcpSession], None] | None = None,
        workspace_name: str = "",
        mcp_enabled: bool = True,
        execution_target: ExecutionTarget | None = None,
        backend_factory: AcpBackendFactory | None = None,
    ) -> None:
        self.owner_key = owner_key
        self.argv = argv
        self.cwd = Path(cwd) if cwd is not None else None
        self.workspace_name = workspace_name
        self.mcp_enabled = mcp_enabled
        self.execution_target = execution_target or DEFAULT_EXECUTION_TARGET
        # Memory tools and execution target are part of what the session was started with: changes start a new one.
        self.fingerprint = (
            argv,
            str(self.cwd.resolve()) if self.cwd is not None else None,
            mcp_enabled,
            self.execution_target.fingerprint_part,
        )
        self.agent_name = agent_name
        self.owner_label = owner_label
        self.registry = registry
        self.credentials = credentials
        self.startup_timeout_sec = startup_timeout_sec
        self.abort_wait_sec = abort_wait_sec
        self.on_idle_title = on_idle_title
        self.on_idle_tool_update = on_idle_tool_update
        self.on_dead = on_dead

        self._grant: SessionGrant | None = SessionGrant() if mcp_enabled else None
        self._grant_secret: str | None = None
        self.client: AcpTransportBackend
        if backend_factory is not None:
            self.client = backend_factory(
                argv=argv,
                cwd=self.cwd,
                owner_key=owner_key,
                execution_target=self.execution_target,
                mcp_enabled=mcp_enabled,
                grant=self._grant,
                registry=registry,
                env_policy=env_policy,
            )
        else:
            if self.cwd is None:
                raise AcpStartError("workspace work directory is not configured")
            self.client = AcpClient(argv, self.cwd, registry=registry, env_policy=env_policy)
        self.session_id: str | None = None
        self.capabilities: dict[str, Any] = {}
        self.auth_methods: list[Any] = []
        self.session_settings: dict[str, Any] = {"configOptions": [], "modes": None}
        self.applied_config: dict[str, Any] | None = None
        self.baseline_pids: set[int] = set()
        self.last_used: float = time.monotonic()

        self._lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._stopped = False
        self._alive = False
        self.runner = AcpTurnRunner(self)
        self.transport = AcpRpcTransport(self.client, on_message=self.runner.route, on_eof=self._on_eof)

    # --- state ------------------------------------------------------------------------------------------------

    @property
    def runtime_cwd(self) -> PurePath:
        return self.client.runtime_cwd

    @property
    def is_container(self) -> bool:
        return self.client.is_container

    @property
    def busy(self) -> bool:
        return self.runner.busy

    def alive(self) -> bool:
        with self._lock:
            if self._stopped or not self._alive:
                return False
        return self.client.alive()

    def matches(
        self,
        argv: tuple[str, ...],
        cwd: Path | None,
        session_id: str | None,
        mcp_enabled: bool = True,
        execution_target: ExecutionTarget | None = None,
    ) -> bool:
        if not self.alive():
            return False
        target = execution_target or DEFAULT_EXECUTION_TARGET
        resolved_cwd = str(Path(cwd).resolve()) if cwd is not None else None
        if self.fingerprint != (
            argv,
            resolved_cwd,
            mcp_enabled,
            target.fingerprint_part,
        ):
            return False
        return not (session_id is None or self.session_id != session_id)

    def has_external_children(self) -> bool:
        """True when the ACP subprocess has running external descendants beyond the session baseline."""
        if not self.alive():
            return False
        return self.client.has_external_children(self.baseline_pids)

    @contextmanager
    def execution_lease(self, observer: TurnObserver) -> Iterator[None]:
        """Hold this session across a full logical execution, so idle reaping or LRU eviction never reaps it between
        subturns."""
        with self.runner.lease(observer):
            yield

    # --- turns (see AcpTurnRunner) ----------------------------------------------------------------------------

    def run_turn(
        self,
        prompt: str,
        observer: TurnObserver,
        cancel: threading.Event | None = None,
        *,
        emit_started: bool = True,
        emit_completed: bool = True,
        part_id: str = "acp_text",
    ) -> TurnResult:
        return self.runner.run_turn(
            prompt, observer, cancel, emit_started=emit_started, emit_completed=emit_completed, part_id=part_id
        )

    def wait_for_background(
        self,
        cancel: threading.Event | None = None,
        *,
        timeout_sec: float,
        poll_interval_sec: float | None = None,
        include_tools: bool = False,
    ) -> str:
        return self.runner.wait_for_background(
            cancel, timeout_sec=timeout_sec, poll_interval_sec=poll_interval_sec, include_tools=include_tools
        )

    def deliver(self, kind: str, external_id: str, reply: Any) -> None:
        self.runner.deliver(kind, external_id, reply)

    def is_pending(self, kind: str, external_id: str) -> bool:
        return self.runner.is_pending(kind, external_id)

    def open_background_tools(self) -> list[dict[str, Any]]:
        return self.runner.open_background_tools()

    def has_background_activity(self) -> bool:
        return self.runner.has_background_activity()

    def call_rpc(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float = 30.0,
        cancel: threading.Event | None = None,
    ) -> Any:
        return self.transport.call_rpc(method, params, timeout=timeout, cancel=cancel)

    # --- startup ----------------------------------------------------------------------------------------------

    def start(
        self,
        *,
        session_id: str | None,
        session_settings: dict[str, Any],
        observer: TurnObserver,
        cancel: threading.Event | None = None,
    ) -> None:
        """Start the ACP subprocess, run ``initialize`` + ``session/new|resume|load``, apply ``session_settings``, and
        start the background dispatcher. Raises ``AcpStartError``, ``AcpCancelledError``, or ``AcpError`` on failure
        (cleaning up first)."""
        if cancel is not None and cancel.is_set():
            raise AcpCancelledError("cancelled before starting the ACP Agent")
        self.client.start(cancel=cancel)
        self.runner.sync_runtime_cwd()
        guard(lambda: observer.runtime_context(self.runtime_cwd, container_mode=self.is_container))
        log(
            "agent",
            "ACP Agent started",
            workspace=self.workspace_name or None,
            owner=self.owner_label,
            agent=self.agent_name,
            pid=self.client.pid,
        )
        try:
            init = self.client.call(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {"elicitation": {"form": {}}},
                    "clientInfo": {"name": "towaflow", "version": __version__},
                },
                timeout=self.startup_timeout_sec,
                cancel=cancel,
            )
            init = init if isinstance(init, dict) else {}
            self.capabilities = init.get("agentCapabilities") or {}
            self.auth_methods = init.get("authMethods") or []

            if self.mcp_enabled:
                mcp_env = self._issue_session_credential(observer)
                mcp_servers = self.client.mcp_servers_for(mcp_env)
            else:
                mcp_servers = []

            session_cwd = str(self.runtime_cwd)
            if session_id is None:
                res = self.client.call(
                    "session/new",
                    {"cwd": session_cwd, "mcpServers": mcp_servers},
                    timeout=self.startup_timeout_sec,
                    cancel=cancel,
                )
                session_id = res["sessionId"]
                self.session_id = session_id
                guard(observer.session, session_id)
                resumed = res
                new_session = True
            else:
                self.session_id = session_id
                new_session = False
                if supports_resume(self.capabilities):
                    resumed = self.client.call(
                        "session/resume",
                        {"sessionId": session_id, "cwd": session_cwd, "mcpServers": mcp_servers},
                        timeout=self.startup_timeout_sec,
                        cancel=cancel,
                    )
                elif supports_load(self.capabilities):
                    replay_state = AcpTurnState(session_id)
                    replay_state.replay_mode = True
                    resumed = self.client.call(
                        "session/load",
                        {"sessionId": session_id, "cwd": session_cwd, "mcpServers": mcp_servers},
                        timeout=self.startup_timeout_sec,
                        on_update=replay_state.feed_notification,
                        cancel=cancel,
                    )
                    replay_state.replay_mode = False
                else:
                    raise AcpError("the ACP Agent does not support resuming an existing session")

            if isinstance(resumed, dict):
                self.session_settings = {
                    "configOptions": [
                        dict(item) for item in resumed.get("configOptions") or [] if isinstance(item, dict)
                    ],
                    "modes": dict(resumed["modes"]) if isinstance(resumed.get("modes"), dict) else None,
                }
            if session_settings:
                self.session_settings = apply_session_config(
                    self.client,
                    resumed,
                    session_id,
                    session_settings,
                    self.owner_label,
                    timeout=self.startup_timeout_sec,
                    new_session=new_session,
                    cancel=cancel,
                )
            self.applied_config = dict(session_settings)
            self.baseline_pids = self.client.descendant_pids()
            with self._lock:
                self._alive = True
                self.transport.open()
                self.last_used = time.monotonic()
            self.transport.start_dispatch()
        except Exception as exc:
            if self.auth_methods and not hasattr(exc, "auth_methods"):
                with contextlib.suppress(Exception):
                    exc.auth_methods = list(self.auth_methods)  # type: ignore[attr-defined]
            self.stop(close_session=False)
            raise

    def _issue_session_credential(self, observer: TurnObserver) -> dict[str, str]:
        if self.credentials is not None and self.credentials.endpoint is not None:
            grant = self._grant if self._grant is not None else SessionGrant()
            secret = self.credentials.issue(grant)
            self._grant = grant
            self._grant_secret = secret
            return self.credentials.environment(secret)
        # Fallback for direct/standalone callers without a shared TurnCredentials instance.
        return observer.environment()

    def ensure_config(
        self,
        session_settings: dict[str, Any],
        owner_label: str,
        *,
        cancel: threading.Event | None = None,
    ) -> None:
        """Apply updated ``session_settings`` to a live persistent session when the Agent definition changed."""
        if session_settings == (self.applied_config or {}):
            return
        if not session_settings:
            self.applied_config = {}
            return
        if self.session_id is None:
            raise RuntimeError("ACP session has no session_id")
        self.session_settings = apply_session_config(
            self.transport,
            self.session_settings,
            self.session_id,
            session_settings,
            owner_label,
            timeout=self.startup_timeout_sec,
            new_session=False,
            cancel=cancel,
        )
        self.applied_config = dict(session_settings)

    # --- shutdown ---------------------------------------------------------------------------------------------

    def _on_eof(self, stopped: bool) -> None:
        """The Agent's output ended (dispatcher thread, no lock held): end the running turn and tell the pool."""
        with self._lock:
            self._alive = False
            turn_inbox = self.runner.inbox
        if turn_inbox is not None:
            turn_inbox.put(("eof", None))
        self.runner.bg_changed.set()
        if not stopped and self.on_dead is not None:
            guard(self.on_dead, self)

    def stop(self, grace_sec: float = 2.0, *, close_session: bool = True) -> None:
        """Stop this ACP session and its entire process tree. Idempotent and thread-safe."""
        with self._stop_lock:
            if self._stopped:
                return
            should_close = (
                close_session
                and self.session_id is not None
                and supports_close(self.capabilities)
                and self.transport.dispatching
                and self.alive()
                and not self.busy
            )
            if should_close:
                with contextlib.suppress(AcpError):
                    self.call_rpc("session/close", {"sessionId": self.session_id}, timeout=min(grace_sec, 2.0))
            with self._lock:
                self._stopped = True
                self._alive = False
                turn_inbox = self.runner.stopped_locked()
                self.transport.close()  # releases every caller still waiting for a reply
            if self._grant is not None:
                self._grant.unbind()
            if self.credentials is not None and self._grant_secret is not None:
                self.credentials.revoke(self._grant_secret)
                self._grant_secret = None
            if turn_inbox is not None:
                turn_inbox.put(("eof", None))
            pid = self.client.pid
            self.client.stop(grace_sec=grace_sec)
            if pid is not None:
                log(
                    "agent",
                    "ACP Agent stopped",
                    workspace=self.workspace_name or None,
                    owner=self.owner_label,
                    agent=self.agent_name,
                    pid=pid,
                    level=logging.INFO,
                )
