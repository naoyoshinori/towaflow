"""Secure creation and update of approved v1 Job artifacts."""

from __future__ import annotations


import json
import os
import re
import threading
import time
from pathlib import Path

from .clock import now_utc
from .redaction import redact_value

APPROVED_FILES = frozenset({"workflow.log", "summary.json"})
DEFAULT_LOG_PART_BYTES = 10 * 1024 * 1024
_WORKFLOW_LOG_PART = re.compile(r"^workflow\.log(?:\.([1-9][0-9]*))?$")


class JobArtifactError(RuntimeError):
    pass


def is_approved_file(filename: str) -> bool:
    """Return whether ``filename`` is an approved Job artifact name (including numbered workflow log parts)."""
    return filename in APPROVED_FILES or bool(_WORKFLOW_LOG_PART.match(filename))


def workflow_log_parts(directory: Path) -> list[Path]:
    """Return existing workflow log part files in ``directory`` ordered chronologically."""
    if not directory.is_dir():
        return []
    parts: list[tuple[int, Path]] = []
    for entry in directory.iterdir():
        match = _WORKFLOW_LOG_PART.match(entry.name)
        if not match:
            continue
        if entry.is_symlink():
            raise JobArtifactError("artifact file is a symlink")
        if entry.is_file():
            index = int(match.group(1)) if match.group(1) else 0
            parts.append((index, entry))
    parts.sort(key=lambda item: item[0])
    return [path for _, path in parts]


def _validate_workspace_name(workspace_name: str) -> None:
    if not workspace_name or workspace_name in {".", ".."} or "/" in workspace_name or "\\" in workspace_name:
        raise JobArtifactError("unsafe workspace name")


def _validate_job_number(job_number: int) -> None:
    if not isinstance(job_number, int) or isinstance(job_number, bool) or job_number < 1:
        raise JobArtifactError("invalid job number")


def _walk_private_tree(base: Path, parts: tuple[str, ...], *, create: bool) -> Path:
    current = base
    for part in parts:
        candidate = current / part
        if candidate.is_symlink():
            raise JobArtifactError("artifact path contains a symlink")
        if create:
            candidate.mkdir(mode=0o700, exist_ok=True)
            candidate.chmod(0o700)
        current = candidate
    return current


def artifact_directory(work_directory: str, workspace_name: str, job_number: int, *, create: bool = False) -> Path:
    _validate_workspace_name(workspace_name)
    _validate_job_number(job_number)
    try:
        work = Path(work_directory).expanduser().resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise JobArtifactError("work directory is unavailable") from exc
    if not work.is_dir():
        raise JobArtifactError("work directory is unavailable")
    root = work / ".towaflow" / "logs"
    current = _walk_private_tree(work, (".towaflow", "logs", workspace_name, str(job_number)), create=create)
    resolved = current.resolve(strict=create)
    if resolved != root / workspace_name / str(job_number) or not resolved.is_relative_to(work):
        raise JobArtifactError("artifact path escapes work directory")
    return resolved


def fallback_artifact_directory(
    towaflow_home: Path | str, workspace_name: str, job_number: int, *, create: bool = False
) -> Path:
    """Return ``<towaflow_home>/workspaces/<workspace_name>/logs/<job_number>/`` for Jobs without a host
    ``work_directory`` (e.g. isolated Docker-mode Workspaces)."""
    _validate_workspace_name(workspace_name)
    _validate_job_number(job_number)
    try:
        home = Path(towaflow_home).expanduser().resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise JobArtifactError("towaflow home is unavailable") from exc
    if not home.is_dir():
        raise JobArtifactError("towaflow home is unavailable")
    expected = home / "workspaces" / workspace_name / "logs" / str(job_number)
    current = _walk_private_tree(home, ("workspaces", workspace_name, "logs", str(job_number)), create=create)
    resolved = current.resolve(strict=create)
    if resolved != expected or not resolved.is_relative_to(home):
        raise JobArtifactError("artifact path escapes towaflow home")
    return resolved


def fallback_workflow_directory(towaflow_home: Path | str, workspace_name: str, *, create: bool = False) -> Path:
    """Return ``<towaflow_home>/workspaces/<workspace_name>/work/`` as a safe fallback cwd for Workflows when a
    Docker-mode Workspace has no host ``work_directory``."""
    _validate_workspace_name(workspace_name)
    try:
        home = Path(towaflow_home).expanduser().resolve(strict=True)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise JobArtifactError("towaflow home is unavailable") from exc
    if not home.is_dir():
        raise JobArtifactError("towaflow home is unavailable")
    expected = home / "workspaces" / workspace_name / "work"
    current = _walk_private_tree(home, ("workspaces", workspace_name, "work"), create=create)
    resolved = current.resolve(strict=create)
    if resolved != expected or not resolved.is_relative_to(home):
        raise JobArtifactError("workflow fallback path escapes towaflow home")
    return resolved


def resolve_artifact_directory(
    work_directory: str | None,
    workspace_name: str,
    job_number: int,
    *,
    towaflow_home: Path | str | None = None,
    create: bool = False,
) -> Path:
    """Resolve the Job artifact directory in ``work_directory`` or fall back to ``towaflow_home`` when unset."""
    if work_directory:
        return artifact_directory(work_directory, workspace_name, job_number, create=create)
    if towaflow_home is not None:
        return fallback_artifact_directory(towaflow_home, workspace_name, job_number, create=create)
    raise JobArtifactError("work directory is unavailable")


def approved_path(directory: Path, filename: str) -> Path:
    if not is_approved_file(filename):
        raise JobArtifactError("unapproved artifact file")
    path = directory / filename
    if path.is_symlink():
        raise JobArtifactError("artifact file is a symlink")
    return path


def write_text(directory: Path, filename: str, text: str) -> Path:
    path = approved_path(directory, filename)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            fd = -1
            stream.write(text)
    finally:
        if fd >= 0:
            os.close(fd)
    return path


class ConsoleLog:
    """``workflow.log`` as a console shows the run: the command, the output as it arrives (stdout and stderr in the
    order they came), then one closing line. It is written while the process runs, splitting into numbered parts
    (``workflow.log``, ``workflow.log.1``, ...) at ``max_file_bytes`` on UTF-8 character boundaries without dropping
    output."""

    def __init__(
        self,
        directory: Path,
        filename: str = "workflow.log",
        *,
        max_file_bytes: int = DEFAULT_LOG_PART_BYTES,
        flush_interval_sec: float = 0.2,
        flush_bytes: int = 64 * 1024,
    ):
        if max_file_bytes < 1:
            raise JobArtifactError("max_file_bytes must be positive")
        self._directory = directory
        self._base_name = filename
        self._max_file_bytes = max_file_bytes
        self._flush_interval_sec = flush_interval_sec
        self._flush_bytes = flush_bytes
        self._part_index = 0
        self.filenames: list[str] = []
        self._lock = threading.Lock()
        self._flush_timer: threading.Timer | None = None
        self._closed = False
        self._stream = self._open_part(filename)
        self._size = 0
        self._unflushed = 0
        self._last_flush = time.monotonic()
        self._at_line_start = True

    def _open_part(self, filename: str):
        path = approved_path(self._directory, filename)
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(path, flags, 0o600)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            stream = os.fdopen(fd, "w", encoding="utf-8", newline="")
            fd = -1
        finally:
            if fd >= 0:
                os.close(fd)
        self.filenames.append(filename)
        return stream

    def _cancel_timer_locked(self) -> None:
        if self._flush_timer is not None:
            self._flush_timer.cancel()
            self._flush_timer = None

    def _flush_locked(self) -> None:
        self._cancel_timer_locked()
        if not self._stream.closed:
            self._stream.flush()
            self._unflushed = 0
            self._last_flush = time.monotonic()

    def _timer_flush(self) -> None:
        with self._lock:
            self._flush_timer = None
            if not self._closed and self._unflushed > 0:
                self._flush_locked()

    def _rotate_locked(self) -> None:
        self._flush_locked()
        if not self._stream.closed:
            self._stream.close()
        self._part_index += 1
        self._stream = self._open_part(f"{self._base_name}.{self._part_index}")
        self._size = 0
        self._unflushed = 0
        self._last_flush = time.monotonic()

    def _write_locked(self, text: str) -> None:
        if not text or self._closed or self._stream.closed:
            return
        remaining = text
        while remaining:
            room = self._max_file_bytes - self._size
            if room <= 0 and self._size > 0:
                self._rotate_locked()
                continue
            if len(remaining.encode("utf-8")) <= room:
                self._put_locked(remaining)
                break
            chunk = remaining.encode("utf-8")[: max(room, 0)].decode("utf-8", errors="ignore")
            if not chunk:
                if self._size > 0:
                    self._rotate_locked()
                    continue
                chunk = remaining[0]
            self._put_locked(chunk)
            remaining = remaining[len(chunk) :]
            if remaining:
                self._rotate_locked()

    def write(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            self._write_locked(text)

    def line(self, text: str, *, force: bool = False) -> None:
        """A line of the log's own (the command, the closing line): always on a line of its own."""
        with self._lock:
            if self._closed or self._stream.closed:
                return
            if not self._at_line_start:
                self._write_locked("\n")
            payload = text + "\n"
            if self._size > 0 and self._size + len(payload.encode("utf-8")) > self._max_file_bytes:
                self._rotate_locked()
            self._write_locked(payload)
            if force:
                self._flush_locked()

    def _put_locked(self, text: str) -> None:
        if not text:
            return
        self._stream.write(text)
        size = len(text.encode("utf-8"))
        self._size += size
        self._unflushed += size
        self._at_line_start = text.endswith("\n")
        now = time.monotonic()
        if self._unflushed >= self._flush_bytes or (now - self._last_flush) >= self._flush_interval_sec:
            self._flush_locked()
        elif self._unflushed > 0 and self._flush_timer is None and self._flush_interval_sec > 0:
            timer = threading.Timer(self._flush_interval_sec, self._timer_flush)
            timer.daemon = True
            self._flush_timer = timer
            timer.start()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._flush_locked()
            if not self._stream.closed:
                self._stream.close()


def write_summary(directory: Path, payload: dict) -> Path:
    payload = redact_value(payload)  # the summary is written here for every Job: Workflow, Agent and failed preparation
    return write_text(
        directory, "summary.json", json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    )


def preparation_failure(
    work_directory: str | None,
    workspace_name: str,
    job_number: int,
    message: str,
    *,
    towaflow_home: Path | str | None = None,
) -> Path:
    directory = resolve_artifact_directory(
        work_directory, workspace_name, job_number, towaflow_home=towaflow_home, create=True
    )
    timestamp = now_utc()
    return write_summary(
        directory,
        {
            "workspace_name": workspace_name,
            "job_number": job_number,
            "state": "failed",
            "agent_result": "preparation_failed",
            "workflow_result": None,
            "started_at": timestamp,
            "finished_at": timestamp,
            "duration_ms": 0,
            "agent_exit_code": None,
            "workflow_exit_code": None,
            "error": {"stage": "preparation", "message": message},
            "available_logs": [],
        },
    )
