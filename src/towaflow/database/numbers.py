"""Transactional Workspace-local number allocation for v1 resources."""

from __future__ import annotations

from typing import Literal

from sqlalchemy import update
from sqlalchemy.orm import Session

from .models import DatabaseError
from .tables import WorkspaceRow

NumberKind = Literal["chat", "task", "queue", "job"]

_COLUMNS = {
    "chat": WorkspaceRow.next_chat_number,
    "task": WorkspaceRow.next_task_number,
    "queue": WorkspaceRow.next_queue_number,
    "job": WorkspaceRow.next_job_number,
}


def allocate_workspace_number(session: Session, workspace_id: int, kind: NumberKind) -> int:
    """Reserve and return the next number in the caller's transaction.

    The counter increment and the row that consumes the returned number should be
    committed in the same transaction. A rollback therefore releases the number.
    """
    try:
        column = _COLUMNS[kind]
    except KeyError as exc:
        raise DatabaseError(f"unknown Workspace-local number kind: {kind}") from exc

    statement = (
        update(WorkspaceRow).where(WorkspaceRow.id == workspace_id).values({column: column + 1}).returning(column)
    )
    next_value = session.execute(statement).scalar_one_or_none()
    if next_value is None:
        raise DatabaseError(f"workspace not found: {workspace_id}")
    return int(next_value) - 1
