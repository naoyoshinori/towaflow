"""Run History, through the Web API.

Run History is the list of a Workspace's finished Jobs. The screen reads ``GET /jobs`` with a state filter, a Job's
details from ``GET /jobs/{n}``, its files from ``/logs`` and its conversation from ``/messages``.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from tests.scenarios.backend.test_queue_runs import RunCase
from tests.support.agents import add_agent, wait_for_job, wait_for_queue
from tests.support.waiters.polling import wait_until

pytestmark = pytest.mark.domain_work


class HistoryCase(RunCase):
    def read_summary(self, base: str) -> dict:
        """The summary is completed just after the Job shows as ended, so wait for the Workflow's part of it."""

        def _ready() -> dict | None:
            try:
                parsed = json.loads(self.app.get(f"{base}?source=summary")["text"])
            except json.JSONDecodeError:
                return None
            return parsed if isinstance(parsed, dict) and "workflow_result" in parsed else None

        return wait_until(_ready, "job summary to include 'workflow_result'", timeout=5.0, every=0.05)

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_agent(cls.app, "slow-agent", "hang")

    def finish(self, workspace: str, *, agent: str, **fields) -> dict:
        """Add a Job that runs as ``agent`` says, run the Queue until it stops or idles, and return the Job."""
        job = self.add_job(workspace, preset_id=self.ensure_preset(agent), **fields)
        self.start(workspace)
        final = {"ok-agent": "completed", "failing-agent": "failed"}[agent]
        wait_for_job(self.app, workspace, job["number"], final)
        wait_for_queue(self.app, workspace, 1, "stopped")
        return self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")

    def finished(self, workspace: str, state: str | None = None) -> list[int]:
        suffix = f"?state={state}" if state else ""
        return [j["number"] for j in self.app.get(f"/workspaces/{workspace}/jobs{suffix}")["items"]]


class ListingTests(HistoryCase):
    def test_finished_jobs_are_listed_newest_first_and_filtered_by_state(self):
        workspace = self.workspace_with_queues()
        done = self.finish(workspace, agent="ok-agent")
        failed = self.finish(workspace, agent="failing-agent")
        self.app.patch(f"/workspaces/{workspace}/queues/1", {"name": "Main"})

        self.assertEqual(self.finished(workspace, "completed"), [done["number"]])
        self.assertEqual(self.finished(workspace, "failed"), [failed["number"]])
        self.assertEqual(self.finished(workspace, "cancelled"), [])
        everything = self.finished(workspace)
        self.assertEqual(everything, sorted(everything, reverse=True))
        self.assertTrue({done["number"], failed["number"]} <= set(everything))

    def test_a_cancelled_job_is_listed_as_cancelled(self):
        workspace = self.workspace_with_queues("hanging-agent")
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "running")

        self.app.call("POST", f"/workspaces/{workspace}/queues/1/cancel")
        wait_for_job(self.app, workspace, job["number"], "cancelled")

        self.assertEqual(self.finished(workspace, "cancelled"), [job["number"]])

    def test_waiting_and_running_jobs_are_not_among_the_finished_ones(self):
        workspace = self.workspace_with_queues("hanging-agent")
        running = self.add_job(workspace)
        waiting = self.add_job(workspace)
        held = self.add_job(workspace)
        self.app.patch(f"/workspaces/{workspace}/jobs/{held['number']}", {"state": "on_hold"})
        self.start(workspace)
        self.addCleanup(self.stop_queue, workspace)
        wait_for_job(self.app, workspace, running["number"], "running")

        for state in ("completed", "failed", "cancelled"):
            self.assertEqual(self.finished(workspace, state), [], state)
        self.assertEqual(self.finished(workspace, "queued"), [waiting["number"]])
        self.assertEqual(self.finished(workspace, "on_hold"), [held["number"]])

    def test_a_workspace_lists_only_its_own_jobs(self):
        mine, other = self.workspace_with_queues(), self.workspace_with_queues()
        job = self.finish(mine, agent="ok-agent")

        self.assertEqual(self.finished(other), [])
        self.assertReply(self.app.call("GET", f"/workspaces/{other}/jobs/{job['number']}"), 404, "not_found")

    def test_the_list_pages_by_number_and_can_be_limited(self):
        workspace = self.workspace_with_queues()
        numbers = [self.finish(workspace, agent="ok-agent")["number"] for _ in range(3)]

        self.assertEqual(len(self.app.get(f"/workspaces/{workspace}/jobs?page_size=2")["items"]), 2)
        older = self.app.get(f"/workspaces/{workspace}/jobs?page=2&page_size=2")["items"]
        self.assertEqual([j["number"] for j in older], [numbers[0]])

    def test_an_unknown_state_and_a_bad_page_are_refused(self):
        workspace = self.workspace_with_queues()

        for query in ("state=bogus", "scope=some", "page=0", "page_size=0", "page_size=501", "sort=queue"):
            with self.subTest(query=query):
                self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/jobs?{query}"), 400, "invalid_request")


class DetailsTests(HistoryCase):
    def test_a_finished_job_carries_what_the_details_panel_shows(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace, title="Ship it", preset_id=self.ensure_preset("ok-agent"), workflow_name="verify")
        self.app.patch(f"/workspaces/{workspace}/tasks/{job['task_number']}", {"content": "Write the file"})
        self.start(workspace)
        done = wait_for_job(self.app, workspace, job["number"], "completed")

        self.assertEqual((done["task_title"], done["task_content"]), ("Ship it", "Write the file"))
        self.assertEqual((done["preset"]["status"], done["workflow"]["name"]), ("ok", "verify"))
        self.assertEqual((done["state"], done["exec_result"], done["workflow_result"]), ("completed", "ok", "passed"))
        self.assertTrue(done["started_at"] and done["finished_at"])
        self.assertLessEqual(done["started_at"], done["finished_at"])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/tasks/{job['task_number']}")["status"], "done")

    def test_the_task_content_is_the_snapshot_from_the_start_not_the_current_text(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace, title="Original")
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")

        self.app.patch(f"/workspaces/{workspace}/tasks/{job['task_number']}", {"title": "Changed", "content": "Later"})

        kept = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")
        self.assertEqual((kept["task_title"], kept["task_content"]), ("Original", "Do it."))
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/tasks/{job['task_number']}")["title"], "Changed")

    def test_the_current_task_status_is_read_from_the_task(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")

        self.app.patch(f"/workspaces/{workspace}/tasks/{job['task_number']}", {"status": "in_progress"})

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/tasks/{job['task_number']}")["status"], "in_progress")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "completed")

    def test_an_unknown_job_is_404(self):
        workspace = self.workspace_with_queues()

        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/jobs/99"), 404, "not_found")


class FilesAndConversationTests(HistoryCase):
    def test_the_summary_and_the_workflow_log_are_readable(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace, workflow_name="verify")
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")
        base = f"/workspaces/{workspace}/jobs/{job['number']}/logs"

        summary = self.read_summary(base)
        log = self.app.get(f"{base}?source=workflow")

        self.assertEqual(
            (summary["job_number"], summary["state"], summary["workflow_result"]),
            (job["number"], "completed", "passed"),
        )
        self.assertIn("workflow.log", summary["available_logs"])
        self.assertIn("verified", log["text"])
        self.assertTrue(log["finished"])

    def test_the_workflow_log_is_the_console_output_not_json(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace, workflow_name="verify")
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")

        text = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=workflow")["text"]

        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("$ "), lines[0])
        self.assertIn("verified", lines)
        self.assertRegex(lines[-1], r"^\[exit code 0 after \d+\.\ds\]$")
        self.assertNotIn('"stdout"', text)

    def test_a_failed_workflow_log_ends_with_its_exit_code(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace, workflow_name="failing-workflow")
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "failed")

        text = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=workflow")["text"]

        self.assertRegex(text.splitlines()[-1], r"^\[exit code [1-9]\d* after ")

    def test_a_log_is_read_in_pieces_by_offset(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace, workflow_name="verify")
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")
        base = f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=workflow"

        first = self.app.get(f"{base}&limit=4")
        rest = self.app.get(f"{base}&offset={first['next_offset']}")

        whole = self.app.get(base)["text"]
        self.assertEqual(first["text"] + rest["text"], whole)
        self.assertFalse(first["finished"])
        self.assertTrue(rest["finished"])
        self.assertEqual(rest["total_bytes"], len(whole.encode("utf-8")))

    def test_a_split_multibyte_log_is_read_across_parts_with_offset_and_tail(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace, workflow_name="verify")
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")

        from towaflow.infra.job_artifacts import artifact_directory, write_text

        directory = artifact_directory(str(self.app.work_directory), workspace, job["number"])
        write_text(directory, "workflow.log", "あいうえお\n")
        write_text(directory, "workflow.log.1", "かきくけこ\n")
        write_text(directory, "workflow.log.2", "TAIL-LINE\n")
        base = f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=workflow"

        full = ""
        offset = 0
        while True:
            chunk = self.app.get(f"{base}&offset={offset}&limit=4")
            full += chunk["text"]
            offset = chunk["next_offset"]
            if chunk["finished"]:
                break
        self.assertEqual(full, "あいうえお\nかきくけこ\nTAIL-LINE\n")

        tail = self.app.get(f"{base}&tail=true&limit=10")
        self.assertTrue(tail["finished"])
        self.assertEqual(tail["text"], "TAIL-LINE\n")
        self.assertGreater(tail["offset"], 0)
        self.assertEqual(tail["total_bytes"], len(full.encode("utf-8")))

    def test_a_log_that_was_never_written_is_404(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)  # no Workflow: there is no workflow log
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")

        self.assertReply(
            self.app.call("GET", f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=workflow"), 404, "not_found"
        )

    def test_logs_of_a_workspace_whose_work_directory_is_gone_are_404_not_an_error(self):
        folder = Path(tempfile.mkdtemp(prefix="towaflow-gone-"))
        self.addCleanup(shutil.rmtree, folder, True)
        workspace = self.make_workspace(work_directory=str(folder), default_job_agent_name="ok-agent")
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "x"})
        job = self.app.post(f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1})
        shutil.rmtree(folder)

        for source in ("workflow", "summary"):
            self.assertReply(
                self.app.call("GET", f"/workspaces/{workspace}/jobs/{job['number']}/logs?source={source}"),
                404,
                "not_found",
            )

    def test_the_conversation_of_a_finished_job_can_be_read_and_continued(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)
        self.start(workspace)
        before_job = wait_for_job(self.app, workspace, job["number"], "completed")
        path = f"/workspaces/{workspace}/jobs/{job['number']}/messages"

        conversation = self.app.get(path)["items"]
        self.assertEqual([m["role"] for m in conversation], ["user", "assistant"])

        accepted = self.app.call("POST", path, {"role": "user", "content": "more"})
        self.assertEqual(accepted.status, 202)
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["runtime"]["state"] == "idle",
            "follow-up turn to finish",
        )
        after_job = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")
        self.assertEqual(after_job["state"], "completed")
        self.assertEqual(after_job["exec_result"], before_job["exec_result"])
        self.assertEqual(after_job["workflow_result"], before_job["workflow_result"])
        self.assertEqual([m["role"] for m in self.app.get(path)["items"]], ["user", "assistant", "user", "assistant"])


class SummaryOutcomeTests(HistoryCase):
    """``summary.json`` says how the Agent and the Workflow ended, and the Job's state follows."""

    workspace_workflows = {  # an Agent has no timeout of its own; a Workflow has
        "timing-out-workflow": {
            "name": "timing-out-workflow",
            "display_name": "timing-out-workflow",
            "type": "command",
            "config": {
                "command": sys.executable,
                "options": "-c 'import time; time.sleep(60)'",
                "timeout_sec": 1,
            },
        },
    }

    def summary_of(self, workspace: str, job: dict, key: str) -> dict:
        """The summary once it holds ``key``: the Workflow's part is written just after the Job shows as ended."""
        base = f"/workspaces/{workspace}/jobs/{job['number']}/logs?source=summary"

        def _ready() -> dict | None:
            reply = self.app.call("GET", base)  # not there yet while the Agent's process is still being stopped
            if reply.status != 200 or not reply.data["text"]:
                return None
            try:
                parsed = json.loads(reply.data["text"])
            except json.JSONDecodeError:
                return None
            return parsed if isinstance(parsed, dict) and key in parsed else None

        return wait_until(_ready, f"job summary to include {key!r}", timeout=10.0, every=0.05)

    def run_job(self, final: str, **fields) -> tuple[str, dict]:
        workspace = self.workspace_with_queues(fields.pop("agent", "ok-agent"))
        job = self.add_job(workspace, **fields)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], final)
        return workspace, job

    def test_an_agent_and_a_workflow_that_pass_complete_the_job(self):
        workspace, job = self.run_job("completed", workflow_name="verify")

        summary = self.summary_of(workspace, job, "workflow_result")

        self.assertEqual(
            (summary["state"], summary["agent_result"], summary["workflow_result"], summary["workflow_status"]),
            ("completed", "passed", "passed", "exited"),
        )
        self.assertEqual(summary["workflow_exit_code"], 0)

    def test_an_agent_that_exits_with_an_error_fails_the_job(self):
        workspace, job = self.run_job("failed", agent="failing-agent")

        summary = self.summary_of(workspace, job, "agent_result")

        self.assertEqual((summary["state"], summary["agent_result"]), ("failed", "exited"))
        self.assertNotEqual(summary["agent_exit_code"], 0)

    def test_a_cancelled_agent_cancels_the_job(self):
        workspace = self.workspace_with_queues("slow-agent")
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "running")
        self.app.call("POST", f"/workspaces/{workspace}/queues/1/cancel")
        wait_for_job(self.app, workspace, job["number"], "cancelled")

        summary = self.summary_of(workspace, job, "agent_result")

        self.assertEqual((summary["state"], summary["agent_result"]), ("cancelled", "cancelled"))

    def test_a_workflow_that_exits_with_an_error_fails_the_job(self):
        workspace, job = self.run_job("failed", workflow_name="failing-workflow")

        summary = self.summary_of(workspace, job, "workflow_result")

        self.assertEqual(
            (summary["state"], summary["workflow_result"], summary["workflow_status"], summary["workflow_exit_code"]),
            ("failed", "failed", "exited", 1),
        )

    def test_a_workflow_that_runs_too_long_is_timed_out_and_fails_the_job(self):
        workspace, job = self.run_job("failed", workflow_name="timing-out-workflow")

        summary = self.summary_of(workspace, job, "workflow_result")

        self.assertEqual((summary["state"], summary["workflow_status"]), ("failed", "timeout"))
        self.assertNotEqual(summary["workflow_exit_code"], 0)

    def test_a_job_that_cannot_be_prepared_fails_with_a_summary_that_names_the_stage(self):
        folder = Path(tempfile.mkdtemp(prefix="towaflow-agent-"))
        self.addCleanup(shutil.rmtree, folder, True)
        script = folder / "agent.sh"
        script.write_text("#!/bin/sh\nexit 0\n")
        script.chmod(0o755)
        self.app.post(
            "/agent-tools",
            {
                "name": "vanishing-agent",
                "display_name": "vanishing-agent",
                "type": "command",
                "config": {"command": str(script)},
            },
        )
        workspace = self.workspace_with_queues("vanishing-agent")
        job = self.add_job(workspace)
        script.unlink()  # the Agent's program is gone by the time the Job runs
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "failed")

        summary = self.summary_of(workspace, job, "error")

        self.assertEqual((summary["state"], summary["error"]["stage"]), ("failed", "preparation"))
        self.assertEqual(summary["available_logs"], [])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["exec_result"], "error")
