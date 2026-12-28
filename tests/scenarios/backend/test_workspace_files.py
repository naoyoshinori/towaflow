"""Backend scenario tests for Workspace-managed file uploads (POST/GET /workspaces/{name}/files)."""

from __future__ import annotations

import http.client
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote

import pytest

from tests.support.app import BackendCase

pytestmark = pytest.mark.domain_workspace


def _build_multipart(
    parts: list[tuple[str, str | None, bytes]], boundary: str = "----TowaFlowBoundary0124"
) -> tuple[str, bytes]:
    chunks: list[bytes] = []
    for field_name, filename, content in parts:
        chunks.append(f"--{boundary}\r\n".encode("ascii"))
        if filename is not None:
            chunks.append(f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode())
            chunks.append(b"Content-Type: application/octet-stream\r\n\r\n")
        else:
            chunks.append(f'Content-Disposition: form-data; name="{field_name}"\r\n\r\n'.encode())
        chunks.append(content)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode("ascii"))
    return f"multipart/form-data; boundary={boundary}", b"".join(chunks)


class WorkspaceFilesApiTests(BackendCase):
    def _isolated_workspace(self) -> tuple[str, Path]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work_dir = Path(tmp.name)
        ws = self.make_workspace(work_directory=str(work_dir))
        return ws, work_dir

    def _upload_raw(
        self,
        workspace: str,
        *,
        content_type: str,
        body: bytes,
        token: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> tuple[int, dict]:
        headers = {
            "Authorization": f"Bearer {token or self.app.daemon.token}",
            "Content-Type": content_type,
        }
        if extra_headers:
            headers.update(extra_headers)
        conn = http.client.HTTPConnection("127.0.0.1", self.app.daemon.port, timeout=15)
        try:
            conn.request("POST", f"/api/v1/workspaces/{workspace}/files", body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
        finally:
            conn.close()

    def test_capabilities_publishes_50mib_upload_limit(self) -> None:
        caps = self.app.get("/capabilities")
        self.assertEqual(caps["limits"]["max_upload_file_bytes"], 50 * 1024 * 1024)

    def test_upload_bypasses_256kib_json_limit_resolves_collisions_and_lists_files(self) -> None:
        ws, work_dir = self._isolated_workspace()

        # 512 KiB payload (> 256 KiB MAX_REQUEST_BYTES) must succeed via streaming upload.
        payload_1 = b"A" * (512 * 1024)
        ct1, body1 = _build_multipart([("file", "report.pdf", payload_1)])
        status1, data1 = self._upload_raw(ws, content_type=ct1, body=body1)
        self.assertEqual(status1, 201)
        self.assertEqual(data1["filename"], "report.pdf")
        self.assertEqual(data1["relative_path"], ".towaflow/files/report.pdf")
        self.assertEqual(data1["size_bytes"], len(payload_1))
        self.assertEqual((work_dir / ".towaflow" / "files" / "report.pdf").read_bytes(), payload_1)

        # Second upload with same name gets Explorer-style suffix without overwriting.
        payload_2 = b"second-version"
        ct2, body2 = _build_multipart([("file", "../nested/report.pdf", payload_2)])
        status2, data2 = self._upload_raw(ws, content_type=ct2, body=body2)
        self.assertEqual(status2, 201)
        self.assertEqual(data2["filename"], "report (1).pdf")
        self.assertEqual(data2["relative_path"], ".towaflow/files/report (1).pdf")
        self.assertEqual(data2["size_bytes"], len(payload_2))
        self.assertEqual((work_dir / ".towaflow" / "files" / "report.pdf").read_bytes(), payload_1)
        self.assertEqual((work_dir / ".towaflow" / "files" / "report (1).pdf").read_bytes(), payload_2)

        # List endpoint returns both saved files.
        listed = self.app.get(f"/workspaces/{ws}/files")["items"]
        self.assertEqual([item["filename"] for item in listed], ["report (1).pdf", "report.pdf"])

        # Audit log records workspace.file.uploaded.
        audit_items = self.app.get("/audit?kind=workspace.file.uploaded")["items"]
        self.assertTrue(any(entry["detail"].get("filename") == "report (1).pdf" for entry in audit_items))

    def test_upload_supports_utf8_filename_star_header(self) -> None:
        ws, _ = self._isolated_workspace()
        boundary = "----TowaFlowUtf8Boundary"
        encoded_name = quote("仕様書.txt")
        body = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="fallback.txt"; '
            f"filename*=UTF-8''{encoded_name}\r\n"
            f"Content-Type: text/plain\r\n\r\n"
            f"hello utf8\r\n"
            f"--{boundary}--\r\n"
        ).encode()
        status, data = self._upload_raw(ws, content_type=f"multipart/form-data; boundary={boundary}", body=body)
        self.assertEqual(status, 201)
        self.assertEqual(data["filename"], "仕様書.txt")
        self.assertEqual(data["relative_path"], ".towaflow/files/仕様書.txt")

    def test_upload_rejects_multiple_files_non_multipart_and_oversized_content_length(self) -> None:
        ws, work_dir = self._isolated_workspace()

        # Two files in one request -> 400 and no partial file left behind.
        ct_multi, body_multi = _build_multipart([("file", "one.txt", b"1"), ("file", "two.txt", b"2")])
        status_multi, data_multi = self._upload_raw(ws, content_type=ct_multi, body=body_multi)
        self.assertEqual(status_multi, 400)
        self.assertIn("one file", data_multi["error"]["message"])
        self.assertEqual(self.app.get(f"/workspaces/{ws}/files")["items"], [])
        files_dir = work_dir / ".towaflow" / "files"
        if files_dir.exists():
            self.assertEqual(list(files_dir.iterdir()), [])

        # Non-multipart Content-Type -> 400.
        status_json, _ = self._upload_raw(ws, content_type="application/json", body=b"{}")
        self.assertEqual(status_json, 400)

        # Oversized Content-Length (> 51 MiB) -> 413 too_large rejected immediately by middleware.
        conn = http.client.HTTPConnection("127.0.0.1", self.app.daemon.port, timeout=10)
        try:
            conn.putrequest("POST", f"/api/v1/workspaces/{ws}/files")
            conn.putheader("Authorization", f"Bearer {self.app.daemon.token}")
            conn.putheader("Content-Type", "multipart/form-data; boundary=----Huge")
            conn.putheader("Content-Length", str(52 * 1024 * 1024))
            conn.endheaders()
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 413)
            self.assertEqual(data["error"]["code"], "too_large")
        finally:
            conn.close()

    def test_viewer_can_list_files_but_cannot_upload(self) -> None:
        ws, _ = self._isolated_workspace()
        viewer = self.app.post("/tokens", {"name": self.unique("viewer"), "role": "viewer", "workspaces": [ws]})[
            "secret"
        ]
        user = self.app.post("/tokens", {"name": self.unique("user"), "role": "user", "workspaces": [ws]})["secret"]

        # Viewer cannot POST -> 403.
        ct, body = _build_multipart([("file", "note.txt", b"hi")])
        status_v, _ = self._upload_raw(ws, content_type=ct, body=body, token=viewer)
        self.assertEqual(status_v, 403)

        # User can POST -> 201.
        status_u, data_u = self._upload_raw(ws, content_type=ct, body=body, token=user)
        self.assertEqual(status_u, 201)
        self.assertEqual(data_u["filename"], "note.txt")

        # Viewer can GET -> 200.
        conn = http.client.HTTPConnection("127.0.0.1", self.app.daemon.port, timeout=10)
        try:
            conn.request("GET", f"/api/v1/workspaces/{ws}/files", headers={"Authorization": f"Bearer {viewer}"})
            resp = conn.getresponse()
            listed = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(resp.status, 200)
            self.assertEqual([item["filename"] for item in listed["items"]], ["note.txt"])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
