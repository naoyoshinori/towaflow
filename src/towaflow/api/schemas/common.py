"""Common, auth, capabilities, system settings, and client preference API schemas."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from ..params import NotNull, omittable

MessageRole = Literal["user", "assistant", "system", "tool"]
MessageKind = Literal["text", "tool_call", "request_event", "system_notice", "instruction", "auto_followup"]
KnowledgeType = Literal["task", "instruction", "preset", "note"]
TokenRole = Literal["viewer", "user", "admin"]


# --- Common & Error -----------------------------------------------------------------------------------------


class ErrorField(BaseModel):
    name: str
    message: str


class ErrorDetail(BaseModel):
    code: str
    message: str
    fields: list[ErrorField] | None = None
    details: dict[str, Any] | None = None


class ErrorResponse(BaseModel):
    error: ErrorDetail


class ReferenceSummary(BaseModel):
    name: str
    display_name: str | None
    status: Literal["ok", "missing"]


class PresetReferenceSummary(BaseModel):
    id: int | None
    name: str
    status: Literal["ok", "missing"]


class SessionResponse(BaseModel):
    name: str


class LogoutResponse(BaseModel):
    result: Literal["ok"]


class MeResponse(BaseModel):
    name: str
    role: TokenRole
    workspaces: list[str]


class StatusResponse(BaseModel):
    status: Literal["ok"]
    schema_version: int
    api_version: Literal["v1"]


class EventTicketCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stream: Literal["events", "agent_events"] = "events"


class EventTicketResponse(BaseModel):
    ticket: str
    expires_at: str


class CapabilitiesFeatures(BaseModel):
    ui_enabled: bool
    etag: bool
    idempotency_key: bool
    sse_tickets: bool
    docker_compose_available: bool


class CapabilitiesLimits(BaseModel):
    max_request_bytes: int
    max_upload_file_bytes: int
    max_text_chars: int
    max_acp_prompt_bytes: int
    max_command_prompt_bytes: int
    max_command_prompt_chars: int
    max_page_size: int
    max_concurrent_runs: int
    background_wait_timeout_sec: int
    max_client_preference_bytes: int
    sse_ticket_ttl_seconds: int


class CapabilitiesEnums(BaseModel):
    agent_types: list[str]
    workflow_types: list[str]
    execution_modes: list[str]
    task_statuses: list[str]
    job_states: list[str]
    queue_states: list[str]
    chat_runtime_states: list[str]
    agent_runtime_phases: list[str]
    knowledge_types: list[str]
    permission_rule_kinds: list[str]
    message_kinds: list[str]
    notification_kinds: list[str]


class CapabilitiesResponse(BaseModel):
    server_version: str
    api_version: Literal["v1"]
    schema_version: int
    features: CapabilitiesFeatures
    limits: CapabilitiesLimits
    enums: CapabilitiesEnums


# --- System Settings & Client Preferences -------------------------------------------------------------------


class SystemRuntimeSettingsResponse(BaseModel):
    max_concurrent_runs: int
    background_wait_timeout_sec: int


class SystemRuntimeSettingsPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_concurrent_runs: Annotated[StrictInt, Field(ge=1, le=10)]
    background_wait_timeout_sec: Annotated[StrictInt, Field(ge=1, le=86400)]


class SystemRuntimeSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_concurrent_runs: Annotated[StrictInt, Field(ge=1, le=10), NotNull] = omittable()
    background_wait_timeout_sec: Annotated[StrictInt, Field(ge=1, le=86400), NotNull] = omittable()


class SystemRetrySettingsResponse(BaseModel):
    clear_agent_on_retry: bool
    clear_workflow_on_retry: bool


class SystemRetrySettingsPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clear_agent_on_retry: StrictBool
    clear_workflow_on_retry: StrictBool


class SystemRetrySettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    clear_agent_on_retry: Annotated[StrictBool, NotNull] = omittable()
    clear_workflow_on_retry: Annotated[StrictBool, NotNull] = omittable()


class ClientPreferencesResponse(BaseModel):
    namespace: str
    values: dict[str, Any]
    updated_at: str | None


class ClientPreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    values: dict[str, Any]
