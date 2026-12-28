"""What a Job looks like to the services and the API: its snapshot, and the lookups that build it."""

from __future__ import annotations

from .audit import record_audit

from dataclasses import dataclass

from sqlalchemy.orm import defer

from ..database.preload import preload
from ..database.tables import AgentPresetRow, JobRow, QueueRow, TaskRow, WorkflowRow, WorkspaceRow
from .system_settings import resolve_preset_reference, resolve_reference


@dataclass(frozen=True)
class Job:
    id: int
    workspace_name: str
    number: int
    task_number: int | None  # None once the Task was deleted
    task_title: str | None
    task_content: str | None
    queue_number: int | None
    queue_position: int | None
    state: str
    preset: dict | None
    agent_session_id: str | None
    workflow: dict | None
    exec_result: str | None
    workflow_result: str | None
    version: int
    started_at: str | None
    finished_at: str | None
    created_at: str
    updated_at: str


def view_job(session, row: JobRow, workspace: WorkspaceRow, *, include_content: bool = True) -> Job:
    task = session.get(TaskRow, row.task_id) if row.task_id is not None else None
    queue = session.get(QueueRow, row.queue_id) if row.queue_id is not None else None
    preset = resolve_preset_reference(session, row.preset_id, row.preset_name_snapshot)
    workflow = resolve_reference(session, WorkflowRow, row.workflow_id, row.workflow_name_snapshot)
    task_content = (
        (row.task_content if row.task_content is not None or task is None else task.content)
        if include_content
        else None
    )
    return Job(
        row.id,
        workspace.name,
        row.number,
        task.number if task else None,
        # Until the Job starts it follows the Task; starting fixes the values on the Job.
        row.task_title if row.task_title is not None or task is None else task.title,
        task_content,
        queue.number if queue else None,
        row.queue_position,
        row.state,
        preset,
        row.agent_session_id,
        workflow,
        row.exec_result,
        row.workflow_result,
        int(row.version or 1),
        row.started_at,
        row.finished_at,
        row.created_at,
        row.updated_at or row.created_at,
    )


def preload_jobs(session, rows, *, include_content: bool = True) -> None:
    """What the views of a page of Jobs look up: their Tasks, Queues, Presets and Workflows, one query for each."""
    task_options = () if include_content else (defer(TaskRow.content),)
    preload(session, TaskRow, (r.task_id for r in rows), options=task_options)
    preload(session, QueueRow, (r.queue_id for r in rows))
    preload(session, AgentPresetRow, (r.preset_id for r in rows))
    preload(session, WorkflowRow, (r.workflow_id for r in rows))


def audit_job(session, kind: str, who: str, client: str, detail: dict) -> None:
    record_audit(session, kind, who, client, detail)
