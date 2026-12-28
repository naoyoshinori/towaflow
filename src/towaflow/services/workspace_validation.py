"""Workspace errors and the checks that creating and updating a Workspace share."""

from __future__ import annotations

from pathlib import Path

from ..infra.work_directory import WorkDirectoryError, require_work_directory
from ..infra.errors import ConflictError, DomainError, NotFoundError

UNSET = object()


class WorkspaceError(DomainError):
    pass


class WorkspaceNotFound(NotFoundError, WorkspaceError):
    pass


class PermissionRuleNotFound(WorkspaceNotFound):
    pass


class WorkspaceConflict(ConflictError, WorkspaceError):
    pass


def normalize_work_directory(value: str | None) -> str | None:
    """The absolute work directory, or None for a blank one; a folder that cannot be used is refused."""
    if value is None or not value.strip():
        return None
    try:
        folder = Path(value).expanduser().resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise WorkspaceError(f"invalid work directory: {exc}") from exc
    try:
        require_work_directory(folder)
    except WorkDirectoryError as exc:
        raise WorkspaceError(str(exc)) from exc
    return str(folder)
