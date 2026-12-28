"""Deleting Queues, through the Web API.

A Workspace always keeps one Queue. A Queue that holds a Job waiting or running cannot be deleted; one that holds only
finished Jobs, or none, can. Creating, renaming and the work directory of a Queue are covered with the Workspace
settings in ``test_workspaces.py``.
"""

from __future__ import annotations

import pytest

from tests.support.agents import add_agent, add_asking_agent, wait_for_job, wait_for_queue
from tests.support.app import BackendCase

pytestmark = pytest.mark.domain_work


class QueueDeletionTests(BackendCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_agent(cls.app, "ok-agent", "ok")
        add_agent(cls.app, "failing-agent", "fail")
        add_asking_agent(cls.app, "asking-agent")
        add_agent(cls.app, "hanging-agent", "hang")

    def workspace_with_second_queue(self, agent: str) -> tuple[str, int]:
        """A Workspace whose first Queue (the one to keep) is empty and whose second Queue (number 2) is the subject."""
        workspace = self.make_workspace(default_job_agent_name=agent)
        self.app.post(f"/workspaces/{workspace}/queues", {"name": "Subject", "preset_id": self.ensure_preset(agent)})
        return workspace, 2

    def add_job(self, workspace: str, queue: int) -> dict:
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "work", "content": ""})
        return self.app.post(f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": queue})

    def delete(self, workspace: str, queue: int):
        return self.app.call("DELETE", f"/workspaces/{workspace}/queues/{queue}")

    def queue_numbers(self, workspace: str) -> list[int]:
        return [q["number"] for q in self.app.get(f"/workspaces/{workspace}/queues")["items"]]

    def cancel_when_done(self, workspace: str, queue: int) -> None:
        def stop() -> None:
            if self.app.call("GET", f"/workspaces/{workspace}/queues/{queue}").status == 404:
                return  # the scenario deleted the Queue: its Job had already ended
            self.app.call("POST", f"/workspaces/{workspace}/queues/{queue}/cancel")
            wait_for_queue(self.app, workspace, queue, "stopped")

        self.addCleanup(stop)

    def test_the_last_queue_of_a_workspace_cannot_be_deleted(self):
        workspace = self.make_workspace()
        self.assertEqual(self.queue_numbers(workspace), [1])

        refused = self.assertReply(self.delete(workspace, 1), 409, "conflict")

        self.assertTrue(refused.data["error"]["message"])
        self.assertEqual(self.queue_numbers(workspace), [1])

    def test_it_is_the_last_one_that_counts_not_the_first(self):
        workspace = self.make_workspace()
        self.app.post(f"/workspaces/{workspace}/queues", {"name": "Second"})

        self.assertReply(self.delete(workspace, 1), 204)  # the first may go while another remains

        self.assertEqual(self.queue_numbers(workspace), [2])
        self.assertReply(self.delete(workspace, 2), 409, "conflict")

    def test_a_queue_with_no_jobs_can_be_deleted(self):
        workspace, queue = self.workspace_with_second_queue("ok-agent")

        self.assertReply(self.delete(workspace, queue), 204)

        self.assertEqual(self.queue_numbers(workspace), [1])
        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/queues/{queue}"), 404, "not_found")

    def test_a_queued_job_blocks_the_deletion(self):
        workspace, queue = self.workspace_with_second_queue("ok-agent")
        job = self.add_job(workspace, queue)

        self.assertReply(self.delete(workspace, queue), 409, "conflict")

        self.assertEqual(self.queue_numbers(workspace), [1, 2])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "queued")

    def test_a_job_on_hold_blocks_the_deletion(self):
        workspace, queue = self.workspace_with_second_queue("ok-agent")
        job = self.add_job(workspace, queue)
        self.app.patch(f"/workspaces/{workspace}/jobs/{job['number']}", {"state": "on_hold"})

        self.assertReply(self.delete(workspace, queue), 409, "conflict")

        self.assertEqual(self.queue_numbers(workspace), [1, 2])

    def test_a_running_job_blocks_the_deletion(self):
        workspace, queue = self.workspace_with_second_queue("hanging-agent")
        job = self.add_job(workspace, queue)
        self.app.post(f"/workspaces/{workspace}/queues/{queue}/start")
        self.cancel_when_done(workspace, queue)
        wait_for_job(self.app, workspace, job["number"], "running")

        self.assertReply(self.delete(workspace, queue), 409, "conflict")

        self.assertEqual(self.queue_numbers(workspace), [1, 2])

    def test_a_job_waiting_for_the_user_blocks_the_deletion(self):
        workspace, queue = self.workspace_with_second_queue("asking-agent")
        job = self.add_job(workspace, queue)
        self.app.post(f"/workspaces/{workspace}/queues/{queue}/start")
        wait_for_job(self.app, workspace, job["number"], "user_input_required")

        self.assertReply(self.delete(workspace, queue), 409, "conflict")

        self.assertEqual(self.queue_numbers(workspace), [1, 2])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "user_input_required")

    def test_a_queue_with_only_completed_jobs_can_be_deleted_and_the_job_stays_in_history(self):
        workspace, queue = self.workspace_with_second_queue("ok-agent")
        job = self.add_job(workspace, queue)
        self.app.post(f"/workspaces/{workspace}/queues/{queue}/start")
        wait_for_job(self.app, workspace, job["number"], "completed")

        self.assertReply(self.delete(workspace, queue), 204)

        self.assertEqual(self.queue_numbers(workspace), [1])
        kept = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")
        self.assertEqual(kept["state"], "completed")  # run history is not lost with the Queue
        self.assertIsNone(kept["queue_number"])

    def test_a_failed_job_leaves_a_queued_copy_that_blocks_the_deletion_until_it_is_moved_away(self):
        workspace, queue = self.workspace_with_second_queue("failing-agent")
        job = self.add_job(workspace, queue)
        self.app.post(f"/workspaces/{workspace}/queues/{queue}/start")
        wait_for_job(self.app, workspace, job["number"], "failed")
        wait_for_queue(self.app, workspace, queue, "stopped")

        self.assertReply(self.delete(workspace, queue), 409, "conflict")  # the copy for the next run is queued

        self.move_queued_copy_to_first_queue(workspace, queue)
        self.assertReply(self.delete(workspace, queue), 204)
        self.assertEqual(self.queue_numbers(workspace), [1])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "failed")

    def test_a_cancelled_job_leaves_a_queued_copy_that_blocks_the_deletion_until_it_is_moved_away(self):
        workspace, queue = self.workspace_with_second_queue("hanging-agent")
        job = self.add_job(workspace, queue)
        self.app.post(f"/workspaces/{workspace}/queues/{queue}/start")
        self.cancel_when_done(workspace, queue)
        wait_for_job(self.app, workspace, job["number"], "running")
        self.app.post(f"/workspaces/{workspace}/queues/{queue}/cancel")
        wait_for_job(self.app, workspace, job["number"], "cancelled")
        wait_for_queue(self.app, workspace, queue, "stopped")

        self.assertReply(self.delete(workspace, queue), 409, "conflict")

        self.move_queued_copy_to_first_queue(workspace, queue)
        self.assertReply(self.delete(workspace, queue), 204)
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "cancelled")

    def move_queued_copy_to_first_queue(self, workspace: str, queue: int) -> None:
        """A Job that failed or was cancelled leaves a queued copy of itself in its Queue; take that copy elsewhere."""
        waiting = [
            j
            for j in self.app.get(f"/workspaces/{workspace}/jobs")["items"]
            if j["queue_number"] == queue and j["state"] == "queued"
        ]
        self.assertEqual(len(waiting), 1)
        self.app.patch(f"/workspaces/{workspace}/jobs/{waiting[0]['number']}", {"queue_number": 1})

    def test_a_queue_that_is_waiting_jobs_and_finished_jobs_together_cannot_be_deleted(self):
        workspace, queue = self.workspace_with_second_queue("ok-agent")
        finished = self.add_job(workspace, queue)
        self.app.post(f"/workspaces/{workspace}/queues/{queue}/start")
        wait_for_job(self.app, workspace, finished["number"], "completed")
        wait_for_queue(self.app, workspace, queue, "stopped")
        self.add_job(workspace, queue)  # a new waiting Job behind the finished one

        self.assertReply(self.delete(workspace, queue), 409, "conflict")

    def test_deleting_an_unknown_queue_is_404_and_nothing_is_deleted(self):
        workspace, queue = self.workspace_with_second_queue("ok-agent")
        self.assertReply(self.delete(workspace, 99), 404, "not_found")
        self.assertEqual(self.queue_numbers(workspace), [1, 2])


class QueueInputTests(BackendCase):
    def field_names(self, reply) -> list[str]:
        return [field["name"] for field in reply.data["error"]["fields"]]

    def test_every_independent_problem_is_reported_together_and_nothing_is_saved(self):
        workspace = self.make_workspace()
        queues = self.app.get(f"/workspaces/{workspace}/queues")
        bad = {"name": " ", "work_directory": "a\x00b"}

        created = self.app.call("POST", f"/workspaces/{workspace}/queues", bad)
        edited = self.app.call("PATCH", f"/workspaces/{workspace}/queues/1", bad)

        for reply in (created, edited):
            self.assertReply(reply, 400, "invalid_request")
            self.assertCountEqual(self.field_names(reply), ["name", "work_directory"])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues"), queues)
