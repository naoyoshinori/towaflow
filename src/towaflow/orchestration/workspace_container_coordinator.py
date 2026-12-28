"""Orchestration coordinator bridging Workspace containers, ACP sessions, Chat/Job activity, and API mutations.

Keeps ``towaflow.execution.workspace_containers`` decoupled from ``agents`` and ``services`` while enforcing atomic
active-Agent protection (``409 Conflict``), idle session eviction, container teardown, and audit logging.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TypeVar

from sqlalchemy import select

from ..agents.acp.pool import AcpSessionPool
from ..database import Database
from ..database.tables import ContainerProfileRow, JobRow, WorkspaceRow
from ..execution.workspace_containers import (
    ContainerState,
    WorkspaceContainerBusyError,
    WorkspaceContainerManager,
)
from ..services.audit import record_audit
from .chat_runtime import ChatAgentRuntime

_ACTIVE_JOB_STATES = ("running", "verifying", "user_input_required")
_T = TypeVar("_T")


class WorkspaceContainerCoordinator:
    """Coordinates active-Agent checks, idle session eviction, and Workspace container destruction."""

    def __init__(
        self,
        database: Database,
        *,
        manager: WorkspaceContainerManager,
        acp_pool: AcpSessionPool | None = None,
        chat_agent: ChatAgentRuntime | None = None,
    ) -> None:
        self.database = database
        self.manager = manager
        self.acp_pool = acp_pool
        self.chat_agent = chat_agent

    # --- Active Agent detection -----------------------------------------------------------------------------

    def _has_active_job(self, workspace_name: str) -> bool:
        with self.database.read() as session:
            found = session.scalar(
                select(JobRow.id)
                .join(WorkspaceRow, JobRow.workspace_id == WorkspaceRow.id)
                .where(WorkspaceRow.name == workspace_name, JobRow.state.in_(_ACTIVE_JOB_STATES))
                .limit(1)
            )
            return found is not None

    def _active_job_workspaces(self, workspace_names: list[str]) -> set[str]:
        if not workspace_names:
            return set()
        with self.database.read() as session:
            rows = session.scalars(
                select(WorkspaceRow.name)
                .distinct()
                .join(JobRow, JobRow.workspace_id == WorkspaceRow.id)
                .where(WorkspaceRow.name.in_(workspace_names), JobRow.state.in_(_ACTIVE_JOB_STATES))
            )
            return set(rows)

    def is_workspace_active(self, workspace_name: str, *, strict: bool = True) -> bool:
        """Return True when any Chat turn, Job, or ACP background work is active in ``workspace_name``.

        ``strict=True`` (used by 409 guards on mutations and container destruction) also queries ACP descendant
        processes; ``strict=False`` (used by list/detail status views) avoids per-session RPC calls."""
        if self.chat_agent is not None and self.chat_agent.has_active_work_for_workspace(workspace_name):
            return True
        if self.acp_pool is not None and self.acp_pool.has_active_work_for_workspace(
            workspace_name, include_background_rpc=strict
        ):
            return True
        return self._has_active_job(workspace_name)

    def workspace_container_info(
        self,
        workspace_name: str,
        execution_mode: str,
        *,
        sync: bool = False,
    ) -> tuple[ContainerState | None, bool]:
        """Return ``(container_state, container_active)`` for a single Workspace response."""
        if execution_mode != "docker":
            return None, False
        status = self.manager.status(workspace_name, sync=sync)
        active = self.is_workspace_active(workspace_name, strict=False)
        return status.state, active

    def workspace_container_info_batch(
        self,
        items: list[tuple[str, str]],
    ) -> dict[str, tuple[ContainerState | None, bool]]:
        """Batch ``(container_state, container_active)`` for ``GET /api/v1/workspaces`` without invoking Docker CLI."""
        docker_names = [name for name, mode in items if mode == "docker"]
        if not docker_names:
            return {name: (None, False) for name, _mode in items}
        active_set = self._active_job_workspaces(docker_names)
        if self.chat_agent is not None:
            active_set |= self.chat_agent.active_workspace_names()
        if self.acp_pool is not None:
            active_set |= self.acp_pool.active_workspace_names(include_background_rpc=False)
        result: dict[str, tuple[ContainerState | None, bool]] = {}
        for name, mode in items:
            if mode != "docker":
                result[name] = (None, False)
            else:
                state = self.manager.status(name, sync=False).state
                result[name] = (state, name in active_set)
        return result

    def workspaces_using_container_profile(self, profile_name: str) -> list[str]:
        """Return names of Workspaces currently referencing ``profile_name``."""
        with self.database.read() as session:
            rows = session.scalars(
                select(WorkspaceRow.name)
                .join(ContainerProfileRow, WorkspaceRow.container_profile_id == ContainerProfileRow.id)
                .where(ContainerProfileRow.name == profile_name)
                .order_by(WorkspaceRow.name)
            )
            return list(rows)

    # --- Container destruction & guarded mutations ----------------------------------------------------------

    def _evict_idle_for_workspace(self, workspace_name: str) -> None:
        if self.acp_pool is not None:
            self.acp_pool.evict_idle_for_workspace(workspace_name)

    def _record_destroyed_audit(self, workspace_name: str, *, who: str, client: str, reason: str) -> None:
        with self.database.transaction() as session:
            record_audit(
                session,
                "workspace.container_destroyed",
                who,
                client,
                {"workspace_name": workspace_name, "reason": reason},
            )

    def destroy_workspace_container(
        self,
        workspace_name: str,
        *,
        who: str = "local",
        client: str = "web-api",
        reason: str = "manual",
        record_audit_event: bool = True,
    ) -> bool:
        """Destroy ``workspace_name``'s resident container after verifying no Agent is running and evicting idle
        sessions. Raises ``WorkspaceContainerBusyError`` (409) when active work is present."""

        def _before_destroy() -> None:
            if self.is_workspace_active(workspace_name, strict=True):
                raise WorkspaceContainerBusyError(
                    "Cannot destroy the container while an Agent is running in this Workspace."
                )
            self._evict_idle_for_workspace(workspace_name)

        destroyed = self.manager.destroy(workspace_name, before_destroy=_before_destroy)
        if destroyed and record_audit_event:
            self._record_destroyed_audit(workspace_name, who=who, client=client, reason=reason)
        return destroyed

    def guard_workspace_mutation(
        self,
        workspace_name: str,
        *,
        action_label: str,
        mutate_fn: Callable[[], _T],
        who: str = "local",
        client: str = "web-api",
        reason: str = "workspace_updated",
    ) -> _T:
        """Serialize a container-affecting Workspace mutation (work_directory / execution_mode / profile / archive)
        with Workspace container operations: reject with 409 if an Agent is active, execute ``mutate_fn``, then evict
        idle sessions and destroy any running Workspace container."""
        with self.manager.workspace_lock(workspace_name):
            if self.is_workspace_active(workspace_name, strict=True):
                raise WorkspaceContainerBusyError(f"Cannot {action_label} while an Agent is running in this Workspace.")
            result = mutate_fn()
            self._evict_idle_for_workspace(workspace_name)
            destroyed = self.manager.destroy_locked(workspace_name)
        if destroyed:
            self._record_destroyed_audit(workspace_name, who=who, client=client, reason=reason)
        return result

    def guard_container_profile_mutation(
        self,
        profile_name: str,
        *,
        action_label: str,
        mutate_fn: Callable[[], _T],
        who: str = "local",
        client: str = "web-api",
        reason: str = "container_profile_changed",
    ) -> _T:
        """Serialize a runtime-affecting Container Profile mutation (service / compose_yaml update or delete): reject
        with 409 if any referencing Workspace has an active Agent, execute ``mutate_fn``, then evict idle sessions and
        destroy running containers for affected Workspaces."""
        affected = self.workspaces_using_container_profile(profile_name)
        destroyed_workspaces: list[str] = []
        with self.manager.workspace_locks(affected):
            if self.acp_pool is not None and self.acp_pool.has_active_work_for_container_profile(
                profile_name, include_background_rpc=True
            ):
                raise WorkspaceContainerBusyError(
                    f"Cannot {action_label} while an Agent using this Container Profile is running."
                )
            for ws_name in affected:
                if self.is_workspace_active(ws_name, strict=True):
                    raise WorkspaceContainerBusyError(
                        f"Cannot {action_label} while an Agent is running in Workspace {ws_name!r}."
                    )
            result = mutate_fn()
            if self.acp_pool is not None:
                self.acp_pool.evict_idle_for_container_profile(profile_name)
            for ws_name in affected:
                self._evict_idle_for_workspace(ws_name)
                if self.manager.destroy_locked(ws_name):
                    destroyed_workspaces.append(ws_name)
        for ws_name in destroyed_workspaces:
            self._record_destroyed_audit(ws_name, who=who, client=client, reason=reason)
        return result
