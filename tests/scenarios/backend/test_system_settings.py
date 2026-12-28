"""System runtime settings through the Web API."""

from __future__ import annotations

import pytest

from tests.support.agents import add_chat_agent
from tests.support.app import BackendCase

pytestmark = pytest.mark.domain_platform


class RuntimeSettingsTests(BackendCase):
    DEFAULT_RUNTIME = {
        "max_concurrent_runs": 4,
        "background_wait_timeout_sec": 3600,
    }

    def setUp(self) -> None:
        self.app.call("PUT", "/system/settings/runtime", self.DEFAULT_RUNTIME)
        self.addCleanup(lambda: self.app.call("PUT", "/system/settings/runtime", self.DEFAULT_RUNTIME))

    def test_runtime_settings_defaults_patch_put_and_validation(self):
        initial = self.assertReply(self.app.call("GET", "/system/settings/runtime"), 200).data
        self.assertEqual(initial, self.DEFAULT_RUNTIME)

        patched = self.assertReply(
            self.app.call("PATCH", "/system/settings/runtime", {"max_concurrent_runs": 5}), 200
        ).data
        self.assertEqual(
            patched,
            {
                "max_concurrent_runs": 5,
                "background_wait_timeout_sec": 3600,
            },
        )
        caps = self.app.get("/capabilities")
        self.assertEqual(caps["limits"]["max_concurrent_runs"], 5)
        self.assertEqual(caps["limits"]["background_wait_timeout_sec"], 3600)
        self.assertEqual(caps["enums"]["chat_runtime_states"], ["idle", "running", "waiting_input"])
        self.assertEqual(caps["enums"]["agent_runtime_phases"], ["working", "waiting_background"])

        replaced = self.assertReply(
            self.app.call(
                "PUT",
                "/system/settings/runtime",
                {
                    "max_concurrent_runs": 10,
                    "background_wait_timeout_sec": 7200,
                },
            ),
            200,
        ).data
        self.assertEqual(replaced["max_concurrent_runs"], 10)

        for method, body in (
            ("PATCH", {}),
            ("PATCH", {"max_concurrent_runs": 0}),
            ("PATCH", {"max_concurrent_runs": 11}),
            ("PATCH", {"max_concurrent_runs": True}),
            ("PATCH", {"unknown": 1}),
            ("PUT", {"max_concurrent_runs": 4}),
        ):
            with self.subTest(method=method, body=body):
                self.assertReply(self.app.call(method, "/system/settings/runtime", body), 400, "invalid_request")

        audit = self.app.get("/audit?kind=system.runtime.updated")["items"]
        self.assertTrue(audit)

    def test_changing_max_concurrent_runs_is_shared_by_chats_and_queues(self):
        agent = add_chat_agent(self.app, self.unique("wait-chat"), "wait")
        preset_id = self.app.post(
            "/agent-presets",
            {"name": self.unique("wait-preset"), "agent_tool_name": agent},
        )["id"]
        ws = self.unique("rt-ws")
        folder = self.app.work_directory / ws
        folder.mkdir()
        self.addCleanup(lambda: (folder / "release").write_text("go", encoding="utf-8"))
        self.app.post(
            "/workspaces",
            {"name": ws, "display_name": ws, "work_directory": str(folder)},
        )
        self.app.patch("/system/settings/runtime", {"max_concurrent_runs": 2})

        # Create 1 Queue with 1 waiting Job and 2 Chats.
        self.app.patch(f"/workspaces/{ws}/queues/1", {"preset_id": preset_id})
        task = self.app.post(f"/workspaces/{ws}/tasks", {"title": "slow job", "content": ""})
        self.app.post(f"/workspaces/{ws}/jobs", {"task_number": task["number"], "queue_number": 1})
        chats = [self.app.post(f"/workspaces/{ws}/chats", {"agent_tool_name": agent})["number"] for _ in range(2)]

        # Start Queue #1 (slot 1/2) and Chat #1 (slot 2/2).
        self.assertReply(self.app.call("POST", f"/workspaces/{ws}/queues/1/start"), 202)
        self.assertReply(
            self.app.call("POST", f"/workspaces/{ws}/chats/{chats[0]}/messages", {"role": "user", "content": "hi"}),
            202,
        )
        # Chat #2 is rejected (409) because Queue #1 + Chat #1 already occupy both shared slots.
        self.assertReply(
            self.app.call("POST", f"/workspaces/{ws}/chats/{chats[1]}/messages", {"role": "user", "content": "hi"}),
            409,
            "conflict",
        )
        # Adding a second Queue and trying to start it is also rejected (409).
        q2 = self.app.post(f"/workspaces/{ws}/queues", {"name": "Second", "preset_id": preset_id})["number"]
        self.assertReply(self.app.call("POST", f"/workspaces/{ws}/queues/{q2}/start"), 409, "conflict")

        (folder / "release").write_text("go", encoding="utf-8")
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{ws}/chats/{chats[0]}")["runtime"]["state"] == "idle",
            "chat #1 idle",
        )
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{ws}/queues/1")["state"] == "stopped",
            "queue #1 idle",
        )


class RetrySettingsTests(BackendCase):
    DEFAULT_RETRY = {
        "clear_agent_on_retry": True,
        "clear_workflow_on_retry": True,
    }

    def setUp(self) -> None:
        self.addCleanup(lambda: self.app.call("PUT", "/system/settings/retry", self.DEFAULT_RETRY))

    def test_retry_settings_defaults_patch_put_validation_and_audit(self):
        # Fresh default state (both True)
        initial = self.assertReply(self.app.call("GET", "/system/settings/retry"), 200).data
        self.assertEqual(initial, self.DEFAULT_RETRY)

        # Partial PATCH updates only the specified field
        patched_agent = self.assertReply(
            self.app.call("PATCH", "/system/settings/retry", {"clear_agent_on_retry": False}), 200
        ).data
        self.assertEqual(
            patched_agent,
            {"clear_agent_on_retry": False, "clear_workflow_on_retry": True},
        )

        patched_wf = self.assertReply(
            self.app.call("PATCH", "/system/settings/retry", {"clear_workflow_on_retry": False}), 200
        ).data
        self.assertEqual(
            patched_wf,
            {"clear_agent_on_retry": False, "clear_workflow_on_retry": False},
        )

        # Full PUT replaces both fields
        replaced = self.assertReply(
            self.app.call(
                "PUT",
                "/system/settings/retry",
                {"clear_agent_on_retry": True, "clear_workflow_on_retry": False},
            ),
            200,
        ).data
        self.assertEqual(replaced, {"clear_agent_on_retry": True, "clear_workflow_on_retry": False})

        # Strict boolean & schema validation
        for method, body in (
            ("PATCH", {}),
            ("PATCH", {"clear_agent_on_retry": 1}),
            ("PATCH", {"clear_agent_on_retry": 0}),
            ("PATCH", {"clear_agent_on_retry": "true"}),
            ("PATCH", {"clear_agent_on_retry": None}),
            ("PATCH", {"clear_workflow_on_retry": "false"}),
            ("PATCH", {"unknown": True}),
            ("PUT", {"clear_agent_on_retry": True}),
            ("PUT", {"clear_agent_on_retry": 1, "clear_workflow_on_retry": 0}),
        ):
            with self.subTest(method=method, body=body):
                self.assertReply(self.app.call(method, "/system/settings/retry", body), 400, "invalid_request")

        audit = self.app.get("/audit?kind=system.retry.updated")["items"]
        self.assertTrue(audit)
        self.assertEqual(
            audit[0]["detail"],
            {"clear_agent_on_retry": True, "clear_workflow_on_retry": False},
        )
