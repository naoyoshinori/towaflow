"""Workspace-managed file uploads stored under ``{work_directory}/.towaflow/files/``.

See ``docs/design/validation.md``.
"""

from __future__ import annotations

from ..infra.safe_io import open_nofollow

from .audit import record_audit

import errno
import os
import stat
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, UTC
from pathlib import Path

from ..infra.errors import DomainError
from ..infra.text_limits import MAX_UPLOAD_FILE_BYTES
from ..infra.work_directory import WorkDirectoryError, require_work_directory
from .workspaces import WorkspaceService
import contextlib

WORKSPACE_FILES_SUBDIR = Path(".towaflow") / "files"
WORKSPACE_FILES_REL_PREFIX = ".towaflow/files"
_MAX_COLLISION_ATTEMPTS = 10_000


class WorkspaceFileError(DomainError):
    """Invalid upload filename, storage directory problem, or OS filesystem save failure (HTTP 400)."""


class WorkspaceFileTooLarge(DomainError):
    """Uploaded file exceeds the 50 MiB per-file limit (HTTP 413)."""


@dataclass(frozen=True)
class WorkspaceFile:
    filename: str
    relative_path: str
    size_bytes: int
    created_at: str


def sanitize_upload_filename(raw_name: str) -> str:
    """Extract a single filename component, stripping any client-side POSIX or Windows directory path.

    Does not impose an OS-specific forbidden-character list; the server OS and filesystem decide
    whether the name can be stored.
    """
    if not isinstance(raw_name, str):
        raise WorkspaceFileError("filename is required")
    if "\x00" in raw_name:
        raise WorkspaceFileError("filename must not contain null bytes")
    # Strip both POSIX '/' and Windows '\' directory prefixes without rewriting other characters.
    normalized = raw_name.replace("\\", "/")
    name = normalized.rsplit("/", 1)[-1]
    if not name or name in {".", ".."}:
        raise WorkspaceFileError("filename is required")
    return name


def split_filename_for_collision(filename: str) -> tuple[str, str]:
    """Split ``filename`` at the final dot boundary for Explorer-style collision suffixes.

    Examples:
    - ``report.pdf`` -> ``("report", ".pdf")``
    - ``report.tar.gz`` -> ``("report.tar", ".gz")``
    - ``README`` -> ``("README", "")``
    - ``.env`` -> ``(".env", "")``
    - ``report.`` -> ``("report.", "")``
    """
    dot = filename.rfind(".")
    if dot <= 0 or dot == len(filename) - 1:
        return filename, ""
    return filename[:dot], filename[dot:]


def candidate_filenames(filename: str) -> Iterator[str]:
    """Yield ``filename``, then ``<stem> (1)<ext>``, ``<stem> (2)<ext>``, ..."""
    yield filename
    stem, ext = split_filename_for_collision(filename)
    for n in range(1, _MAX_COLLISION_ATTEMPTS + 1):
        yield f"{stem} ({n}){ext}"


def _format_utc_timestamp(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_files_dir(work_directory: Path, *, create: bool) -> Path:
    """Resolve and validate ``{work_directory}/.towaflow/files/``, refusing symlink escapes."""
    try:
        require_work_directory(work_directory)
    except WorkDirectoryError as exc:
        raise WorkspaceFileError(str(exc)) from exc

    work_resolved = work_directory.resolve()
    towaflow_dir = work_directory / ".towaflow"
    if towaflow_dir.is_symlink():
        raise WorkspaceFileError(".towaflow must not be a symbolic link")
    if towaflow_dir.exists() and not towaflow_dir.is_dir():
        raise WorkspaceFileError(".towaflow is not a directory")

    files_dir = towaflow_dir / "files"
    if files_dir.is_symlink():
        raise WorkspaceFileError(".towaflow/files must not be a symbolic link")
    if files_dir.exists() and not files_dir.is_dir():
        raise WorkspaceFileError(".towaflow/files is not a directory")

    if create:
        try:
            towaflow_dir.mkdir(exist_ok=True)
            if towaflow_dir.is_symlink():
                raise WorkspaceFileError(".towaflow must not be a symbolic link")
            files_dir.mkdir(exist_ok=True)
            if files_dir.is_symlink():
                raise WorkspaceFileError(".towaflow/files must not be a symbolic link")
        except OSError as exc:
            raise WorkspaceFileError(f"could not create workspace files directory: {exc.strerror or exc}") from exc

    if files_dir.exists():
        files_resolved = files_dir.resolve()
        if not files_resolved.is_relative_to(work_resolved):
            raise WorkspaceFileError(".towaflow/files escapes the workspace work directory")
        return files_resolved
    return files_dir


def open_unique_upload_file(files_dir: Path, filename: str) -> tuple[int, Path, str]:
    """Atomically create a new file in ``files_dir`` without overwriting existing files.

    Uses ``O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW`` so concurrent uploads cannot race or
    overwrite an existing file or follow a symlink.
    """
    files_resolved = files_dir.resolve()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    for candidate in candidate_filenames(filename):
        if "/" in candidate or "\\" in candidate or "\x00" in candidate or candidate in {".", ".."}:
            raise WorkspaceFileError("invalid upload filename")
        target = files_resolved / candidate
        if target.parent.resolve() != files_resolved:
            raise WorkspaceFileError("upload path escapes the workspace files directory")
        try:
            fd = open_nofollow(target, flags, 0o600)
            return fd, target, candidate
        except FileExistsError:
            continue
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                continue
            raise WorkspaceFileError(f"could not save file {filename!r}: {exc.strerror or exc}") from exc
    raise WorkspaceFileError(f"too many files with the same name as {filename!r}")


class WorkspaceFileService:
    """Manages Workspace-uploaded files under ``{work_directory}/.towaflow/files/``."""

    def __init__(self, workspaces: WorkspaceService) -> None:
        self.workspaces = workspaces
        self.database = workspaces.database

    def _require_work_dir(self, workspace_name: str) -> tuple[str, Path]:
        ws = self.workspaces.get(workspace_name)
        if not ws.work_directory:
            raise WorkspaceFileError("workspace work directory is not configured")
        return ws.name, Path(ws.work_directory)

    def list_files(self, workspace_name: str) -> list[WorkspaceFile]:
        _, work_dir = self._require_work_dir(workspace_name)
        files_dir = resolve_files_dir(work_dir, create=False)
        if not files_dir.exists():
            return []
        items: list[WorkspaceFile] = []
        try:
            with os.scandir(files_dir) as entries:
                for entry in entries:
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if not stat.S_ISREG(st.st_mode):
                        continue
                    items.append(
                        WorkspaceFile(
                            filename=entry.name,
                            relative_path=f"{WORKSPACE_FILES_REL_PREFIX}/{entry.name}",
                            size_bytes=int(st.st_size),
                            created_at=_format_utc_timestamp(st.st_mtime),
                        )
                    )
        except OSError as exc:
            raise WorkspaceFileError(f"could not list workspace files: {exc.strerror or exc}") from exc
        items.sort(key=lambda item: (item.filename.lower(), item.filename))
        return items

    def open_upload_target(self, workspace_name: str, raw_filename: str) -> tuple[int, Path, str, str]:
        """Validate workspace & filename, then atomically open the destination file for streaming writes."""
        ws_name, work_dir = self._require_work_dir(workspace_name)
        clean_name = sanitize_upload_filename(raw_filename)
        files_dir = resolve_files_dir(work_dir, create=True)
        fd, target_path, saved_name = open_unique_upload_file(files_dir, clean_name)
        return fd, target_path, saved_name, ws_name

    def finalize_upload(
        self,
        workspace_name: str,
        fd: int,
        saved_filename: str,
        size_bytes: int,
        *,
        who: str = "local",
        client: str = "service",
    ) -> WorkspaceFile:
        """Flush, fsync, close, and audit-log a completed file upload."""
        try:
            os.fsync(fd)
            st = os.fstat(fd)
        finally:
            os.close(fd)
        result = WorkspaceFile(
            filename=saved_filename,
            relative_path=f"{WORKSPACE_FILES_REL_PREFIX}/{saved_filename}",
            size_bytes=size_bytes,
            created_at=_format_utc_timestamp(st.st_mtime),
        )
        with self.database.transaction() as session:
            record_audit(
                session,
                "workspace.file.uploaded",
                who,
                client,
                {
                    "workspace_name": workspace_name,
                    "filename": result.filename,
                    "relative_path": result.relative_path,
                    "size_bytes": result.size_bytes,
                },
            )
        return result

    @staticmethod
    def abort_upload(fd: int | None, target_path: Path | None) -> None:
        """Close any open file descriptor and remove the partial file after a failed or oversized upload."""
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)
        if target_path is not None:
            with contextlib.suppress(OSError):
                target_path.unlink()

    def save_stream(
        self,
        workspace_name: str,
        raw_filename: str,
        chunks: Iterable[bytes],
        *,
        max_bytes: int = MAX_UPLOAD_FILE_BYTES,
        who: str = "local",
        client: str = "service",
    ) -> WorkspaceFile:
        """Stream ``chunks`` directly into a newly allocated Workspace file, enforcing ``max_bytes``."""
        fd, target_path, saved_name, ws_name = self.open_upload_target(workspace_name, raw_filename)
        total = 0
        closed = False
        try:
            for chunk in chunks:
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise WorkspaceFileTooLarge(f"uploaded file exceeds {max_bytes} bytes (50 MiB)")
                view = memoryview(chunk)
                written = 0
                while written < len(view):
                    written += os.write(fd, view[written:])
            closed = True
            return self.finalize_upload(ws_name, fd, saved_name, total, who=who, client=client)
        except BaseException:
            if not closed:
                self.abort_upload(fd, target_path)
            raise
