"""Unit tests for streaming single-file multipart upload boundary handling."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

import pytest
from fastapi import Request

from towaflow.api.upload_stream import stream_single_file_upload
from towaflow.database import Database
from towaflow.initialize import initialize_home
from towaflow.services.workspace_files import (
    WorkspaceFileError,
    WorkspaceFileService,
    WorkspaceFileTooLarge,
)
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_workspace


def _make_streaming_request(content_type: str, chunks: list[bytes]) -> Request:
    iterator = iter(chunks)

    async def receive() -> dict[str, object]:
        try:
            body = next(iterator)
            return {"type": "http.request", "body": body, "more_body": True}
        except StopIteration:
            return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/v1/workspaces/ws1/files",
        "raw_path": b"/api/v1/workspaces/ws1/files",
        "query_string": b"",
        "headers": [(b"content-type", content_type.encode("latin-1"))],
    }
    return Request(scope, receive)


class UploadStreamBranchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        initialize_home(self.root)
        self.db = Database(self.root / "towaflow.db")
        self.addCleanup(self.db.close)
        self.work_dir = self.root / "work"
        self.work_dir.mkdir()
        self.workspaces = WorkspaceService(self.db)
        self.workspaces.create(name="ws1", display_name="WS1", work_directory=str(self.work_dir))
        self.files = WorkspaceFileService(self.workspaces)

    def _run_upload(self, content_type: str, chunks: list[bytes], *, max_file_bytes: int = 1024):
        req = _make_streaming_request(content_type, chunks)
        return asyncio.run(
            stream_single_file_upload(
                req,
                files=self.files,
                workspace_name="ws1",
                who="daemon",
                max_file_bytes=max_file_bytes,
            )
        )

    def test_decode_filename_rfc5987_fallbacks_and_latin1(self) -> None:
        boundary = "----B1Name"
        ctype = f"multipart/form-data; boundary={boundary}"

        def payload(disposition: bytes) -> list[bytes]:
            return [
                f"--{boundary}\r\n".encode()
                + b"Content-Disposition: "
                + disposition
                + b"\r\nContent-Type: text/plain\r\n\r\nhello\r\n"
                + f"--{boundary}--\r\n".encode()
            ]

        # Malformed filename* (missing '') falls back to plain filename parameter.
        saved = self._run_upload(
            ctype, payload(b'form-data; name="file"; filename*=malformed.txt; filename="fallback.txt"')
        )
        self.assertEqual(saved.filename, "fallback.txt")

        # Unknown charset in filename* falls back to UTF-8 unquoting.
        saved = self._run_upload(
            ctype, payload(b"form-data; name=\"file\"; filename*=no-such-charset''hello%20world.txt")
        )
        self.assertEqual(saved.filename, "hello world.txt")

        # Missing both filename* and filename is rejected as a missing file part.
        with self.assertRaises(WorkspaceFileError):
            self._run_upload(ctype, payload(b'form-data; name="file"'))

        # Non-UTF-8 raw bytes in filename fall back to latin-1 decoding.
        saved = self._run_upload(ctype, payload(b'form-data; name="file"; filename="caf\xe9.txt"'))
        self.assertEqual(saved.filename, "caf\xe9.txt")

    def test_rejects_oversized_and_excessive_part_headers(self) -> None:
        boundary = "----B1Hdr"
        ct = f"multipart/form-data; boundary={boundary}"

        # Oversized single header line is rejected as malformed multipart upload.
        body_huge_val = (
            f"--{boundary}\r\n".encode()
            + b'Content-Disposition: form-data; name="file"; filename="a.txt"\r\nX-Big: '
            + (b"V" * 8192)
            + b"\r\n\r\nhi\r\n"
            + f"--{boundary}--\r\n".encode()
        )
        with self.assertRaisesRegex(WorkspaceFileError, "malformed multipart upload"):
            self._run_upload(ct, [body_huge_val])

        # Excessive header count in a single part is rejected as malformed multipart upload.
        many_headers = b"".join(f"X-H-{i}: v\r\n".encode() for i in range(20))
        body_many = (
            f"--{boundary}\r\n".encode()
            + b'Content-Disposition: form-data; name="file"; filename="a.txt"\r\n'
            + many_headers
            + b"\r\nhi\r\n"
            + f"--{boundary}--\r\n".encode()
        )
        with self.assertRaisesRegex(WorkspaceFileError, "malformed multipart upload"):
            self._run_upload(ct, [body_many])

    def test_rejects_missing_disposition_wrong_field_name_and_invalid_filename(self) -> None:
        boundary = "----B1Disp"
        ct = f"multipart/form-data; boundary={boundary}"

        # Missing Content-Disposition header.
        no_disp = f"--{boundary}\r\nContent-Type: text/plain\r\n\r\nhi\r\n--{boundary}--\r\n".encode()
        with self.assertRaisesRegex(WorkspaceFileError, "missing Content-Disposition"):
            self._run_upload(ct, [no_disp])

        # Wrong field name (not 'file').
        wrong_field = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="other"; filename="a.txt"\r\n\r\nhi\r\n'
            f"--{boundary}--\r\n"
        ).encode()
        with self.assertRaisesRegex(WorkspaceFileError, "single 'file' multipart field"):
            self._run_upload(ct, [wrong_field])

        # Missing filename parameter.
        no_filename = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"\r\n\r\nhi\r\n--{boundary}--\r\n'
        ).encode()
        with self.assertRaisesRegex(WorkspaceFileError, "single 'file' multipart field"):
            self._run_upload(ct, [no_filename])

        # Invalid filename rejected by open_upload_target ('..').
        bad_filename = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename=".."\r\n\r\nhi\r\n'
            f"--{boundary}--\r\n"
        ).encode()
        with self.assertRaisesRegex(WorkspaceFileError, "filename is required"):
            self._run_upload(ct, [bad_filename])

    def test_streaming_file_size_limit_and_stream_framing_limit_clean_up_partial_file(self) -> None:
        boundary = "----B1Size"
        ct = f"multipart/form-data; boundary={boundary}"

        # File payload exceeds max_file_bytes during streaming -> WorkspaceFileTooLarge + cleanup.
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="big.bin"\r\n\r\n'.encode()
        tail = f"\r\n--{boundary}--\r\n".encode()
        with self.assertRaises(WorkspaceFileTooLarge):
            self._run_upload(ct, [head, b"A" * 60, b"B" * 60, tail], max_file_bytes=100)
        files_dir = self.work_dir / ".towaflow" / "files"
        self.assertEqual(list(files_dir.iterdir()), [])

        # Raw stream exceeds max_file_bytes + 1 MiB framing headroom before part data even starts.
        preamble = b"P" * (1024 * 1024 + 200)
        with self.assertRaises(WorkspaceFileTooLarge):
            self._run_upload(ct, [preamble], max_file_bytes=100)

    def test_truncated_and_malformed_multipart_uploads_fail_and_clean_up(self) -> None:
        boundary = "----B1Trunc"
        ct = f"multipart/form-data; boundary={boundary}"

        # Truncated stream (missing closing boundary) cleans up partial file.
        truncated = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="partial.txt"\r\n\r\npartial-data'
        ).encode()
        with self.assertRaisesRegex(WorkspaceFileError, "single 'file' multipart field"):
            self._run_upload(ct, [truncated])
        files_dir = self.work_dir / ".towaflow" / "files"
        self.assertEqual(list(files_dir.iterdir()), [])

        # Empty body with no parts fails cleanly.
        with self.assertRaisesRegex(WorkspaceFileError, "single 'file' multipart field"):
            self._run_upload(ct, [b""])

        # Malformed multipart header triggers MultipartParseError -> WorkspaceFileError.
        malformed = f"--{boundary}\r\nInvalidHeaderWithoutColon\r\n\r\nbody\r\n--{boundary}--\r\n".encode()
        with self.assertRaisesRegex(WorkspaceFileError, "malformed multipart upload"):
            self._run_upload(ct, [malformed])


if __name__ == "__main__":
    unittest.main()
