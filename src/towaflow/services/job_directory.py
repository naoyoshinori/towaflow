"""The directory a Job runs in: the Queue's work directory when it has one, else the Workspace's."""

from __future__ import annotations

from pathlib import Path

from ..database.tables import JobRow, WorkspaceRow, QueueRow


class JobDirectoryError(ValueError):
    """The directory the Job would run in cannot be determined."""


def resolve_directory_optional(workspace_directory: str | None, queue_directory: str | None) -> str | None:
    """Resolve the effective directory, returning ``None`` when neither Workspace nor Queue configures one.

    Still raises ``JobDirectoryError`` when ``queue_directory`` is relative and ``workspace_directory`` is unset."""
    if queue_directory is None or not queue_directory.strip():
        return workspace_directory or None
    path = Path(queue_directory).expanduser()
    if path.is_absolute():
        return str(path)
    if not workspace_directory:
        raise JobDirectoryError(
            f"queue work directory {queue_directory!r} is relative but the workspace work directory is not configured"
        )
    return str(Path(workspace_directory) / path)


def resolve_directory(workspace_directory: str | None, queue_directory: str | None) -> str:
    """An absolute Queue path is used as it is, a relative one is resolved against the Workspace's work directory, and
    a Queue without a path uses the Workspace's."""
    resolved = resolve_directory_optional(workspace_directory, queue_directory)
    if not resolved:
        raise JobDirectoryError("workspace work directory is not configured")
    return resolved


def job_directory(session, workspace: WorkspaceRow, job: JobRow) -> str:
    """The Job's recorded directory, or the one its Queue and Workspace give now."""
    if job.work_directory:
        return job.work_directory
    queue = session.get(QueueRow, job.queue_id) if job.queue_id is not None else None
    return resolve_directory(workspace.work_directory, queue.work_directory if queue else None)


def job_directory_optional(session, workspace: WorkspaceRow, job: JobRow) -> str | None:
    """Like ``job_directory``, returning ``None`` instead of raising when neither Workspace nor Queue sets one."""
    if job.work_directory:
        return job.work_directory
    queue = session.get(QueueRow, job.queue_id) if job.queue_id is not None else None
    return resolve_directory_optional(workspace.work_directory, queue.work_directory if queue else None)


def current_directory(session, workspace: WorkspaceRow, job: JobRow) -> str:
    """The directory the Queue and Workspace give now, whatever was recorded earlier."""
    queue = session.get(QueueRow, job.queue_id) if job.queue_id is not None else None
    return resolve_directory(workspace.work_directory, queue.work_directory if queue else None)


def current_directory_optional(session, workspace: WorkspaceRow, job: JobRow) -> str | None:
    """Like ``current_directory``, returning ``None`` when neither Workspace nor Queue configures a directory."""
    queue = session.get(QueueRow, job.queue_id) if job.queue_id is not None else None
    return resolve_directory_optional(workspace.work_directory, queue.work_directory if queue else None)
