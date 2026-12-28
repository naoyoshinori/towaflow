"""Job creation, retrieval, and queue placement for the approved v1 model."""

from __future__ import annotations

from sqlalchemy.engine import CursorResult
from typing import Any, cast
import builtins
from collections.abc import Sequence
from dataclasses import asdict

from sqlalchemy import func, select, update
from sqlalchemy.orm import defer
from sqlalchemy.orm.attributes import flag_modified

from .agent_requests import AgentRequestService
from ..infra.clock import now_utc
from .job_directory import JobDirectoryError, job_directory
from .job_snapshots import Job, audit_job, preload_jobs, view_job
from .job_transitions import (
    compact_queue_positions,
    _ACTIVE_STATES,
    _WAITING,
    JOB_SCOPES,
    JOB_SORTS,
    JOB_STATES,
    JobState,
    TERMINAL_STATES,
    JobConflict,
    JobError,
    JobNotFound,
    end_job,
    insert_position,
    requeue_copy,
    resolve_job_execution,
    transition_job,
    waiting_count,
)
from ..database import Database
from ..database.numbers import allocate_workspace_number
from ..database.tables import (
    AgentPresetRow,
    AgentRequestRow,
    JobRow,
    MessageRow,
    QueueRow,
    TaskRow,
    WorkflowRow,
    WorkspaceRow,
    new_conversation,
)
from ..infra.paging import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, Page, choices
from .query_helpers import contains, ordering, paginate
from ..infra.validation import Validation
from ..infra.versioning import check_expected_version

# The Job types and the state rules live in job_snapshots.py and job_transitions.py; the names other modules import
# from here stay available.
__all__ = [
    "JOB_SCOPES",
    "JOB_SORTS",
    "JOB_STATES",
    "JobState",
    "TERMINAL_STATES",
    "Job",
    "JobConflict",
    "JobError",
    "JobNotFound",
    "JobService",
    "end_job",
    "transition_job",
]

_UNSET = object()


class JobService:
    requeue_copy = staticmethod(requeue_copy)

    def __init__(self, database: Database):
        self.database = database

    def create(
        self,
        workspace_name: str,
        *,
        task_number: int,
        queue_number: int,
        queue_position: int | None = None,
        preset_id=_UNSET,
        workflow_name=_UNSET,
        who: str = "local",
        client: str = "service",
    ) -> Job:
        """A Job is always created in a Queue. Explicit preset_id or workflow_name overrides the Queue's setting;
        when omitted or null, NULL is stored and resolved dynamically from the Queue at run time."""
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            task = self._task(session, workspace.id, task_number)
            if task.archived:
                raise JobConflict("archived tasks cannot create jobs")
            problems = Validation()
            if queue_number is None:  # the API refuses this before the service; a direct caller gets the same answer
                problems.add("queue_number", "queue_number is required: a Job is always created in a Queue")
                problems.raise_if_any()
            queue = self._queue(session, workspace.id, queue_number)
            message = self._position_problem(session, queue, queue_position)
            if message:
                problems.add("queue_position", message)
            preset_pair = None if preset_id is _UNSET else self._preset(session, problems, preset_id)
            workflow_pair = (
                None if workflow_name is _UNSET else self._workflow(session, problems, workspace.id, workflow_name)
            )
            problems.raise_if_any()  # nothing is shifted, numbered or written while a problem is known
            position = insert_position(session, queue, queue_position)
            number = allocate_workspace_number(session, workspace.id, "job")
            row = JobRow(
                workspace_id=workspace.id,
                conversation_id=new_conversation(session, workspace.id, "job"),
                task_id=task.id,
                task_title=None,
                task_content=None,
                queue_id=queue.id,
                queue_position=position,
                number=number,
                state="queued",
                preset_id=preset_pair[0] if preset_pair else None,
                preset_name_snapshot=preset_pair[1] if preset_pair else None,
                agent_session_id=None,
                workflow_id=workflow_pair[0] if workflow_pair else None,
                workflow_name_snapshot=workflow_pair[1] if workflow_pair else None,
                exec_result=None,
                workflow_result=None,
                started_at=None,
                finished_at=None,
                created_at=now_utc(),
            )
            session.add(row)
            session.flush()
            value = view_job(session, row, workspace)
            audit_job(session, "job.created", who, client, asdict(value))
            return value

    def get(self, workspace_name: str, number: int) -> Job:
        with self.database.read() as session:
            workspace = self._workspace(session, workspace_name)
            return view_job(session, self._job(session, workspace.id, number), workspace)

    def list(
        self,
        workspace_name: str,
        *,
        scope: str = "all",
        state: str | Sequence[str] | None = None,
        task_number: int | None = None,
        queue_number: int | None = None,
        q: str | None = None,
        sort: str = "number",
        order: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Page:
        if page < 1:
            raise JobError("page must be at least 1")
        if page_size < 1 or page_size > MAX_PAGE_SIZE:
            raise JobError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        if scope not in JOB_SCOPES:
            raise JobError(f"scope must be one of: {', '.join(JOB_SCOPES)}")
        if sort not in JOB_SORTS:
            raise JobError(f"sort must be one of: {', '.join(JOB_SORTS)}")
        if order not in (None, "asc", "desc"):
            raise JobError("order must be asc or desc")
        states = choices(state, JOB_STATES, "state", JobError)
        with self.database.read() as session:
            workspace = self._workspace(session, workspace_name)
            query = (
                select(JobRow)
                .options(defer(JobRow.task_content))
                .outerjoin(TaskRow, JobRow.task_id == TaskRow.id)
                .where(JobRow.workspace_id == workspace.id)
            )
            scope_states = JOB_SCOPES[scope]
            if scope_states is not None:
                query = query.where(JobRow.state.in_(scope_states))
            if states is not None:
                query = query.where(JobRow.state.in_(states))
            if task_number is not None:
                query = query.where(JobRow.task_id == self._task(session, workspace.id, task_number).id)
            if queue_number is not None:
                query = query.where(JobRow.queue_id == self._queue(session, workspace.id, queue_number).id)
            # a Job keeps the Task's title and content from when it was made; one not started yet reads the Task's
            title = func.coalesce(JobRow.task_title, TaskRow.title)
            content = func.coalesce(JobRow.task_content, TaskRow.content)
            search = contains(q, title, content)
            if search is not None:
                query = query.where(search)
            spec = {
                "number": (JobRow.number, JobRow.number, "desc"),
                "title": (func.lower(func.coalesce(title, "")), JobRow.number, "asc"),
                "state": (JobRow.state, JobRow.number, "asc"),
                "finished_at": (func.coalesce(JobRow.finished_at, ""), JobRow.number, "desc"),
                "started_at": (func.coalesce(JobRow.started_at, ""), JobRow.number, "desc"),
                "created_at": (JobRow.created_at, JobRow.number, "desc"),
            }
            result = paginate(session, query.order_by(*ordering(sort, order, spec)), page, page_size)
            preload_jobs(session, result.items, include_content=False)
            return Page(
                [view_job(session, row, workspace, include_content=False) for row in result.items],
                result.total,
            )

    def update(
        self,
        workspace_name: str,
        number: int,
        *,
        queue_number=_UNSET,
        queue_position=_UNSET,
        preset_id=_UNSET,
        workflow_name=_UNSET,
        state=_UNSET,
        expected_version=None,
        who: str = "local",
        client: str = "service",
    ) -> Job:
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._job(session, workspace.id, number)
            check_expected_version(expected_version, int(row.version or 1))
            if row.state not in _WAITING:
                raise JobConflict("only queued or on-hold jobs can be changed")
            problems = Validation()
            if queue_number is None:
                problems.add(
                    "queue_number", "queue_number must not be null; delete the job to take it out of its queue"
                )
            if state is not _UNSET and state not in _WAITING:
                problems.add("state", "state may only be changed to queued or on_hold")
            target = None
            if queue_number is not _UNSET and queue_number is not None:
                target = self._queue(session, workspace.id, queue_number)  # 404 when there is none
            elif queue_number is _UNSET and row.queue_id is not None:
                target = session.get(QueueRow, row.queue_id)
            if target is not None and queue_position is not _UNSET:
                message = self._position_problem(session, target, queue_position, leaving=row.id)
                if message:
                    problems.add("queue_position", message)
            preset_pair = _UNSET if preset_id is _UNSET else self._preset(session, problems, preset_id)
            workflow_pair = (
                _UNSET if workflow_name is _UNSET else self._workflow(session, problems, workspace.id, workflow_name)
            )
            problems.raise_if_any()
            if state is not _UNSET and state == row.state:
                raise JobConflict(f"job is already {state}")  # a state conflict, not a field problem
            if queue_number is not _UNSET or queue_position is not _UNSET:
                self._move(session, workspace.id, row, queue_number, queue_position)
            if state is not _UNSET:
                row.state = state
            if preset_pair is not _UNSET:
                new_preset_id = preset_pair[0] if preset_pair else None
                if new_preset_id != row.preset_id:
                    row.agent_session_id = None  # a session belongs to the Agent that issued it
                row.preset_id = new_preset_id
                row.preset_name_snapshot = preset_pair[1] if preset_pair else None
            if workflow_pair is not _UNSET:
                row.workflow_id = workflow_pair[0] if workflow_pair else None
                row.workflow_name_snapshot = workflow_pair[1] if workflow_pair else None
            row.version = int(row.version or 1) + 1
            row.updated_at = now_utc()
            value = view_job(session, row, workspace)
            audit_job(session, "job.updated", who, client, asdict(value))
            return value

    def cancel(
        self, workspace_name: str, number: int, *, who: str = "local", client: str = "service"
    ) -> tuple[Job, bool]:
        """Cancel an active Job and stop its Queue with JOB_CANCELLED (matching Queue cancel semantics).

        Returns ``(job, stopped_active)``. Already terminal Jobs return idempotently with ``stopped_active=False``.
        Waiting Jobs raise ``JobConflict`` (remove waiting Jobs via DELETE)."""
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._job(session, workspace.id, number)
            if row.state in _WAITING:
                raise JobConflict("waiting jobs cannot be cancelled; delete the job to remove it from its queue")
            if row.state in TERMINAL_STATES:
                return view_job(session, row, workspace), False
            in_verifying = row.state == "verifying"
            value = transition_job(
                session,
                row,
                expected=_ACTIVE_STATES,
                to="cancelled",
                exec_result=row.exec_result if in_verifying else ("cancelled" if row.started_at is not None else None),
                workflow_result="cancelled" if in_verifying else row.workflow_result,
                who=who,
                client=client,
            )
            queue = session.get(QueueRow, row.queue_id) if row.queue_id is not None else None
            if queue is not None:
                queue.state = "stopped"
            AgentRequestService.cancel_open_in(session, row.conversation_id)
            requeue_copy(session, row, who=who, client=client)
            audit_job(session, "job.cancelled", who, client, asdict(value))
            return value, True

    def delete(
        self, workspace_name: str, number: int, *, expected_version=None, who: str = "local", client: str = "service"
    ) -> None:
        """Delete a Job that is not running. A Job waiting in a Queue leaves a gap that the Jobs behind it close; the
        Job's chat messages and Agent requests go with it, the Task's `latest_job` falls back to the Jobs that remain,
        and the log files on disk stay."""
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._job(session, workspace.id, number)
            check_expected_version(expected_version, int(row.version or 1))
            if row.state in _ACTIVE_STATES:
                raise JobConflict("running jobs cannot be deleted")
            detail = asdict(view_job(session, row, workspace))
            queue_id = row.queue_id
            session.delete(row)
            session.flush()
            if queue_id is not None:
                compact_queue_positions(session, queue_id)
            audit_job(session, "job.deleted", who, client, detail)

    def begin_next(self, workspace_name: str, queue_number: int, *, who="scheduler", client="runtime") -> Job | None:
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            queue = self._queue(session, workspace.id, queue_number)
            if queue.state != "running":
                raise JobConflict("queue is not running")
            if session.execute(
                select(JobRow.id).where(JobRow.queue_id == queue.id, JobRow.state == "user_input_required").limit(1)
            ).first():
                raise JobConflict("a job is waiting for a person")
            if session.execute(
                select(JobRow.id)
                .where(JobRow.queue_id == queue.id, JobRow.state.in_(("running", "verifying")))
                .limit(1)
            ).first():
                raise JobConflict("queue already has a running job")
            row = session.execute(
                select(JobRow)
                .where(JobRow.queue_id == queue.id, JobRow.state == "queued")
                .order_by(JobRow.queue_position, JobRow.id)
                .limit(1)
            ).scalar_one_or_none()
            if row is None:
                queue.state = "stopped"
                audit_job(
                    session,
                    "queue.drained",
                    who,
                    client,
                    {"workspace_name": workspace.name, "queue_number": queue.number},
                )
                return None
            # 1. Pre-execution preflight check before claiming/snapshotting the Job.
            resolved_preset, resolved_workflow, preflight_error = resolve_job_execution(session, queue, row)
            if preflight_error is not None:
                row.queue_position = None
                transition_job(
                    session,
                    row,
                    expected=("queued",),
                    to="failed",
                    exec_result="failed",
                    who=who,
                    client=client,
                )
                compact_queue_positions(session, queue.id)
                session.add(
                    MessageRow(
                        conversation_id=row.conversation_id,
                        role="system",
                        kind="system_notice",
                        content=preflight_error,
                        created_at=now_utc(),
                    )
                )
                queue.state = "stopped"
                queue.version = int(queue.version or 1) + 1
                queue.updated_at = now_utc()
                audit_job(
                    session,
                    "queue.stopped",
                    who,
                    client,
                    {
                        "workspace_name": workspace.name,
                        "queue_number": queue.number,
                        "job_number": row.number,
                        "reason": preflight_error,
                    },
                )
                return None
            # 2. Claim the Job in the database itself: only one caller can move it from queued to running.
            claimed = cast(
                CursorResult[Any],
                session.execute(
                    update(JobRow)
                    .where(JobRow.id == row.id, JobRow.state == "queued")
                    .values(state="running", queue_position=None)
                ),
            ).rowcount
            if claimed != 1:
                raise JobConflict("job is no longer queued")
            session.refresh(row)
            flag_modified(row, "state")  # a bulk UPDATE is invisible to change notifications
            compact_queue_positions(session, queue.id)
            task = session.get(TaskRow, row.task_id) if row.task_id is not None else None
            if task is not None:
                row.task_title = task.title
                row.task_content = task.content
                task.set_status("in_progress")  # the Task is being worked on; it is done when the Job completes
            if resolved_preset is not None:
                row.preset_id = resolved_preset.id
                row.preset_name_snapshot = resolved_preset.name
            if resolved_workflow is not None:
                row.workflow_id = resolved_workflow.id
                row.workflow_name_snapshot = resolved_workflow.name
            else:
                row.workflow_id = None
                row.workflow_name_snapshot = None
            now = now_utc()
            row.version = int(row.version or 1) + 1
            row.updated_at = now
            row.started_at = now
            row.finished_at = None
            row.exec_result = None
            row.workflow_result = None
            value = view_job(session, row, workspace)
            audit_job(session, "job.started", who, client, asdict(value))
            return value

    def begin_workflow(self, workspace_name: str, number: int, *, who="runtime", client="runtime") -> Job:
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._job(session, workspace.id, number)
            if row.state != "running":
                raise JobConflict("only running jobs can begin workflow")
            return transition_job(
                session, row, expected=("running",), to="verifying", exec_result="ok", who=who, client=client
            )

    def finish(
        self,
        workspace_name: str,
        number: int,
        *,
        state: str,
        exec_result: str | None,
        workflow_result: str | None = None,
        who="runtime",
        client="runtime",
    ) -> Job:
        if state not in {"completed", "failed", "cancelled"}:
            raise JobError("invalid terminal job state")
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._job(session, workspace.id, number)
            if row.state not in _ACTIVE_STATES:
                raise JobConflict("job is not active")
            # the Queue of a failed or cancelled Job stops, and the copy is made, in this transaction (`end_job`)
            return end_job(
                session,
                row,
                expected=_ACTIVE_STATES,
                to=state,
                exec_result=exec_result,
                workflow_result=workflow_result,
                who=who,
                client=client,
            )

    def await_user(self, workspace_name: str, number: int, *, who="runtime", client="runtime") -> bool:
        """The Agent asked a person for something: the running Job waits while its Queue, worker, Agent process,
        and stream stay active. False when the Job is not running (already waiting, or cancelled)."""
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._job(session, workspace.id, number)
            if row.state != "running":
                return False
            transition_job(session, row, expected=("running",), to="user_input_required", who=who, client=client)
            return True

    def user_answered(self, workspace_name: str, number: int, *, who="runtime", client="runtime") -> bool:
        """No request of the Job is open any more: it runs again and its Queue resumes. The check and the
        change are one statement, so a request asked at the same moment keeps the Job waiting."""
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._job(session, workspace.id, number)
            queue = session.get(QueueRow, row.queue_id) if row.queue_id is not None else None
            if queue is not None:
                other_running = session.execute(
                    select(QueueRow.id)
                    .where(
                        QueueRow.workspace_id == workspace.id,
                        QueueRow.state == "running",
                        QueueRow.id != queue.id,
                    )
                    .limit(1)
                ).first()
                if other_running is not None:
                    raise JobConflict("another queue is already running for this workspace")
            open_request = (
                select(AgentRequestRow.id)
                .where(
                    AgentRequestRow.conversation_id == row.conversation_id,
                    AgentRequestRow.state.in_(("pending", "delivering", "delivery_failed")),
                )
                .exists()
            )
            now = now_utc()
            changed = cast(
                CursorResult[Any],
                session.execute(
                    update(JobRow)
                    .where(JobRow.id == row.id, JobRow.state == "user_input_required", ~open_request)
                    .values(state="running", version=JobRow.version + 1, updated_at=now)
                ),
            ).rowcount
            if changed != 1:
                return False
            session.refresh(row)
            flag_modified(row, "state")  # a bulk UPDATE is invisible to change notifications
            audit_job(session, "job.user_answered", who, client, asdict(view_job(session, row, workspace)))
            return True

    def work_directory(self, workspace_name: str, number: int) -> str | None:
        """The directory the Job ran (or would run) in; None when it cannot be determined."""
        with self.database.read() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._job(session, workspace.id, number)
            try:
                return job_directory(session, workspace, row)
            except JobDirectoryError:
                return None

    def queue_jobs(self, workspace_name: str, queue_number: int) -> builtins.list[Job]:
        with self.database.read() as session:
            workspace = self._workspace(session, workspace_name)
            queue = self._queue(session, workspace.id, queue_number)
            rows = list(
                session.scalars(
                    select(JobRow)
                    .options(defer(JobRow.task_content))
                    .where(JobRow.queue_id == queue.id, JobRow.state.in_(_WAITING))
                    .order_by(JobRow.queue_position, JobRow.id)
                )
            )
            preload_jobs(session, rows, include_content=False)
            return [view_job(session, row, workspace, include_content=False) for row in rows]

    def reorder(
        self,
        workspace_name: str,
        queue_number: int,
        job_numbers: builtins.list[int],
        *,
        who: str = "local",
        client: str = "service",
    ) -> builtins.list[Job]:
        if len(job_numbers) != len(set(job_numbers)):
            raise JobError("job_numbers must not contain duplicates")
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            queue = self._queue(session, workspace.id, queue_number)
            rows = list(
                session.scalars(
                    select(JobRow)
                    .options(defer(JobRow.task_content))
                    .where(JobRow.queue_id == queue.id, JobRow.state.in_(_WAITING))
                    .order_by(JobRow.queue_position, JobRow.id)
                )
            )
            by_number = {row.number: row for row in rows}
            if set(job_numbers) != set(by_number):
                raise JobConflict("job_numbers must contain every queued job exactly once")
            for position, job_number in enumerate(job_numbers):
                by_number[job_number].queue_position = position
            preload_jobs(session, rows, include_content=False)
            result = [view_job(session, by_number[number], workspace, include_content=False) for number in job_numbers]
            audit_job(
                session,
                "queue.reordered",
                who,
                client,
                {"workspace_name": workspace.name, "queue_number": queue.number, "job_numbers": job_numbers},
            )
            return result

    @staticmethod
    def _workspace(session, name: str) -> WorkspaceRow:
        row = session.execute(select(WorkspaceRow).where(WorkspaceRow.name == name)).scalar_one_or_none()
        if row is None:
            raise JobNotFound(f"workspace not found: {name}")
        return row

    @staticmethod
    def _task(session, workspace_id: int, number: int) -> TaskRow:
        row = session.execute(
            select(TaskRow).where(TaskRow.workspace_id == workspace_id, TaskRow.number == number)
        ).scalar_one_or_none()
        if row is None:
            raise JobNotFound(f"task not found: {number}")
        return row

    @staticmethod
    def _queue(session, workspace_id: int, number: int) -> QueueRow:
        row = session.execute(
            select(QueueRow).where(QueueRow.workspace_id == workspace_id, QueueRow.number == number)
        ).scalar_one_or_none()
        if row is None:
            raise JobNotFound(f"queue not found: {number}")
        return row

    @staticmethod
    def _job(session, workspace_id: int, number: int) -> JobRow:
        row = session.execute(
            select(JobRow).where(JobRow.workspace_id == workspace_id, JobRow.number == number)
        ).scalar_one_or_none()
        if row is None:
            raise JobNotFound(f"job not found: {number}")
        return row

    @staticmethod
    def _workflow(session, problems: Validation, workspace_id: int, name) -> tuple[int, str] | None:
        """The (id, name) of the Workflow named ``name`` in the Workspace (None clears it)."""
        if name is None:
            return None
        row = session.execute(
            select(WorkflowRow).where(WorkflowRow.workspace_id == workspace_id, WorkflowRow.name == name)
        ).scalar_one_or_none()
        if row is None:
            problems.add("workflow_name", f"workflow not found: {name}")
            return None
        return row.id, row.name

    @staticmethod
    def _preset(session, problems: Validation, preset_id) -> tuple[int, str] | None:
        """The (id, name) of the Agent Preset with ID ``preset_id`` (None clears it)."""
        if preset_id is None:
            return None
        if isinstance(preset_id, bool) or not isinstance(preset_id, int) or preset_id < 1:
            problems.add("preset_id", "preset_id must be a positive integer")
            return None
        row = session.get(AgentPresetRow, preset_id)
        if row is None:
            problems.add("preset_id", f"preset not found: {preset_id}")
            return None
        return row.id, row.name

    @staticmethod
    def _position_problem(session, queue: QueueRow, requested, leaving: int | None = None) -> str | None:
        """Why ``requested`` is not a place in the Queue (None: it is one, or the Job goes last)."""
        if requested is None:
            return None
        count = waiting_count(session, queue, leaving)
        if not isinstance(requested, int) or isinstance(requested, bool) or requested < 0 or requested > count:
            return f"queue_position must be between 0 and {count}"
        return None

    def _move(self, session, workspace_id: int, row: JobRow, queue_number, queue_position) -> None:
        old_queue_id = row.queue_id
        old_position = row.queue_position
        if queue_number is _UNSET:
            target_queue = session.get(QueueRow, row.queue_id) if row.queue_id is not None else None
        else:
            target_queue = self._queue(session, workspace_id, queue_number)
        requested = None if queue_position is _UNSET else queue_position

        if old_queue_id is not None:
            session.execute(
                update(JobRow)
                .where(
                    JobRow.queue_id == old_queue_id,
                    JobRow.state.in_(_WAITING),
                    JobRow.queue_position > old_position,
                    JobRow.id != row.id,
                )
                .values(queue_position=JobRow.queue_position - 1)
            )
        row.queue_id = None
        row.queue_position = None
        session.flush()
        if target_queue is not None:
            row.queue_id = target_queue.id
            row.queue_position = insert_position(session, target_queue, requested)
