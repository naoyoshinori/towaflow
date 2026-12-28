"""Follow-up interactive conversation turns on Jobs via POST /jobs/{number}/messages."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.support.agents import add_chat_agent, wait_for_job, wait_for_queue
from tests.support.app import BackendCase

pytestmark = [pytest.mark.domain_work, pytest.mark.domain_conversation]


class JobChatTurnTests(BackendCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_chat_agent(cls.app, "job-echo-agent", "echo")
        add_chat_agent(cls.app, "job-wait-agent", "wait")

    def _workspace_with_preset(self, agent_name: str) -> tuple[str, Path, int]:
        name = self.unique("jobchat")
        folder = self.app.work_directory / name
        folder.mkdir()
        self.app.post("/workspaces", {"name": name, "display_name": name.upper(), "work_directory": str(folder)})
        preset = self.app.post(
            "/agent-presets",
            {"name": self.unique(agent_name), "agent_tool_name": agent_name},
        )
        self.app.patch(f"/workspaces/{name}/queues/1", {"preset_id": preset["id"]})
        return name, folder, preset["id"]

    def _create_job(
        self, workspace: str, title: str, preset_id: int | None = None, workflow_name: str | None = None
    ) -> int:
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": title, "content": ""})
        body: dict = {"task_number": task["number"], "queue_number": 1}
        if preset_id is not None:
            body["preset_id"] = preset_id
        if workflow_name is not None:
            body["workflow_name"] = workflow_name
        return self.app.post(f"/workspaces/{workspace}/jobs", body)["number"]

    def _send(self, workspace: str, job_number: int, text: str = "follow up"):
        return self.app.call(
            "POST",
            f"/workspaces/{workspace}/jobs/{job_number}/messages",
            {"role": "user", "content": text},
        )

    def _messages(self, workspace: str, job_number: int) -> list[dict]:
        return self.app.get(f"/workspaces/{workspace}/jobs/{job_number}/messages")["items"]

    def test_finished_job_accepts_followup_message_without_mutating_job_or_rerunning_workflow(self):
        workspace, folder, preset_id = self._workspace_with_preset("job-echo-agent")
        counter_file = folder / "wf_runs.txt"
        wf_name = self.unique("wf")
        self.app.post(
            f"/workspaces/{workspace}/workflows",
            {
                "name": wf_name,
                "display_name": wf_name,
                "type": "command",
                "config": {
                    "command": sys.executable,
                    "options": (
                        f"-c \"from pathlib import Path; p = Path(r'{counter_file}'); "
                        "p.write_text((p.read_text() if p.exists() else '') + 'run\\n')\""
                    ),
                },
            },
        )
        job_number = self._create_job(workspace, "Echo job with workflow", preset_id=preset_id, workflow_name=wf_name)
        self.app.post(f"/workspaces/{workspace}/queues/1/start", {})
        wait_for_job(self.app, workspace, job_number, "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")

        before = self.app.get(f"/workspaces/{workspace}/jobs/{job_number}")
        self.assertEqual(before["runtime"]["state"], "idle")
        self.assertEqual(counter_file.read_text().splitlines(), ["run"])
        initial_count = len(self._messages(workspace, job_number))

        reply = self._send(workspace, job_number, "Please summarize what changed.")
        self.assertReply(reply, 202)
        self.assertEqual(reply.data["role"], "user")
        self.assertEqual(reply.data["content"], "Please summarize what changed.")

        def followup_replied() -> bool:
            msgs = self._messages(workspace, job_number)
            if not (len(msgs) >= initial_count + 2 and msgs[-1]["role"] == "assistant"):
                return False
            return self.app.get(f"/workspaces/{workspace}/jobs/{job_number}")["runtime"]["state"] == "idle"

        self.app.wait_until(followup_replied, "assistant follow-up reply and idle runtime state on completed Job")

        after = self.app.get(f"/workspaces/{workspace}/jobs/{job_number}")
        queue_after = self.app.get(f"/workspaces/{workspace}/queues/1")
        self.assertEqual(after["state"], "completed")
        self.assertEqual(after["exec_result"], before["exec_result"])
        self.assertEqual(after["workflow_result"], before["workflow_result"])
        self.assertEqual(after["finished_at"], before["finished_at"])
        self.assertEqual(after["runtime"]["state"], "idle")
        self.assertEqual(queue_after["state"], "stopped")
        self.assertEqual(counter_file.read_text().splitlines(), ["run"])

    def test_queued_on_hold_and_running_jobs_reject_new_messages(self):
        workspace, folder, preset_id = self._workspace_with_preset("job-wait-agent")
        job_number = self._create_job(workspace, "Waiting job", preset_id=preset_id)

        # Queued Job rejects new messages
        self.assertReply(self._send(workspace, job_number, "too early"), 409)
        self.assertEqual(self._messages(workspace, job_number), [])

        # On-hold Job rejects new messages
        self.app.patch(f"/workspaces/{workspace}/jobs/{job_number}", {"state": "on_hold"})
        self.assertReply(self._send(workspace, job_number, "still on hold"), 409)
        self.assertEqual(self._messages(workspace, job_number), [])

        # Running Job rejects new messages and reports runtime.state == running
        self.app.patch(f"/workspaces/{workspace}/jobs/{job_number}", {"state": "queued"})
        self.app.post(f"/workspaces/{workspace}/queues/1/start", {})

        def job_and_runtime_running() -> dict | None:
            view = self.app.get(f"/workspaces/{workspace}/jobs/{job_number}")
            return view if view["state"] == "running" and view["runtime"]["state"] == "running" else None

        running_view = self.app.wait_until(
            job_and_runtime_running,
            f"Job #{job_number} and its runtime to enter running state",
        )
        self.assertEqual(running_view["runtime"]["state"], "running")

        before_count = len(self._messages(workspace, job_number))
        self.assertReply(self._send(workspace, job_number, "mid-run message"), 409)
        self.assertEqual(len(self._messages(workspace, job_number)), before_count)

        # Clean up running wait-agent cleanly
        (folder / "release").write_text("go")
        wait_for_job(self.app, workspace, job_number, "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")

    def test_followup_turn_conflict_and_cancel_leaves_job_state_intact(self):
        workspace, folder, wait_preset_id = self._workspace_with_preset("job-wait-agent")
        job_number = self._create_job(workspace, "Finish then follow up", preset_id=wait_preset_id)
        self.app.post(f"/workspaces/{workspace}/queues/1/start", {})
        wait_for_job(self.app, workspace, job_number, "running")
        (folder / "release").write_text("go")
        wait_for_job(self.app, workspace, job_number, "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        (folder / "release").unlink()  # next turn will wait until cancelled

        self.assertReply(self._send(workspace, job_number, "first follow-up"), 202)
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{workspace}/jobs/{job_number}")["runtime"]["state"] == "running",
            "Job follow-up turn to become running",
        )

        # Second follow-up while first is running is refused with 409
        self.assertReply(self._send(workspace, job_number, "overlapping follow-up"), 409)

        # Cancel stops only the follow-up turn and preserves Job state == completed
        cancel_reply = self.app.call("POST", f"/workspaces/{workspace}/jobs/{job_number}/cancel", {})
        self.assertReply(cancel_reply, 202)
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{workspace}/jobs/{job_number}")["runtime"]["state"] == "idle",
            "Job follow-up turn to finish after cancel",
        )
        after = self.app.get(f"/workspaces/{workspace}/jobs/{job_number}")
        self.assertEqual(after["state"], "completed")
        self.assertEqual(after["exec_result"], "ok")

    def test_job_and_chat_with_same_number_do_not_collide(self):
        workspace, folder, wait_preset_id = self._workspace_with_preset("job-wait-agent")
        job_number = self._create_job(workspace, "Job #1", preset_id=wait_preset_id)
        self.app.post(f"/workspaces/{workspace}/queues/1/start", {})
        wait_for_job(self.app, workspace, job_number, "running")
        (folder / "release").write_text("go")
        wait_for_job(self.app, workspace, job_number, "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        (folder / "release").unlink()

        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": "job-wait-agent"})
        self.assertEqual(chat["number"], job_number)

        # Start interactive turns on both Chat #1 and Job #1 simultaneously
        chat_reply = self.app.call(
            "POST",
            f"/workspaces/{workspace}/chats/{chat['number']}/messages",
            {"role": "user", "content": "chat turn"},
        )
        job_reply = self._send(workspace, job_number, "job follow-up turn")
        self.assertReply(chat_reply, 202)
        self.assertReply(job_reply, 202)

        self.app.wait_until(
            lambda: (
                self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["runtime"]["state"] == "running"
                and self.app.get(f"/workspaces/{workspace}/jobs/{job_number}")["runtime"]["state"] == "running"
            ),
            "both Chat #1 and Job #1 turns to run concurrently",
        )

        (folder / "release").write_text("go")
        self.app.wait_until(
            lambda: (
                self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["runtime"]["state"] == "idle"
                and self.app.get(f"/workspaces/{workspace}/jobs/{job_number}")["runtime"]["state"] == "idle"
            ),
            "both Chat #1 and Job #1 turns to finish",
        )
