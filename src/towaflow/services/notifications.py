"""Persistent notifications: indexed store and reconciliation helpers.

A notification says that something needs attention until it is dismissed or its cause is resolved. Each row stores
normalized ``workspace_id``, ``source_type``, ``source_id``, deterministic ``dedupe_key``, and optional ``source_meta``
JSON.
"""

from __future__ import annotations

from sqlalchemy.engine import CursorResult
from typing import Any, cast
from datetime import timedelta
import json

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..infra import access
from ..infra.clock import format_utc, now_utc, utc_now
from ..database import Database
from ..database.preload import preload
from ..database.tables import AgentRequestRow, ChatRow, JobRow, NotificationRow, QueueRow, WorkspaceRow
from ..infra.redaction import redact_value

JOB_FAILED = "job_failed"
JOB_COMPLETED = "job_completed"
JOB_CANCELLED = "job_cancelled"
JOB_USER_INPUT_REQUIRED = "job_user_input_required"
CHAT_USER_INPUT_REQUIRED = "chat_user_input_required"
CONFIGURATION_ISSUE = "configuration_issue"
SEVERITY = {
    JOB_FAILED: "error",
    JOB_COMPLETED: "info",
    JOB_CANCELLED: "info",
    JOB_USER_INPUT_REQUIRED: "action",
    CHAT_USER_INPUT_REQUIRED: "action",
    CONFIGURATION_ISSUE: "warning",
}
DISMISS_POLICY = {
    JOB_FAILED: "user",
    JOB_COMPLETED: "user",
    JOB_CANCELLED: "user",
    JOB_USER_INPUT_REQUIRED: "system",
    CHAT_USER_INPUT_REQUIRED: "system",
    CONFIGURATION_ISSUE: "system",
}
JOB_EVENTS = {"failed": JOB_FAILED, "completed": JOB_COMPLETED, "cancelled": JOB_CANCELLED}
JOB_WAITS = {"user_input_required": JOB_USER_INPUT_REQUIRED}


class NotificationError(ValueError):
    pass


class NotificationNotFound(NotificationError):
    pass


class NotificationConflict(NotificationError):
    pass


class NotificationForbidden(NotificationError):
    pass


def dedupe_key_for(kind: str, source: dict) -> str:
    """Deterministic deduplication key for a notification kind and source dictionary."""
    source_type = source.get("type")
    if source_type == "job":
        return f"job:{source['id']}:{kind}"
    if source_type == "chat":
        return f"chat:{source['id']}:{kind}"
    if source_type == "queue":
        return f"queue:{source['id']}:issue:{source['issue']}"
    if source_type == "workspace":
        return f"workspace:{source['id']}:issue:{source['issue']}"
    if source_type == "system":
        return f"system:issue:{source['issue']}"
    raise NotificationError(f"unsupported notification source: {source!r}")


def _extract_fields(
    session: Session, kind: str, source: dict, workspace_id: int | None = None
) -> tuple[int | None, str, int | None, str, str | None]:
    clean = redact_value(source)
    source_type = clean.get("type")
    key = dedupe_key_for(kind, clean)
    if source_type == "job":
        job_id = int(clean["id"])
        if workspace_id is None:
            job = session.get(JobRow, job_id)
            workspace_id = job.workspace_id if job is not None else None
        return workspace_id, "job", job_id, key, None
    if source_type == "chat":
        chat_id = int(clean["id"])
        if workspace_id is None:
            chat = session.get(ChatRow, chat_id)
            workspace_id = chat.workspace_id if chat is not None else None
        return workspace_id, "chat", chat_id, key, None
    if source_type == "queue":
        queue_id = int(clean["id"])
        if workspace_id is None:
            queue = session.get(QueueRow, queue_id)
            workspace_id = queue.workspace_id if queue is not None else None
        meta = json.dumps({"issue": clean["issue"]}, sort_keys=True, separators=(",", ":"))
        return workspace_id, "queue", queue_id, key, meta
    if source_type == "workspace":
        ws_id = int(clean["id"])
        meta = json.dumps({"issue": clean["issue"]}, sort_keys=True, separators=(",", ":"))
        return ws_id, "workspace", ws_id, key, meta
    if source_type == "system":
        meta = json.dumps({"issue": clean["issue"]}, sort_keys=True, separators=(",", ":"))
        return None, "system", None, key, meta
    raise NotificationError(f"unsupported notification source: {source!r}")


def add(session: Session, kind: str, source: dict, *, workspace_id: int | None = None) -> NotificationRow:
    """Insert an active notification in the caller's transaction (it commits or rolls back with the caller)."""
    if kind not in SEVERITY:
        raise NotificationError(f"unknown notification kind: {kind}")
    ws_id, source_type, source_id, key, meta = _extract_fields(session, kind, source, workspace_id=workspace_id)
    row = NotificationRow(
        kind=kind,
        severity=SEVERITY[kind],
        workspace_id=ws_id,
        source_type=source_type,
        source_id=source_id,
        dedupe_key=key,
        source_meta=meta,
        created_at=now_utc(),
    )
    session.add(row)
    return row


def exists_for_job(session: Session, job_id: int, kind: str = JOB_FAILED) -> bool:
    """Guard against a second event notification of a kind for the same Job (active or dismissed)."""
    key = dedupe_key_for(kind, {"type": "job", "id": job_id})
    query = select(NotificationRow.id).where(NotificationRow.dedupe_key == key)
    return session.scalar(query.limit(1)) is not None


def active_for(session: Session, kind: str, source: dict) -> list[NotificationRow]:
    key = dedupe_key_for(kind, source)
    query = select(NotificationRow).where(
        NotificationRow.dedupe_key == key,
        NotificationRow.dismissed_at.is_(None),
    )
    return list(session.scalars(query))


def sync_job(session: Session, job: JobRow, entered: set[str]) -> None:
    """Bring a Job's notifications in line with a change of its state, in the caller's transaction."""
    source = {"type": "job", "id": job.id}
    for state, kind in JOB_EVENTS.items():
        if state in entered and not exists_for_job(session, job.id, kind):
            add(session, kind, source, workspace_id=job.workspace_id)
    for state, kind in JOB_WAITS.items():
        active = active_for(session, kind, source)
        if job.state == state:
            if not active:
                add(session, kind, source, workspace_id=job.workspace_id)
        else:
            for row in active:
                row.dismissed_at = now_utc()


def sync_chat_waiting(session: Session, conversation_id: int) -> None:
    """Keep a Chat's `chat_user_input_required` notification in sync with its open Agent requests."""
    chat = session.scalar(select(ChatRow).where(ChatRow.conversation_id == conversation_id))
    if chat is None:
        return
    source = {"type": "chat", "id": chat.id}
    has_open = (
        session.scalar(
            select(AgentRequestRow.id)
            .where(
                AgentRequestRow.conversation_id == conversation_id,
                AgentRequestRow.state.in_(("pending", "delivering", "delivery_failed")),
            )
            .limit(1)
        )
        is not None
    )
    active = active_for(session, CHAT_USER_INPUT_REQUIRED, source)
    if has_open:
        if not active:
            add(session, CHAT_USER_INPUT_REQUIRED, source, workspace_id=chat.workspace_id)
    else:
        for row in active:
            row.dismissed_at = now_utc()


DEFAULT_ACTIVE_LIMIT = 500


def active_rows(session: Session, *, limit: int | None = DEFAULT_ACTIVE_LIMIT) -> list[NotificationRow]:
    """Active notifications, newest first (bounded by ``limit`` when set)."""
    query = (
        select(NotificationRow)
        .where(NotificationRow.dismissed_at.is_(None))
        .order_by(NotificationRow.created_at.desc(), NotificationRow.id.desc())
    )
    if limit is not None:
        query = query.limit(limit)
    return list(session.scalars(query))


SYSTEM_SOURCES = {"no_active_workspace": "admin", "no_agent_registered": "admin"}
Requirement = tuple[str, "int | None"]


def _parse_meta(row: NotificationRow) -> dict:
    if not row.source_meta:
        return {}
    try:
        loaded = json.loads(row.source_meta)
        return loaded if isinstance(loaded, dict) else {}
    except (TypeError, ValueError):
        return {}


def preload_sources(session: Session, rows: list[NotificationRow]) -> None:
    """Load what `resolve` looks up for these notifications: one query per table."""
    job_ids = [r.source_id for r in rows if r.source_type == "job" and r.source_id is not None]
    chat_ids = [r.source_id for r in rows if r.source_type == "chat" and r.source_id is not None]
    queue_ids = [r.source_id for r in rows if r.source_type == "queue" and r.source_id is not None]
    preload(session, JobRow, job_ids)
    preload(session, ChatRow, chat_ids)
    preload(session, QueueRow, queue_ids)
    jobs = [j for jid in job_ids if (j := session.get(JobRow, jid)) is not None]
    chats = [c for cid in chat_ids if (c := session.get(ChatRow, cid)) is not None]
    queues = [q for qid in queue_ids if (q := session.get(QueueRow, qid)) is not None]
    preload(session, QueueRow, (j.queue_id for j in jobs if j.state not in ("completed", "failed", "cancelled")))
    preload(
        session,
        WorkspaceRow,
        [j.workspace_id for j in jobs]
        + [c.workspace_id for c in chats]
        + [q.workspace_id for q in queues]
        + [r.source_id for r in rows if r.source_type == "workspace" and r.source_id is not None],
    )


def resolve(session: Session, row: NotificationRow) -> tuple[dict, Requirement] | None:
    """The public source (names and numbers, no internal ids) and the read requirement of a stored notification, or
    None when its source is malformed, unknown to this version, or no longer exists."""
    meta = _parse_meta(row)
    if row.source_type == "chat" and row.source_id is not None:
        chat = session.get(ChatRow, row.source_id)
        workspace = None if chat is None else session.get(WorkspaceRow, chat.workspace_id)
        if chat is None or workspace is None:
            return None
        return {"type": "chat", "workspace_name": workspace.name, "chat_number": chat.number}, ("viewer", workspace.id)
    if row.source_type == "job" and row.source_id is not None:
        job = session.get(JobRow, row.source_id)
        workspace = None if job is None else session.get(WorkspaceRow, job.workspace_id)
        if job is None or workspace is None:
            return None
        public = {"type": "job", "workspace_name": workspace.name, "job_number": job.number}
        queue = (
            None
            if job.queue_id is None or job.state in ("completed", "failed", "cancelled")
            else session.get(QueueRow, job.queue_id)
        )
        if queue is not None:
            public["queue_number"] = queue.number
        return public, ("viewer", workspace.id)
    if row.source_type == "queue" and row.source_id is not None:
        queue = session.get(QueueRow, row.source_id)
        workspace = None if queue is None else session.get(WorkspaceRow, queue.workspace_id)
        if queue is None or workspace is None:
            return None
        issue = meta.get("issue")
        if not isinstance(issue, str):
            return None
        return {
            "type": "queue",
            "workspace_name": workspace.name,
            "queue_number": queue.number,
            "issue": issue,
        }, ("viewer", workspace.id)
    if row.source_type == "workspace" and row.source_id is not None:
        issue = meta.get("issue")
        if not isinstance(issue, str):
            return None
        workspace = session.get(WorkspaceRow, row.source_id)
        if workspace is None:
            return None
        return {"type": "workspace", "workspace_name": workspace.name, "issue": issue}, ("viewer", workspace.id)
    if row.source_type == "system":
        issue = meta.get("issue")
        if not isinstance(issue, str) or issue not in SYSTEM_SOURCES:
            return None
        return {"type": "system", "issue": issue}, (SYSTEM_SOURCES[issue], None)
    return None


def allowed(principal, requirement: Requirement) -> bool:
    """Whether ``principal`` may read a source with this requirement."""
    need, workspace_id = requirement
    return access.permits(principal, need, workspace_id)


def may_dismiss(principal, requirement: Requirement) -> bool:
    """Whether ``principal`` may end a notification it can read: ``user`` in its Workspace, or ``admin`` for System."""
    need, workspace_id = requirement
    return access.permits(principal, "user" if workspace_id is not None else need, workspace_id)


class NotificationService:
    def __init__(self, database: Database):
        self.database = database

    def list(self, principal) -> tuple[list[dict], int]:
        """The active notifications ``principal`` may read, newest first, and how many there are."""
        with self.database.read() as session:
            items = []
            rows = active_rows(session)
            preload_sources(session, rows)
            for row in rows:
                found = resolve(session, row)
                if found is not None and allowed(principal, found[1]):
                    items.append(
                        {
                            "id": row.id,
                            "kind": row.kind,
                            "severity": row.severity,
                            "dismiss_policy": DISMISS_POLICY[row.kind],
                            "source": found[0],
                            "created_at": row.created_at,
                        }
                    )
            return items, len(items)

    def dismiss(self, principal, notification_id: int) -> None:
        with self.database.transaction() as session:
            row = session.get(NotificationRow, notification_id)
            found = None if row is None else resolve(session, row)
            if row is None or found is None or not allowed(principal, found[1]):
                raise NotificationNotFound("notification not found")
            if not may_dismiss(principal, found[1]):
                raise NotificationForbidden("dismissing a notification needs work in its Workspace")
            policy = DISMISS_POLICY.get(row.kind)
            if policy == "system":
                raise NotificationConflict("this notification is resolved by the backend and cannot be dismissed")
            if row.dismissed_at is None:
                row.dismissed_at = now_utc()


DISMISSED_RETENTION_DAYS = 30


def prune_dismissed(database: Database, *, keep_days: int = DISMISSED_RETENTION_DAYS) -> int:
    """Remove dismissed notification rows older than `keep_days` to keep the table bounded over long runs."""
    cutoff = format_utc(utc_now() - timedelta(days=max(0, keep_days)))
    with database.transaction() as session:
        result = session.execute(
            delete(NotificationRow).where(
                NotificationRow.dismissed_at.is_not(None),
                NotificationRow.dismissed_at < cutoff,
            )
        )
        return int(cast(CursorResult[Any], result).rowcount or 0)
