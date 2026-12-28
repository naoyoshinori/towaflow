"""Agent tool, workflow, knowledge, and preset API schemas."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from ..params import (
    AgentType,
    NotNull,
    WorkflowType,
    omittable,
)
from .common import KnowledgeType, ReferenceSummary


# --- Agents & Workflows -------------------------------------------------------------------------------------


class AgentConfigEntry(BaseModel):
    """One named set of session settings of an ACP Agent; the first one is applied at the start of every turn."""

    model_config = ConfigDict(extra="forbid")
    name: str
    session_settings: dict[str, str | bool | int | float] = Field(default_factory=dict)


class AcpAgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str
    options: str = ""
    configs: list[AgentConfigEntry] = Field(default_factory=list)
    #: The last "Test connection" result as the Agent form kept it.
    probe_result: dict[str, Any] | None = None
    #: Do not attach the built-in `towaflow` MCP server to ACP sessions.
    disable_towaflow_mcp: bool = False


class CommandAgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str
    options: str = ""


class AcpAgentToolDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    display_name: str
    type: Literal["acp"]
    config: AcpAgentConfig


class CommandAgentToolDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    display_name: str
    type: Literal["command"]
    config: CommandAgentConfig


AgentToolDefinition = Annotated[AcpAgentToolDefinition | CommandAgentToolDefinition, Field(discriminator="type")]


class AcpAgentToolResponse(BaseModel):
    name: str
    display_name: str
    type: Literal["acp"]
    config: AcpAgentConfig
    version: int
    created_at: str
    updated_at: str


class CommandAgentToolResponse(BaseModel):
    name: str
    display_name: str
    type: Literal["command"]
    config: CommandAgentConfig
    version: int
    created_at: str
    updated_at: str


AgentToolResponse = Annotated[AcpAgentToolResponse | CommandAgentToolResponse, Field(discriminator="type")]


class AgentToolSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    display_name: str
    type: AgentType
    config_names: list[str]
    version: int
    created_at: str
    updated_at: str


class WorkflowConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str
    options: str = ""
    timeout_sec: StrictInt = 3600


class WorkflowDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    display_name: str
    type: WorkflowType
    config: WorkflowConfig


class WorkflowResponse(BaseModel):
    workspace_name: str
    name: str
    display_name: str
    type: WorkflowType
    config: WorkflowConfig
    version: int
    created_at: str
    updated_at: str


class WorkflowSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_name: str
    name: str
    display_name: str
    type: WorkflowType
    timeout_sec: int
    version: int
    created_at: str
    updated_at: str


class CommandPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str
    options: str = ""
    kind: Literal["command", "acp", "workflow"] = "command"


class CommandPreviewResponse(BaseModel):
    ok: bool
    message: str | None
    arguments: list[str] | None


class AgentProbe(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str
    options: str = ""


class AgentProbeResponse(BaseModel):
    ok: bool
    message: str | None
    result: dict[str, Any] | None


# --- Knowledge ----------------------------------------------------------------------------------------------


class KnowledgeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: KnowledgeType
    title: str
    content: str = ""
    pinned: StrictBool = False
    favorite: StrictBool = False


class KnowledgeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Annotated[KnowledgeType, NotNull] = omittable()
    title: Annotated[str, NotNull] = omittable()
    content: Annotated[str, NotNull] = omittable()
    pinned: Annotated[StrictBool, NotNull] = omittable()
    favorite: Annotated[StrictBool, NotNull] = omittable()
    archived: Annotated[StrictBool, NotNull] = omittable()


class KnowledgePinOrderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: KnowledgeType
    ids: list[StrictInt]


class KnowledgeSummaryResponse(BaseModel):
    id: int
    type: KnowledgeType
    title: str
    excerpt: str
    pinned_at: str | None
    pin_order: int | None
    favorited_at: str | None
    archived: bool
    version: int
    created_at: str
    updated_at: str


class KnowledgeResponse(BaseModel):
    id: int
    type: KnowledgeType
    title: str
    content: str
    pinned_at: str | None
    pin_order: int | None
    favorited_at: str | None
    archived: bool
    version: int
    created_at: str
    updated_at: str


# --- Presets ------------------------------------------------------------------------------------------------


class PresetPromptLink(BaseModel):
    id: int
    title: str
    content: str
    archived: bool


class PresetCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    agent_tool_name: str | None = None
    agent_config_name: str | None = None
    prompt_knowledge_ids: list[StrictInt] = Field(default_factory=list, max_length=3)


class PresetUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, NotNull] = omittable()
    agent_tool_name: str | None = None
    agent_config_name: str | None = None
    prompt_knowledge_ids: Annotated[list[StrictInt], Field(max_length=3), NotNull] = omittable()


class PresetOrderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ids: list[StrictInt]


class PresetResponse(BaseModel):
    id: int
    name: str
    agent_tool: ReferenceSummary | None
    agent_config_name: str | None
    prompt_knowledges: list[PresetPromptLink]
    sort_order: int
    version: int
    created_at: str
    updated_at: str
