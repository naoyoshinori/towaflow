"""Workspace-scoped resident Docker Compose container lifecycle manager.

Separates container lifetime (per Workspace: on-demand ``up -d`` and explicit/config-change ``down`` without ``-v``)
from Agent process lifetime (per Chat/Job ``docker compose exec -T towaflow-runner``).

Layering: lives in ``towaflow.execution`` and depends only on ``towaflow.infra`` and ``towaflow.database``; active
Agent/Job checks and idle session eviction are coordinated by ``towaflow.orchestration`` via callbacks.
"""

from __future__ import annotations

import contextlib
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from ..infra.concurrency import KeyedLock
from ..infra.errors import ConflictError
from ..infra.work_directory import WorkDirectoryError, check_work_directory
from .compose_runtime import (
    DEFAULT_DOWN_TIMEOUT_SEC,
    DEFAULT_PULL_TIMEOUT_SEC,
    ComposeError,
    ComposeSession,
    ComposeSpec,
)
from .process_registry import ProcessRegistry
from .process_runner import EnvPolicy

_LOG = logging.getLogger("towaflow.execution.workspace_containers")

DEFAULT_STATUS_SYNC_TTL_SEC = 3.0
DEFAULT_UP_TIMEOUT_SEC = 60.0

ContainerState = Literal["running", "stopped"]
StateChangeCallback = Callable[[int, str, ContainerState], None]


class WorkspaceContainerBusyError(ConflictError):
    """Raised when a Workspace container cannot be modified or destroyed because an Agent is running."""


def workspace_compose_project_name(workspace_id: int) -> str:
    """Deterministic Docker Compose project name for a Workspace resident container."""
    return f"towaflow-ws-{int(workspace_id)}"


def work_directory_fingerprint(work_directory: Path | None) -> tuple[str | None, int | None, int | None]:
    """Return ``(resolved_path, st_dev, st_ino)`` so host directory recreation (inode change) triggers recreate."""
    if work_directory is None:
        return (None, None, None)
    resolved = work_directory.resolve()
    try:
        st = os.stat(resolved)
        return (str(resolved), int(st.st_dev), int(st.st_ino))
    except OSError:
        return (str(resolved), None, None)


@dataclass(frozen=True)
class WorkspaceContainerSpec:
    """Configuration needed to start or verify a Workspace's resident Docker Compose container."""

    workspace_id: int
    workspace_name: str
    container_profile_name: str
    compose_yaml: str
    compose_yaml_sha256: str
    service: str
    work_directory: Path | None = None
    env_policy: EnvPolicy = field(default_factory=EnvPolicy)
    pull_timeout_sec: float = DEFAULT_PULL_TIMEOUT_SEC
    up_timeout_sec: float = DEFAULT_UP_TIMEOUT_SEC
    towaflow_home: Path | None = None
    docker_executable: str = "docker"

    def fingerprint(self) -> tuple[str, str, str, tuple[str | None, int | None, int | None]]:
        return (
            self.container_profile_name,
            self.compose_yaml_sha256,
            self.service,
            work_directory_fingerprint(self.work_directory),
        )


@dataclass
class RunningWorkspaceContainer:
    """In-memory handle for a live resident Workspace Compose project."""

    workspace_id: int
    workspace_name: str
    project_name: str
    service: str
    container_profile_name: str
    work_directory: str | None
    config_fingerprint: tuple[str, str, str, tuple[str | None, int | None, int | None]]
    compose: ComposeSession
    last_used_at: float = field(default_factory=time.monotonic)
    last_checked_at: float = field(default_factory=time.monotonic)


@dataclass(frozen=True)
class WorkspaceContainerStatus:
    """Public status snapshot for one Workspace container."""

    state: ContainerState
    project_name: str | None = None
    container_profile_name: str | None = None
    work_directory: str | None = None
    last_used_at: float | None = None


class WorkspaceContainerManager:
    """Owns resident per-Workspace Docker Compose projects and serializes start/destroy per Workspace."""

    def __init__(
        self,
        *,
        registry: ProcessRegistry | None = None,
        host_environ: Mapping[str, str] | None = None,
        on_state_change: StateChangeCallback | None = None,
        status_ttl_sec: float = DEFAULT_STATUS_SYNC_TTL_SEC,
    ) -> None:
        self.registry = registry
        self._host_environ = host_environ
        self._on_state_change = on_state_change
        self.status_ttl_sec = max(0.0, float(status_ttl_sec))
        self._lock = threading.Lock()
        self._workspace_locks = KeyedLock()
        self._containers: dict[str, RunningWorkspaceContainer] = {}
        self._closed = False

    @contextmanager
    def workspace_lock(self, workspace_name: str) -> Iterator[None]:
        """Serialize lifecycle operations and settings mutations for ``workspace_name``."""
        with self._workspace_locks.acquire(workspace_name):
            yield

    @contextmanager
    def workspace_locks(self, workspace_names: list[str] | tuple[str, ...]) -> Iterator[None]:
        """Acquire per-Workspace locks in deterministic sorted order to avoid deadlocks."""
        ordered = sorted(set(workspace_names))
        with contextlib.ExitStack() as stack:
            for name in ordered:
                stack.enter_context(self._workspace_locks.acquire(name))
            yield

    def _notify(self, workspace_id: int, workspace_name: str, state: ContainerState) -> None:
        callback = self._on_state_change
        if callback is None:
            return
        try:
            callback(workspace_id, workspace_name, state)
        except Exception:
            _LOG.exception("workspace container state callback failed for %s (%s)", workspace_name, state)

    def status(self, workspace_name: str, *, sync: bool = False) -> WorkspaceContainerStatus:
        """Return the current container status for ``workspace_name``.

        When ``sync=False`` (used by list endpoints), reads only the in-memory table without invoking Docker CLI.
        When ``sync=True`` (used by single-workspace detail endpoints), verifies liveness via ``docker compose ps``
        at most once per ``status_ttl_sec`` and reconciles externally stopped containers back to ``stopped``."""
        with self._lock:
            entry = self._containers.get(workspace_name)
        if entry is None:
            return WorkspaceContainerStatus(state="stopped")

        if sync:
            now = time.monotonic()
            if now - entry.last_checked_at >= self.status_ttl_sec:
                with self._workspace_locks.acquire(workspace_name):
                    with self._lock:
                        current = self._containers.get(workspace_name)
                    if current is None:
                        return WorkspaceContainerStatus(state="stopped")
                    now = time.monotonic()
                    if now - current.last_checked_at >= self.status_ttl_sec:
                        if current.compose.is_service_running():
                            current.last_checked_at = time.monotonic()
                            entry = current
                        else:
                            with self._lock:
                                if self._containers.get(workspace_name) is current:
                                    del self._containers[workspace_name]
                            current.compose.down()
                            self._notify(current.workspace_id, current.workspace_name, "stopped")
                            return WorkspaceContainerStatus(state="stopped")
                    else:
                        entry = current

        return WorkspaceContainerStatus(
            state="running",
            project_name=entry.project_name,
            container_profile_name=entry.container_profile_name,
            work_directory=entry.work_directory,
            last_used_at=entry.last_used_at,
        )

    def ensure_running(
        self,
        spec: WorkspaceContainerSpec,
        *,
        cancel: threading.Event | None = None,
        is_busy: Callable[[], bool] | None = None,
    ) -> RunningWorkspaceContainer:
        """Ensure the Workspace container matching ``spec`` is running, starting or recreating it if needed."""
        with self._lock:
            if self._closed:
                raise ComposeError("the daemon is shutting down")

        if spec.work_directory is not None:
            try:
                check_work_directory(spec.work_directory)
            except WorkDirectoryError as exc:
                raise ComposeError(str(exc)) from exc

        desired_fp = spec.fingerprint()

        with self._workspace_locks.acquire(spec.workspace_name):
            with self._lock:
                if self._closed:
                    raise ComposeError("the daemon is shutting down")
                existing = self._containers.get(spec.workspace_name)

            if existing is not None:
                if existing.config_fingerprint == desired_fp:
                    if existing.compose.is_service_running():
                        now = time.monotonic()
                        existing.last_used_at = now
                        existing.last_checked_at = now
                        return existing
                    _LOG.warning(
                        "Workspace container %s (%s) is no longer running; recreating",
                        spec.workspace_name,
                        existing.project_name,
                    )
                    with self._lock:
                        if self._containers.get(spec.workspace_name) is existing:
                            del self._containers[spec.workspace_name]
                    existing.compose.down()
                    self._notify(existing.workspace_id, existing.workspace_name, "stopped")
                else:
                    if is_busy is not None and is_busy():
                        raise WorkspaceContainerBusyError(
                            "Cannot recreate the container while an Agent is running in this Workspace."
                        )
                    _LOG.info(
                        "Workspace container %s (%s) configuration changed; recreating",
                        spec.workspace_name,
                        existing.project_name,
                    )
                    with self._lock:
                        if self._containers.get(spec.workspace_name) is existing:
                            del self._containers[spec.workspace_name]
                    existing.compose.down()
                    self._notify(existing.workspace_id, existing.workspace_name, "stopped")

            # Re-verify work directory existence immediately before `up -d` so Docker never auto-creates an empty dir.
            if spec.work_directory is not None:
                try:
                    check_work_directory(spec.work_directory)
                except WorkDirectoryError as exc:
                    raise ComposeError(str(exc)) from exc

            project_name = workspace_compose_project_name(spec.workspace_id)
            compose_spec = ComposeSpec(
                project_name=project_name,
                compose_yaml=spec.compose_yaml,
                service=spec.service,
                work_directory=spec.work_directory,
                env_policy=spec.env_policy,
                pull_timeout_sec=spec.pull_timeout_sec,
                towaflow_home=spec.towaflow_home,
                docker_executable=spec.docker_executable,
            )
            compose = ComposeSession(
                compose_spec,
                registry=self.registry,
                host_environ=self._host_environ,
                resident=True,
                workspace_name=spec.workspace_name,
            )
            try:
                compose.prepare()
                compose.register(purpose="workspace")
                compose.pull_missing(cancel=cancel)
                if spec.work_directory is not None:
                    try:
                        check_work_directory(spec.work_directory)
                    except WorkDirectoryError as exc:
                        raise ComposeError(str(exc)) from exc
                compose.up_detached(timeout_sec=spec.up_timeout_sec, cancel=cancel)
            except BaseException:
                compose.down()
                raise

            now = time.monotonic()
            running = RunningWorkspaceContainer(
                workspace_id=spec.workspace_id,
                workspace_name=spec.workspace_name,
                project_name=project_name,
                service=spec.service,
                container_profile_name=spec.container_profile_name,
                work_directory=str(spec.work_directory.resolve()) if spec.work_directory is not None else None,
                config_fingerprint=desired_fp,
                compose=compose,
                last_used_at=now,
                last_checked_at=now,
            )
            with self._lock:
                if self._closed:
                    closing = True
                else:
                    self._containers[spec.workspace_name] = running
                    closing = False
            if closing:
                compose.down()
                raise ComposeError("the daemon is shutting down")

            self._notify(running.workspace_id, running.workspace_name, "running")
            return running

    def spawn_exec_runner(
        self,
        spec: WorkspaceContainerSpec,
        *,
        cancel: threading.Event | None = None,
        is_busy: Callable[[], bool] | None = None,
    ) -> tuple[RunningWorkspaceContainer, subprocess.Popen[bytes]]:
        """Ensure the Workspace container is running and spawn ``towaflow-runner`` via ``docker compose exec -T``."""
        running = self.ensure_running(spec, cancel=cancel, is_busy=is_busy)
        running.last_used_at = time.monotonic()
        proc = running.compose.spawn_exec_runner()
        return running, proc

    def destroy_locked(
        self,
        workspace_name: str,
        *,
        before_destroy: Callable[[], None] | None = None,
        timeout_sec: int = DEFAULT_DOWN_TIMEOUT_SEC,
    ) -> bool:
        """Destroy ``workspace_name``'s container assuming the caller already holds ``workspace_lock(workspace_name)``.

        ``before_destroy`` runs inside the lock before removing the container so callers can atomically reject active
        Agents and evict idle sessions. Returns True if a running container was destroyed, False if already stopped."""
        if before_destroy is not None:
            before_destroy()
        with self._lock:
            entry = self._containers.pop(workspace_name, None)
        if entry is None:
            return False
        entry.compose.down(timeout_sec=timeout_sec)
        self._notify(entry.workspace_id, entry.workspace_name, "stopped")
        return True

    def destroy(
        self,
        workspace_name: str,
        *,
        before_destroy: Callable[[], None] | None = None,
        timeout_sec: int = DEFAULT_DOWN_TIMEOUT_SEC,
    ) -> bool:
        """Acquire ``workspace_lock(workspace_name)`` and destroy its resident container if running."""
        with self._workspace_locks.acquire(workspace_name):
            return self.destroy_locked(
                workspace_name,
                before_destroy=before_destroy,
                timeout_sec=timeout_sec,
            )

    def running_workspaces(self) -> list[str]:
        """Return names of Workspaces currently tracked as running."""
        with self._lock:
            return sorted(self._containers.keys())

    # --- Stoppable (Daemon shutdown) ------------------------------------------------------------------------

    def request_shutdown(self) -> None:
        """Refuse new Workspace container starts. Actual teardown runs in ``wait_for_shutdown`` after ACP stops."""
        with self._lock:
            self._closed = True

    def wait_for_shutdown(self, deadline: float) -> list[str]:
        """Tear down all running Workspace containers in parallel before ``deadline``."""
        return self.destroy_all(deadline)

    def destroy_all(self, deadline: float) -> list[str]:
        """Tear down all tracked Workspace containers in parallel within ``deadline``. Returns any still pending."""
        with self._lock:
            self._closed = True
            remaining = list(self._containers.items())
            self._containers.clear()
        if not remaining:
            return []

        failed: set[str] = set()
        threads: list[tuple[str, threading.Thread]] = []
        for ws_name, entry in remaining:
            label = f"workspace:{ws_name}({entry.project_name})"
            thread = threading.Thread(
                target=self._stop_entry,
                args=(entry, label, deadline, failed),
                name=f"ws-container-down-{ws_name}",
                daemon=True,
            )
            thread.start()
            threads.append((label, thread))

        still_running: list[str] = []
        for label, thread in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
            if thread.is_alive():
                _LOG.warning("Workspace container %s did not stop before the deadline", label)
            if thread.is_alive() or label in failed:
                still_running.append(label)
        return still_running

    @staticmethod
    def _stop_entry(entry: RunningWorkspaceContainer, label: str, deadline: float, failed: set[str]) -> None:
        left = max(1.0, deadline - time.monotonic())
        timeout_sec = max(1, min(DEFAULT_DOWN_TIMEOUT_SEC, int(left)))
        try:
            entry.compose.down(timeout_sec=timeout_sec)
        except Exception:
            _LOG.exception("failed to tear down Workspace container %s", label)
            failed.add(label)
