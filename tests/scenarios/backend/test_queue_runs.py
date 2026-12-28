"""Running a Queue, through the Web API.

The end-to-end tests in ``tests/e2e`` follow one run through real processes; these scenarios pin the rules around it:
the order Jobs run in, why a Queue stops and what it leaves behind, what the Job's Agent and Workflow decide, and
what the audit log and the Job's files record.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from tests.scenarios.backend.test_jobs import JobCase
from tests.support.agents import add_agent, add_workflow, wait_for_job, wait_for_queue

pytestmark = pytest.mark.domain_work


class RunCase(JobCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_agent(cls.app, "failing-agent", "fail")

    workspace_workflows = {
        "failing-workflow": {
            "name": "failing-workflow",
            "display_name": "failing-workflow",
            "type": "command",
            "config": {
                "command": sys.executable,
                "options": "-c 'raise SystemExit(1)'",
                "timeout_sec": 30,
            },
        },
    }

    def daemon_log(self) -> str:
        files = sorted(self.app.daemon.root.glob("daemon-*.log"))
        home_log = self.app.daemon.home / "daemon.log"
        if home_log.is_file():
            files.append(home_log)
        return "".join(path.read_text(errors="replace") for path in files)

    def jobs(self, workspace: str) -> list[dict]:
        return self.app.get(f"/workspaces/{workspace}/jobs")["items"]

    def states(self, workspace: str) -> list[str]:
        return [job["state"] for job in sorted(self.jobs(workspace), key=lambda job: job["number"])]

    def audit_kinds(self, workspace: str, job_number: int) -> list[str]:
        entries = self.app.get("/audit?order=asc&page_size=500")["items"]
        return [
            e["kind"]
            for e in entries
            if e["kind"].startswith("job.")
            and (e["detail"].get("workspace_name"), e["detail"].get("number")) == (workspace, job_number)
        ]


class RunOrderTests(RunCase):
    def test_jobs_run_one_after_another_in_queue_order_and_the_queue_returns_to_idle(self):
        workspace = self.workspace_with_queues()
        first, second, third = (self.add_job(workspace) for _ in range(3))
        self.app.call(
            "PUT",
            f"/workspaces/{workspace}/queues/1/order",
            {"job_numbers": [third["number"], first["number"], second["number"]]},
        )

        self.start(workspace)
        for job in (first, second, third):
            wait_for_job(self.app, workspace, job["number"], "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")

        started = {j["number"]: j["started_at"] for j in self.jobs(workspace)}
        self.assertLessEqual(started[third["number"]], started[first["number"]])
        self.assertLessEqual(started[first["number"]], started[second["number"]])

    def test_a_job_on_hold_is_skipped_and_keeps_its_place(self):
        workspace = self.workspace_with_queues()
        first, held, last = (self.add_job(workspace) for _ in range(3))
        self.edit(workspace, held, state="on_hold")

        self.start(workspace)
        for job in (first, last):
            wait_for_job(self.app, workspace, job["number"], "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")

        self.assertEqual(self.states(workspace), ["completed", "on_hold", "completed"])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{held['number']}")["queue_position"], 0)

    def test_appending_a_job_while_another_runs_keeps_dense_positions_and_order(self):
        workspace = self.workspace_with_queues("hanging-agent")
        first, second, third = (self.add_job(workspace) for _ in range(3))

        self.start(workspace)
        self.addCleanup(self.stop_queue, workspace)
        wait_for_job(self.app, workspace, first["number"], "running")

        fourth = self.add_job(workspace)
        waiting = self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]
        self.assertEqual(
            [(j["number"], j["queue_position"]) for j in waiting],
            [(second["number"], 0), (third["number"], 1), (fourth["number"], 2)],
        )


class StopTests(RunCase):
    def test_a_failed_job_stops_the_queue_and_leaves_a_copy_in_front_of_the_rest(self):
        workspace = self.workspace_with_queues("failing-agent")
        failing = self.add_job(workspace)
        after = self.add_job(workspace)

        self.start(workspace)
        wait_for_job(self.app, workspace, failing["number"], "failed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        waiting = self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]
        self.assertEqual(len(waiting), 2)
        self.assertEqual(waiting[1]["number"], after["number"])
        copy = waiting[0]
        self.assertEqual((copy["state"], copy["task_number"]), ("queued", failing["task_number"]))
        self.assertNotEqual(copy["number"], failing["number"])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{after['number']}")["state"], "queued")

    def test_a_failed_job_stops_the_queue_and_makes_its_copy_exactly_once(self):
        workspace = self.workspace_with_queues("failing-agent")
        failing = self.add_job(workspace)

        self.start(workspace)
        wait_for_job(self.app, workspace, failing["number"], "failed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        self.assertEqual(len(self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]), 1)  # one copy, not two

        entries = self.app.get("/audit?order=asc&page_size=500")["items"]
        stopped = [
            e for e in entries if e["kind"] == "queue.stopped" and e["detail"].get("workspace_name") == workspace
        ]
        copies = [
            e
            for e in entries
            if e["kind"] == "job.created"
            and e["detail"].get("workspace_name") == workspace
            and e["detail"].get("duplicated_from") == failing["number"]
        ]
        self.assertEqual(len(stopped), 1)
        self.assertEqual(len(copies), 1)

    def test_a_cancelled_job_stops_the_queue_with_a_copy_and_leaves_the_others(self):
        workspace = self.workspace_with_queues("hanging-agent")
        running = self.add_job(workspace)
        other = self.add_job(workspace)
        self.start(workspace)
        self.addCleanup(self.stop_queue, workspace)
        wait_for_job(self.app, workspace, running["number"], "running")

        self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/queues/1/cancel"), 202)
        wait_for_job(self.app, workspace, running["number"], "cancelled")
        wait_for_queue(self.app, workspace, 1, "stopped")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{other['number']}")["state"], "queued")
        self.assertEqual(
            len(self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]), 2
        )  # the copy and the other Job

    def test_post_job_cancel_cancels_active_is_idempotent_on_terminal_and_409_on_waiting(self):
        workspace = self.workspace_with_queues("hanging-agent")
        waiting = self.add_job(workspace)
        self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/jobs/{waiting['number']}/cancel"), 409, "conflict"
        )

        self.start(workspace)
        self.addCleanup(self.stop_queue, workspace)
        wait_for_job(self.app, workspace, waiting["number"], "running")
        cancelled = self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/jobs/{waiting['number']}/cancel"), 202
        ).data
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1")["state"], "stopped")

        again = self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/jobs/{waiting['number']}/cancel"), 202
        ).data
        self.assertEqual(again["state"], "cancelled")

    def test_a_job_waiting_for_a_reply_keeps_the_queue_running_and_leaves_no_copy(self):
        workspace = self.workspace_with_queues("asking-agent")
        job = self.add_job(workspace)

        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "user_input_required")
        queue = self.app.get(f"/workspaces/{workspace}/queues/1")

        self.assertEqual(queue["state"], "running")
        self.assertEqual(self.states(workspace), ["user_input_required"])

    def test_a_stopped_queue_can_be_started_again_and_runs_the_copy(self):
        workspace = self.workspace_with_queues("failing-agent")
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "failed")
        wait_for_queue(self.app, workspace, 1, "stopped")

        self.assertReply(self.start(workspace), 202)
        wait_for_job(self.app, workspace, job["number"] + 1, "failed")

        self.assertEqual(self.states(workspace)[:2], ["failed", "failed"])

    def test_cancelling_while_the_workflow_runs_cancels_the_job_and_it_stays_cancelled(self):
        workspace = self.workspace_with_queues()
        self.app.post(
            f"/workspaces/{workspace}/workflows",
            {
                "name": "slow-workflow",
                "display_name": "slow-workflow",
                "type": "command",
                "config": {
                    "command": sys.executable,
                    "options": "-c 'import time; time.sleep(60)'",
                },
            },
        )
        job = self.add_job(workspace, workflow_name="slow-workflow")
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "verifying")

        self.app.call("POST", f"/workspaces/{workspace}/queues/1/cancel")
        wait_for_job(self.app, workspace, job["number"], "cancelled")
        wait_for_queue(self.app, workspace, 1, "stopped")
        self.assertEqual(self.states(workspace), ["cancelled", "queued"])  # and a copy waits at the front
        self.app.wait_until(  # the process is stopped, and its late end does not change the Job
            lambda: (
                "[cancelled after"
                in self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=workflow")["text"]
            ),
            "the Workflow process to end",
        )
        cancelled_job = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")
        self.assertEqual(
            (cancelled_job["state"], cancelled_job["exec_result"], cancelled_job["workflow_result"]),
            ("cancelled", "ok", "cancelled"),
        )
        self.app.wait_until(
            lambda: (
                json.loads(
                    self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=summary")["text"]
                ).get("workflow_result")
                == "cancelled"
            ),
            "summary.json to record cancelled workflow",
        )
        summary = json.loads(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=summary")["text"])
        self.assertEqual((summary["state"], summary["workflow_status"]), ("cancelled", "cancelled"))
        self.assertIn("workflow.log", summary["available_logs"])

    def test_a_workflow_that_cannot_be_prepared_fails_the_job_and_records_summary(self):
        script = Path(tempfile.mkdtemp(prefix="towaflow-wf-")) / "verify.sh"
        self.addCleanup(shutil.rmtree, script.parent, True)
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        identifier = self.unique("vanishing-wf")
        workspace = self.workspace_with_queues()
        self.app.post(
            f"/workspaces/{workspace}/workflows",
            {"name": identifier, "display_name": identifier, "type": "command", "config": {"command": str(script)}},
        )
        job = self.add_job(workspace, workflow_name=identifier)
        script.unlink()

        self.start(workspace)
        failed = wait_for_job(self.app, workspace, job["number"], "failed")

        self.assertEqual((failed["exec_result"], failed["workflow_result"]), ("ok", "failed"))
        summary = json.loads(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=summary")["text"])
        self.assertEqual(
            (summary["state"], summary["workflow_result"], summary["error"]["stage"]),
            ("failed", "failed", "workflow_preparation"),
        )

    def test_a_job_whose_composed_input_is_over_command_limit_fails_before_the_agent_runs(self):
        workspace = self.workspace_with_queues()
        inst = self.app.post(
            "/knowledge",
            {"type": "instruction", "title": "Long inst", "content": "C" * 3000},
        )
        preset = self.app.post(
            "/agent-presets",
            {"name": self.unique("big-preset"), "agent_tool_name": "ok-agent", "prompt_knowledge_ids": [inst["id"]]},
        )
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "Too big", "content": "x" * 14000})
        job = self.app.post(
            f"/workspaces/{workspace}/jobs",
            {"task_number": task["number"], "queue_number": 1, "preset_id": preset["id"]},
        )

        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "failed")

        summary = json.loads(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=summary")["text"])
        self.assertIn("64 KiB", summary["error"]["message"])
        self.assertEqual(summary["agent_result"], "preparation_failed")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"], [])

    def test_a_work_directory_that_is_gone_when_the_job_starts_fails_the_job(self):
        folder = Path(tempfile.mkdtemp(prefix="towaflow-gone-"))
        self.addCleanup(shutil.rmtree, folder, True)
        workspace = self.make_workspace(work_directory=str(folder), default_job_agent_name="ok-agent")
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "x"})
        job = self.app.post(f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1})
        shutil.rmtree(folder)

        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "failed")

        wait_for_queue(self.app, workspace, 1, "stopped")
        self.assertEqual(
            self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"], []
        )  # nothing was said
        self.assertNotIn("failed unexpectedly", self.daemon_log())  # a known failure, not a defect with a traceback

    def test_an_agent_program_that_is_missing_fails_the_job_without_a_first_message(self):
        folder = Path(tempfile.mkdtemp(prefix="towaflow-missing-"))
        self.addCleanup(shutil.rmtree, folder, True)
        identifier = self.unique("no-program")
        program = Path(tempfile.mkdtemp(prefix="towaflow-program-")) / "agent"
        self.addCleanup(shutil.rmtree, program.parent, True)
        program.write_text("#!/bin/sh\nexit 0\n")
        program.chmod(0o755)
        self.app.post(
            "/agent-tools",
            {
                "name": identifier,
                "display_name": identifier,
                "type": "command",
                "config": {"command": str(program), "options": ""},
            },
        )
        workspace = self.make_workspace(work_directory=str(folder), default_job_agent_name=identifier)
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "x"})
        job = self.app.post(f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1})
        program.unlink()  # the program is gone when the Job starts

        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "failed")

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"], [])
        self.assertNotIn("failed unexpectedly", self.daemon_log())


class MissingChoiceTests(RunCase):
    def test_a_job_without_an_agent_refuses_queue_start_and_leaves_job_queued(self):
        workspace = self.make_workspace()
        job = self.add_job(workspace)
        reply = self.assertReply(self.start(workspace), 409, "conflict")
        self.assertIn("Preset", reply.data["error"]["message"])

        queue = self.app.get(f"/workspaces/{workspace}/queues/1")
        self.assertEqual(queue["state"], "stopped")
        waiting = self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]
        self.assertEqual([j["task_number"] for j in waiting], [job["task_number"]])
        self.assertEqual(waiting[0]["state"], "queued")
        self.assertIsNone(waiting[0]["preset"])

    def test_an_agent_deleted_after_the_job_was_added_refuses_queue_start(self):
        add_agent(self.app, self.unique("gone"), "ok")
        gone = self.app.get("/agent-tools")["items"][-1]["name"]
        workspace = self.workspace_with_queues(gone)
        self.add_job(workspace)
        self.app.delete(f"/agent-tools/{gone}")
        reply = self.assertReply(self.start(workspace), 409, "conflict")
        self.assertIn("Agent", reply.data["error"]["message"])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1")["state"], "stopped")

    def test_a_workflow_deleted_after_the_job_was_added_refuses_queue_start(self):
        workspace = self.workspace_with_queues()
        gone = add_workflow(self.app, workspace, self.unique("gone-wf"))
        self.add_job(workspace, workflow_name=gone)
        self.app.delete(f"/workspaces/{workspace}/workflows/{gone}")
        reply = self.assertReply(self.start(workspace), 409, "conflict")
        self.assertIn("Workflow", reply.data["error"]["message"])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1")["state"], "stopped")

    def test_deleting_a_queues_workflow_clears_it_and_lets_jobs_run_without_workflow(self):
        workspace = self.workspace_with_queues()
        gone = add_workflow(self.app, workspace, self.unique("gone-q-wf"))
        self.app.patch(f"/workspaces/{workspace}/queues/1", {"workflow_name": gone})
        job = self.add_job(workspace)
        self.app.delete(f"/workspaces/{workspace}/workflows/{gone}")

        self.assertIsNone(self.app.get(f"/workspaces/{workspace}/queues/1")["workflow"])
        self.assertReply(self.start(workspace), 202)
        done = wait_for_job(self.app, workspace, job["number"], "completed")
        self.assertEqual((done["exec_result"], done["workflow_result"]), ("ok", None))

    def test_preflight_failure_on_second_job_fails_it_notifies_and_stops_queue(self):
        workspace = self.make_workspace()
        preset = self.app.post(
            "/agent-presets",
            {"name": self.unique("ok-preset"), "agent_tool_name": "ok-agent"},
        )
        t1 = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "First"})
        t2 = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "Second without preset"})
        first = self.app.post(
            f"/workspaces/{workspace}/jobs",
            {"task_number": t1["number"], "queue_number": 1, "preset_id": preset["id"]},
        )
        second = self.app.post(
            f"/workspaces/{workspace}/jobs",
            {"task_number": t2["number"], "queue_number": 1},
        )

        self.assertReply(self.start(workspace), 202)
        wait_for_job(self.app, workspace, first["number"], "completed")
        failed = wait_for_job(self.app, workspace, second["number"], "failed")
        wait_for_queue(self.app, workspace, 1, "stopped")

        self.assertEqual(failed["exec_result"], "failed")
        messages = self.app.get(f"/workspaces/{workspace}/jobs/{second['number']}/messages")["items"]
        notices = [m for m in messages if m["kind"] == "system_notice"]
        self.assertEqual(len(notices), 1)
        self.assertIn("Preset", notices[0]["content"])
        notifications = self.app.get("/notifications?status=active")["items"]
        self.assertTrue(
            any(
                n["kind"] == "job_failed"
                and n["source"].get("workspace_name") == workspace
                and n["source"].get("job_number") == second["number"]
                for n in notifications
            )
        )


class AgentAndWorkflowTests(RunCase):
    def test_a_job_without_a_workflow_completes_when_the_agent_succeeds(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace, workflow_name=None)

        self.start(workspace)
        done = wait_for_job(self.app, workspace, job["number"], "completed")

        self.assertEqual((done["exec_result"], done["workflow_result"]), ("ok", None))

    def test_completion_needs_the_workflow_to_pass_too(self):
        workspace = self.workspace_with_queues()
        passing = self.add_job(workspace, workflow_name="verify")

        self.start(workspace)
        done = wait_for_job(self.app, workspace, passing["number"], "completed")

        self.assertEqual((done["exec_result"], done["workflow_result"]), ("ok", "passed"))

    def test_queue_default_workflow_runs_when_job_omits_workflow(self):
        workspace = self.workspace_with_queues()
        self.app.patch(f"/workspaces/{workspace}/queues/1", {"workflow_name": "verify"})
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "inherit-passing-wf"})
        job = self.app.post(f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1})
        self.assertIsNone(job["workflow"])

        self.start(workspace)
        done = wait_for_job(self.app, workspace, job["number"], "completed")
        self.assertEqual((done["exec_result"], done["workflow_result"]), ("ok", "passed"))

        self.app.patch(f"/workspaces/{workspace}/queues/1", {"workflow_name": "failing-workflow"})
        task2 = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "inherit-failing-wf"})
        job2 = self.app.post(f"/workspaces/{workspace}/jobs", {"task_number": task2["number"], "queue_number": 1})
        self.assertIsNone(job2["workflow"])

        self.start(workspace)
        failed = wait_for_job(self.app, workspace, job2["number"], "failed")
        self.assertEqual((failed["exec_result"], failed["workflow_result"]), ("ok", "failed"))
        wait_for_queue(self.app, workspace, 1, "stopped")

    def test_a_workflow_failure_fails_the_job_and_stops_the_queue(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace, workflow_name="failing-workflow")

        self.start(workspace)
        failed = wait_for_job(self.app, workspace, job["number"], "failed")

        self.assertEqual((failed["exec_result"], failed["workflow_result"]), ("ok", "failed"))
        wait_for_queue(self.app, workspace, 1, "stopped")

    def test_an_agent_failure_fails_the_job_without_running_the_workflow(self):
        workspace = self.workspace_with_queues("failing-agent")
        job = self.add_job(workspace, workflow_name="verify")

        self.start(workspace)
        failed = wait_for_job(self.app, workspace, job["number"], "failed")

        self.assertEqual(failed["exec_result"], "error")
        self.assertIsNone(failed["workflow_result"])

    def test_a_failed_job_keeps_why_it_failed_in_its_messages_and_summary(self):
        workspace = self.workspace_with_queues("failing-agent")
        job = self.add_job(workspace)

        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "failed")

        messages = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"]
        failure = [m for m in messages if m["role"] == "system"]
        self.assertEqual(len(failure), 1)
        self.assertIn("Agent failed", failure[0]["content"])
        self.assertIn("the Agent could not do it", failure[0]["content"])  # what the Agent wrote to stderr
        summary = json.loads(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=summary")["text"])
        self.assertIn("reason", summary)


class ReplyTests(RunCase):
    def waiting(self) -> tuple[str, dict]:
        workspace = self.workspace_with_queues("asking-agent")
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "user_input_required")
        return workspace, job

    def test_a_reply_to_the_request_continues_the_same_job_and_the_queue(self):
        workspace, job = self.waiting()
        request = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/requests")["items"][0]
        answer = self.app.call(
            "POST",
            f"/workspaces/{workspace}/jobs/{job['number']}/requests/{request['id']}/reply",
            {"decision": "allow_once"},
        )
        self.assertReply(answer, 200)

        done = wait_for_job(self.app, workspace, job["number"], "completed")

        self.assertEqual(done["number"], job["number"])
        self.assertTrue(done["agent_session_id"])

    def test_a_reply_for_a_request_that_does_not_exist_is_refused(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)

        reply = self.app.call(
            "POST", f"/workspaces/{workspace}/jobs/{job['number']}/requests/999/reply", {"decision": "allow_once"}
        )

        self.assertReply(reply, 404, "not_found")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "queued")


class RecordTests(RunCase):
    def test_the_state_changes_of_a_job_are_in_the_audit_log(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace, workflow_name="verify")
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")

        kinds = self.audit_kinds(workspace, job["number"])

        for kind in ("job.created", "job.started", "job.completed"):
            self.assertIn(kind, kinds)
        self.assertLess(kinds.index("job.created"), kinds.index("job.started"))
        self.assertLess(kinds.index("job.started"), kinds.index("job.completed"))

    def test_the_workflow_log_and_the_summary_of_a_finished_job_can_be_read(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace, workflow_name="verify")
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")

        log = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=workflow")
        summary = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=summary")

        self.assertIn("verified", log["text"])
        self.assertTrue(summary["text"])

    def test_an_unknown_log_source_is_refused(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)

        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=nope"), 400)
        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/jobs/{job['number']}/logs"), 400)


class ConcurrencyTests(RunCase):
    def test_two_starts_at_once_run_the_job_once(self):
        workspace = self.workspace_with_queues("hanging-agent")
        job = self.add_job(workspace)
        self.addCleanup(self.stop_queue, workspace)
        replies: list[int] = []

        def start():
            replies.append(self.start(workspace).status)

        threads = [threading.Thread(target=start) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        wait_for_job(self.app, workspace, job["number"], "running")

        self.assertEqual(sorted(replies), [202, 409])
        self.assertEqual(len(self.jobs(workspace)), 1)

    def test_two_cancels_at_once_cancel_the_job_once(self):
        workspace = self.workspace_with_queues("hanging-agent")
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "running")

        threads = [
            threading.Thread(target=lambda: self.app.call("POST", f"/workspaces/{workspace}/queues/1/cancel"))
            for _ in range(2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        wait_for_job(self.app, workspace, job["number"], "cancelled")
        wait_for_queue(self.app, workspace, 1, "stopped")

        self.assertEqual(self.states(workspace), ["cancelled", "queued"])  # one copy, not two
        cancelled = [kind for kind in self.audit_kinds(workspace, job["number"]) if kind == "job.cancelled"]
        self.assertEqual(len(cancelled), 1)


class TaskJobThreeElementTests(RunCase):
    def test_task_and_job_support_config_and_instruction_and_record_template_message(self):
        workspace = self.workspace_with_queues()
        # Create an ACP agent with two configs and an instruction knowledge item.
        self.app.post(
            "/agent-tools",
            {
                "name": "acp-three-el",
                "display_name": "ACP Three El",
                "type": "acp",
                "config": {
                    "command": sys.executable,
                    "options": "-c 'pass'",
                    "configs": [
                        {"name": "Default", "session_settings": {}},
                        {"name": "Fast", "session_settings": {"mode": "fast"}},
                    ],
                },
            },
        )
        instr = self.app.post(
            "/knowledge",
            {"title": "Job Template Instr", "type": "instruction", "content": "Always respond concisely."},
        )
        note = self.app.post(
            "/knowledge",
            {"title": "Plain Note", "type": "note", "content": "Not an instruction."},
        )

        # Invalid config or non-instruction knowledge is rejected on Task create.
        self.assertReply(
            self.app.call(
                "POST",
                f"/workspaces/{workspace}/tasks",
                {
                    "title": "Bad config task",
                    "agent_tool_name": "acp-three-el",
                    "agent_config_name": "MissingCfg",
                },
            ),
            400,
            "invalid_request",
        )
        self.assertReply(
            self.app.call(
                "POST",
                f"/workspaces/{workspace}/tasks",
                {
                    "title": "Bad instr task",
                    "instruction_knowledge_id": note["id"],
                },
            ),
            400,
            "invalid_request",
        )

        # Valid Preset with ACP agent + config + instruction, assigned to a Job.
        acp_preset = self.app.post(
            "/agent-presets",
            {
                "name": self.unique("acp-three-el-preset"),
                "agent_tool_name": "acp-three-el",
                "agent_config_name": "Fast",
                "prompt_knowledge_ids": [instr["id"]],
            },
        )
        task = self.app.post(
            f"/workspaces/{workspace}/tasks",
            {"title": "Configured task", "content": "Do the thing"},
        )
        inherited = self.app.post(
            f"/workspaces/{workspace}/jobs",
            {"task_number": task["number"], "queue_number": 1, "preset_id": acp_preset["id"]},
        )
        self.assertEqual(inherited["preset"]["id"], acp_preset["id"])
        self.app.delete(f"/workspaces/{workspace}/jobs/{inherited['number']}")

        # Run a Job with a command agent Preset + prompt_knowledge_id and verify template + text messages.
        cmd_preset = self.app.post(
            "/agent-presets",
            {
                "name": self.unique("cmd-instr-preset"),
                "agent_tool_name": "ok-agent",
                "prompt_knowledge_ids": [instr["id"]],
            },
        )
        run_task = self.app.post(
            f"/workspaces/{workspace}/tasks",
            {"title": "Run with instruction", "content": "Execute step 1"},
        )
        job = self.app.post(
            f"/workspaces/{workspace}/jobs",
            {"task_number": run_task["number"], "queue_number": 1, "preset_id": cmd_preset["id"]},
        )
        self.assertEqual(job["preset"]["id"], cmd_preset["id"])
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")

        msgs = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/messages")["items"]
        user_msgs = [m for m in msgs if m["role"] == "user"]
        self.assertEqual(len(user_msgs), 2)
        self.assertEqual(user_msgs[0]["kind"], "instruction")
        self.assertEqual(user_msgs[0]["content"], "Job Template Instr\n\nAlways respond concisely.")
        self.assertIsNone(user_msgs[0]["payload"])
        self.assertEqual(user_msgs[1]["kind"], "text")
        self.assertIn("Run with instruction", user_msgs[1]["content"])
        self.assertIn("Execute step 1", user_msgs[1]["content"])

    def test_requeue_copy_respects_retry_policy_and_snapshot_isolation(self):
        self.addCleanup(
            lambda: self.app.call(
                "PUT",
                "/system/settings/retry",
                {"clear_agent_on_retry": True, "clear_workflow_on_retry": True},
            )
        )
        workspace = self.workspace_with_queues("failing-agent")
        wf_name = add_workflow(self.app, workspace, self.unique("retry-wf"))
        self.app.patch(f"/workspaces/{workspace}/queues/1", {"workflow_name": wf_name})
        instr = self.app.post(
            "/knowledge",
            {"title": "Requeue Instr", "type": "instruction", "content": "Keep trying."},
        )
        failing_preset = self.app.post(
            "/agent-presets",
            {
                "name": self.unique("failing-instr-preset"),
                "agent_tool_name": "failing-agent",
                "prompt_knowledge_ids": [instr["id"]],
            },
        )

        # 1) Default policy (both True): Job snapshots Queue workflow at start, and requeue copy clears both.
        task1 = self.app.post(
            f"/workspaces/{workspace}/tasks",
            {"title": "Failing task default", "content": "Will fail"},
        )
        failing1 = self.app.post(
            f"/workspaces/{workspace}/jobs",
            {"task_number": task1["number"], "queue_number": 1, "preset_id": failing_preset["id"]},
        )
        self.start(workspace)
        done1 = wait_for_job(self.app, workspace, failing1["number"], "failed")
        wait_for_queue(self.app, workspace, 1, "stopped")
        self.assertEqual(done1["preset"]["id"], failing_preset["id"])
        self.assertEqual(done1["workflow"]["name"], wf_name)

        waiting1 = self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]
        self.assertEqual(len(waiting1), 1)
        copy1 = waiting1[0]
        self.assertIsNone(copy1["preset"])
        self.assertIsNone(copy1["workflow"])
        self.assertIsNone(copy1["agent_session_id"])

        # Changing retry settings after copy1 was created does not retroactively mutate copy1.
        self.app.patch(
            "/system/settings/retry",
            {"clear_agent_on_retry": False, "clear_workflow_on_retry": False},
        )
        copy1_after = self.app.get(f"/workspaces/{workspace}/jobs/{copy1['number']}")
        self.assertIsNone(copy1_after["preset"])
        self.assertIsNone(copy1_after["workflow"])
        self.app.delete(f"/workspaces/{workspace}/jobs/{copy1['number']}")

        # 2) clear_agent_on_retry=False, clear_workflow_on_retry=True: preserves preset, clears workflow.
        self.app.patch(
            "/system/settings/retry",
            {"clear_agent_on_retry": False, "clear_workflow_on_retry": True},
        )
        task2 = self.app.post(
            f"/workspaces/{workspace}/tasks",
            {"title": "Failing task keep preset", "content": "Will fail"},
        )
        failing2 = self.app.post(
            f"/workspaces/{workspace}/jobs",
            {"task_number": task2["number"], "queue_number": 1, "preset_id": failing_preset["id"]},
        )
        self.start(workspace)
        wait_for_job(self.app, workspace, failing2["number"], "failed")
        wait_for_queue(self.app, workspace, 1, "stopped")

        copy2 = self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"][0]
        self.assertEqual(copy2["preset"]["id"], failing_preset["id"])
        self.assertIsNone(copy2["workflow"])
        self.app.delete(f"/workspaces/{workspace}/jobs/{copy2['number']}")

        # 3) clear_agent_on_retry=True, clear_workflow_on_retry=False: clears preset, preserves workflow.
        self.app.patch(
            "/system/settings/retry",
            {"clear_agent_on_retry": True, "clear_workflow_on_retry": False},
        )
        task3 = self.app.post(
            f"/workspaces/{workspace}/tasks",
            {"title": "Failing task keep wf", "content": "Will fail"},
        )
        failing3 = self.app.post(
            f"/workspaces/{workspace}/jobs",
            {"task_number": task3["number"], "queue_number": 1, "preset_id": failing_preset["id"]},
        )
        self.start(workspace)
        wait_for_job(self.app, workspace, failing3["number"], "failed")
        wait_for_queue(self.app, workspace, 1, "stopped")

        copy3 = self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"][0]
        self.assertIsNone(copy3["preset"])
        self.assertEqual(copy3["workflow"]["name"], wf_name)

    def test_started_job_uses_snapshotted_workflow_even_if_queue_workflow_changes_mid_run(self):
        wait_agent = add_agent(self.app, self.unique("wait-snap"), "wait")
        ws = self.workspace_with_queues(wait_agent)
        work_dir = self.app.get(f"/workspaces/{ws}")["work_directory"]
        release_file = Path(work_dir) / "release"
        self.addCleanup(lambda: release_file.write_text("go", encoding="utf-8"))
        wf_initial = self.unique("wf-initial")
        wf_later = self.unique("wf-later")
        self.app.post(
            f"/workspaces/{ws}/workflows",
            {
                "name": wf_initial,
                "display_name": wf_initial,
                "type": "command",
                "config": {"command": sys.executable, "options": "-c \"print('initial-ok')\""},
            },
        )
        self.app.post(
            f"/workspaces/{ws}/workflows",
            {
                "name": wf_later,
                "display_name": wf_later,
                "type": "command",
                "config": {"command": sys.executable, "options": '-c "raise SystemExit(1)"'},
            },
        )
        self.app.patch(f"/workspaces/{ws}/queues/1", {"workflow_name": wf_initial})
        task = self.app.post(f"/workspaces/{ws}/tasks", {"title": "Mid-run mutation", "content": "Check snapshot"})
        job = self.app.post(f"/workspaces/{ws}/jobs", {"task_number": task["number"], "queue_number": 1})
        # Before start, Job has no explicit override.
        self.assertIsNone(job["preset"])
        self.assertIsNone(job["workflow"])

        self.start(ws)
        running = wait_for_job(self.app, ws, job["number"], "running")
        # Once started, Preset and Workflow are snapshotted onto the Job.
        self.assertIsNotNone(running["preset"])
        self.assertEqual(running["workflow"]["name"], wf_initial)

        # Mutating the Queue's workflow to a failing workflow while running must not affect this Job.
        self.app.patch(f"/workspaces/{ws}/queues/1", {"workflow_name": wf_later})
        release_file.write_text("go", encoding="utf-8")
        done = wait_for_job(self.app, ws, job["number"], "completed")
        wait_for_queue(self.app, ws, 1, "stopped")
        self.assertEqual(done["workflow"]["name"], wf_initial)
        self.assertEqual(done["workflow_result"], "passed")
