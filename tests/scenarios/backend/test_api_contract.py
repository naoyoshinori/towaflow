"""Web API v1 contract tests: capabilities, ETag/If-Match (412), Idempotency-Key, opaque cursors,
Workspace sub-resources, system defaults, and client-preferences."""

from __future__ import annotations

import sqlite3
import threading
import time
from unittest import mock

from towaflow.services.idempotency import IdempotencyService
from contextlib import contextmanager

import pytest

from tests.support.agents import add_agent, add_workflow
from tests.support.app import BackendCase

pytestmark = [pytest.mark.domain_architecture, pytest.mark.domain_platform]


class ApiContractTests(BackendCase):
    @contextmanager
    def database_write_locked(self):
        """Another writer holds the Database's write lock for as long as the block runs."""
        connection = sqlite3.connect(self.app.daemon.home / "towaflow.db", isolation_level=None, timeout=1)
        connection.execute("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            connection.execute("ROLLBACK")
            connection.close()

    def test_capabilities_exposes_versions_features_limits_and_enums(self) -> None:
        caps = self.assertReply(self.app.call("GET", "/capabilities"), 200).data
        self.assertEqual(caps["api_version"], "v1")
        self.assertIsInstance(caps["schema_version"], int)
        self.assertTrue(caps["server_version"])
        self.assertTrue(caps["features"]["etag"])
        self.assertTrue(caps["features"]["idempotency_key"])
        self.assertGreater(caps["limits"]["max_request_bytes"], 0)
        self.assertEqual(caps["limits"]["max_text_chars"], 16000)
        self.assertEqual(caps["limits"]["max_acp_prompt_bytes"], 256 * 1024)
        self.assertEqual(caps["limits"]["max_command_prompt_bytes"], 64 * 1024)
        self.assertEqual(caps["limits"]["max_command_prompt_chars"], 16000)
        self.assertIn("acp", caps["enums"]["agent_types"])
        self.assertIn("request_event", caps["enums"]["message_kinds"])
        self.assertIn("configuration_issue", caps["enums"]["notification_kinds"])

        # Any authenticated token (even viewer) may read /capabilities
        viewer_tok = self.app.make_token(self.unique("cap-view"), "viewer", ["*"])
        self.assertReply(self.app.call("GET", "/capabilities", token=viewer_tok), 200)
        self.assertReply(self.app.call("GET", "/capabilities", token=""), 401, "unauthorized")

    def test_etag_and_if_match_enforce_optimistic_concurrency_with_412(self) -> None:
        ws = self.make_workspace("etag")
        # Workspace ETag
        status, headers, data = self.app.raw(
            "GET", f"/workspaces/{ws}", headers={"Authorization": f"Bearer {self.app.daemon.token}"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(headers["ETag"], f'"v{data["version"]}"')
        self.assertNotIn("id", data)

        # Matching If-Match succeeds and bumps version
        updated = self.assertReply(
            self.app.call("PATCH", f"/workspaces/{ws}", {"display_name": "New Title"}, headers={"If-Match": '"v1"'}),
            200,
        ).data
        self.assertEqual(updated["version"], 2)

        # Stale If-Match returns 412 precondition_failed
        self.assertReply(
            self.app.call("PATCH", f"/workspaces/{ws}", {"display_name": "Stale"}, headers={"If-Match": '"v1"'}),
            412,
            "precondition_failed",
        )
        self.assertEqual(self.app.get(f"/workspaces/{ws}")["display_name"], "New Title")

        # Task ETag on GET / PATCH / DELETE
        task = self.app.post(f"/workspaces/{ws}/tasks", {"title": "T1", "content": "c"})
        self.assertEqual(task["version"], 1)
        self.assertNotIn("id", task)
        self.assertReply(
            self.app.call(
                "PATCH", f"/workspaces/{ws}/tasks/{task['number']}", {"title": "T2"}, headers={"If-Match": '"v1"'}
            ),
            200,
        )
        self.assertReply(
            self.app.call("DELETE", f"/workspaces/{ws}/tasks/{task['number']}", headers={"If-Match": '"v1"'}),
            412,
            "precondition_failed",
        )
        self.assertReply(
            self.app.call("DELETE", f"/workspaces/{ws}/tasks/{task['number']}", headers={"If-Match": '"v2"'}),
            204,
        )

    def test_idempotency_key_replays_conflicts_and_excludes_tokens(self) -> None:
        ws = self.make_workspace("idem")
        key = self.unique("idem-key")
        body = {"title": "Created once", "content": "body"}

        status1, headers1, data1 = self.app.raw(
            "POST",
            f"/workspaces/{ws}/tasks",
            body,
            headers={"Authorization": f"Bearer {self.app.daemon.token}", "Idempotency-Key": key},
        )
        self.assertEqual(status1, 201)
        self.assertIsNone(headers1.get("Idempotency-Replayed"))

        # Identical replay returns exact same Task number and Idempotency-Replayed: true
        status2, headers2, data2 = self.app.raw(
            "POST",
            f"/workspaces/{ws}/tasks",
            body,
            headers={"Authorization": f"Bearer {self.app.daemon.token}", "Idempotency-Key": key},
        )
        self.assertEqual(status2, 201)
        self.assertEqual(headers2.get("Idempotency-Replayed"), "true")
        self.assertEqual(data2["number"], data1["number"])
        self.assertEqual(self.app.get(f"/workspaces/{ws}/tasks")["total"], 1)

        # Reusing the same key with a different body is 409 conflict
        self.assertReply(
            self.app.call(
                "POST",
                f"/workspaces/{ws}/tasks",
                {"title": "Different body", "content": "x"},
                headers={"Idempotency-Key": key},
            ),
            409,
            "conflict",
        )

        # Malformed Idempotency-Key is 400 invalid_request
        self.assertReply(
            self.app.call("POST", f"/workspaces/{ws}/tasks", body, headers={"Idempotency-Key": "x" * 129}),
            400,
            "invalid_request",
        )

        # /tokens is explicitly excluded from Idempotency-Key response caching
        tok_name = self.unique("tok-excl")
        tok_key = self.unique("tok-idem")
        tok_body = {"name": tok_name, "role": "viewer", "workspaces": ["*"]}
        self.assertReply(self.app.call("POST", "/tokens", tok_body, headers={"Idempotency-Key": tok_key}), 201)
        # Second call with same Idempotency-Key executes normally and hits 409 duplicate name (not replayed secret)
        self.assertReply(
            self.app.call("POST", "/tokens", tok_body, headers={"Idempotency-Key": tok_key}), 409, "conflict"
        )

    def test_opaque_cursor_pagination_and_validation_on_chats_and_knowledge(self) -> None:
        ws = self.make_workspace("cur")
        for i in range(3):
            self.app.post(f"/workspaces/{ws}/chats", {"title": f"C{i}"})

        page1 = self.app.get(f"/workspaces/{ws}/chats?pinned=false&limit=2")
        self.assertEqual(len(page1["items"]), 2)
        self.assertTrue(page1["page_info"]["has_more"])
        cursor = page1["page_info"]["next_cursor"]
        self.assertIsInstance(cursor, str)

        page2 = self.app.get(f"/workspaces/{ws}/chats?pinned=false&limit=2&cursor={cursor}")
        self.assertEqual(len(page2["items"]), 1)
        self.assertFalse(page2["page_info"]["has_more"])
        self.assertIsNone(page2["page_info"]["next_cursor"])

        # Invalid cursor is 400 invalid_request on both chats and knowledge
        for bad in ("not-base64!!!", "e30", "eyJ1IjoiMjAyNi0xMS0yNiIsImsiOjF9"):
            self.assertReply(self.app.call("GET", f"/workspaces/{ws}/chats?pinned=false&cursor={bad}"), 400)
            self.assertReply(self.app.call("GET", f"/knowledge?cursor={bad}"), 400)

    def test_workspace_subresources_and_system_defaults_and_client_preferences(self) -> None:
        ag = add_agent(self.app, self.unique("ag"), "ok")
        ws = self.make_workspace("sub")
        wf = add_workflow(self.app, ws, self.unique("wf"))

        # Queue preset and workflow references
        preset = self.app.post("/agent-presets", {"name": f"Preset {ag}", "agent_tool_name": ag})
        q = self.app.patch(f"/workspaces/{ws}/queues/1", {"preset_id": preset["id"], "workflow_name": wf})
        self.assertEqual(q["preset"], {"id": preset["id"], "name": preset["name"], "status": "ok"})
        self.assertEqual(q["workflow"], {"name": wf, "display_name": wf, "status": "ok"})

        # Deleting the preset or workflow clears the Queue reference cleanly back to None
        self.assertReply(self.app.call("DELETE", f"/agent-presets/{preset['id']}"), 204)
        self.assertReply(self.app.call("DELETE", f"/workspaces/{ws}/workflows/{wf}"), 204)
        after = self.app.get(f"/workspaces/{ws}/queues/1")
        self.assertIsNone(after["preset"])
        self.assertIsNone(after["workflow"])

        # Workspace permissions sub-resource
        rules = self.app.get(f"/workspaces/{ws}/permissions")["items"]
        self.assertEqual(len(rules), 8)  # the tools of TowaFlow, which a new Workspace starts with
        self.assertReply(self.app.call("DELETE", f"/workspaces/{ws}/permissions/{rules[0]['id']}"), 204)
        self.assertEqual(len(self.app.get(f"/workspaces/{ws}/permissions")["items"]), 7)

        # Client preferences permissions: read=viewer, write=user
        ns = "com.example.ui"
        viewer_tok = self.app.make_token(self.unique("cp-view"), "viewer", ["*"])
        user_tok = self.app.make_token(self.unique("cp-user"), "user", ["*"])
        self.assertReply(self.app.call("GET", f"/client-preferences/{ns}", token=viewer_tok), 200)
        self.assertReply(
            self.app.call("PATCH", f"/client-preferences/{ns}", {"values": {"theme": "dark"}}, token=viewer_tok),
            403,
            "forbidden",
        )
        saved = self.assertReply(
            self.app.call("PATCH", f"/client-preferences/{ns}", {"values": {"theme": "dark"}}, token=user_tok), 200
        ).data
        self.assertEqual(saved["values"], {"theme": "dark"})
        self.assertReply(self.app.call("DELETE", f"/client-preferences/{ns}/theme", token=user_tok), 204)
        self.assertEqual(self.app.get(f"/client-preferences/{ns}")["values"], {})

    def test_concurrent_requests_with_one_idempotency_key_create_once(self) -> None:
        ws = self.make_workspace("race")
        headers = {"Authorization": f"Bearer {self.app.daemon.token}", "Idempotency-Key": self.unique("race-key")}
        body = {"title": "Created once", "content": "body"}
        results: list = [None] * 5

        def send(index: int) -> None:
            results[index] = self.app.raw("POST", f"/workspaces/{ws}/tasks", body, headers=headers)

        arrived_lock = threading.Lock()
        arrived_count = 0
        all_arrived = threading.Event()
        original_reserve = IdempotencyService.reserve

        def observed_reserve(store, *args, **kwargs):
            nonlocal arrived_count
            with arrived_lock:
                arrived_count += 1
                if arrived_count >= len(results):
                    all_arrived.set()
            return original_reserve(store, *args, **kwargs)

        threads = [threading.Thread(target=send, args=(index,)) for index in range(len(results))]
        with (
            mock.patch.object(IdempotencyService, "reserve", observed_reserve),
            self.database_write_locked(),
        ):
            for thread in threads:
                thread.start()
            self.assertTrue(all_arrived.wait(timeout=5.0), "concurrent requests did not reach idempotency reserve")
        for thread in threads:
            thread.join(15)
        statuses = [result[0] for result in results]
        self.assertTrue(set(statuses) <= {201, 409}, statuses)
        created = [result[2]["number"] for result in results if result[0] == 201]
        self.assertGreaterEqual(len(created), 1)
        self.assertEqual(len(set(created)), 1)
        for status, _headers, data in results:
            if status == 409:
                self.assertEqual(data["error"]["code"], "conflict")
        self.assertEqual(self.app.get(f"/workspaces/{ws}/tasks")["total"], 1)

    def test_failed_request_releases_its_idempotency_key(self) -> None:
        ws = self.make_workspace("release")
        key = self.unique("release-key")
        bad = {"content": "no title"}
        good = {"title": "Now valid", "content": "body"}
        for _ in range(2):
            self.assertReply(
                self.app.call("POST", f"/workspaces/{ws}/tasks", bad, headers={"Idempotency-Key": key}),
                400,
                "invalid_request",
            )
        first = self.app.raw(
            "POST",
            f"/workspaces/{ws}/tasks",
            good,
            headers={"Authorization": f"Bearer {self.app.daemon.token}", "Idempotency-Key": key},
        )
        self.assertEqual(first[0], 201)
        replay = self.app.raw(
            "POST",
            f"/workspaces/{ws}/tasks",
            good,
            headers={"Authorization": f"Bearer {self.app.daemon.token}", "Idempotency-Key": key},
        )
        self.assertEqual(replay[0], 201)
        self.assertEqual(replay[1].get("Idempotency-Replayed"), "true")

    def test_requests_are_answered_while_another_writer_holds_the_database(self) -> None:
        ws = self.make_workspace("loop")
        reader = self.app.make_token(self.unique("loop-tok"), "user", [ws])
        bearer = {"Authorization": f"Bearer {self.app.daemon.token}"}
        results: list = [None, None]

        def create() -> None:
            results[0] = self.app.raw(
                "POST",
                f"/workspaces/{ws}/tasks",
                {"title": "Waits for the lock", "content": "body"},
                headers={**bearer, "Idempotency-Key": self.unique("loop-key")},
            )

        def read() -> None:
            results[1] = self.app.call("GET", f"/workspaces/{ws}/tasks", token=reader)

        writer_arrived = threading.Event()
        original_reserve = IdempotencyService.reserve

        def observed_reserve(store, *args, **kwargs):
            writer_arrived.set()
            return original_reserve(store, *args, **kwargs)

        threads = [threading.Thread(target=create), threading.Thread(target=read)]
        with (
            mock.patch.object(IdempotencyService, "reserve", observed_reserve),
            self.database_write_locked(),
        ):
            for thread in threads:
                thread.start()
            self.assertTrue(writer_arrived.wait(timeout=5.0), "writer request did not reach idempotency reserve")
            started = time.monotonic()
            self.assertReply(self.app.call("GET", "/capabilities"), 200)
            self.assertLess(time.monotonic() - started, 2)
        for thread in threads:
            thread.join(15)
        self.assertEqual(results[0][0], 201)
        self.assertReply(results[1], 200)
