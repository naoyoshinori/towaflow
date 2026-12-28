"""Queue, job, and log chunk API schemas."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict

from ..params import JobState, NotNull, omittable
from .common import PresetReferenceSummary, ReferenceSummary
from .tasks_chats import ChatRuntimeResponse


# --- Queues, Jobs, Logs -------------------------------------------------------------------------------------


class QueueCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    work_directory: str | None = None
    preset_id: int | None = None
    workflow_name: str | None = None


class QueueUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, NotNull] = omittable()
    work_directory: str | None = None
    preset_id: int | None = None
    workflow_name: str | None = None


class QueueResponse(BaseModel):
    workspace_name: str
    number: int
    name: str
    state: Literal["running", "stopped"]
    work_directory: str | None
    preset: PresetReferenceSummary | None
    workflow: ReferenceSummary | None
    sort_order: int
    version: int
    created_at: str
    updated_at: str


class QueueListOrderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    numbers: list[int]


class QueueOrderUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    job_numbers: list[int]


class JobCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task_number: int
    queue_number: int
    queue_position: int | None = None
    preset_id: int | None = None
    workflow_name: str | None = None


class JobUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    queue_number: Annotated[int, NotNull] = omittable()
    queue_position: Annotated[int, NotNull] = omittable()
    preset_id: int | None = None
    workflow_name: str | None = None
    state: Annotated[Literal["queued", "on_hold"], NotNull] = omittable()


class JobSummaryResponse(BaseModel):
    workspace_name: str
    number: int
    task_number: int | None
    task_title: str | None
    queue_number: int | None
    queue_position: int | None
    state: JobState
    phase: Literal["working", "waiting_background"] | None = None
    preset: PresetReferenceSummary | None
    agent_session_id: str | None
    workflow: ReferenceSummary | None
    exec_result: str | None
    workflow_result: str | None
    version: int
    started_at: str | None
    finished_at: str | None
    created_at: str
    updated_at: str
    runtime: ChatRuntimeResponse


class JobResponse(BaseModel):
    workspace_name: str
    number: int
    task_number: int | None
    task_title: str | None
    task_content: str | None
    queue_number: int | None
    queue_position: int | None
    state: JobState
    phase: Literal["working", "waiting_background"] | None = None
    preset: PresetReferenceSummary | None
    agent_session_id: str | None
    workflow: ReferenceSummary | None
    exec_result: str | None
    workflow_result: str | None
    version: int
    started_at: str | None
    finished_at: str | None
    created_at: str
    updated_at: str
    runtime: ChatRuntimeResponse


class LogChunkResponse(BaseModel):
    source: Literal["workflow", "summary"]
    offset: int
    next_offset: int
    total_bytes: int
    finished: bool
    text: str
