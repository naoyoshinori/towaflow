"""Task domain service for the approved v1 model."""

from __future__ import annotations

from .audit import record_audit

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Literal, get_args

from sqlalchemy import func, select
from sqlalchemy.orm import defer

from ..infra.clock import now_utc
from ..infra.errors import ConflictError, DomainError, NotFoundError
from ..infra.versioning import ExpectedVersion, check_expected_version
from ..database import Database
from .job_transitions import compact_queue_positions
from ..database.numbers import allocate_workspace_number
from ..database.preload import preload
from ..infra.paging import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, Page, choices
from .query_helpers import contains, ordering, paginate
from ..infra.text_limits import text_length_error
from ..infra.validation import Validation
from ..database.tables import (
    ChatRow,
    JobRow,
    QueueRow,
    TaskRevisionRow,
    TaskRow,
    WorkspaceRow,
)

_UNSET = object()


_UNFINISHED = ("queued", "on_hold", "running", "verifying", "user_input_required")


class TaskError(DomainError):
    pass


class TaskNotFound(NotFoundError, TaskError):
    pass


class TaskConflict(ConflictError, TaskError):
    pass


@dataclass(frozen=True)
class Task:
    id: int
    workspace_name: str
    chat_number: int | None
    number: int
    title: str
    content: str
    status: str
    archived: bool
    version: int
    created_at: str
    updated_at: str
    pinned_at: str | None
    latest_job: dict | None = None


def _text(value: str, field: str, *, allow_empty: bool = False) -> str:
    value = value.strip() if field != "content" else value
    if not allow_empty and not value:
        raise TaskError(f"{field} must not be empty")
    return value


_NOT_STARTED = ("queued", "on_hold")  # the Job states before a Job starts
_ACTIVE = ("running", "verifying", "user_input_required")
TaskStatus = Literal["todo", "in_progress", "done"]
TASK_STATUSES: tuple[TaskStatus, ...] = get_args(TaskStatus)
# sort name: (column, tie-break column, default direction); "default" (pinned first, then recent) is built in `list`
_TASK_ORDER = {
    "number": (TaskRow.number, TaskRow.number, "desc"),
    "title": (func.lower(TaskRow.title), TaskRow.number, "asc"),
    "status": (TaskRow.status, TaskRow.number, "asc"),
    "updated_at": (TaskRow.updated_at, TaskRow.number, "desc"),
    "created_at": (TaskRow.created_at, TaskRow.number, "desc"),
}
TASK_SORTS = ("default", *_TASK_ORDER)


class TaskService:
    def __init__(self, database: Database):
        self.database = database

    def create(
        self,
        workspace_name: str,
        *,
        title: str,
        content: str = "",
        status: str = "todo",
        chat_number: int | None = None,
        who: str = "local",
        client: str = "service",
    ) -> Task:
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            return self.create_in(
                session,
                workspace,
                title=title,
                content=content,
                status=status,
                chat_number=chat_number,
                who=who,
                client=client,
            )

    def create_in(
        self,
        session,
        workspace,
        *,
        title: str,
        content: str = "",
        status: str = "todo",
        chat_number: int | None = None,
        who: str = "local",
        client: str = "service",
    ) -> Task:
        """`create` in the caller's transaction, for a caller that checked something in it first (a Chat)."""
        problems = Validation()
        found = self._check(
            session,
            problems,
            workspace.id,
            title=title,
            content=content,
            status=status,
            chat_number=chat_number,
        )
        problems.raise_if_any()  # nothing is numbered or written while a problem is known
        number = allocate_workspace_number(session, workspace.id, "task")
        now = now_utc()
        row = TaskRow(
            workspace_id=workspace.id,
            chat_id=found["chat_id"],
            number=number,
            title=found["title"],
            content=found["content"],
            status=found["status"],
            archived=0,
            version=1,
            created_at=now,
            updated_at=now,
            pinned_at=None,
        )
        session.add(row)
        session.flush()
        value = self._view(session, row, workspace.name)
        self._audit(session, "task.created", who, client, value)
        return value

    def get(self, workspace_name: str, number: int) -> Task:
        with self.database.read() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._task(session, workspace.id, number)
            return self._view(session, row, workspace.name)

    def list(
        self,
        workspace_name: str,
        *,
        status: str | Sequence[str] | None = None,
        chat_number: int | None = None,
        archive: str = "active",
        pinned: bool | None = None,
        q: str | None = None,
        sort: str = "default",
        order: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Page:
        if archive not in {"active", "archived", "all"}:
            raise TaskError("archive must be active, archived, or all")
        if page < 1:
            raise TaskError("page must be at least 1")
        if page_size < 1 or page_size > MAX_PAGE_SIZE:
            raise TaskError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        if sort not in TASK_SORTS:
            raise TaskError(f"sort must be one of: {', '.join(TASK_SORTS)}")
        if order not in (None, "asc", "desc"):
            raise TaskError("order must be asc or desc")
        statuses = choices(status, TASK_STATUSES, "status", TaskError)
        with self.database.read() as session:
            workspace = self._workspace(session, workspace_name)
            query = select(TaskRow).options(defer(TaskRow.content)).where(TaskRow.workspace_id == workspace.id)
            if statuses is not None:
                query = query.where(TaskRow.status.in_(statuses))
            if chat_number is not None:
                query = query.where(TaskRow.chat_id == self._chat_id(session, workspace.id, chat_number))
            if archive != "all":
                query = query.where(TaskRow.archived == (1 if archive == "archived" else 0))
            if pinned is not None:
                query = query.where(TaskRow.pinned_at.is_not(None) if pinned else TaskRow.pinned_at.is_(None))
            search = contains(q, TaskRow.title, TaskRow.content)
            if search is not None:
                query = query.where(search)
            if sort == "default":
                # pinned items first, both groups sorted by updated_at
                pick = (lambda c: c.asc()) if order == "asc" else (lambda c: c.desc())
                query = query.order_by(
                    TaskRow.pinned_at.is_(None),
                    pick(TaskRow.updated_at),
                    pick(TaskRow.number),
                )
            else:
                query = query.order_by(TaskRow.pinned_at.is_(None), *ordering(sort, order, _TASK_ORDER))
            result = paginate(session, query, page, page_size)
            latest = self._preload(session, result.items)
            return Page(
                [self._view(session, row, workspace.name, latest, include_content=False) for row in result.items],
                result.total,
            )

    def update(
        self,
        workspace_name: str,
        number: int,
        *,
        title=_UNSET,
        content=_UNSET,
        status=_UNSET,
        archived=_UNSET,
        pinned=_UNSET,
        expected_version: ExpectedVersion = None,
        who: str = "local",
        client: str = "service",
    ) -> Task:
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._task(session, workspace.id, number)
            check_expected_version(expected_version, row.version)
            problems = Validation()
            found = self._check(
                session,
                problems,
                workspace.id,
                title=title,
                content=content,
                status=status,
            )
            if archived is not _UNSET and not isinstance(archived, bool):
                raise TaskError("archived must be a boolean")
            if pinned is not _UNSET and not isinstance(pinned, bool):
                raise TaskError("pinned must be a boolean")
            problems.raise_if_any()
            if archived is True and self._has_active_job(session, row.id):
                raise TaskConflict("task has a queued or active job")  # a state conflict, not a field problem
            if any(
                column in found and found[column] != getattr(row, column) for column in ("title", "content", "status")
            ):
                session.add(
                    TaskRevisionRow(
                        task_id=row.id,
                        version=row.version or 1,
                        title=row.title,
                        content=row.content,
                        status=row.status,
                        created_at=now_utc(),
                        created_by=who,
                    )
                )
            for column in ("title", "content", "status"):
                if column in found:
                    setattr(row, column, found[column])
            if archived is not _UNSET:
                row.archived = int(bool(archived))
            if pinned is not _UNSET:
                if pinned and row.pinned_at is None:
                    row.pinned_at = now_utc()
                elif not pinned:
                    row.pinned_at = None
            if any(value is not _UNSET for value in (title, content, status, archived)):
                row.updated_at = now_utc()  # pinning alone does not count as an update
            row.version = (row.version or 1) + 1
            value = self._view(session, row, workspace.name)
            self._audit(session, "task.updated", who, client, value)
            return value

    def delete(
        self,
        workspace_name: str,
        number: int,
        *,
        expected_version: ExpectedVersion = None,
        who: str = "local",
        client: str = "service",
    ) -> None:
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._task(session, workspace.id, number)
            check_expected_version(expected_version, row.version)
            jobs = session.execute(select(JobRow).where(JobRow.task_id == row.id)).scalars().all()
            if any(job.state in _ACTIVE for job in jobs):
                raise TaskConflict("task has a running job")
            removed = [job for job in jobs if job.state in _NOT_STARTED]
            kept = [job for job in jobs if job.state not in _NOT_STARTED]
            affected_queues = {job.queue_id for job in removed if job.queue_id is not None}
            for job in removed:  # a Job that never started has nothing to keep and goes with its Task
                session.delete(job)
            for job in kept:  # a finished Job stays in Run History with the Task content it started with
                job.task_id = None
            session.flush()
            for queue_id in affected_queues:
                compact_queue_positions(session, queue_id)
            detail = {
                "workspace_name": workspace.name,
                "number": row.number,
                "removed_jobs": sorted(j.number for j in removed),
                "kept_jobs": sorted(j.number for j in kept),
            }
            session.delete(row)
            self._audit_detail(session, "task.deleted", who, client, detail)

    @staticmethod
    def _workspace(session, name: str) -> WorkspaceRow:
        row = session.execute(select(WorkspaceRow).where(WorkspaceRow.name == name)).scalar_one_or_none()
        if row is None:
            raise TaskNotFound(f"workspace not found: {name}")
        return row

    @staticmethod
    def _task(session, workspace_id: int, number: int) -> TaskRow:
        row = session.execute(
            select(TaskRow).where(TaskRow.workspace_id == workspace_id, TaskRow.number == number)
        ).scalar_one_or_none()
        if row is None:
            raise TaskNotFound(f"task not found: {number}")
        return row

    @staticmethod
    def _check(
        session,
        problems: Validation,
        workspace_id: int,
        *,
        title=_UNSET,
        content=_UNSET,
        status=_UNSET,
        chat_number=_UNSET,
    ) -> dict:
        """Check every field that was given, collecting each problem; the values that passed come back by column."""
        found: dict = {}
        if title is not _UNSET:
            if isinstance(title, str) and title.strip():
                found["title"] = title.strip()
            else:
                problems.add("title", "title must not be empty")
        if content is not _UNSET:
            if isinstance(content, str):
                length_error = text_length_error(content, "content")
                if length_error is not None:
                    problems.add("content", length_error)
                else:
                    found["content"] = content
            else:
                problems.add("content", "content must be a string")
        if status is not _UNSET:
            if status in TASK_STATUSES:
                found["status"] = status
            else:
                problems.add("status", f"status must be one of: {', '.join(TASK_STATUSES)}")
        if chat_number is not _UNSET:
            found["chat_id"] = None
            if chat_number is not None:
                chat = session.execute(
                    select(ChatRow.id).where(ChatRow.workspace_id == workspace_id, ChatRow.number == chat_number)
                ).scalar_one_or_none()
                if chat is None:
                    problems.add("chat_number", f"source chat not found: {chat_number}")
                found["chat_id"] = chat
        return found

    @staticmethod
    def _chat_id(session, workspace_id: int, number: int | None) -> int | None:
        if number is None:
            return None
        row = session.execute(
            select(ChatRow).where(ChatRow.workspace_id == workspace_id, ChatRow.number == number)
        ).scalar_one_or_none()
        if row is None:
            raise TaskError(f"source chat not found: {number}")
        return row.id

    @staticmethod
    def _has_active_job(session, task_id: int) -> bool:
        return (
            session.execute(
                select(JobRow.id).where(JobRow.task_id == task_id, JobRow.state.in_(_UNFINISHED)).limit(1)
            ).first()
            is not None
        )

    @staticmethod
    def _preload(session, rows) -> dict[int, JobRow]:
        """What the views of a page of Tasks look up, in a few queries: the Chats, each Task's
        latest Job (the highest number) and the Queues of the Jobs that have not finished."""
        preload(session, ChatRow, (r.chat_id for r in rows))
        ids = [r.id for r in rows]
        latest: dict[int, JobRow] = {}
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            newest = (
                select(JobRow.task_id, func.max(JobRow.number).label("number"))
                .where(JobRow.task_id.in_(chunk))
                .group_by(JobRow.task_id)
                .subquery()
            )
            for job in session.scalars(
                select(JobRow).join(newest, (JobRow.task_id == newest.c.task_id) & (JobRow.number == newest.c.number))
            ):
                latest[job.task_id] = job
        preload(session, QueueRow, (j.queue_id for j in latest.values() if j.state in _UNFINISHED))
        return latest

    @staticmethod
    def _view(
        session, row: TaskRow, workspace_name: str, latest: dict | None = None, *, include_content: bool = True
    ) -> Task:
        chat_number = session.get(ChatRow, row.chat_id).number if row.chat_id is not None else None
        return Task(
            row.id,
            workspace_name,
            chat_number,
            row.number,
            row.title,
            row.content if include_content else "",
            row.status,
            bool(row.archived),
            row.version,
            row.created_at,
            row.updated_at,
            row.pinned_at,
            TaskService._latest_job(session, row.id, latest),
        )

    @staticmethod
    def _latest_job(session, task_id: int, latest: dict | None = None) -> dict | None:
        if latest is not None:  # a page of Tasks: found for all of them at once
            job = latest.get(task_id)
        else:
            job = session.scalars(
                select(JobRow).where(JobRow.task_id == task_id).order_by(JobRow.number.desc()).limit(1)
            ).first()
        if job is None:
            return None
        unfinished = job.state in _UNFINISHED
        queue = session.get(QueueRow, job.queue_id) if unfinished and job.queue_id is not None else None
        return {
            "number": job.number,
            "state": job.state,
            "queue_number": queue.number if queue else None,
            "queue_name": queue.name if queue else None,
            "queue_position": job.queue_position if queue and job.state in ("queued", "on_hold") else None,
        }

    @classmethod
    def _audit(cls, session, kind: str, who: str, client: str, value: Task) -> None:
        detail = asdict(value)
        detail.pop("latest_job")  # derived from Jobs, not part of the Task record
        cls._audit_detail(session, kind, who, client, detail)

    @staticmethod
    def _audit_detail(session, kind: str, who: str, client: str, detail: dict) -> None:
        record_audit(session, kind, who, client, detail)
