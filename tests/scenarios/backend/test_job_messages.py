"""A waiting Job interacts with a person through an Agent request, not through chat messages.

Specification: docs/queue-and-jobs.md, docs/agent-tools.md, docs/design/web-api.md.
"""

from __future__ import annotations

import pytest

from tests.support.agents import add_asking_agent, wait_for_job, wait_for_queue
from tests.support.app import BackendCase

pytestmark = [pytest.mark.domain_work, pytest.mark.domain_conversation]


class JobRequestTests(BackendCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_asking_agent(cls.app, "asking-agent")

    def waiting_job(self) -> tuple[str, dict]:
        workspace = self.make_workspace(default_job_agent_name="asking-agent")
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "ask me", "content": ""})
        job = self.app.post(f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1})
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        return workspace, wait_for_job(self.app, workspace, job["number"], "user_input_required")

    def test_a_waiting_job_takes_no_message_from_a_client(self):
        workspace, job = self.waiting_job()
        path = f"/workspaces/{workspace}/jobs/{job['number']}/messages"
        before = self.app.get(path)

        self.assertReply(self.app.call("POST", path, {"role": "user", "content": "pretend"}), 409, "conflict")
        for role in ("assistant", "system"):
            with self.subTest(role=role):
                self.assertReply(
                    self.app.call("POST", path, {"role": role, "content": "pretend"}), 400, "invalid_request"
                )

        self.assertEqual(self.app.get(path), before)
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "user_input_required")

    def test_the_job_waits_while_queue_runs_and_the_reply_continues_both(self):
        workspace, job = self.waiting_job()
        queue = self.app.get(f"/workspaces/{workspace}/queues/1")
        self.assertEqual(queue["state"], "running")
        self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/queues/1/start"), 409, "conflict")
        requests = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/requests")["items"]
        self.assertEqual([(r["kind"], r["state"]) for r in requests], [("permission", "pending")])
        self.assertEqual(requests[0]["payload"]["permission"], "edit")

        answered = self.app.post(
            f"/workspaces/{workspace}/jobs/{job['number']}/requests/{requests[0]['id']}/reply",
            {"decision": "allow_once"},
        )

        self.assertEqual((answered["state"], answered["response"]["decision"]), ("resolved", "allow_once"))
        wait_for_job(self.app, workspace, job["number"], "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")

    def test_a_reply_of_the_wrong_shape_is_refused_and_the_request_stays_open(self):
        workspace, job = self.waiting_job()
        requests = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/requests")["items"]
        path = f"/workspaces/{workspace}/jobs/{job['number']}/requests/{requests[0]['id']}/reply"

        for body in ({}, {"answers": [["x"]]}, {"decision": "maybe"}, {"decision": "deny", "answers": [["x"]]}):
            with self.subTest(body=body):
                self.assertReply(self.app.call("POST", path, body), 400, "invalid_request")

        after = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/requests")["items"]
        self.assertEqual(after[0]["state"], "pending")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "user_input_required")
