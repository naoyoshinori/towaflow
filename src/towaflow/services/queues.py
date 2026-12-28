"""Queue domain service for the approved v1 model."""

from __future__ import annotations

from typing import TypedDict
import builtins
from .audit import record_audit
from dataclasses import asdict, dataclass
from sqlalchemy import func, select
from .agent_requests import AgentRequestService
from ..infra.versioning import ExpectedVersion, check_expected_version
from ..infra.clock import now_utc
from ..infra.validation import Validation
from .job_transitions import resolve_job_execution
from .jobs import JobService, transition_job
from ..database import Database
from ..database.numbers import allocate_workspace_number
from ..database.preload import preload
from ..database.tables import AgentPresetRow, JobRow, QueueRow, WorkflowRow, WorkspaceRow
from .system_settings import resolve_preset_reference, resolve_reference
from ..infra.errors import ConflictError, DomainError, NotFoundError

_UNSET = object()


_OCCUPYING = ("running", "verifying", "user_input_required")
_PENDING = ("queued", "on_hold") + _OCCUPYING


class QueueError(DomainError):
    pass


class QueueNotFound(NotFoundError, QueueError):
    pass


class QueueConflict(ConflictError, QueueError):
    pass


class _CheckedQueueFields(TypedDict, total=False):
    name: str
    work_directory: str | None
    preset_id: int | None
    workflow_id: int | None


def stop_queue_in_session(row: QueueRow) -> None:
    """Transition a Queue row to ``stopped`` within an active session."""
    row.state = "stopped"
    row.version = int(row.version or 1) + 1
    row.updated_at = now_utc()


@dataclass(frozen=True)
class Queue:
    id: int
    workspace_name: str
    number: int
    name: str
    state: str
    created_at: str
    updated_at: str
    version: int = 1
    work_directory: str | None = None
    preset: dict | None = None
    workflow: dict | None = None
    sort_order: int = 0


class QueueService:
    def __init__(self, database: Database):
        self.database = database

    def create(
        self,
        workspace_name,
        *,
        name,
        work_directory=None,
        preset_id=None,
        workflow_name=None,
        who="local",
        client="service",
    ):
        with self.database.transaction() as s:
            workspace = self._workspace(s, workspace_name)
            problems = Validation()
            found = self._check(
                s,
                problems,
                workspace.id,
                name=name,
                work_directory=work_directory,
                preset_id=preset_id,
                workflow_name=workflow_name,
            )
            problems.raise_if_any()  # nothing is numbered or written while a problem is known
            n = allocate_workspace_number(s, workspace.id, "queue")
            max_order = s.scalar(select(func.max(QueueRow.sort_order)).where(QueueRow.workspace_id == workspace.id))
            next_order = 0 if max_order is None else int(max_order) + 1
            now = now_utc()
            r = QueueRow(
                workspace_id=workspace.id,
                number=n,
                name=found["name"],
                sort_order=next_order,
                state="stopped",
                version=1,
                created_at=now,
                updated_at=now,
                work_directory=found.get("work_directory"),
                preset_id=found.get("preset_id"),
                workflow_id=found.get("workflow_id"),
            )
            s.add(r)
            s.flush()
            v = self._view(s, r, workspace.name)
            self._audit(s, "queue.created", who, client, asdict(v))
            return v

    def get(self, workspace_name, number):
        with self.database.read() as s:
            workspace = self._workspace(s, workspace_name)
            return self._view(s, self._queue(s, workspace.id, number), workspace.name)

    def list(self, workspace_name):
        with self.database.read() as s:
            workspace = self._workspace(s, workspace_name)
            rows = list(
                s.scalars(
                    select(QueueRow)
                    .where(QueueRow.workspace_id == workspace.id)
                    .order_by(QueueRow.sort_order.asc(), QueueRow.number.asc())
                )
            )
            preload(s, AgentPresetRow, (r.preset_id for r in rows))
            preload(s, WorkflowRow, (r.workflow_id for r in rows))
            return [self._view(s, r, workspace.name) for r in rows]

    def reorder(self, workspace_name, numbers: builtins.list[int], *, who="local", client="service"):
        with self.database.transaction() as s:
            workspace = self._workspace(s, workspace_name)
            rows = list(
                s.scalars(
                    select(QueueRow)
                    .where(QueueRow.workspace_id == workspace.id)
                    .order_by(QueueRow.sort_order.asc(), QueueRow.number.asc())
                )
            )
            by_number = {row.number: row for row in rows}
            ordered: list[QueueRow] = []
            seen: set[int] = set()
            for num in numbers:
                if num in by_number and num not in seen:
                    ordered.append(by_number[num])
                    seen.add(num)
            for row in rows:
                if row.number not in seen:
                    ordered.append(row)
            for idx, row in enumerate(ordered):
                row.sort_order = idx
            s.flush()
            self._audit(
                s,
                "queue.order.updated",
                who,
                client,
                {"workspace": workspace.name, "numbers": [r.number for r in ordered]},
            )
            preload(s, AgentPresetRow, (r.preset_id for r in ordered))
            preload(s, WorkflowRow, (r.workflow_id for r in ordered))
            return [self._view(s, r, workspace.name) for r in ordered]

    def update(
        self,
        workspace_name,
        number,
        *,
        name=_UNSET,
        work_directory=_UNSET,
        preset_id=_UNSET,
        workflow_name=_UNSET,
        expected_version: ExpectedVersion = None,
        who="local",
        client="service",
    ):
        with self.database.transaction() as s:
            workspace = self._workspace(s, workspace_name)
            r = self._queue(s, workspace.id, number)
            check_expected_version(expected_version, r.version)
            problems = Validation()
            found = self._check(
                s,
                problems,
                workspace.id,
                name=name,
                work_directory=work_directory,
                preset_id=preset_id,
                workflow_name=workflow_name,
            )
            problems.raise_if_any()
            if "name" in found:
                r.name = found["name"]
            if "work_directory" in found:
                r.work_directory = found["work_directory"]
            if "preset_id" in found:
                r.preset_id = found["preset_id"]
            if "workflow_id" in found:
                r.workflow_id = found["workflow_id"]
            r.updated_at = now_utc()
            r.version = (r.version or 1) + 1
            v = self._view(s, r, workspace.name)
            self._audit(s, "queue.updated", who, client, asdict(v))
            return v

    def start(self, workspace_name, number, *, who="local", client="service"):
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._queue(session, workspace.id, number)
            if row.state == "running":
                raise QueueConflict("queue is already running")
            workspace_running = session.execute(
                select(QueueRow.id)
                .where(
                    QueueRow.workspace_id == workspace.id,
                    QueueRow.state == "running",
                    QueueRow.id != row.id,
                )
                .limit(1)
            ).first()
            other_active = session.execute(
                select(JobRow.id)
                .join(QueueRow, JobRow.queue_id == QueueRow.id)
                .where(
                    QueueRow.workspace_id == workspace.id,
                    QueueRow.id != row.id,
                    JobRow.state.in_(_OCCUPYING),
                )
                .limit(1)
            ).first()
            if workspace_running is not None or other_active is not None:
                raise QueueConflict("another queue is already running for this workspace")
            if session.execute(
                select(JobRow.id).where(JobRow.queue_id == row.id, JobRow.state == "user_input_required").limit(1)
            ).first():
                raise QueueConflict("a job is waiting for a person; answer its request or cancel the queue")
            if session.execute(
                select(JobRow.id).where(JobRow.queue_id == row.id, JobRow.state.in_(("running", "verifying"))).limit(1)
            ).first():
                raise QueueConflict("queue already has a running job")
            first_job = session.execute(
                select(JobRow)
                .where(
                    JobRow.queue_id == row.id,
                    JobRow.state == "queued",
                )
                .order_by(JobRow.queue_position, JobRow.id)
                .limit(1)
            ).scalar_one_or_none()
            if first_job is None:
                raise QueueConflict("queue has no queued jobs")
            _, _, preflight_error = resolve_job_execution(session, row, first_job)
            if preflight_error is not None:
                raise QueueConflict(preflight_error)
            row.state = "running"
            row.version = int(row.version or 1) + 1
            row.updated_at = now_utc()
            value = self._view(session, row, workspace.name)
            self._audit(session, "queue.started", who, client, asdict(value))
            return value

    def stop(self, workspace_name, number, *, who="local", client="service"):
        """Stop a running Queue."""
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._queue(session, workspace.id, number)
            if row.state != "running":
                raise QueueConflict("queue is not running")
            stop_queue_in_session(row)
            value = self._view(session, row, workspace.name)
            self._audit(session, "queue.stopped", who, client, asdict(value))
            return value

    def cancel(self, workspace_name, number, *, who="local", client="service"):
        """Cancel the Job occupying the Queue's slot and leave the Queue stopped. Without such a Job, change nothing.

        Returns the Queue and the number of the cancelled Job (None when there was nothing to cancel)."""
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._queue(session, workspace.id, number)
            job = session.execute(
                select(JobRow).where(JobRow.queue_id == row.id, JobRow.state.in_(_OCCUPYING)).limit(1)
            ).scalar_one_or_none()
            if job is None:
                return self._view(session, row, workspace.name), None
            in_verifying = job.state == "verifying"
            transition_job(
                session,
                job,
                expected=_OCCUPYING,
                to="cancelled",
                exec_result=job.exec_result if in_verifying else ("cancelled" if job.started_at is not None else None),
                workflow_result="cancelled" if in_verifying else job.workflow_result,
                who=who,
                client=client,
            )
            stop_queue_in_session(row)
            AgentRequestService.cancel_open_in(session, job.conversation_id)  # not left to the worker's last step
            JobService.requeue_copy(session, job, who=who, client=client)
            value = self._view(session, row, workspace.name)
            self._audit(session, "queue.cancelled", who, client, {**asdict(value), "job_number": job.number})
            return value, job.number

    def delete(
        self, workspace_name, number, *, expected_version: ExpectedVersion = None, who="local", client="service"
    ):
        with self.database.transaction() as s:
            workspace = self._workspace(s, workspace_name)
            r = self._queue(s, workspace.id, number)
            check_expected_version(expected_version, r.version)
            queue_count = s.scalar(select(func.count(QueueRow.id)).where(QueueRow.workspace_id == workspace.id)) or 0
            if queue_count <= 1:
                raise QueueConflict("the last queue cannot be deleted")
            if r.state == "running":
                raise QueueConflict("running queues cannot be deleted")
            if s.execute(select(JobRow.id).where(JobRow.queue_id == r.id, JobRow.state.in_(_PENDING)).limit(1)).first():
                raise QueueConflict("queue contains queued or active jobs")
            detail = {"workspace_name": workspace.name, "number": r.number}
            s.delete(r)
            self._audit(s, "queue.deleted", who, client, detail)

    @staticmethod
    def _check(
        s,
        problems,
        workspace_id,
        *,
        name: object = _UNSET,
        work_directory: object = _UNSET,
        preset_id: object = _UNSET,
        workflow_name: object = _UNSET,
    ) -> _CheckedQueueFields:
        """Check each field that was given, collecting every problem; the values that passed come back by column.
        A relative work directory is used as it is: it is resolved against the Workspace when a Job runs."""
        found: _CheckedQueueFields = {}
        if name is not _UNSET:
            if isinstance(name, str) and name.strip():
                found["name"] = name.strip()
            else:
                problems.add("name", "name must not be empty")
        if work_directory is not _UNSET:
            value = None if work_directory is None or not str(work_directory).strip() else str(work_directory).strip()
            if value is not None and "\x00" in value:
                problems.add("work_directory", "work directory must not contain NUL")
            found["work_directory"] = value
        if preset_id is not _UNSET:
            found["preset_id"] = None
            if preset_id is not None:
                if isinstance(preset_id, bool) or not isinstance(preset_id, int) or preset_id < 1:
                    problems.add("preset_id", "preset_id must be a positive integer")
                else:
                    preset = s.get(AgentPresetRow, preset_id)
                    if preset is None:
                        problems.add("preset_id", f"preset not found: {preset_id}")
                    else:
                        found["preset_id"] = preset.id
        if workflow_name is not _UNSET:
            found["workflow_id"] = None
            if workflow_name is not None:
                wf = s.execute(
                    select(WorkflowRow).where(
                        WorkflowRow.workspace_id == workspace_id, WorkflowRow.name == workflow_name
                    )
                ).scalar_one_or_none()
                if wf is None:
                    problems.add("workflow_name", f"workflow not found: {workflow_name}")
                else:
                    found["workflow_id"] = wf.id
        return found

    @staticmethod
    def _workspace(s, name):
        r = s.execute(select(WorkspaceRow).where(WorkspaceRow.name == name)).scalar_one_or_none()
        if r is None:
            raise QueueNotFound(f"workspace not found: {name}")
        return r

    @staticmethod
    def _queue(s, workspace_id, n):
        r = s.execute(
            select(QueueRow).where(QueueRow.workspace_id == workspace_id, QueueRow.number == n)
        ).scalar_one_or_none()
        if r is None:
            raise QueueNotFound(f"queue not found: {n}")
        return r

    @staticmethod
    def _view(s, r, workspace_name):
        preset = resolve_preset_reference(s, r.preset_id, None)
        workflow = resolve_reference(s, WorkflowRow, r.workflow_id, None)
        return Queue(
            r.id,
            workspace_name,
            r.number,
            r.name,
            r.state,
            r.created_at,
            r.updated_at,
            r.version,
            r.work_directory,
            preset,
            workflow,
            int(r.sort_order or 0),
        )

    @staticmethod
    def _audit(s, kind, who, client, detail):
        record_audit(s, kind, who, client, detail)
