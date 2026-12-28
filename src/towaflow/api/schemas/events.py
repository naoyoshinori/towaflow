"""SSE change and agent event API schemas."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from .common import KnowledgeType


# --- SSE Event Schemas (registered in OpenAPI components.schemas via x-sse-events) --------------------------


class ChangeEventHello(BaseModel):
    revision: int


class ChangeEventUpdate(BaseModel):
    revision: int
    workspace: str | None
    areas: list[str]
    targets: dict[str, list[str | int]] | None = None


class AgentEventStarted(BaseModel):
    pass


class AgentEventStatus(BaseModel):
    phase: Literal["working", "waiting_background"]


class AgentEventTextDelta(BaseModel):
    text: str
    part_id: str | None = None


class AgentEventTextSnapshot(BaseModel):
    text: str
    part_id: str | None = None


class AgentEventStderrDelta(BaseModel):
    text: str


class AgentEventTool(BaseModel):
    call_id: str
    tool: str
    status: str
    title: str | None = None
    input: str | None = None


class AgentEventRequestAsked(BaseModel):
    request_id: int
    kind: Literal["permission", "question"]
    source: Literal["acp"]


class AgentEventRequestSettled(BaseModel):
    request_id: int
    kind: Literal["permission", "question"]


class AgentEventTaskCreated(BaseModel):
    task_number: int
    title: str


class AgentEventTaskUpdated(BaseModel):
    task_number: int
    title: str


class AgentEventKnowledgeCreated(BaseModel):
    knowledge_id: int
    type: KnowledgeType
    title: str


class AgentEventKnowledgeUpdated(BaseModel):
    knowledge_id: int
    type: KnowledgeType
    title: str


class AgentEventTerminal(BaseModel):
    message: str | None = None


class AgentEventEmpty(BaseModel):
    pass
