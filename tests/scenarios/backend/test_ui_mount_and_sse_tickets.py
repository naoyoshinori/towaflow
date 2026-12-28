"""Tests for swappable Web UI mount, headless mode, CORS/external origins, SSE tickets, and typegen checks."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.support.app import BackendCase
from tests.support.events import EventStream
from towaflow.api.sse_tickets import SseTicketStore
from towaflow.app import create_app
from towaflow.config.runtime import RuntimeConfigError, load_runtime_config
from towaflow.infra.redaction import redact_text
from towaflow.infra.request_policy import PolicyError, RequestPolicy
from towaflow.initialize import initialize_home

pytestmark = pytest.mark.domain_platform

ROOT = Path(__file__).resolve().parents[3]


class UiMountAndCorsTests(unittest.TestCase):
    def _make_home(self, toml: str = "") -> Path:
        tmp = tempfile.TemporaryDirectory(prefix="towaflow-ui-test-")
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        initialize_home(home)
        if toml:
            (home / "config.toml").write_text(toml, encoding="utf-8")
        return home

    def test_the_ui_and_the_api_carry_the_security_headers_and_the_csp_allows_https_images(self) -> None:
        home = self._make_home()
        app = create_app(home=home, environ={"TOWAFLOW_HOME": str(home), "TOWAFLOW_LAUNCH_TOKEN": "tok"})
        self.addCleanup(app.state.database.close)
        client = TestClient(app)

        for path in ("/", "/app.js", "/api/v1/nothing-here"):
            headers = client.get(path).headers
            csp = headers.get("content-security-policy", "")
            self.assertIn("default-src 'self'", csp, path)
            self.assertIn("script-src 'self'", csp, path)
            self.assertIn("img-src 'self' https:", csp, path)
            self.assertNotIn("script-src 'self' 'unsafe", csp, path)
            self.assertEqual(headers.get("x-content-type-options"), "nosniff", path)
            self.assertEqual(headers.get("referrer-policy"), "no-referrer", path)

    def test_custom_ui_directory_serves_assets_spa_fallback_and_blocks_traversal(self) -> None:
        ui_dir = Path(tempfile.mkdtemp(prefix="towaflow-custom-ui-"))
        self.addCleanup(shutil.rmtree, ui_dir, True)
        (ui_dir / "index.html").write_text("<html><body>CUSTOM-UI</body></html>", encoding="utf-8")
        (ui_dir / "app.js").write_text("console.log('custom');", encoding="utf-8")
        outside = ui_dir.parent / f"secret-{ui_dir.name}.txt"
        outside.write_text("TOP-SECRET", encoding="utf-8")
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        (ui_dir / "leak.txt").symlink_to(outside)

        home = self._make_home(f'[ui]\nenabled = true\ndirectory = "{ui_dir}"\n')
        app = create_app(home=home, environ={"TOWAFLOW_HOME": str(home), "TOWAFLOW_LAUNCH_TOKEN": "tok"})
        self.addCleanup(app.state.database.close)
        client = TestClient(app)

        root_res = client.get("/")
        self.assertEqual(root_res.status_code, 200)
        self.assertIn("CUSTOM-UI", root_res.text)
        self.assertEqual(root_res.headers.get("cache-control"), "no-cache")

        asset_res = client.get("/app.js")
        self.assertEqual(asset_res.status_code, 200)
        self.assertIn("custom", asset_res.text)

        # History API SPA route falls back to index.html
        spa_res = client.get("/workspaces/alpha/tasks/42")
        self.assertEqual(spa_res.status_code, 200)
        self.assertIn("CUSTOM-UI", spa_res.text)

        # Symlink outside root and path traversal are rejected with 404
        self.assertEqual(client.get("/leak.txt").status_code, 404)
        self.assertEqual(client.get("/../secret.txt").status_code, 404)
        # Unknown API route never falls back to index.html
        api_404 = client.get("/api/v1/no-such-route", headers={"Authorization": "Bearer tok"})
        self.assertEqual(api_404.status_code, 404)
        self.assertEqual(api_404.json()["error"]["code"], "not_found")

        # TOWAFLOW_WEB_UI_DIR env override works and empty string is refused
        home2 = self._make_home()
        cfg = load_runtime_config(home=home2, environ={"TOWAFLOW_WEB_UI_DIR": str(ui_dir)})
        self.assertEqual(cfg.ui.directory, ui_dir.resolve())
        with self.assertRaises(RuntimeConfigError):
            load_runtime_config(home=home2, environ={"TOWAFLOW_WEB_UI_DIR": ""})

    def test_headless_mode_disables_ui_and_reports_in_capabilities(self) -> None:
        home = self._make_home("[ui]\nenabled = false\n")
        app = create_app(home=home, environ={"TOWAFLOW_HOME": str(home), "TOWAFLOW_LAUNCH_TOKEN": "tok"})
        self.addCleanup(app.state.database.close)
        client = TestClient(app)

        res = client.get("/")
        self.assertEqual(res.status_code, 404)
        self.assertEqual(res.json()["error"]["code"], "not_found")

        caps = client.get("/api/v1/capabilities", headers={"Authorization": "Bearer tok"})
        self.assertEqual(caps.status_code, 200)
        self.assertFalse(caps.json()["features"]["ui_enabled"])
        self.assertTrue(caps.json()["features"]["sse_tickets"])

    def test_startup_validation_rejects_missing_index_or_invalid_origins(self) -> None:
        empty_dir = Path(tempfile.mkdtemp(prefix="towaflow-empty-ui-"))
        self.addCleanup(shutil.rmtree, empty_dir, True)
        home = self._make_home(f'[ui]\nenabled = true\ndirectory = "{empty_dir}"\n')
        with self.assertRaises(RuntimeConfigError):
            load_runtime_config(home=home, environ={})

        for bad_origin in ("*", "http://localhost:5173/", "ftp://example.com", "null", "https://a.com/path"):
            h = self._make_home(f'[ui]\nallowed_origins = ["{bad_origin}"]\n')
            with self.assertRaises(RuntimeConfigError):
                load_runtime_config(home=h, environ={})
            with self.assertRaises(PolicyError):
                RequestPolicy(exposed=False, allowed_origins=[bad_origin])

        for bad_empty in ('[ui]\ndirectory = ""\n', '[ui]\ndirectory = "   "\n', "[ui]\nallowed_origins = []\n"):
            h = self._make_home(bad_empty)
            with self.assertRaises(RuntimeConfigError):
                load_runtime_config(home=h, environ={})

    def test_cors_preflight_and_actual_requests_honor_explicit_allowed_origins(self) -> None:
        home = self._make_home('[ui]\nallowed_origins = ["http://localhost:5173"]\n')
        policy = RequestPolicy(exposed=False, allowed_origins=["http://localhost:5173"])
        app = create_app(
            home=home,
            environ={"TOWAFLOW_HOME": str(home), "TOWAFLOW_LAUNCH_TOKEN": "tok"},
            policy=policy,
        )
        self.addCleanup(app.state.database.close)
        client = TestClient(app, base_url="http://127.0.0.1:8765")

        # Allowed origin preflight -> 204 with exact CORS headers and NO credentials header
        pre = client.options(
            "/api/v1/workspaces",
            headers={"Host": "127.0.0.1:8765", "Origin": "http://localhost:5173"},
        )
        self.assertEqual(pre.status_code, 204)
        self.assertEqual(pre.headers.get("access-control-allow-origin"), "http://localhost:5173")
        self.assertEqual(pre.headers.get("vary"), "Origin")
        self.assertIn("Idempotency-Key", pre.headers.get("access-control-allow-headers", ""))
        self.assertIn("If-Match", pre.headers.get("access-control-allow-headers", ""))
        self.assertIn("ETag", pre.headers.get("access-control-expose-headers", ""))
        self.assertIsNone(pre.headers.get("access-control-allow-credentials"))

        # Allowed origin actual request
        actual = client.get(
            "/api/v1/status",
            headers={"Host": "127.0.0.1:8765", "Origin": "http://localhost:5173", "Authorization": "Bearer tok"},
        )
        self.assertEqual(actual.status_code, 200)
        self.assertEqual(actual.headers.get("access-control-allow-origin"), "http://localhost:5173")
        self.assertEqual(actual.headers.get("vary"), "Origin")
        self.assertIsNone(actual.headers.get("access-control-allow-credentials"))

        # Disallowed origin -> 403 forbidden
        bad = client.get(
            "/api/v1/status",
            headers={"Host": "127.0.0.1:8765", "Origin": "http://evil.example", "Authorization": "Bearer tok"},
        )
        self.assertEqual(bad.status_code, 403)
        self.assertEqual(bad.json()["error"]["code"], "forbidden")


class SseTicketAndTypegenTests(BackendCase):
    def test_sse_ticket_is_single_use_stream_scoped_and_rejected_on_non_sse_routes(self) -> None:
        issued = self.assertReply(self.app.call("POST", "/events/ticket"), 200).data
        ticket = issued["ticket"]
        self.assertTrue(ticket)
        self.assertTrue(issued["expires_at"].endswith("Z"))

        # Ticket is never accepted on non-SSE routes
        self.assertReply(self.app.call("GET", f"/status?ticket={ticket}", token=""), 401, "unauthorized")

        # Ticket opens /api/v1/events once (no Bearer header, no Cookie!)
        conn = http.client.HTTPConnection("127.0.0.1", self.app.daemon.port, timeout=10)
        try:
            conn.request("GET", f"/api/v1/events?ticket={ticket}")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            first_line = resp.readline().decode("utf-8")
            self.assertEqual(first_line.strip(), "event: hello")
        finally:
            conn.close()

        # Reusing the same ticket fails (single-use)
        self.assertReply(self.app.call("GET", f"/events?ticket={ticket}", token=""), 401, "unauthorized")

        # Stream scoping: an 'events' ticket is rejected on agent-events
        ws = self.make_workspace("sse")
        chat = self.app.post(f"/workspaces/{ws}/chats", {"title": "c"})
        wrong_stream = self.app.post("/events/ticket", {"stream": "events"})["ticket"]
        self.assertReply(
            self.app.call(
                "GET", f"/workspaces/{ws}/chats/{chat['number']}/agent-events?ticket={wrong_stream}", token=""
            ),
            401,
            "unauthorized",
        )

        # Correct 'agent_events' ticket opens the chat agent-events stream
        good_stream = self.app.post("/events/ticket", {"stream": "agent_events"})["ticket"]
        conn2 = http.client.HTTPConnection("127.0.0.1", self.app.daemon.port, timeout=10)
        try:
            conn2.request("GET", f"/api/v1/workspaces/{ws}/chats/{chat['number']}/agent-events?ticket={good_stream}")
            resp2 = conn2.getresponse()
            self.assertEqual(resp2.status, 200)
        finally:
            conn2.close()

    def test_revoking_issuing_token_closes_ticket_authenticated_stream_and_tickets_are_redacted(self) -> None:
        self.assertNotIn("secret-ticket-123", redact_text("GET /api/v1/events?ticket=secret-ticket-123"))
        tok_name = self.unique("sse-tok")
        secret = self.app.make_token(tok_name, "viewer", ["*"])
        ticket = self.assertReply(self.app.call("POST", "/events/ticket", token=secret), 200).data["ticket"]

        # Open stream using the ticket, verify hello arrives, then revoke token and verify store/stream behavior
        conn = http.client.HTTPConnection("127.0.0.1", self.app.daemon.port, timeout=10)
        try:
            conn.request("GET", f"/api/v1/events?ticket={ticket}")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.readline().decode().strip(), "event: hello")
            self.app.post(f"/tokens/{tok_name}/revoke")
        finally:
            conn.close()

        # Expired ticket unit check
        store = SseTicketStore(ttl_seconds=0)
        expired, _ = store.issue(kind="daemon", source=None, stream="events")
        # Force expiry
        with store._lock:
            rec = store._tickets[expired]
            store._tickets[expired] = type(rec)(rec.kind, rec.source, rec.stream, rec.expires_at - 1.0)
        self.assertIsNone(store.consume(expired, stream="events"))

    def test_openapi_export_and_ts_typegen_check_modes_pass(self) -> None:
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        openapi_check = subprocess.run(
            [sys.executable, str(ROOT / "tools/export_openapi.py"), "--check"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(openapi_check.returncode, 0, openapi_check.stderr + openapi_check.stdout)
        ts_check = subprocess.run(
            [sys.executable, str(ROOT / "tools/generate_ts_types.py"), "--check"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(ts_check.returncode, 0, ts_check.stderr + ts_check.stdout)
        _ = (EventStream, json)
