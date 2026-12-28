"""Job message service for the approved v1 model."""

from __future__ import annotations

import builtins
from dataclasses import asdict, dataclass

from sqlalchemy import select

from ..database import Database
from ..database.tables import JobRow, MessageRow, WorkspaceRow
from ..infra.errors import ConflictError, DomainError, NotFoundError
from .audit import record_audit
from .conversations import (
    MESSAGE_KINDS,
    ROLES,
    ConversationError,
    ConversationService,
    parse_message_payload,
    validate_message_input as _validate_conversation_message_input,
)
from .jobs import JobService

__all__ = [
    "MESSAGE_KINDS",
    "ROLES",
    "JobMessage",
    "JobMessageConflict",
    "JobMessageError",
    "JobMessageNotFound",
    "JobMessageService",
]


class JobMessageError(DomainError):
    pass


class JobMessageNotFound(NotFoundError, JobMessageError):
    pass


class JobMessageConflict(ConflictError, JobMessageError):
    pass


@dataclass(frozen=True)
class JobMessage:
    id: int
    job_number: int
    role: str
    text: str
    created_at: str
    turn_id: str | None = None
    kind: str = "text"
    content: str = ""
    payload: dict | None = None


def _job_message(row: MessageRow, job_number: int) -> JobMessage:
    return JobMessage(
        id=row.id,
        job_number=job_number,
        role=row.role,
        text=row.text,
        created_at=row.created_at,
        turn_id=row.turn_id,
        kind=row.kind,
        content=row.content,
        payload=parse_message_payload(row.payload),
    )


class JobMessageService:
    def __init__(self, database: Database):
        self.database = database
        self.jobs = JobService(database)

    @staticmethod
    def validate_message_input(*, role, text, instructions=None) -> tuple[str, builtins.list[str]]:
        try:
            return _validate_conversation_message_input(role=role, text=text, instructions=instructions)
        except ConversationError as exc:
            raise JobMessageError(str(exc)) from exc

    def add_message(
        self,
        workspace_name,
        job_number,
        *,
        role,
        text,
        instructions=None,
        turn_id: str | None = None,
        who="local",
        client="service",
    ) -> JobMessage:
        self.validate_message_input(role=role, text=text, instructions=instructions)
        with self.database.transaction() as s:
            workspace = self._workspace(s, workspace_name)
            j = self._job(s, workspace.id, job_number)
            try:
                inst_rows, main_row = ConversationService.append_message(
                    s,
                    j.conversation_id,
                    role=role,
                    text=text,
                    instructions=instructions,
                    turn_id=turn_id,
                )
            except ConversationError as exc:
                raise JobMessageError(str(exc)) from exc
            for ir in inst_rows:
                iv = _job_message(ir, j.number)
                record_audit(s, "job.message.created", who, client, asdict(iv))
            j.updated_at = main_row.created_at
            v = _job_message(main_row, j.number)
            record_audit(s, "job.message.created", who, client, asdict(v))
            return v

    def list(
        self,
        workspace_name,
        job_number,
        *,
        after_id=None,
        before_id=None,
        tail: bool = False,
        limit=200,
        role=None,
        kind=None,
        with_more: bool = False,
    ):
        with self.database.read() as s:
            workspace = self._workspace(s, workspace_name)
            j = self._job(s, workspace.id, job_number)
            try:
                ordered, has_more = ConversationService.list_rows(
                    s,
                    j.conversation_id,
                    after_id=after_id,
                    before_id=before_id,
                    tail=tail,
                    limit=limit,
                    role=role,
                    kind=kind,
                    with_more=with_more,
                )
            except ConversationError as exc:
                raise JobMessageError(str(exc)) from exc
            items = [_job_message(r, j.number) for r in ordered]
            return (items, has_more) if with_more else items

    @staticmethod
    def _workspace(s, name):
        r = s.execute(select(WorkspaceRow).where(WorkspaceRow.name == name)).scalar_one_or_none()
        if r is None:
            raise JobMessageNotFound(f"workspace not found: {name}")
        return r

    @staticmethod
    def _job(s, workspace_id, number):
        r = s.execute(
            select(JobRow).where(JobRow.workspace_id == workspace_id, JobRow.number == number)
        ).scalar_one_or_none()
        if r is None:
            raise JobMessageNotFound(f"job not found: {number}")
        return r
