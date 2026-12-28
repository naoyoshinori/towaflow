"""Streaming single-file ``multipart/form-data`` reader for Workspace file uploads.

Streams incoming chunks directly into the destination file opened by ``WorkspaceFileService``
without buffering the full upload in memory or spooling to a temporary file.
"""

from __future__ import annotations

from typing import NoReturn
import os
import re
from pathlib import Path
from urllib.parse import unquote

from fastapi import Request
from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.concurrency import run_in_threadpool

from ..infra.text_limits import MAX_UPLOAD_FILE_BYTES
from ..services.workspace_files import (
    WorkspaceFile,
    WorkspaceFileError,
    WorkspaceFileService,
    WorkspaceFileTooLarge,
)

_MAX_PART_HEADER_BYTES = 64 * 1024
_MULTIPART_FRAMING_HEADROOM = 1024 * 1024  # 1 MiB


_FILENAME_STAR_RE = re.compile(r"(?:^|;)\s*filename\*\s*=\s*([^;]+)", re.IGNORECASE)


def _decode_filename(raw_disp: bytes, params: dict[bytes, bytes]) -> str | None:
    """Decode ``filename*`` (RFC 5987) if present, otherwise ``filename``."""
    match = _FILENAME_STAR_RE.search(raw_disp.decode("latin-1"))
    if match:
        val = match.group(1).strip().strip('"')
        if "''" in val:
            charset, _, encoded = val.partition("''")
            encoding = charset.strip() or "utf-8"
            try:
                return unquote(encoded, encoding=encoding, errors="replace")
            except LookupError:
                return unquote(encoded, encoding="utf-8", errors="replace")
    raw = params.get(b"filename")
    if raw is None:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


async def stream_single_file_upload(
    request: Request,
    *,
    files: WorkspaceFileService,
    workspace_name: str,
    who: str,
    client: str = "web-api",
    max_file_bytes: int = MAX_UPLOAD_FILE_BYTES,
) -> WorkspaceFile:
    """Stream one ``multipart/form-data`` file part directly into ``{work_directory}/.towaflow/files/``."""
    raw_content_type = request.headers.get("content-type") or ""
    content_type, ct_params = parse_options_header(raw_content_type.encode("latin-1", errors="ignore"))
    boundary = ct_params.get(b"boundary")
    if content_type.lower() != b"multipart/form-data" or not boundary:
        raise WorkspaceFileError("Content-Type must be multipart/form-data with a boundary")

    max_stream_bytes = max_file_bytes + _MULTIPART_FRAMING_HEADROOM

    part_count = 0
    current_header_name = bytearray()
    current_header_value = bytearray()
    current_headers: dict[str, bytes] = {}
    current_header_bytes = 0

    fd: int | None = None
    target_path: Path | None = None
    saved_name: str | None = None
    resolved_ws: str | None = None
    file_bytes = 0
    part_completed = False
    stream_ended = False
    aborted_error: BaseException | None = None

    def _fail(exc: BaseException) -> NoReturn:
        nonlocal aborted_error
        if aborted_error is None:
            aborted_error = exc
        raise exc

    def on_part_begin() -> None:
        nonlocal part_count, current_headers, current_header_bytes
        part_count += 1
        if part_count > 1:
            _fail(WorkspaceFileError("only one file per request is allowed"))
        current_headers = {}
        current_header_name.clear()
        current_header_value.clear()
        current_header_bytes = 0

    def on_header_field(data: bytes, start: int, end: int) -> None:
        nonlocal current_header_bytes
        current_header_bytes += end - start
        if current_header_bytes > _MAX_PART_HEADER_BYTES:
            _fail(WorkspaceFileError("multipart part headers are too large"))
        current_header_name.extend(data[start:end])

    def on_header_value(data: bytes, start: int, end: int) -> None:
        nonlocal current_header_bytes
        current_header_bytes += end - start
        if current_header_bytes > _MAX_PART_HEADER_BYTES:
            _fail(WorkspaceFileError("multipart part headers are too large"))
        current_header_value.extend(data[start:end])

    def on_header_end() -> None:
        name = current_header_name.decode("latin-1").strip().lower()
        current_headers[name] = bytes(current_header_value)
        current_header_name.clear()
        current_header_value.clear()

    def on_headers_finished() -> None:
        nonlocal fd, target_path, saved_name, resolved_ws
        raw_disp = current_headers.get("content-disposition")
        if not raw_disp:
            _fail(WorkspaceFileError("missing Content-Disposition header in multipart part"))
        disp, params = parse_options_header(raw_disp)
        field_name = params.get(b"name", b"").decode("latin-1", errors="ignore")
        filename = _decode_filename(raw_disp, params)
        if disp.lower() != b"form-data" or field_name != "file" or filename is None:
            _fail(WorkspaceFileError("a single 'file' multipart field with a filename is required"))
        try:
            fd, target_path, saved_name, resolved_ws = files.open_upload_target(workspace_name, filename)
        except BaseException as exc:
            _fail(exc)

    def on_part_data(data: bytes, start: int, end: int) -> None:
        nonlocal file_bytes
        if fd is None:
            return
        chunk_len = end - start
        if chunk_len <= 0:
            return
        file_bytes += chunk_len
        if file_bytes > max_file_bytes:
            _fail(WorkspaceFileTooLarge(f"uploaded file exceeds {max_file_bytes} bytes (50 MiB)"))
        view = memoryview(data)[start:end]
        written = 0
        while written < chunk_len:
            written += os.write(fd, view[written:])

    def on_part_end() -> None:
        nonlocal part_completed
        part_completed = True

    def on_end() -> None:
        nonlocal stream_ended
        stream_ended = True

    parser = MultipartParser(
        boundary,
        {
            "on_part_begin": on_part_begin,
            "on_header_field": on_header_field,
            "on_header_value": on_header_value,
            "on_header_end": on_header_end,
            "on_headers_finished": on_headers_finished,
            "on_part_data": on_part_data,
            "on_part_end": on_part_end,
            "on_end": on_end,
        },
    )

    finalized = False
    raw_bytes_read = 0
    try:
        async for chunk in request.stream():
            if not chunk:
                continue
            raw_bytes_read += len(chunk)
            if raw_bytes_read > max_stream_bytes:
                raise WorkspaceFileTooLarge(f"uploaded file exceeds {max_file_bytes} bytes (50 MiB)")
            await run_in_threadpool(parser.write, chunk)
        await run_in_threadpool(parser.finalize)
        if aborted_error is not None:
            raise aborted_error
        if (
            not stream_ended
            or not part_completed
            or fd is None
            or target_path is None
            or saved_name is None
            or resolved_ws is None
        ):
            raise WorkspaceFileError("a single 'file' multipart field with a filename is required")
        finalized = True
        return await run_in_threadpool(
            files.finalize_upload,
            resolved_ws,
            fd,
            saved_name,
            file_bytes,
            who=who,
            client=client,
        )
    except MultipartParseError as exc:
        if not finalized:
            files.abort_upload(fd, target_path)
        raise WorkspaceFileError(f"malformed multipart upload: {exc}") from exc
    except BaseException:
        if not finalized:
            files.abort_upload(fd, target_path)
        raise
