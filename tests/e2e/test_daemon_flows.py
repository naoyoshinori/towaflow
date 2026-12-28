"""End-to-end checks against a real daemon, driven through the Web API.

The Agents are dummy commands (tests/e2e/agents), so no model, key, container or network is needed. They check what
the unit tests can only fake: real processes, real process groups, a real SIGKILL and a real restart.

Run alone with: bash tools/test.sh --profile deep --layer e2e
"""

from __future__ import annotations

import json
import unittest

import pytest

from tests.e2e.harness import (
    EndToEnd,
    alive,
    requires_linux,
    skipped_by_request,
    tagged_processes,
    wait_until,
)
from tests.support.levels import deep

pytestmark = [
    pytest.mark.domain_platform,
    pytest.mark.domain_work,
    pytest.mark.domain_conversation,
    pytest.mark.domain_agent_acl,
]


@deep
@requires_linux
@skipped_by_request
class DaemonFlowTests(EndToEnd):
    def test_a_job_runs_its_agent_and_workflow_and_completes(self):
        workspace = self.workspace(agent=self.agent("writer", "ok"), workflow="verify")
        queue = self.queue(workspace)
        job = self.job(workspace, queue, "write the feature")

        self.start_queue(workspace, queue)
        finished = self.wait_job(workspace, job["number"], "completed")
        self.wait_queue(workspace, queue, "stopped")

        self.assertEqual((self.daemon.work / "feature.txt").read_text(), "done\n")
        self.assertTrue(finished["finished_at"])
        self.assertEqual(
            self.daemon.request("GET", f"/workspaces/{workspace}/tasks/{job['task_number']}")["status"], "done"
        )
        self.assertEqual(self.waiting_jobs(workspace, queue), [])

    def test_a_failed_job_stops_the_queue_and_leaves_a_copy_at_the_front(self):
        failing = self.agent("failing", "fail")
        writer = self.agent("writer", "ok")
        writer_preset = self.daemon.request(
            "POST", "/agent-presets", {"name": "writer-preset", "agent_tool_name": writer}
        )["id"]
        workspace = self.workspace(agent=failing)
        queue = self.queue(workspace)
        first = self.job(workspace, queue, "first")
        second = self.job(workspace, queue, "second", preset_id=writer_preset)

        self.start_queue(workspace, queue)
        self.wait_job(workspace, first["number"], "failed")
        self.wait_queue(workspace, queue, "stopped")
        waiting = self.waiting_jobs(workspace, queue)
        self.assertEqual([j["state"] for j in waiting], ["queued", "queued"])
        copy = waiting[0]
        self.assertEqual(copy["task_number"], first["task_number"])  # the same Task
        self.assertNotEqual(copy["number"], first["number"])  # a new Job
        self.assertEqual(waiting[1]["number"], second["number"])  # the Job that was waiting moved back one place
        self.assertEqual(self.get_job(workspace, second["number"])["state"], "queued")  # and never started

        # the user changes the copy's Agent and starts the Queue again: the copy runs first, then the next Job
        self.daemon.request("PATCH", f"/workspaces/{workspace}/jobs/{copy['number']}", {"preset_id": writer_preset})
        self.start_queue(workspace, queue)
        self.wait_job(workspace, copy["number"], "completed")
        self.wait_job(workspace, second["number"], "completed")
        self.wait_queue(workspace, queue, "stopped")
        self.assertEqual(self.get_job(workspace, first["number"])["state"], "failed")  # the ended Job stays as it was

    def test_cancel_ends_the_whole_process_tree(self):
        workspace = self.workspace(agent=self.agent("hanging", "hang"))
        queue = self.queue(workspace)
        job = self.job(workspace, queue, "hang")

        self.start_queue(workspace, queue)
        self.wait_job(workspace, job["number"], "running")
        wait_until(lambda: (self.daemon.work / "started").exists(), "the Agent to start its processes")
        pids = json.loads((self.daemon.work / "pids.json").read_text())
        tree = [pids["agent"][0], pids["child"][0], pids["grandchild"][0]]
        self.assertTrue(all(alive(pid) for pid in tree), tree)

        self.daemon.request("POST", f"/workspaces/{workspace}/queues/{queue}/cancel", {})

        self.wait_job(workspace, job["number"], "cancelled")
        wait_until(lambda: not any(alive(pid) for pid in tree), f"the process tree {tree} to end", timeout=20)
        self.assertEqual(self.get_queue(workspace, queue)["state"], "stopped")
        self.assertEqual([j["state"] for j in self.waiting_jobs(workspace, queue)], ["queued"])  # the copy
        assert self.daemon.process is not None
        self.assertEqual(tagged_processes(self.tag), [self.daemon.process.pid])  # only the daemon is left

    def test_a_graceful_stop_with_a_running_job_cancels_it_and_leaves_no_process(self):
        workspace = self.workspace(agent=self.agent("hanging", "hang"))
        queue = self.queue(workspace)
        running = self.job(workspace, queue, "hang")
        waiting = self.job(workspace, queue, "later")
        self.start_queue(workspace, queue)
        self.wait_job(workspace, running["number"], "running")
        wait_until(lambda: (self.daemon.work / "started").exists(), "the Agent to start its processes")
        pids = json.loads((self.daemon.work / "pids.json").read_text())
        tree = [pids["agent"][0], pids["child"][0], pids["grandchild"][0]]

        self.daemon.stop()  # SIGTERM: the daemon shuts down the way `towaflow stop` asks it to

        assert self.daemon.process is not None
        self.assertIsNotNone(self.daemon.process.poll(), "the daemon is still running")
        self.assertFalse(any(alive(pid) for pid in tree), f"the Agent's processes {tree} are still running")
        self.assertEqual(tagged_processes(self.tag), [])  # not even the daemon is left
        self.daemon.start()  # the same state directory
        self.assertEqual(self.get_job(workspace, running["number"])["state"], "cancelled")
        stopped = self.get_queue(workspace, queue)
        self.assertEqual(stopped["state"], "stopped")
        jobs = self.waiting_jobs(workspace, queue)
        self.assertEqual([j["state"] for j in jobs], ["queued", "queued"])  # the next Job never started
        self.assertEqual(jobs[0]["task_number"], running["task_number"])  # the copy is first
        self.assertEqual(jobs[1]["number"], waiting["number"])

    def test_after_a_daemon_crash_the_restart_recovers_the_queue(self):
        workspace = self.workspace(agent=self.agent("hanging", "hang"))
        queue = self.queue(workspace)
        running = self.job(workspace, queue, "hang")
        waiting = self.job(workspace, queue, "later")
        self.start_queue(workspace, queue)
        self.wait_job(workspace, running["number"], "running")
        wait_until(lambda: (self.daemon.work / "started").exists(), "the Agent to start its processes")
        pids = json.loads((self.daemon.work / "pids.json").read_text())
        tree = [pids["agent"][0], pids["child"][0], pids["grandchild"][0]]

        self.daemon.kill()  # SIGKILL: nothing in the daemon gets to clean up
        self.daemon.start()  # the same state directory, a new daemon on a new port

        self.assertEqual(self.get_job(workspace, running["number"])["state"], "cancelled")
        stopped = self.get_queue(workspace, queue)
        self.assertEqual(stopped["state"], "stopped")
        jobs = self.waiting_jobs(workspace, queue)
        self.assertEqual([j["state"] for j in jobs], ["queued", "queued"])
        self.assertEqual(jobs[0]["task_number"], running["task_number"])  # the copy is first
        self.assertEqual(jobs[1]["number"], waiting["number"])

        # The Agent's processes run in a session of their own, so the crash left them running. The restarted daemon
        # ends them before it serves: nothing of the first run is left, and the test did not have to clean up.
        wait_until(lambda: not any(alive(pid) for pid in tree), "the first run's processes to end")
        assert self.daemon.process is not None
        self.assertEqual(tagged_processes(self.tag), [self.daemon.process.pid])  # only the new daemon is left


if __name__ == "__main__":
    unittest.main()
