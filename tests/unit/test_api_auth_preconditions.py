"""Regression tests for Batch 8: API auth, 500 prevention, preconditions, and security fixes."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from towaflow.api import concurrency
from towaflow.api.authentication import Authenticator
from towaflow.api.sse_tickets import SseTicketStore, TicketRecord
from towaflow.api.static import mount_web_ui
from towaflow.app import create_app
from towaflow.database import Database
from towaflow.database.core import create_database
from towaflow.infra.redaction import MASK, redact_mapping, redact_value
from towaflow.services.sessions import COOKIE, Sessions
from towaflow.services.tokens import TokenService
from towaflow.services.workspace_validation import WorkspaceError, normalize_work_directory
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_platform


class ApiAuthPreconditionsSecurityFixesTest(unittest.TestCase):
    def test_still_valid_uses_atomic_session_peek_preventing_toctou(self) -> None:
        now = [100.0]
        sessions = Sessions(lifetime=3600, idle=300, clock=lambda: now[0])

        with tempfile.TemporaryDirectory() as tmp:
            db = Database.create(Path(tmp) / "towaflow.db")
            self.addCleanup(db.close)
            tokens = TokenService(db)
            tokens.create(name="issued-token", role="admin")
            authenticator = Authenticator(launch_token="launch-secret", tokens=tokens, sessions=sessions)

            sid = sessions.create("issued-token")
            cookie_req = Request(
                {
                    "type": "http",
                    "method": "GET",
                    "path": "/api/v1/events",
                    "headers": [(b"cookie", f"{COOKIE}={sid}".encode())],
                }
            )
            self.assertTrue(authenticator.still_valid(cookie_req))

            # Even if the session is ended, still_valid MUST return False (never treat None source as daemon)
            sessions.end(sid)
            self.assertEqual(sessions.peek(sid), (False, None))
            self.assertFalse(authenticator.still_valid(cookie_req))

            # SSE ticket bound to a session that expires
            sid2 = sessions.create("issued-token")
            ticket_req = Request({"type": "http", "method": "GET", "path": "/api/v1/events", "headers": []})
            ticket_req.state.sse_ticket_record = TicketRecord("session", sid2, "events", 9999.0)
            self.assertTrue(authenticator.still_valid(ticket_req))
            now[0] += 400.0  # past idle limit
            self.assertEqual(sessions.peek(sid2), (False, None))
            self.assertFalse(authenticator.still_valid(ticket_req))

    def test_static_web_ui_returns_404_instead_of_500_for_malformed_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "index.html").write_text("<html>ok</html>", encoding="utf-8")
            app = FastAPI()
            mount_web_ui(app, enabled=True, directory=root)
            client = TestClient(app, raise_server_exceptions=False)

            # Segment exceeding OS NAME_MAX (255 bytes) triggers OSError ENAMETOOLONG on resolve/is_file
            long_segment = "a" * 400 + ".js"
            res_long = client.get(f"/{long_segment}")
            self.assertEqual(res_long.status_code, 404)

            # Encoded NUL byte in path
            res_nul = client.get("/foo%00bar.js")
            self.assertEqual(res_nul.status_code, 404)

    def test_normalize_work_directory_wraps_malformed_path_errors_as_workspace_error(self) -> None:
        with self.assertRaises(WorkspaceError):
            normalize_work_directory("/tmp/bad\x00path")

        with (
            mock.patch.object(Path, "expanduser", side_effect=RuntimeError("cannot determine home")),
            self.assertRaises(WorkspaceError),
        ):
            normalize_work_directory("~/some-dir")

    def test_sessions_and_sse_tickets_enforce_capacity_caps(self) -> None:
        now = [10.0]
        sessions = Sessions(lifetime=3600, idle=300, max_sessions=2, clock=lambda: now[0])
        s1 = sessions.create("t1")
        now[0] += 1.0
        s2 = sessions.create("t2")
        now[0] += 1.0
        # Touch s1 so s2 becomes the least-recently-seen
        self.assertIsNotNone(sessions.get(s1))
        now[0] += 1.0
        s3 = sessions.create("t3")
        self.assertEqual(len(sessions), 2)
        self.assertTrue(sessions.alive(s1))
        self.assertFalse(sessions.alive(s2))
        self.assertTrue(sessions.alive(s3))

        tickets = SseTicketStore(ttl_seconds=60, max_tickets=2)
        t1, _ = tickets.issue(kind="daemon", source=None, stream="events")
        t2, _ = tickets.issue(kind="daemon", source=None, stream="events")
        t3, _ = tickets.issue(kind="daemon", source=None, stream="events")
        self.assertIsNone(tickets.consume(t1, stream="events"))
        self.assertIsNotNone(tickets.consume(t2, stream="events"))
        self.assertIsNotNone(tickets.consume(t3, stream="events"))

    def test_expected_version_from_removed_and_redaction_propagates_sensitive_keys(self) -> None:
        self.assertFalse(hasattr(concurrency, "expected_version_from"))

        payload = {
            "entries": [
                {"custom_secret": "top-secret-1", "normal": "ok"},
                ("nested", {"custom_secret": "top-secret-2"}),
            ]
        }
        # Pass a generator to verify sensitive_keys is not exhausted across elements
        keys = (k for k in ["custom_secret"])
        redacted = redact_mapping(payload, sensitive_keys=keys)
        self.assertEqual(redacted["entries"][0]["custom_secret"], MASK)
        self.assertEqual(redacted["entries"][0]["normal"], "ok")
        self.assertEqual(redacted["entries"][1][1]["custom_secret"], MASK)

        redacted_list = redact_value([{"custom_secret": "s3"}], sensitive_keys=["custom_secret"])
        self.assertEqual(redacted_list[0]["custom_secret"], MASK)


class ApiRoutesPreconditionAndSecurityTest(unittest.TestCase):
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

    def test_agents_md_and_memory_if_match_edge_cases(self) -> None:
        # Empty If-Match on AGENTS.md -> 412
        res_empty = self.client.put(
            "/api/v1/workspaces/demo/agents-md",
            headers={**self.headers, "If-Match": "   "},
            json={"content": "hello"},
        )
        self.assertEqual(res_empty.status_code, 412, res_empty.text)

        # Create AGENTS.md
        res_create = self.client.put(
            "/api/v1/workspaces/demo/agents-md",
            headers=self.headers,
            json={"content": "# v1\n", "expected_sha256": None, "force": False},
        )
        self.assertEqual(res_create.status_code, 200, res_create.text)
        sha1 = hashlib.sha256(b"# v1\n").hexdigest()

        # Conflicting If-Match and expected_sha256 -> 400 validation error
        res_conflict_hdr = self.client.put(
            "/api/v1/workspaces/demo/agents-md",
            headers={**self.headers, "If-Match": f'"{sha1}"'},
            json={"content": "# v2\n", "expected_sha256": "0" * 64},
        )
        self.assertEqual(res_conflict_hdr.status_code, 400, res_conflict_hdr.text)

        # DELETE existing AGENTS.md without expected_sha256 or with If-Match: "missing" -> 409 Conflict
        res_del_no_hash = self.client.delete("/api/v1/workspaces/demo/agents-md", headers=self.headers)
        self.assertEqual(res_del_no_hash.status_code, 409, res_del_no_hash.text)
        res_del_missing = self.client.delete(
            "/api/v1/workspaces/demo/agents-md",
            headers={**self.headers, "If-Match": '"missing"'},
        )
        self.assertEqual(res_del_missing.status_code, 409, res_del_missing.text)
        self.assertTrue((self.work_dir / "AGENTS.md").is_file())

        # DELETE with force=true succeeds
        res_del_force = self.client.delete("/api/v1/workspaces/demo/agents-md?force=true", headers=self.headers)
        self.assertEqual(res_del_force.status_code, 200, res_del_force.text)
        self.assertFalse((self.work_dir / "AGENTS.md").exists())

    def test_trailing_newline_workspace_name_and_https_logout_secure_cookie(self) -> None:
        # Trailing newline in workspace name must be treated as malformed (400), not matched by regex $
        res_nl = self.client.get("/api/v1/workspaces/demo%0A", headers=self.headers)
        self.assertEqual(res_nl.status_code, 400, res_nl.text)

        # HTTPS logout must include Secure attribute on Set-Cookie
        https_client = TestClient(self.app, base_url="https://testserver", raise_server_exceptions=False)
        res_logout = https_client.post("/api/v1/auth/logout", headers=self.headers)
        self.assertEqual(res_logout.status_code, 200, res_logout.text)
        set_cookie = res_logout.headers.get("set-cookie", "")
        self.assertIn("Secure", set_cookie)


if __name__ == "__main__":
    unittest.main()
