"""Daemon-wide pool of persistent ACP sessions shared by Chat and Job runtimes.

One live ``AcpSession`` is kept per owner (``("chat", chat_id)`` or ``("job", job_id)``). Chat sessions stay resident
between turns so background commands survive ``end_turn`` and follow-up messages reuse the warm process without
restarting. Job sessions are always stopped and evicted when the Job's Agent stage ends.

Idle sessions are reaped after ``idle_timeout_sec`` or evicted LRU when the pool exceeds ``max_sessions``, while
sessions with active background tools or child processes are protected from idle eviction until their work finishes.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ...infra.concurrency import KeyedLock
from ...infra.logs import event as log
from ...execution.process_registry import ProcessRegistry
from ...execution.process_runner import EnvPolicy
from ...execution.turn_credentials import TurnCredentials
from ..contract import ExecutionTarget, TurnObserver
from .backend import AcpBackendFactory
from .session import AcpSession

DEFAULT_MAX_SESSIONS = 4
DEFAULT_IDLE_TIMEOUT_SEC = 15 * 60.0
DEFAULT_REAPER_INTERVAL_SEC = 10.0

OwnerKey = tuple[str, int]  # ("chat" | "job", database row id)


class AcpSessionPool:
    """Manages resident ``AcpSession`` instances, LRU eviction, idle reaping, and graceful Daemon shutdown."""

    def __init__(
        self,
        *,
        registry: ProcessRegistry | None = None,
        credentials: TurnCredentials | None = None,
        env_policy: EnvPolicy | None = None,
        max_sessions: int = DEFAULT_MAX_SESSIONS,
        max_sessions_provider: Callable[[], int] | None = None,
        idle_timeout_sec: float = DEFAULT_IDLE_TIMEOUT_SEC,
        reaper_interval_sec: float = DEFAULT_REAPER_INTERVAL_SEC,
        startup_timeout_sec: float = 30.0,
        abort_wait_sec: float = 5.0,
        backend_factory: AcpBackendFactory | None = None,
    ) -> None:
        self.registry = registry
        self.credentials = credentials
        self.env_policy = env_policy or EnvPolicy()
        self.max_sessions = max_sessions
        self._max_sessions_provider = max_sessions_provider
        self.idle_timeout_sec = idle_timeout_sec
        self.reaper_interval_sec = reaper_interval_sec
        self.startup_timeout_sec = startup_timeout_sec
        self.abort_wait_sec = abort_wait_sec
        self.backend_factory = backend_factory

        self._lock = threading.Lock()
        self._owner_locks = KeyedLock()
        self._sessions: dict[OwnerKey, AcpSession] = {}
        self._closed = False
        self._stop_reaper = threading.Event()
        self._reaper: threading.Thread | None = None

    def _effective_max_sessions(self) -> int:
        if self._max_sessions_provider is not None:
            with contextlib.suppress(Exception):
                return max(1, int(self._max_sessions_provider()))
        return self.max_sessions

    def _ensure_reaper(self) -> None:
        if self._reaper is not None or self._closed:
            return
        self._reaper = threading.Thread(target=self._reap_loop, name="acp-session-reaper", daemon=True)
        self._reaper.start()

    def _reap_loop(self) -> None:
        while not self._stop_reaper.wait(self.reaper_interval_sec):
            try:
                self.reap_idle()
            except Exception:
                logging.getLogger("towaflow.agent").exception("ACP session reaper failed")

    def acquire(
        self,
        owner_key: OwnerKey,
        *,
        argv: tuple[str, ...],
        cwd: Path | None,
        session_id: str | None,
        session_settings: dict[str, Any],
        agent_name: str,
        owner_label: str,
        observer: TurnObserver,
        on_idle_title: Callable[[str], None] | None = None,
        on_idle_tool_update: Callable[[dict[str, Any]], None] | None = None,
        workspace_name: str = "",
        mcp_enabled: bool = True,
        execution_target: ExecutionTarget | None = None,
        cancel: threading.Event | None = None,
        lease: bool = False,
    ) -> AcpSession:
        """Return an existing matching live session for ``owner_key``, or start a new one.

        Concurrent ``acquire()`` calls for the same ``owner_key`` serialize on a per-owner lock so duplicate
        subprocesses are never spawned. When ``lease=True``, the returned session's execution lease is acquired
        atomically under the pool lock before returning (the caller must release it with ``session.runner.end_lease()``
        or use ``acquire_lease()``)."""
        with self._owner_locks.acquire(owner_key):
            return self._acquire_locked(
                owner_key,
                argv=argv,
                cwd=cwd,
                session_id=session_id,
                session_settings=session_settings,
                agent_name=agent_name,
                owner_label=owner_label,
                observer=observer,
                on_idle_title=on_idle_title,
                on_idle_tool_update=on_idle_tool_update,
                workspace_name=workspace_name,
                mcp_enabled=mcp_enabled,
                execution_target=execution_target,
                cancel=cancel,
                lease=lease,
            )

    @contextmanager
    def acquire_lease(
        self,
        owner_key: OwnerKey,
        *,
        argv: tuple[str, ...],
        cwd: Path | None,
        session_id: str | None,
        session_settings: dict[str, Any],
        agent_name: str,
        owner_label: str,
        observer: TurnObserver,
        on_idle_title: Callable[[str], None] | None = None,
        on_idle_tool_update: Callable[[dict[str, Any]], None] | None = None,
        workspace_name: str = "",
        mcp_enabled: bool = True,
        execution_target: ExecutionTarget | None = None,
        cancel: threading.Event | None = None,
    ) -> Iterator[AcpSession]:
        """Acquire a session and hold its execution lease atomically under the pool lock so no concurrent eviction
        can reap it between acquisition and turn execution."""
        session = self.acquire(
            owner_key,
            argv=argv,
            cwd=cwd,
            session_id=session_id,
            session_settings=session_settings,
            agent_name=agent_name,
            owner_label=owner_label,
            observer=observer,
            on_idle_title=on_idle_title,
            on_idle_tool_update=on_idle_tool_update,
            workspace_name=workspace_name,
            mcp_enabled=mcp_enabled,
            execution_target=execution_target,
            cancel=cancel,
            lease=True,
        )
        try:
            yield session
        finally:
            session.runner.end_lease()

    def _acquire_locked(
        self,
        owner_key: OwnerKey,
        *,
        argv: tuple[str, ...],
        cwd: Path | None,
        session_id: str | None,
        session_settings: dict[str, Any],
        agent_name: str,
        owner_label: str,
        observer: TurnObserver,
        on_idle_title: Callable[[str], None] | None = None,
        on_idle_tool_update: Callable[[dict[str, Any]], None] | None = None,
        workspace_name: str = "",
        mcp_enabled: bool = True,
        execution_target: ExecutionTarget | None = None,
        cancel: threading.Event | None = None,
        lease: bool = False,
    ) -> AcpSession:
        to_stop: AcpSession | None = None
        existing: AcpSession | None = None
        with self._lock:
            if self._closed:
                raise RuntimeError("the daemon is shutting down")
            candidate = self._sessions.get(owner_key)
            if candidate is not None:
                if candidate.matches(argv, cwd, session_id, mcp_enabled, execution_target):
                    candidate.on_idle_title = on_idle_title
                    candidate.on_idle_tool_update = on_idle_tool_update
                    if lease:
                        candidate.runner.begin_lease(observer)
                    existing = candidate
                else:
                    del self._sessions[owner_key]
                    to_stop = candidate

        if to_stop is not None:
            to_stop.stop()

        if existing is not None:
            try:
                existing.ensure_config(session_settings, owner_label, cancel=cancel)
                return existing
            except Exception:
                if lease:
                    existing.runner.end_lease()
                self.release_and_stop(owner_key, expected=existing)
                raise

        self._evict_for_capacity()

        session = AcpSession(
            owner_key=owner_key,
            argv=argv,
            cwd=cwd,
            agent_name=agent_name,
            owner_label=owner_label,
            registry=self.registry,
            credentials=self.credentials,
            env_policy=self.env_policy,
            startup_timeout_sec=self.startup_timeout_sec,
            abort_wait_sec=self.abort_wait_sec,
            on_idle_title=on_idle_title,
            on_idle_tool_update=on_idle_tool_update,
            on_dead=self._on_session_dead,
            workspace_name=workspace_name,
            mcp_enabled=mcp_enabled,
            execution_target=execution_target,
            backend_factory=self.backend_factory,
        )
        session.start(session_id=session_id, session_settings=session_settings, observer=observer, cancel=cancel)

        replaced: AcpSession | None = None
        with self._lock:
            if self._closed:
                replaced = session
            else:
                replaced = self._sessions.get(owner_key)
                self._sessions[owner_key] = session
                if lease:
                    session.runner.begin_lease(observer)
                self._ensure_reaper()
        if replaced is session:
            session.stop(close_session=False)
            raise RuntimeError("the daemon is shutting down")
        if replaced is not None:
            replaced.stop()
        return session

    def release_and_stop(
        self,
        owner_key: OwnerKey,
        *,
        close_session: bool = True,
        expected: AcpSession | None = None,
    ) -> bool:
        """Remove and stop the resident session for ``owner_key``, if any.

        When ``expected`` is given, the pool entry is removed only if it still refers to ``expected`` so a newer
        replacement session is never evicted; ``expected`` itself is still stopped if needed. Returns True if a
        session was removed or stopped."""
        removed = False
        with self._lock:
            if expected is None:
                session = self._sessions.pop(owner_key, None)
                removed = session is not None
            elif self._sessions.get(owner_key) is expected:
                session = self._sessions.pop(owner_key, None)
                removed = True
            else:
                session = expected
        if session is None:
            return False
        was_alive = session.alive()
        session.stop(close_session=close_session)
        return removed or was_alive

    def get(self, owner_key: OwnerKey) -> AcpSession | None:
        with self._lock:
            session = self._sessions.get(owner_key)
            return session if session is not None and session.alive() else None

    def has_session(self, owner_key: OwnerKey) -> bool:
        return self.get(owner_key) is not None

    def _evict_matching_idle(self, predicate: Callable[[AcpSession], bool]) -> int:
        """Close idle sessions matching ``predicate`` that have no running background work.

        Background process checks run outside ``self._lock`` so slow OS inspection never blocks other threads."""
        with self._lock:
            snapshot = [(key, session) for key, session in self._sessions.items() if predicate(session)]
        candidates: list[AcpSession] = []
        for key, session in snapshot:
            if session.busy or session.has_background_activity():
                continue
            with self._lock:
                if self._sessions.get(key) is session and not session.busy:
                    del self._sessions[key]
                    candidates.append(session)
        for session in candidates:
            session.stop()
        return len(candidates)

    def evict_idle_for_agent(self, agent_name: str) -> int:
        """Close idle sessions of ``agent_name`` that have no running background work."""
        return self._evict_matching_idle(lambda session: session.agent_name == agent_name)

    def evict_idle_for_workspace(self, workspace_name: str) -> int:
        """Close idle sessions of ``workspace_name`` that have no running background work (e.g. Memory, work
        directory, or execution mode changed: the next turn starts with the updated configuration)."""
        return self._evict_matching_idle(lambda session: session.workspace_name == workspace_name)

    def evict_idle_for_container_profile(self, container_profile_name: str) -> int:
        """Close idle sessions using ``container_profile_name`` that have no running background work."""
        return self._evict_matching_idle(
            lambda session: session.execution_target.container_profile_name == container_profile_name
        )

    @staticmethod
    def _session_is_active(session: AcpSession, *, include_background_rpc: bool) -> bool:
        if session.busy:
            return True
        if not session.alive():
            return False
        if include_background_rpc:
            return session.has_background_activity()
        return bool(session.open_background_tools())

    def has_active_work_for_workspace(self, workspace_name: str, *, include_background_rpc: bool = True) -> bool:
        """Return True when any session for ``workspace_name`` is busy or has active background work."""
        with self._lock:
            snapshot = [session for session in self._sessions.values() if session.workspace_name == workspace_name]
        return any(
            self._session_is_active(session, include_background_rpc=include_background_rpc) for session in snapshot
        )

    def has_active_work_for_container_profile(
        self, container_profile_name: str, *, include_background_rpc: bool = True
    ) -> bool:
        """Return True when any session using ``container_profile_name`` is busy or has active background work."""
        with self._lock:
            snapshot = [
                session
                for session in self._sessions.values()
                if session.execution_target.container_profile_name == container_profile_name
            ]
        return any(
            self._session_is_active(session, include_background_rpc=include_background_rpc) for session in snapshot
        )

    def active_workspace_names(self, *, include_background_rpc: bool = False) -> set[str]:
        """Return names of Workspaces that currently have at least one active session."""
        with self._lock:
            snapshot = list(self._sessions.values())
        active: set[str] = set()
        for session in snapshot:
            if not session.workspace_name or session.workspace_name in active:
                continue
            if self._session_is_active(session, include_background_rpc=include_background_rpc):
                active.add(session.workspace_name)
        return active

    def _on_session_dead(self, session: AcpSession) -> None:
        with self._lock:
            if session.owner_key is not None and self._sessions.get(session.owner_key) is session:
                del self._sessions[session.owner_key]
        session.stop(close_session=False)

    def _evict_for_capacity(self) -> None:
        self.reap_idle()
        limit = self._effective_max_sessions()
        with self._lock:
            if len(self._sessions) < limit:
                return
            snapshot = list(self._sessions.items())
        # Inspect background activity outside `self._lock` to avoid holding the pool lock during OS process scans.
        idle = [
            (key, session) for key, session in snapshot if not session.busy and not session.has_background_activity()
        ]
        idle.sort(key=lambda item: item[1].last_used)
        evicted: list[AcpSession] = []
        with self._lock:
            need = len(self._sessions) - limit + 1
            if need > 0:
                for key, session in idle:
                    if len(evicted) >= need:
                        break
                    if self._sessions.get(key) is session and not session.busy:
                        del self._sessions[key]
                        evicted.append(session)
            if len(self._sessions) >= limit:
                log(
                    "agent",
                    "ACP session pool temporarily over capacity because idle sessions have active background work",
                    level=logging.WARNING,
                    count=len(self._sessions),
                    limit=limit,
                )
        for session in evicted:
            log("agent", "Evicting idle ACP session (LRU)", owner=session.owner_label, pid=session.client.pid)
            session.stop()

    def reap_idle(self) -> int:
        """Evict dead sessions and idle sessions past ``idle_timeout_sec`` (skipping busy or background-active ones)."""
        now = time.monotonic()
        to_stop: list[tuple[AcpSession, bool]] = []
        with self._lock:
            items = list(self._sessions.items())
        for key, session in items:
            if not session.alive():
                with self._lock:
                    if self._sessions.get(key) is session:
                        del self._sessions[key]
                        to_stop.append((session, False))
                continue
            if session.busy:
                continue
            if session.has_background_activity():
                # Extend idle deadline while background work is still running.
                session.last_used = now
                continue
            if now - session.last_used >= self.idle_timeout_sec:
                with self._lock:
                    if self._sessions.get(key) is session and not session.busy:
                        del self._sessions[key]
                        to_stop.append((session, True))
        for session, close_session in to_stop:
            log("agent", "Reaping idle ACP session", owner=session.owner_label, pid=session.client.pid)
            session.stop(close_session=close_session)
        return len(to_stop)

    # --- Stoppable (Daemon shutdown) --------------------------------------------------------------------

    def request_shutdown(self) -> None:
        """Refuse new sessions and stop the reaper thread. Idempotent; does not wait."""
        with self._lock:
            self._closed = True
        self._stop_reaper.set()

    def wait_for_shutdown(self, deadline: float) -> list[str]:
        """Stop every remaining resident ACP session before ``deadline`` and return what is still running.

        Each session is stopped on a daemon thread of its own, so a stop that hangs (an Agent process that will not
        end) costs the others nothing and can never hold this call past ``deadline``: the thread is left behind and
        the session is reported."""
        with self._lock:
            remaining = list(self._sessions.items())
            self._sessions.clear()
        failed: set[str] = set()
        threads: list[tuple[str, threading.Thread]] = []
        for (kind, owner_id), session in remaining:
            label = f"{kind}#{owner_id}"
            thread = threading.Thread(
                target=self._stop_for_shutdown,
                args=(session, label, deadline, failed),
                name=f"acp-shutdown-{label}",
                daemon=True,
            )
            thread.start()
            threads.append((label, thread))
        still_running: list[str] = []
        for label, thread in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                logging.getLogger("towaflow.agent").warning("ACP session %s did not stop before the deadline", label)
            if thread.is_alive() or label in failed:
                still_running.append(label)
        reaper = self._reaper
        if reaper is not None and reaper.is_alive():
            reaper.join(timeout=max(0.0, min(1.0, deadline - time.monotonic())))
        return still_running

    @staticmethod
    def _stop_for_shutdown(session: AcpSession, label: str, deadline: float, failed: set[str]) -> None:
        left = deadline - time.monotonic()
        try:
            # past the deadline there is no time to ask the Agent to close: end it at once
            session.stop(grace_sec=max(0.2, min(2.0, left)), close_session=left > 0)
        except Exception:
            logging.getLogger("towaflow.agent").exception("failed to stop ACP session %s", label)
            failed.add(label)
