"""Workspace, permission rule, and AGENTS.md API schemas."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StrictBool

from ..params import NotNull, omittable
from .common import ReferenceSummary

ExecutionMode = Literal["host", "docker"]
ContainerState = Literal["stopped", "running"]


# --- Workspaces & Sub-resources -----------------------------------------------------------------------------


class PermissionRuleResponse(BaseModel):
    id: int
    kind: str
    tool_name: str
    match_target: str
    label: str
    created_by: str
    created_at: str


class WorkspaceAgentsMdResponse(BaseModel):
    exists: bool
    path: str
    content: str
    sha256: str | None
    updated_at: str | None
    size_bytes: int


class WorkspaceAgentsMdUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str
    expected_sha256: str | None = None
    force: StrictBool = False


class WorkspaceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    display_name: str
    work_directory: str | None = None
    execution_mode: ExecutionMode = "host"
    container_profile_name: str | None = None


class WorkspaceUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: Annotated[str, NotNull] = omittable()
    work_directory: str | None = None
    execution_mode: Annotated[ExecutionMode, NotNull] = omittable()
    container_profile_name: str | None = None
    archived: Annotated[StrictBool, NotNull] = omittable()


class WorkspaceAgentProbe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_tool_name: str
    work_directory: str | None = None
    execution_mode: ExecutionMode | None = None
    container_profile_name: str | None = None


class WorkspaceResponse(BaseModel):
    name: str
    display_name: str
    work_directory: str | None
    execution_mode: ExecutionMode = "host"
    container_profile_name: str | None = None
    container_state: ContainerState | None = None
    container_active: bool = False
    archived: bool
    version: int
    created_at: str
    updated_at: str
    last_agent_tool: ReferenceSummary | None = None
    last_agent_config_name: str | None = None


class WorkspaceFileResponse(BaseModel):
    filename: str
    relative_path: str
    size_bytes: int
    created_at: str


class WorkspaceFileListResponse(BaseModel):
    items: list[WorkspaceFileResponse]
