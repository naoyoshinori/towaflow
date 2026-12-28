"""Task, chat, and message API schemas."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from ..params import (
    JobState,
    NotNull,
    TaskStatus,
    omittable,
)
from .common import MessageKind, MessageRole, ReferenceSummary


# --- Tasks, Chats, Messages ---------------------------------------------------------------------------------


class TaskLatestJob(BaseModel):
    number: int
    state: JobState
    queue_number: int | None
    queue_name: str | None
    queue_position: int | None


class TaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    content: str = ""
    status: TaskStatus = "todo"
    chat_number: int | None = None


class TaskUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Annotated[str, NotNull] = omittable()
    content: Annotated[str, NotNull] = omittable()
    status: Annotated[TaskStatus, NotNull] = omittable()
    archived: Annotated[StrictBool, NotNull] = omittable()
    pinned: Annotated[StrictBool, NotNull] = omittable()


class TaskSummaryResponse(BaseModel):
    workspace_name: str
    chat_number: int | None
    number: int
    title: str
    status: TaskStatus
    archived: bool
    version: int
    created_at: str
    updated_at: str
    pinned_at: str | None
    latest_job: TaskLatestJob | None


class TaskResponse(BaseModel):
    workspace_name: str
    chat_number: int | None
    number: int
    title: str
    content: str
    status: TaskStatus
    archived: bool
    version: int
    created_at: str
    updated_at: str
    pinned_at: str | None
    latest_job: TaskLatestJob | None


class ChatCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = None
    agent_tool_name: str | None = None
    agent_config_name: str | None = None


class ChatUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Annotated[str, NotNull] = omittable()
    agent_tool_name: str | None = None
    agent_config_name: str | None = None
    archived: Annotated[StrictBool, NotNull] = omittable()
    pinned: Annotated[StrictBool, NotNull] = omittable()


class ChatRuntimeResponse(BaseModel):
    state: Literal["idle", "running", "waiting_input"]
    phase: Literal["working", "waiting_background"] | None = None
    active_turn_id: str | None
    open_request_count: int
    has_background_activity: bool = False


class ChatResponse(BaseModel):
    workspace_name: str
    number: int
    title: str
    agent_tool: ReferenceSummary | None
    agent_config_name: str | None
    agent_session_id: str | None
    archived: bool
    version: int
    created_at: str
    updated_at: str
    pinned_at: str | None
    runtime: ChatRuntimeResponse


class ChatMessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user"]
    content: str
    instructions: list[str] | None = Field(default=None, max_length=3)


class MessageItem(BaseModel):
    id: int
    turn_id: str | None
    role: MessageRole
    kind: MessageKind
    content: str
    payload: dict[str, Any] | None
    created_at: str


class ChatTaskCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: int | None = None
    title: str | None = None
    content: str | None = None
    status: TaskStatus = "todo"
