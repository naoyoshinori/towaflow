"""Agent request, notification, token, and audit API schemas."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .common import TokenRole


# --- Agent Requests, Notifications, Tokens, Audit -----------------------------------------------------------


class AgentRequestReply(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["allow_once", "allow_always", "deny"] | None = None
    answers: list[list[str]] | None = None


class AgentRequestResponse(BaseModel):
    id: int
    kind: Literal["permission", "question"]
    source: Literal["acp"]
    state: Literal["pending", "delivering", "delivery_failed", "resolved", "cancelled", "interrupted"]
    payload: dict[str, Any]
    response: dict[str, Any] | None
    created_at: str
    resolved_at: str | None


class ChatNotificationSource(BaseModel):
    type: Literal["chat"]
    workspace_name: str
    chat_number: int


class JobNotificationSource(BaseModel):
    type: Literal["job"]
    workspace_name: str
    job_number: int
    queue_number: int | None = None


class QueueNotificationSource(BaseModel):
    type: Literal["queue"]
    workspace_name: str
    queue_number: int
    issue: str


class WorkspaceNotificationSource(BaseModel):
    type: Literal["workspace"]
    workspace_name: str
    issue: str


class SystemNotificationSource(BaseModel):
    type: Literal["system"]
    issue: str


NotificationSource = Annotated[
    ChatNotificationSource
    | JobNotificationSource
    | QueueNotificationSource
    | WorkspaceNotificationSource
    | SystemNotificationSource,
    Field(discriminator="type"),
]


class NotificationItem(BaseModel):
    id: int
    kind: Literal[
        "job_failed",
        "job_completed",
        "job_cancelled",
        "job_user_input_required",
        "chat_user_input_required",
        "configuration_issue",
    ]
    severity: Literal["info", "warning", "action", "error"]
    dismiss_policy: Literal["user", "system"]
    source: NotificationSource
    created_at: str


class NotificationListResponse(BaseModel):
    items: list[NotificationItem]
    active_count: int


class TokenCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    role: TokenRole
    workspaces: list[str] = Field(default_factory=list)
    expires_at: str | None = None


class TokenResponse(BaseModel):
    name: str
    role: TokenRole
    workspaces: list[str]
    created_at: str
    expires_at: str | None
    last_used: str | None
    revoked_at: str | None


class TokenCreatedResponse(BaseModel):
    token: TokenResponse
    secret: str


class AuditEntryResponse(BaseModel):
    id: int
    created_at: str
    kind: str
    who: str
    client: str
    detail: Any
