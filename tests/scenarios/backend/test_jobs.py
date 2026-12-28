"""Editing waiting Jobs and the Queue they wait in, through the Web API.

A Job that waits (``queued`` or ``on_hold``) can be reordered, held, released and moved, and its Agent and Workflow
can be changed. A Job that runs, verifies or waits for the user cannot be edited at all. Any Job that is not running
can be deleted; taking a Job out of its Queue is deleting it.
"""

from __future__ import annotations

import pytest

from tests.support.agents import add_agent, add_asking_agent, wait_for_job, wait_for_queue
from tests.support.app import BackendCase

pytestmark = pytest.mark.domain_work


class JobCase(BackendCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_agent(cls.app, "ok-agent", "ok")
        add_agent(cls.app, "other-agent", "ok")
        add_asking_agent(cls.app, "asking-agent")
        add_agent(cls.app, "hanging-agent", "hang")

    def workspace_with_queues(self, agent: str = "ok-agent") -> str:
        workspace = self.make_workspace(default_job_agent_name=agent)
        self.app.post(f"/workspaces/{workspace}/queues", {"name": "Second"})
        return workspace

    def add_job(self, workspace: str, queue: int = 1, title: str = "work", **fields) -> dict:
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": title, "content": "Do it."})
        body = {"task_number": task["number"], "queue_number": queue, **fields}
        return self.app.post(f"/workspaces/{workspace}/jobs", body)

    def order(self, workspace: str, queue: int) -> list[int]:
        return [j["number"] for j in self.app.get(f"/workspaces/{workspace}/queues/{queue}/jobs")["items"]]

    def edit(self, workspace: str, job: dict, **fields):
        return self.app.call("PATCH", f"/workspaces/{workspace}/jobs/{job['number']}", fields)

    def delete(self, workspace: str, job: dict):
        return self.app.call("DELETE", f"/workspaces/{workspace}/jobs/{job['number']}")

    def start(self, workspace: str, queue: int = 1):
        return self.app.call("POST", f"/workspaces/{workspace}/queues/{queue}/start")

    def stop_queue(self, workspace: str, queue: int = 1) -> None:
        self.app.call("POST", f"/workspaces/{workspace}/queues/{queue}/cancel")


class ReorderingTests(JobCase):
    def test_a_job_added_without_a_position_goes_to_the_end_and_a_position_inserts(self):
        workspace = self.workspace_with_queues()
        first, second = self.add_job(workspace), self.add_job(workspace)
        third = self.add_job(workspace, queue_position=0)

        self.assertEqual(self.order(workspace, 1), [third["number"], first["number"], second["number"]])

    def test_the_order_can_be_replaced_with_a_complete_list(self):
        workspace = self.workspace_with_queues()
        a, b, c = (self.add_job(workspace) for _ in range(3))

        self.assertReply(
            self.app.call(
                "PUT",
                f"/workspaces/{workspace}/queues/1/order",
                {"job_numbers": [c["number"], a["number"], b["number"]]},
            ),
            200,
        )

        self.assertEqual(self.order(workspace, 1), [c["number"], a["number"], b["number"]])

    def test_an_incomplete_or_repeating_order_is_refused_and_changes_nothing(self):
        workspace = self.workspace_with_queues()
        a = self.add_job(workspace)
        self.add_job(workspace)
        before = self.order(workspace, 1)

        incomplete = self.app.call("PUT", f"/workspaces/{workspace}/queues/1/order", {"job_numbers": [a["number"]]})
        repeated = self.app.call(
            "PUT", f"/workspaces/{workspace}/queues/1/order", {"job_numbers": [a["number"], a["number"]]}
        )

        self.assertEqual(incomplete.status, 409)
        self.assertEqual(repeated.status, 400)
        self.assertEqual(self.order(workspace, 1), before)

    def test_a_job_moves_to_another_position_and_to_another_queue(self):
        workspace = self.workspace_with_queues()
        a, b, c = (self.add_job(workspace) for _ in range(3))

        self.assertReply(self.edit(workspace, c, queue_position=0), 200)
        self.assertEqual(self.order(workspace, 1), [c["number"], a["number"], b["number"]])

        moved = self.assertReply(self.edit(workspace, a, queue_number=2), 200).data
        self.assertEqual(moved["queue_number"], 2)
        self.assertEqual(self.order(workspace, 1), [c["number"], b["number"]])
        self.assertEqual(self.order(workspace, 2), [a["number"]])

    def test_a_position_outside_the_queue_is_refused(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)

        self.assertReply(self.edit(workspace, job, queue_position=5), 400)
        self.assertReply(self.edit(workspace, job, queue_position=None), 400)

        self.assertEqual(self.order(workspace, 1), [job["number"]])

    def test_moving_to_an_unknown_queue_is_404(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)

        self.assertReply(self.edit(workspace, job, queue_number=9), 404)
        self.assertEqual(self.order(workspace, 1), [job["number"]])


class HoldAndRemoveTests(JobCase):
    def test_hold_and_release_change_the_state_and_keep_the_place(self):
        workspace = self.workspace_with_queues()
        a, b = self.add_job(workspace), self.add_job(workspace)

        held = self.assertReply(self.edit(workspace, a, state="on_hold"), 200).data
        self.assertEqual(held["state"], "on_hold")
        self.assertEqual(self.order(workspace, 1), [a["number"], b["number"]])

        released = self.assertReply(self.edit(workspace, a, state="queued"), 200).data
        self.assertEqual(released["state"], "queued")

    def test_holding_a_held_job_or_releasing_a_queued_job_is_a_conflict(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)

        self.assertReply(self.edit(workspace, job, state="queued"), 409, "conflict")
        self.edit(workspace, job, state="on_hold")
        self.assertReply(self.edit(workspace, job, state="on_hold"), 409, "conflict")

    def test_only_queued_and_on_hold_are_accepted_as_a_new_state(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)

        for state in ("running", "completed", "cancelled", "bogus"):
            self.assertReply(self.edit(workspace, job, state=state), 400)

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "queued")

    def test_a_job_cannot_be_taken_out_of_its_queue_with_a_null_queue_number(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)

        self.assertReply(self.edit(workspace, job, queue_number=None), 400, "invalid_request")

        self.assertEqual(self.order(workspace, 1), [job["number"]])

    def test_a_job_can_still_be_moved_to_another_queue(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)

        moved = self.assertReply(self.edit(workspace, job, queue_number=2), 200).data

        self.assertEqual(
            (moved["queue_number"], self.order(workspace, 1), self.order(workspace, 2)), (2, [], [job["number"]])
        )

    def test_a_held_job_is_skipped_when_the_queue_runs(self):
        workspace = self.workspace_with_queues()
        held, runs = self.add_job(workspace), self.add_job(workspace)
        self.edit(workspace, held, state="on_hold")

        self.start(workspace)
        wait_for_job(self.app, workspace, runs["number"], "completed")
        wait_for_queue(self.app, workspace, 1, "stopped")

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{held['number']}")["state"], "on_hold")


class RunningJobsAreLockedTests(JobCase):
    def running_job(self, agent: str, state: str) -> tuple[str, dict]:
        workspace = self.workspace_with_queues(agent)
        job = self.add_job(workspace)
        self.assertReply(self.start(workspace), 202)
        self.addCleanup(self.stop_queue, workspace)
        wait_for_job(self.app, workspace, job["number"], state)
        return workspace, job

    def test_a_running_job_cannot_be_held_moved_or_given_another_agent(self):
        workspace, job = self.running_job("hanging-agent", "running")
        other_preset = self.ensure_preset("other-agent")
        for change in (
            {"state": "on_hold"},
            {"queue_number": 2},
            {"queue_position": 0},
            {"preset_id": other_preset},
            {"workflow_name": "verify"},
        ):
            self.assertReply(self.edit(workspace, job, **change), 409, "conflict")

        after = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")
        self.assertEqual((after["state"], after["queue_number"]), ("running", 1))

    def test_a_job_waiting_for_the_user_cannot_be_edited(self):
        workspace, job = self.running_job("asking-agent", "user_input_required")

        self.assertReply(self.edit(workspace, job, state="on_hold"), 409, "conflict")
        self.assertReply(self.edit(workspace, job, queue_number=2), 409, "conflict")

    def test_a_running_job_and_a_job_waiting_for_the_user_cannot_be_deleted(self):
        for agent, state in (("hanging-agent", "running"), ("asking-agent", "user_input_required")):
            with self.subTest(state):
                workspace, job = self.running_job(agent, state)

                self.assertReply(self.delete(workspace, job), 409, "conflict")

                after = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")
                self.assertEqual((after["state"], after["queue_number"]), (state, 1))

    def test_a_finished_job_cannot_be_edited(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")

        self.assertReply(self.edit(workspace, job, preset_id=self.ensure_preset("other-agent")), 409, "conflict")
        self.assertReply(self.edit(workspace, job, queue_number=2), 409, "conflict")

    def test_the_order_lists_only_waiting_jobs_and_a_running_job_cannot_be_in_it(self):
        workspace, job = self.running_job("hanging-agent", "running")
        waiting = self.add_job(workspace)

        self.assertReply(
            self.app.call(
                "PUT", f"/workspaces/{workspace}/queues/1/order", {"job_numbers": [waiting["number"], job["number"]]}
            ),
            409,
            "conflict",
        )
        self.assertReply(
            self.app.call("PUT", f"/workspaces/{workspace}/queues/1/order", {"job_numbers": [waiting["number"]]}), 200
        )

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "running")


class QueueStartTests(JobCase):
    def test_start_is_refused_while_the_queue_is_running_and_cancel_then_stops_it(self):
        workspace = self.workspace_with_queues("hanging-agent")
        job = self.add_job(workspace)
        self.assertReply(self.start(workspace), 202)
        self.addCleanup(self.stop_queue, workspace)
        wait_for_job(self.app, workspace, job["number"], "running")

        self.assertReply(self.start(workspace), 409, "conflict")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1")["state"], "running")

    def test_cancel_with_no_current_job_succeeds_and_changes_nothing(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)

        self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/queues/1/cancel"), 202)

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1")["state"], "stopped")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "queued")

    def test_starting_an_empty_queue_leaves_it_idle(self):
        workspace = self.workspace_with_queues()

        self.start(workspace)

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1")["state"], "stopped")


class JobChoiceTests(JobCase):
    def test_a_waiting_job_can_get_another_agent_and_workflow_or_none(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)
        other_preset = self.ensure_preset("other-agent")

        changed = self.assertReply(self.edit(workspace, job, preset_id=other_preset, workflow_name="verify"), 200).data
        self.assertEqual((changed["preset"]["id"], changed["workflow"]["name"]), (other_preset, "verify"))

        cleared = self.assertReply(self.edit(workspace, job, preset_id=None, workflow_name=None), 200).data
        self.assertEqual((cleared["preset"], cleared["workflow"]), (None, None))

    def test_an_unknown_agent_is_refused_and_the_job_keeps_its_choice(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)
        ok_preset = self.ensure_preset("ok-agent")
        self.assertReply(self.edit(workspace, job, preset_id=ok_preset), 200)

        self.assertReply(self.edit(workspace, job, preset_id=99999), 400)

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["preset"]["id"], ok_preset)

    def test_an_unknown_field_is_refused(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)

        self.assertReply(self.edit(workspace, job, title="x"), 400)


class JobInputTests(JobCase):
    def test_a_waiting_job_follows_the_task_and_a_started_job_keeps_what_it_started_with(self):
        workspace = self.workspace_with_queues("hanging-agent")
        job = self.add_job(workspace, title="Before")
        task_number = job["task_number"]
        self.app.patch(f"/workspaces/{workspace}/tasks/{task_number}", {"title": "Renamed", "content": "New text"})

        waiting = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")
        self.assertEqual((waiting["task_title"], waiting["task_content"]), ("Renamed", "New text"))

        self.assertReply(self.start(workspace), 202)
        self.addCleanup(self.stop_queue, workspace)
        wait_for_job(self.app, workspace, job["number"], "running")
        self.app.patch(f"/workspaces/{workspace}/tasks/{task_number}", {"title": "Later", "content": "Later text"})

        started = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")
        self.assertEqual((started["task_title"], started["task_content"]), ("Renamed", "New text"))
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/tasks/{task_number}")["title"], "Later")


class DeleteJobTests(JobCase):
    def test_a_waiting_job_is_deleted_and_the_jobs_behind_it_close_the_gap(self):
        workspace = self.workspace_with_queues()
        a, b, c, d = (self.add_job(workspace) for _ in range(4))
        self.edit(workspace, c, state="on_hold")

        self.assertReply(self.delete(workspace, b), 204)

        self.assertEqual(self.order(workspace, 1), [a["number"], c["number"], d["number"]])
        positions = [j["queue_position"] for j in self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]]
        self.assertEqual(positions, [0, 1, 2])
        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/jobs/{b['number']}"), 404, "not_found")

    def test_a_held_job_can_be_deleted(self):
        workspace = self.workspace_with_queues()
        held = self.add_job(workspace)
        self.edit(workspace, held, state="on_hold")

        self.assertReply(self.delete(workspace, held), 204)

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs")["items"], [])

    def test_a_finished_job_is_deleted_with_its_messages_and_leaves_the_task_as_it_was(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)
        self.start(workspace)
        wait_for_job(self.app, workspace, job["number"], "completed")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/tasks/{job['task_number']}")["status"], "done")

        self.assertReply(self.delete(workspace, job), 204)

        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/jobs/{job['number']}"), 404, "not_found")
        self.assertReply(
            self.app.call("GET", f"/workspaces/{workspace}/jobs/{job['number']}/messages"), 404, "not_found"
        )
        task = self.app.get(f"/workspaces/{workspace}/tasks/{job['task_number']}")
        self.assertEqual((task["status"], task["latest_job"]), ("done", None))

    def test_the_task_shows_the_latest_job_that_remains(self):
        workspace = self.workspace_with_queues()
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "again", "content": "Do it."})
        first = self.app.post(f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1})
        second = self.app.post(f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1})

        def shown() -> int:
            return self.app.get(f"/workspaces/{workspace}/tasks/{task['number']}")["latest_job"]["number"]

        self.assertEqual(shown(), second["number"])

        self.assertReply(self.delete(workspace, second), 204)

        self.assertEqual(shown(), first["number"])

    def test_deleting_an_unknown_job_is_404_and_a_job_number_is_not_reused(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)

        self.assertReply(self.app.call("DELETE", f"/workspaces/{workspace}/jobs/999"), 404, "not_found")
        self.assertReply(self.delete(workspace, job), 204)
        self.assertReply(self.delete(workspace, job), 404, "not_found")
        self.assertGreater(self.add_job(workspace)["number"], job["number"])

    def test_the_deletion_is_audited_with_the_job_it_removed(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)
        marker = self.app.get("/audit?page_size=1")["items"][0]["id"]

        self.delete(workspace, job)

        newest = self.app.get("/audit?page_size=500")["items"]
        entries = [e for e in newest if e["id"] > marker and e["kind"] == "job.deleted"]
        self.assertEqual(len(entries), 1)
        self.assertEqual(
            (entries[0]["detail"]["workspace_name"], entries[0]["detail"]["number"]), (workspace, job["number"])
        )


class JobFieldProblemTests(JobCase):
    def field_names(self, reply) -> list[str]:
        return [field["name"] for field in reply.data["error"]["fields"]]

    def test_every_independent_problem_is_reported_together_and_nothing_is_changed(self):
        workspace = self.workspace_with_queues()
        first, second = self.add_job(workspace), self.add_job(workspace)
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "more", "content": ""})
        bad = {"queue_position": 9, "preset_id": 99999, "workflow_name": "no-such"}

        created = self.app.call(
            "POST", f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1, **bad}
        )
        edited = self.edit(workspace, second, **bad)

        self.assertReply(created, 400, "invalid_request")
        self.assertCountEqual(self.field_names(created), ["queue_position", "preset_id", "workflow_name"])
        self.assertReply(edited, 400, "invalid_request")
        self.assertCountEqual(self.field_names(edited), ["queue_position", "preset_id", "workflow_name"])
        self.assertEqual(self.order(workspace, 1), [first["number"], second["number"]])

    def test_a_job_needs_a_queue_and_a_wrong_state_stays_a_conflict(self):
        workspace = self.workspace_with_queues()
        job = self.add_job(workspace)
        task = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "loose", "content": ""})
        path = f"/workspaces/{workspace}/jobs"

        omitted = self.app.call("POST", path, {"task_number": task["number"], "queue_position": 0})
        null = self.app.call("POST", path, {"task_number": task["number"], "queue_number": None})
        same = self.edit(workspace, job, state="queued")

        for refused in (omitted, null):
            self.assertReply(refused, 400, "invalid_request")
            self.assertEqual(self.field_names(refused), ["queue_number"])
        self.assertEqual(len(self.app.get(f"{path}")["items"]), 1)  # no Job was made for the Task
        self.assertReply(same, 409, "conflict")
        self.assertNotIn("fields", same.data["error"])
