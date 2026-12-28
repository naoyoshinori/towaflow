"""Read approved v1 Job execution artifacts safely."""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from ..infra.job_artifacts import (
    JobArtifactError,
    approved_path,
    fallback_artifact_directory,
    resolve_artifact_directory,
    workflow_log_parts,
)
from .jobs import JobService
from .workspaces import WorkspaceService
import contextlib


class JobLogError(ValueError):
    pass


class JobLogUnavailable(JobLogError):
    pass


@dataclass(frozen=True)
class JobLogChunk:
    source: str
    offset: int
    next_offset: int
    total_bytes: int
    finished: bool
    text: str


_FILES = {"workflow": "workflow.log", "summary": "summary.json"}


def _trim_leading_utf8_continuations(buf: bytearray, start: int) -> tuple[bytearray, int]:
    """Advance past up to 3 leading UTF-8 continuation bytes when tail-slicing inside a stream."""
    skip = 0
    while skip < min(3, len(buf)) and 0x80 <= buf[skip] <= 0xBF:
        skip += 1
    if skip:
        del buf[:skip]
        start += skip
    return buf, start


def _trim_trailing_incomplete_utf8(buf: bytearray) -> bytearray:
    """Drop an incomplete trailing multi-byte UTF-8 sequence when more bytes follow."""
    size = len(buf)
    for back in range(1, min(4, size) + 1):
        idx = size - back
        byte = buf[idx]
        if byte < 0x80:
            return buf
        if byte >= 0xC0:
            if byte <= 0xDF:
                expected = 2
            elif byte <= 0xEF:
                expected = 3
            elif byte <= 0xF7:
                expected = 4
            else:
                return buf
            if idx > 0 and (size - idx) < expected:
                del buf[idx:]
            return buf
    return buf


class JobLogService:
    def __init__(self, workspaces: WorkspaceService, jobs: JobService, *, towaflow_home: Path | None = None):
        self.workspaces = workspaces
        self.jobs = jobs
        self.towaflow_home = towaflow_home or workspaces.database.path.parent

    def read(
        self,
        workspace_name: str,
        job_number: int,
        *,
        source: str,
        offset: int = 0,
        limit: int = 256 * 1024,
        tail: bool = False,
    ) -> JobLogChunk:
        if source not in _FILES:
            raise JobLogError("unknown log source")
        if offset < 0 or not 1 <= limit <= 256 * 1024:
            raise JobLogError("invalid log range")
        workspace = self.workspaces.get(workspace_name)
        job = self.jobs.get(workspace_name, job_number)
        directory = self.jobs.work_directory(workspace_name, job_number)
        if not directory and workspace.execution_mode != "docker":
            raise JobLogUnavailable("work directory is not configured")
        try:
            root = (
                resolve_artifact_directory(directory, workspace_name, job_number)
                if directory
                else fallback_artifact_directory(self.towaflow_home, workspace_name, job_number)
            )
            paths = workflow_log_parts(root) if source == "workflow" else [approved_path(root, _FILES[source])]
        except JobArtifactError as exc:
            raise JobLogUnavailable("unsafe job log path") from exc
        if not paths:
            raise JobLogUnavailable("job log is not available")

        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        sized_parts: list[tuple[int, int]] = []
        opened_fds: list[int] = []
        total_bytes = 0
        try:
            for path in paths:
                if path.parent != root or path.is_symlink():
                    raise JobLogUnavailable("unsafe job log path")
                try:
                    fd = os.open(path, flags)
                except FileNotFoundError as exc:
                    raise JobLogUnavailable("job log is not available") from exc
                except OSError as exc:
                    raise JobLogUnavailable("unsafe job log path") from exc
                opened_fds.append(fd)
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise JobLogUnavailable("unsafe job log path")
                size = st.st_size
                sized_parts.append((fd, size))
                total_bytes += size

            start = max(0, total_bytes - limit) if tail else offset
            buf = bytearray()
            remaining = limit
            pos = 0
            for fd, size in sized_parts:
                part_end = pos + size
                if part_end <= start:
                    pos = part_end
                    continue
                local_start = max(0, start - pos)
                take = min(remaining, size - local_start)
                if take > 0:
                    os.lseek(fd, local_start, os.SEEK_SET)
                    chunk = os.read(fd, take)
                    buf.extend(chunk)
                    remaining -= len(chunk)
                    if remaining <= 0 or len(chunk) < take:
                        break
                pos = part_end
        finally:
            for fd in opened_fds:
                with contextlib.suppress(OSError):
                    os.close(fd)

        if tail and start > 0 and buf:
            buf, start = _trim_leading_utf8_continuations(buf, start)
        if start + len(buf) < total_bytes and buf:
            buf = _trim_trailing_incomplete_utf8(buf)

        text = bytes(buf).decode("utf-8", errors="replace")
        nxt = start + len(buf)
        still_running = source == "workflow" and job.state == "verifying"
        finished = False if still_running else nxt >= total_bytes
        return JobLogChunk(source, start, nxt, total_bytes, finished, text)
