"""Job states and the one place that moves a Job between them (with what ending a Job means for its Queue)."""

from __future__ import annotations

from dataclasses import asdict
from typing import Literal, get_args

from sqlalchemy import select, update

from ..infra.clock import now_utc
from .agent_requests import AgentRequestService
from .job_snapshots import Job, audit_job, view_job
from .system_settings import read_system_retry
from ..database.numbers import allocate_workspace_number
from ..database.tables import (
    AgentPresetRow,
    AgentToolRow,
    JobRow,
    QueueRow,
    TaskRow,
    WorkflowRow,
    WorkspaceRow,
    new_conversation,
)
from ..infra.errors import ConflictError, DomainError, NotFoundError

_WAITING = ("queued", "on_hold")
_ACTIVE_STATES = ("running", "verifying", "user_input_required")
TERMINAL_STATES = ("completed", "failed", "cancelled")
JobState = Literal[
    "queued",
    "on_hold",
    "running",
    "verifying",
    "user_input_required",
    "completed",
    "failed",
    "cancelled",
]
JOB_STATES: tuple[JobState, ...] = get_args(JobState)
# scope name: the states it lists (None: every state)
JOB_SCOPES = {
    "all": None,
    "finished": TERMINAL_STATES,
    "waiting": _WAITING,
    "active": _ACTIVE_STATES,
}
JOB_SORTS = ("number", "title", "state", "finished_at", "started_at", "created_at")
_KEEP = object()


class JobError(DomainError):
    pass


class JobNotFound(NotFoundError, JobError):
    pass


class JobConflict(ConflictError, JobError):
    pass


def effective_workflow_id(job: JobRow, queue: QueueRow | None) -> int | None:
    """Resolve the effective Workflow ID for a Job: explicit Job selection takes precedence over its Queue default."""
    if job.workflow_id is not None:
        return job.workflow_id
    return queue.workflow_id if queue is not None else None


def compact_queue_positions(session, queue_id: int) -> None:
    """Renumber waiting (queued/on_hold) Jobs in a Queue to contiguous 0..N-1 positions."""
    waiting = list(
        session.scalars(
            select(JobRow)
            .where(JobRow.queue_id == queue_id, JobRow.state.in_(_WAITING))
            .order_by(JobRow.queue_position, JobRow.id)
        )
    )
    for index, job in enumerate(waiting):
        if job.queue_position != index:
            job.queue_position = index


def waiting_count(session, queue: QueueRow, leaving: int | None = None) -> int:
    query = select(JobRow.id).where(JobRow.queue_id == queue.id, JobRow.state.in_(_WAITING))
    if leaving is not None:
        query = query.where(JobRow.id != leaving)  # the Job being moved no longer counts in the Queue
    return len(list(session.scalars(query)))


def insert_position(session, queue: QueueRow, requested: int | None) -> int:
    count = len(list(session.scalars(select(JobRow.id).where(JobRow.queue_id == queue.id, JobRow.state.in_(_WAITING)))))
    position = count if requested is None else requested
    if not isinstance(position, int) or isinstance(position, bool) or position < 0 or position > count:
        raise JobError(f"queue_position must be between 0 and {count}")
    session.execute(
        update(JobRow)
        .where(
            JobRow.queue_id == queue.id,
            JobRow.state.in_(_WAITING),
            JobRow.queue_position >= position,
        )
        .values(queue_position=JobRow.queue_position + 1)
    )
    return position


def requeue_copy(session, row: JobRow, *, who: str, client: str, queue_id: int | None = None) -> JobRow | None:
    """A Job that ended failed or cancelled and stopped its Queue gets a copy at the front of that Queue:
    same Task, Agent, Workflow and Agent session, so that starting the Queue again runs it again. A copy is not made
    for a Job that is no longer in a Queue."""
    queue_id = queue_id or row.queue_id
    queue = session.get(QueueRow, queue_id) if queue_id is not None else None
    if queue is None or row.state not in ("failed", "cancelled"):
        return None
    workspace = session.get(WorkspaceRow, row.workspace_id)
    retry_policy = read_system_retry(session)
    clear_agent = retry_policy["clear_agent_on_retry"]
    clear_workflow = retry_policy["clear_workflow_on_retry"]
    copy = JobRow(
        workspace_id=row.workspace_id,
        conversation_id=new_conversation(session, row.workspace_id, "job"),
        task_id=row.task_id,
        task_title=None,
        task_content=None,
        queue_id=queue.id,
        queue_position=insert_position(session, queue, 0),
        number=allocate_workspace_number(session, row.workspace_id, "job"),
        state="queued",
        preset_id=None if clear_agent else row.preset_id,
        preset_name_snapshot=None if clear_agent else row.preset_name_snapshot,
        agent_session_id=None if clear_agent else row.agent_session_id,
        workflow_id=None if clear_workflow else row.workflow_id,
        workflow_name_snapshot=None if clear_workflow else row.workflow_name_snapshot,
        exec_result=None,
        workflow_result=None,
        started_at=None,
        finished_at=None,
        created_at=now_utc(),
    )
    session.add(copy)
    session.flush()
    audit_job(
        session,
        "job.created",
        who,
        client,
        {
            "workspace_name": workspace.name,
            "number": copy.number,
            "task_id": copy.task_id,
            "queue_number": queue.number,
            "duplicated_from": row.number,
        },
    )
    return copy


def resolve_job_execution(
    session, queue: QueueRow, row: JobRow
) -> tuple[AgentPresetRow | None, WorkflowRow | None, str | None]:
    """Verify that a queued Job's effective Preset, Agent, and Workflow exist before running it.

    Returns ``(preset, workflow, error_message)``. ``error_message`` is ``None`` when ready to run.
    """
    resolved_preset: AgentPresetRow | None = None
    resolved_workflow: WorkflowRow | None = None
    job_preset_missing = row.preset_id is None and bool(row.preset_name_snapshot)
    effective_preset_id = row.preset_id if row.preset_id is not None else queue.preset_id
    if job_preset_missing:
        return None, None, "The next Job's Preset no longer exists."
    if effective_preset_id is None:
        return None, None, "No Agent Preset is configured for this Queue or the next Job."
    resolved_preset = session.get(AgentPresetRow, effective_preset_id)
    if resolved_preset is None:
        return None, None, "The next Job's Preset no longer exists."
    if resolved_preset.agent_tool_id is None:
        return None, None, "The next Job's Preset has no Agent configured."
    if session.get(AgentToolRow, resolved_preset.agent_tool_id) is None:
        return None, None, "The next Job's Agent no longer exists."
    job_wf_missing = row.workflow_id is None and bool(row.workflow_name_snapshot)
    resolved_workflow_id = effective_workflow_id(row, queue)
    if resolved_workflow_id is not None:
        resolved_workflow = session.get(WorkflowRow, resolved_workflow_id)
    if job_wf_missing or (resolved_workflow_id is not None and resolved_workflow is None):
        return None, None, "The next Job's Workflow no longer exists."
    return resolved_preset, resolved_workflow, None


def end_job(
    session,
    row: JobRow,
    *,
    to: str,
    expected,
    exec_result=_KEEP,
    workflow_result=_KEEP,
    who: str = "runtime",
    client: str = "runtime",
) -> Job:
    """`transition_job` to completed, failed or cancelled, and what an ended Job means for its Queue, all in the
    caller's transaction: a failed or cancelled Job stops its running Queue and leaves a copy at the front of it
    (as cancelling the Queue does), so a crash cannot leave the Job ended and the Queue still running."""
    value = transition_job(
        session,
        row,
        expected=expected,
        to=to,
        exec_result=exec_result,
        workflow_result=workflow_result,
        who=who,
        client=client,
    )
    queue = session.get(QueueRow, row.queue_id) if row.queue_id is not None else None
    if to in ("failed", "cancelled"):
        AgentRequestService.cancel_open_in(session, row.conversation_id)
        if queue is not None and queue.state == "running":
            queue.state = "stopped"
            queue.version = int(queue.version or 1) + 1
            queue.updated_at = now_utc()
            audit_job(
                session,
                "queue.stopped",
                who,
                client,
                {"workspace_name": value.workspace_name, "number": queue.number},
            )
            requeue_copy(session, row, who=who, client=client)
    return value


def transition_job(
    session,
    row: JobRow,
    *,
    expected,
    to: str,
    exec_result=_KEEP,
    workflow_result=_KEEP,
    kind: str | None = None,
    who: str = "runtime",
    client: str = "runtime",
) -> Job:
    """Move a Job to a new state: the one place that keeps a transition consistent.

    The Job must be in one of the `expected` states, or `JobConflict` is raised and nothing changes. A terminal state
    (completed, failed, cancelled) sets `finished_at`; completed also marks the Task done. `exec_result` and
    `workflow_result` are changed only when given. The change is audited (`job.<state>`, or `kind`). Notifications
    follow from the state change itself (a Database hook), and what else the transition means (stopping the Queue, the
    copy of an ended Job) stays with the caller, in the same transaction.
    """
    if row.state not in expected:
        raise JobConflict(f"job is {row.state}, not {' or '.join(expected)}")
    row.state = to
    row.version = int(row.version or 1) + 1
    row.updated_at = now_utc()
    if exec_result is not _KEEP:
        row.exec_result = exec_result
    if workflow_result is not _KEEP:
        row.workflow_result = workflow_result
    if to in TERMINAL_STATES:
        row.finished_at = row.updated_at
        task = session.get(TaskRow, row.task_id) if row.task_id is not None else None
        if to == "completed" and task is not None:
            task.set_status("done")
    value = view_job(session, row, session.get(WorkspaceRow, row.workspace_id))
    audit_job(session, kind or f"job.{to}", who, client, asdict(value))
    return value
