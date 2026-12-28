"""Workspace execution-target resolution, ACP backend factory, and Workspace Agent probe."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..agents.acp.backend import AcpBackendFactory, AcpTransportBackend
from ..agents.acp.client import AcpStartError, HostAcpClient
from ..agents.acp.docker_client import DockerComposeAcpClient, McpRequestHandler
from ..agents.acp.probe import probe_acp
from ..agents.contract import DEFAULT_EXECUTION_TARGET, ExecutionTarget
from ..database import Database
from ..database.tables import AgentToolRow, ContainerProfileRow, WorkspaceRow
from ..execution.compose_runtime import compose_requires_work_directory, docker_compose_available
from ..execution.process_registry import ProcessRegistry
from ..execution.process_runner import EnvPolicy
from ..execution.workspace_containers import WorkspaceContainerManager
from ..infra.identifiers import validate_identifier
from ..infra.work_directory import WorkDirectoryError, check_work_directory
from ..services.workspaces import EXECUTION_MODES, WorkspaceError, WorkspaceNotFound

_UNSET = object()


class ExecutionTargetError(RuntimeError):
    """The Workspace's Docker execution target is misconfigured or missing its Container Profile."""


def directories_match(workspace_directory: str | Path | None, effective_directory: str | Path | None) -> bool:
    """Return True when ``effective_directory`` resolves to the same path as ``workspace_directory`` (or both None)."""
    ws_clean = str(workspace_directory).strip() if workspace_directory is not None else ""
    eff_clean = str(effective_directory).strip() if effective_directory is not None else ""
    if not ws_clean and not eff_clean:
        return True
    if not ws_clean or not eff_clean:
        return False
    try:
        return Path(ws_clean).expanduser().resolve() == Path(eff_clean).expanduser().resolve()
    except (OSError, RuntimeError, ValueError):
        return ws_clean == eff_clean


def execution_target_from_profile(
    profile: ContainerProfileRow,
    *,
    workspace_id: int | None = None,
    workspace_name: str | None = None,
    use_workspace_container: bool = False,
) -> ExecutionTarget:
    digest = hashlib.sha256(profile.compose_yaml.encode("utf-8")).hexdigest()
    return ExecutionTarget(
        mode="docker",
        container_profile_id=profile.id,
        container_profile_name=profile.name,
        service=profile.service,
        compose_yaml=profile.compose_yaml,
        compose_yaml_sha256=digest,
        workspace_id=workspace_id,
        workspace_name=workspace_name,
        use_workspace_container=use_workspace_container,
    )


def resolve_workspace_execution_target(
    session: Session,
    workspace: WorkspaceRow,
    *,
    override_mode: str | None = None,
    override_profile_name: str | None | object = _UNSET,
    use_workspace_container: bool = False,
) -> ExecutionTarget:
    """Resolve ``ExecutionTarget`` for ``workspace`` (optionally overridden for unsaved UI probe testing)."""
    mode = workspace.execution_mode if override_mode is None else override_mode
    if mode not in EXECUTION_MODES:
        raise ExecutionTargetError(f"Workspace {workspace.name!r}: invalid execution_mode {mode!r}")
    if mode != "docker":
        return DEFAULT_EXECUTION_TARGET

    profile: ContainerProfileRow | None = None
    if override_profile_name is not _UNSET:
        if override_profile_name is None or not str(override_profile_name).strip():
            raise ExecutionTargetError(
                f"Workspace {workspace.name!r}: container_profile_name is required for docker execution mode"
            )
        cleaned = str(override_profile_name).strip()
        profile = session.scalar(select(ContainerProfileRow).where(ContainerProfileRow.name == cleaned))
        if profile is None:
            raise ExecutionTargetError(f"Workspace {workspace.name!r}: container profile not found: {cleaned}")
    else:
        if workspace.container_profile_id is None:
            raise ExecutionTargetError(
                f"Workspace {workspace.name!r} uses docker execution mode, but its Container Profile is missing "
                "(it may have been deleted). Select a Container Profile in Workspace Settings."
            )
        profile = session.get(ContainerProfileRow, workspace.container_profile_id)
        if profile is None:
            raise ExecutionTargetError(
                f"Workspace {workspace.name!r} uses docker execution mode, but its Container Profile was not found."
            )
    return execution_target_from_profile(
        profile,
        workspace_id=workspace.id,
        workspace_name=workspace.name,
        use_workspace_container=use_workspace_container,
    )


def make_acp_backend_factory(
    *,
    mcp_handler: McpRequestHandler | None = None,
    towaflow_home: Path | None = None,
    docker_executable: str = "docker",
    workspace_containers: WorkspaceContainerManager | None = None,
) -> AcpBackendFactory:
    """Build an ``AcpBackendFactory`` that instantiates ``HostAcpClient`` or ``DockerComposeAcpClient``."""

    def factory(
        *,
        argv,
        cwd: Path | None,
        owner_key=None,
        execution_target: ExecutionTarget | None = None,
        mcp_enabled: bool = True,
        grant=None,
        registry: ProcessRegistry | None = None,
        env_policy: EnvPolicy | None = None,
    ) -> AcpTransportBackend:
        target = execution_target or DEFAULT_EXECUTION_TARGET
        if target.is_docker:
            if not target.compose_yaml or not target.service:
                raise RuntimeError("docker execution target is missing compose_yaml or service")
            use_exec = (
                target.use_workspace_container
                and workspace_containers is not None
                and target.workspace_id is not None
                and bool(target.workspace_name)
            )
            return DockerComposeAcpClient(
                argv,
                cwd,
                compose_yaml=target.compose_yaml,
                service=target.service,
                owner_key=owner_key,
                mode="exec" if use_exec else "ephemeral",
                workspace_containers=workspace_containers if use_exec else None,
                workspace_id=target.workspace_id,
                workspace_name=target.workspace_name,
                container_profile_name=target.container_profile_name,
                compose_yaml_sha256=target.compose_yaml_sha256,
                mcp_enabled=mcp_enabled,
                grant=grant,
                mcp_handler=mcp_handler,
                registry=registry,
                env_policy=env_policy,
                towaflow_home=towaflow_home,
                docker_executable=docker_executable,
            )
        if cwd is None:
            raise AcpStartError("workspace work directory is not configured")
        return HostAcpClient(argv, cwd, registry=registry, env_policy=env_policy)

    return factory


def probe_workspace_agent(
    database: Database,
    workspace_name: str | None,
    *,
    agent_tool_name: str,
    work_directory: str | None | object = _UNSET,
    execution_mode: str | None = None,
    container_profile_name: str | None | object = _UNSET,
    backend_factory: AcpBackendFactory | None = None,
    registry: ProcessRegistry | None = None,
    env_policy: EnvPolicy | None = None,
    docker_executable: str = "docker",
) -> dict[str, Any]:
    """Probe an ACP ``AgentTool`` using saved or unsaved Workspace settings (with or without a saved Workspace)."""
    if workspace_name is not None:
        validate_identifier(workspace_name, field="workspace name")
    validate_identifier(agent_tool_name, field="agent tool name")
    with database.read() as session:
        workspace: WorkspaceRow | None = None
        if workspace_name is not None:
            workspace = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
            if workspace is None:
                raise WorkspaceNotFound(f"workspace not found: {workspace_name}")
        if work_directory is _UNSET:
            raw_work_dir = workspace.work_directory if workspace is not None else None
        else:
            raw_work_dir = work_directory.strip() or None if isinstance(work_directory, str) else None
        agent_tool = session.scalar(select(AgentToolRow).where(AgentToolRow.name == agent_tool_name))
        if agent_tool is None:
            return {"ok": False, "message": f"agent tool not found: {agent_tool_name}", "result": None}
        if agent_tool.type != "acp":
            return {
                "ok": False,
                "message": f"agent tool {agent_tool_name!r} is type {agent_tool.type!r}; only ACP agents can be probed",
                "result": None,
            }
        try:
            if workspace is not None:
                target = resolve_workspace_execution_target(
                    session,
                    workspace,
                    override_mode=execution_mode,
                    override_profile_name=container_profile_name,
                )
            else:
                mode = execution_mode or "host"
                if mode not in EXECUTION_MODES:
                    raise ExecutionTargetError(f"invalid execution_mode {mode!r}")
                if mode != "docker":
                    target = DEFAULT_EXECUTION_TARGET
                else:
                    if (
                        container_profile_name is _UNSET
                        or container_profile_name is None
                        or not str(container_profile_name).strip()
                    ):
                        raise ExecutionTargetError("container_profile_name is required for docker execution mode")
                    cleaned = str(container_profile_name).strip()
                    profile = session.scalar(select(ContainerProfileRow).where(ContainerProfileRow.name == cleaned))
                    if profile is None:
                        raise ExecutionTargetError(f"container profile not found: {cleaned}")
                    target = execution_target_from_profile(profile)
        except ExecutionTargetError as exc:
            return {"ok": False, "message": str(exc), "result": None}
        command = agent_tool.command
        options = agent_tool.options

    if not target.is_docker:
        if not raw_work_dir:
            raise WorkspaceError("workspace work directory is not configured")
        work_dir: Path | None = Path(raw_work_dir)
    elif raw_work_dir:
        work_dir = Path(raw_work_dir)
    else:
        if compose_requires_work_directory(target.compose_yaml or ""):
            return {
                "ok": False,
                "message": (
                    "this Container Profile references ${TOWAFLOW_WORK_DIR} or ${TOWAFLOW_WORK_DIR_NAME}, "
                    "so the Workspace must configure a work_directory"
                ),
                "result": None,
            }
        work_dir = None

    if work_dir is not None:
        try:
            check_work_directory(work_dir)
        except WorkDirectoryError as exc:
            return {"ok": False, "message": str(exc), "result": None}

    if target.is_docker and not docker_compose_available(docker_executable):
        return {"ok": False, "message": "Docker Compose is not available on this host", "result": None}

    return probe_acp(
        command,
        options,
        cwd=work_dir,
        execution_target=target,
        backend_factory=backend_factory,
        registry=registry,
        env_policy=env_policy,
    )
