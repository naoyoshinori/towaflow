"""Regression tests for Security Batch (0121): middleware, TLS verification, SSE headers, permission policy,
and O_NOFOLLOW."""

from __future__ import annotations

import asyncio
import json
import os
import ssl
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from towaflow.api.authentication import Authenticator
from towaflow.api.middleware import MAX_REQUEST_BYTES, ApiMiddleware
from towaflow.app import create_app
from towaflow.database import Database
from towaflow.database.core import create_database
from towaflow.execution.turn_credentials import ENV_TLS_CERT, Endpoint, TurnCredentials
from towaflow.infra.auth import DaemonInfo, write_daemon_file
from towaflow.infra.job_artifacts import artifact_directory, write_text
from towaflow.infra.permission_policy import extract_permission_rule
from towaflow.infra.work_directory import WorkDirectoryLock
from towaflow_runtime.mcp_server import Bridge, BridgeError
from towaflow.services.job_logs import JobLogService, JobLogUnavailable
from towaflow.services.jobs import JobService
from towaflow.services.queues import QueueService
from towaflow.services.sessions import Sessions
from towaflow.services.tasks import TaskService
from towaflow.services.tokens import TokenService
from towaflow.services.workspaces import WorkspaceService

pytestmark = [pytest.mark.domain_platform, pytest.mark.domain_agent_acl, pytest.mark.domain_workspace]


class MiddlewareAndHeaderSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.work_dir = self.root / "work"
        self.work_dir.mkdir()
        create_database(self.home / "towaflow.db")
        self.app = create_app(home=self.home)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        WorkspaceService(self.app.state.database).create(
            name="demo", display_name="Demo", work_directory=str(self.work_dir)
        )
        token = TokenService(self.app.state.database).create(
            name="admin",
            role="admin",
            workspaces=["*"],
        )
        self.headers = {"Authorization": f"Bearer {token.secret}"}

    def tearDown(self) -> None:
        self.app.state.chat_agent.request_shutdown()
        self.app.state.chat_agent.wait_idle(timeout=5)
        self.app.state.acp_pool.request_shutdown()
        self.app.state.database.close()
        self._tmp.cleanup()

    def test_unicode_or_malformed_content_length_returns_400(self) -> None:
        async def _call_asgi(raw_headers: list[tuple[bytes, bytes]], body: bytes = b"{}") -> tuple[int, dict]:
            app = FastAPI()

            @app.post("/api/v1/echo")
            async def echo():
                return {"ok": True}

            mw = ApiMiddleware(
                app,
                authenticator=Authenticator(launch_token="secret", tokens=None, sessions=Sessions()),
                workspace_id=lambda _name: None,
            )
            sent: list[dict] = []
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/api/v1/echo",
                "raw_path": b"/api/v1/echo",
                "query_string": b"",
                "headers": raw_headers,
                "client": ("127.0.0.1", 12345),
                "server": ("127.0.0.1", 8765),
            }
            delivered = False

            async def receive() -> dict:
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return {"type": "http.disconnect"}

            async def send(message: dict) -> None:
                sent.append(message)

            await mw(scope, receive, send)
            status = sent[0]["status"]
            payload = json.loads(b"".join(m.get("body", b"") for m in sent[1:]).decode("utf-8"))
            return status, payload

        for bad_len in (b"\xc2\xb2", b"-1", b"abc", b""):
            status, payload = asyncio.run(_call_asgi([(b"host", b"127.0.0.1:8765"), (b"content-length", bad_len)]))
            self.assertEqual(status, 400, f"failed for {bad_len!r}")
            self.assertEqual(payload["error"]["code"], "invalid_request")

        # Duplicate Content-Length headers -> 400
        status_dup, payload_dup = asyncio.run(
            _call_asgi([(b"host", b"127.0.0.1:8765"), (b"content-length", b"2"), (b"content-length", b"2")])
        )
        self.assertEqual(status_dup, 400)
        self.assertEqual(payload_dup["error"]["code"], "invalid_request")

        # Lying Content-Length smaller than actual body (> MAX_REQUEST_BYTES) -> 413
        oversized = b"x" * (MAX_REQUEST_BYTES + 1)
        status_big, payload_big = asyncio.run(
            _call_asgi([(b"host", b"127.0.0.1:8765"), (b"content-length", b"10")], body=oversized)
        )
        self.assertEqual(status_big, 413)
        self.assertEqual(payload_big["error"]["code"], "too_large")

    def test_last_event_id_with_unicode_digits_does_not_500(self) -> None:
        chat = self.client.post("/api/v1/workspaces/demo/chats", headers=self.headers, json={}).json()

        # Invoke the ASGI app directly with a raw non-ASCII Last-Event-ID (e.g., UTF-8 '²')
        async def _call_sse() -> int:
            sent: list[dict] = []
            path = f"/api/v1/workspaces/demo/chats/{chat['number']}/agent-events"
            scope = {
                "type": "http",
                "asgi": {"version": "3.0"},
                "http_version": "1.1",
                "method": "GET",
                "scheme": "http",
                "path": path,
                "raw_path": path.encode("ascii"),
                "query_string": b"",
                "headers": [
                    (b"host", b"127.0.0.1:8765"),
                    (b"authorization", self.headers["Authorization"].encode("ascii")),
                    (b"last-event-id", b"\xc2\xb2"),
                ],
                "client": ("127.0.0.1", 12345),
                "server": ("127.0.0.1", 8765),
            }
            calls = 0

            async def receive() -> dict:
                nonlocal calls
                calls += 1
                if calls == 1:
                    return {"type": "http.request", "body": b"", "more_body": False}
                await asyncio.sleep(0.05)
                return {"type": "http.disconnect"}

            async def send(message: dict) -> None:
                sent.append(message)

            self.app.state.turns.close_all()
            await self.app(scope, receive, send)
            return sent[0]["status"]

        self.assertEqual(asyncio.run(_call_sse()), 200)


class McpTlsAndCredentialsTests(unittest.TestCase):
    def test_turn_credentials_propagate_tls_cert_and_bridge_verifies_tls(self) -> None:
        creds = TurnCredentials()
        creds.endpoint = Endpoint("https://127.0.0.1:8443", "localhost:8443", tls_cert="/tmp/daemon.crt")
        env = creds.environment("tok-1")
        self.assertEqual(env[ENV_TLS_CERT], "/tmp/daemon.crt")

        bridge = Bridge.from_environment(env)
        self.assertEqual(bridge.tls_cert, "/tmp/daemon.crt")

        # Missing/unreadable cafile fails closed with BridgeError
        with self.assertRaisesRegex(BridgeError, "cannot reach TowaFlow"):
            bridge._call("GET", "/tasks")

        # When cafile is valid, ssl.create_default_context(cafile=...) is used with verification enabled
        fake_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with (
            mock.patch("towaflow_runtime.mcp_server.ssl.create_default_context", return_value=fake_ctx) as ctx_mock,
            mock.patch("towaflow_runtime.mcp_server.http.client.HTTPSConnection") as conn_cls,
        ):
            conn = conn_cls.return_value
            conn.getresponse.return_value = SimpleNamespace(status=200, read=lambda: b'{"ok":true}')
            data = bridge._call("GET", "/tasks")
            self.assertEqual(data, {"ok": True})
            ctx_mock.assert_called_once_with(cafile="/tmp/daemon.crt")
            self.assertTrue(fake_ctx.check_hostname)
            self.assertEqual(fake_ctx.verify_mode, ssl.CERT_REQUIRED)


class PermissionAndFileSafetyTests(unittest.TestCase):
    def test_execute_permission_rule_does_not_fallback_to_title(self) -> None:
        tool_call = {"toolCallId": "c1", "kind": "execute", "title": "rm -rf /"}
        self.assertIsNone(extract_permission_rule(tool_call, cwd=None))

    def test_write_daemon_file_ignores_stale_daemon_tmp_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp) / "state"
            state_dir.mkdir(mode=0o700)
            victim = Path(tmp) / "victim.txt"
            victim.write_text("do-not-touch", encoding="utf-8")
            os.symlink(victim, state_dir / "daemon.tmp")

            info = DaemonInfo(port=8765, pid=12345, startup_token="tok")
            written = write_daemon_file(state_dir, info)
            self.assertTrue(written.is_file())
            self.assertEqual(victim.read_text(encoding="utf-8"), "do-not-touch")

    def test_work_directory_lock_and_job_logs_reject_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_dir = root / "state"
            work_dir = root / "work"
            work_dir.mkdir()

            lock = WorkDirectoryLock(state_dir, work_dir)
            lock.path.parent.mkdir(parents=True, exist_ok=True)
            target = root / "outside.lock"
            target.write_text("", encoding="utf-8")
            os.symlink(target, lock.path)
            if hasattr(os, "O_NOFOLLOW"):
                with self.assertRaises(OSError), lock:
                    pass

            # JobLogService rejects symlinked log file and reads normal log file cleanly
            create_database(state_dir / "towaflow.db")
            db = Database(state_dir / "towaflow.db")
            try:
                ws_svc = WorkspaceService(db)
                job_svc = JobService(db)
                log_svc = JobLogService(ws_svc, job_svc)
                ws_svc.create(name="demo", display_name="Demo", work_directory=str(work_dir))
                task = TaskService(db).create("demo", title="t", content="c")
                queue = QueueService(db).create("demo", name="q")
                job = job_svc.create("demo", task_number=task.number, queue_number=queue.number)
                art_dir = artifact_directory(str(work_dir), "demo", job.number, create=True)
                write_text(art_dir, "workflow.log", "hello log\n")
                chunk = log_svc.read("demo", job.number, source="workflow")
                self.assertEqual(chunk.text, "hello log\n")

                # Replace summary.json with a symlink -> rejected
                outside_secret = root / "secret.json"
                outside_secret.write_text('{"secret":1}', encoding="utf-8")
                os.symlink(outside_secret, art_dir / "summary.json")
                with self.assertRaises(JobLogUnavailable):
                    log_svc.read("demo", job.number, source="summary")
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
