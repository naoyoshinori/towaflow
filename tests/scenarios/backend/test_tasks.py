"""Tasks, through the Web API.

Specification: docs/tasks.md, docs/design/web-api.md.

Two Task rules of the guide belong to the Web UI and are covered by the browser scenarios, not here: reopening a
completed Task before it is added to a Queue (the server leaves the status as it is), and the Markdown preview.
"""

from __future__ import annotations

import time

import pytest

from tests.support.agents import add_agent, add_asking_agent, wait_for_job, wait_for_queue
from tests.support.app import BackendCase

pytestmark = pytest.mark.domain_work

# The timestamps of the API have a resolution of one second: an order that depends on them needs a pause between
# the two actions.
TICK = 1.1


class TaskCase(BackendCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_agent(cls.app, "ok-agent", "ok")
        add_agent(cls.app, "failing-agent", "fail")
        add_asking_agent(cls.app, "asking-agent")
        add_agent(cls.app, "hanging-agent", "hang")

    def make_task(self, workspace: str, title: str = "A task", content: str = "", **fields) -> dict:
        return self.app.post(f"/workspaces/{workspace}/tasks", {"title": title, "content": content, **fields})

    def task(self, workspace: str, number: int) -> dict:
        return self.app.get(f"/workspaces/{workspace}/tasks/{number}")

    def numbers(self, workspace: str, query: str = "") -> list[int]:
        return [t["number"] for t in self.app.get(f"/workspaces/{workspace}/tasks{query}")["items"]]

    def stop_queue(self, workspace: str) -> None:
        """End what a scenario started: cancel the running Job and wait for its processes to be gone."""
        self.app.call("POST", f"/workspaces/{workspace}/queues/1/cancel")
        wait_for_queue(self.app, workspace, 1, "stopped")

    def add_job(self, workspace: str, task: dict, queue: int = 1, **choice) -> dict:
        body = {"task_number": task["number"], "queue_number": queue, **choice}
        return self.app.post(f"/workspaces/{workspace}/jobs", body)


class CreatingATaskTests(TaskCase):
    def test_a_task_starts_as_todo_with_no_choices_and_is_read_back(self):
        workspace = self.make_workspace()

        created = self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/tasks", {"title": "Write it", "content": "Details"}), 201
        ).data

        self.assertEqual((created["title"], created["content"], created["status"]), ("Write it", "Details", "todo"))
        self.assertFalse(created["archived"])
        for empty in ("chat_number", "pinned_at", "latest_job"):
            self.assertIsNone(created[empty], empty)
        self.assertEqual(self.task(workspace, created["number"]), created)

    def test_execution_settings_on_task_are_rejected(self):
        workspace = self.make_workspace()

        refused = self.app.call(
            "POST",
            f"/workspaces/{workspace}/tasks",
            {"title": "x", "agent_tool_name": "ok-agent", "workflow_name": "verify"},
        )

        self.assertReply(refused, 400, "invalid_request")
        self.assertEqual(self.numbers(workspace), [])

    def test_numbers_are_local_to_the_workspace(self):
        one, two = self.make_workspace(), self.make_workspace()

        first, second = self.make_task(one), self.make_task(one)
        other = self.make_task(two)

        self.assertEqual((first["number"], second["number"], other["number"]), (1, 2, 1))

    def test_the_content_is_optional_and_stored_as_typed(self):
        workspace = self.make_workspace()
        typed = "# Heading\n\n- [ ] item  \n\n```py\nprint('x')\n```\n\n  indented\n"

        plain = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "No content"})
        marked = self.make_task(workspace, "Markdown", typed)

        self.assertEqual(plain["content"], "")
        self.assertEqual(self.task(workspace, marked["number"])["content"], typed)

    def test_a_task_may_start_with_a_status_but_only_one_of_the_three(self):
        workspace = self.make_workspace()

        self.assertEqual(self.make_task(workspace, status="in_progress")["status"], "in_progress")
        self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/tasks", {"title": "x", "content": "", "status": "open"}),
            400,
            "invalid_request",
        )

    def test_invalid_input_creates_nothing(self):
        workspace = self.make_workspace()
        for body in (
            {"title": "", "content": ""},
            {"content": "no title"},
            {"title": "x", "content": "", "unknown_field": 1},
            {"title": "x", "content": 5},
        ):
            with self.subTest(body=body):
                self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/tasks", body), 400, "invalid_request")
        self.assertEqual(self.numbers(workspace), [])

    def test_a_task_in_an_unknown_workspace_is_404(self):
        self.assertReply(
            self.app.call("POST", "/workspaces/ghost/tasks", {"title": "x", "content": ""}), 404, "not_found"
        )
        self.assertReply(self.app.call("GET", "/workspaces/ghost/tasks"), 404, "not_found")


class TasksFromAChatTests(TaskCase):
    def test_a_task_made_from_a_chat_links_back_to_it(self):
        workspace = self.make_workspace()
        chat = self.app.post(f"/workspaces/{workspace}/chats", {})

        created = self.assertReply(
            self.app.call(
                "POST",
                f"/workspaces/{workspace}/chats/{chat['number']}/tasks",
                {"title": "From chat", "content": "Do x"},
            ),
            201,
        ).data

        self.assertEqual(
            (created["chat_number"], created["title"], created["content"]), (chat["number"], "From chat", "Do x")
        )
        self.assertEqual(created["status"], "todo")
        self.assertEqual(self.numbers(workspace, f"?chat_number={chat['number']}"), [created["number"]])

    def test_a_task_made_on_the_tasks_screen_has_no_source_chat(self):
        workspace = self.make_workspace()
        chat = self.app.post(f"/workspaces/{workspace}/chats", {})
        from_chat = self.app.post(
            f"/workspaces/{workspace}/chats/{chat['number']}/tasks", {"title": "linked", "content": "x"}
        )
        direct = self.make_task(workspace, "direct")

        self.assertIsNone(direct["chat_number"])
        self.assertEqual(self.numbers(workspace, f"?chat_number={chat['number']}"), [from_chat["number"]])

    def test_a_task_can_name_its_source_chat_when_created_directly(self):
        workspace = self.make_workspace()
        chat = self.app.post(f"/workspaces/{workspace}/chats", {})

        linked = self.make_task(workspace, chat_number=chat["number"])

        self.assertEqual(linked["chat_number"], chat["number"])
        self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/tasks", {"title": "x", "content": "", "chat_number": 99}),
            400,
            "invalid_request",
        )

    def test_a_chat_task_needs_content_or_a_message_and_a_known_chat(self):
        workspace = self.make_workspace()
        chat = self.app.post(f"/workspaces/{workspace}/chats", {})

        self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/chats/{chat['number']}/tasks", {}), 400, "invalid_request"
        )
        self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/chats/99/tasks", {"title": "x", "content": "y"}),
            404,
            "not_found",
        )
        self.assertEqual(self.numbers(workspace), [])


class EditingATaskTests(TaskCase):
    def test_title_content_and_status_are_edited_together_or_alone(self):
        workspace = self.make_workspace()
        task = self.make_task(workspace, "Before", "old")

        changed = self.app.patch(
            f"/workspaces/{workspace}/tasks/{task['number']}",
            {"title": "After", "content": "new", "status": "in_progress"},
        )
        self.assertEqual((changed["title"], changed["content"], changed["status"]), ("After", "new", "in_progress"))

        only_status = self.app.patch(f"/workspaces/{workspace}/tasks/{task['number']}", {"status": "done"})
        self.assertEqual(
            (only_status["title"], only_status["content"], only_status["status"]), ("After", "new", "done")
        )
        self.assertEqual(self.task(workspace, task["number"]), only_status)

    def test_a_status_outside_the_three_values_is_refused(self):
        workspace = self.make_workspace()
        task = self.make_task(workspace)
        for status in ("open", "closed", "DONE", "", None):
            with self.subTest(status=status):
                self.assertReply(
                    self.app.call("PATCH", f"/workspaces/{workspace}/tasks/{task['number']}", {"status": status}),
                    400,
                    "invalid_request",
                )
        self.assertEqual(self.task(workspace, task["number"])["status"], "todo")

    def test_fields_that_cannot_be_cleared_refuse_null_and_an_empty_title_is_refused(self):
        workspace = self.make_workspace()
        task = self.make_task(workspace, "Keep", "keep")
        path = f"/workspaces/{workspace}/tasks/{task['number']}"
        for body in ({"title": None}, {"title": ""}, {"content": None}, {"archived": None}, {"pinned": None}):
            with self.subTest(body=body):
                self.assertReply(self.app.call("PATCH", path, body), 400, "invalid_request")
        self.assertEqual(self.task(workspace, task["number"])["title"], "Keep")

    def field_names(self, reply) -> list[str]:
        return [field["name"] for field in reply.data["error"]["fields"]]

    def test_every_independent_problem_is_reported_together_and_nothing_is_saved(self):
        workspace = self.make_workspace()
        task = self.make_task(workspace, "Keep", "keep")
        path = f"/workspaces/{workspace}/tasks/{task['number']}"
        bad = {"title": " "}

        edited = self.app.call("PATCH", path, bad)
        created = self.app.call(
            "POST",
            f"/workspaces/{workspace}/tasks",
            {"title": " ", "chat_number": 99},
        )

        self.assertReply(edited, 400, "invalid_request")
        self.assertIn("title", self.field_names(edited))
        self.assertReply(created, 400, "invalid_request")
        self.assertCountEqual(self.field_names(created), ["title", "chat_number"])
        self.assertEqual(self.task(workspace, task["number"])["title"], "Keep")
        self.assertEqual(self.numbers(workspace), [task["number"]])

    def test_archiving_a_task_with_an_active_job_is_a_conflict_without_fields(self):
        workspace = self.make_workspace()
        task = self.make_task(workspace)
        self.add_job(workspace, task)

        reply = self.app.call("PATCH", f"/workspaces/{workspace}/tasks/{task['number']}", {"archived": True})

        self.assertReply(reply, 409, "conflict")
        self.assertNotIn("fields", reply.data["error"])

    def test_an_edit_updates_the_update_time_and_a_pin_does_not(self):
        workspace = self.make_workspace()
        task = self.make_task(workspace)
        path = f"/workspaces/{workspace}/tasks/{task['number']}"
        time.sleep(TICK)

        pinned = self.app.patch(path, {"pinned": True})
        self.assertEqual(pinned["updated_at"], task["updated_at"])
        time.sleep(TICK)
        edited = self.app.patch(path, {"title": "Edited"})

        self.assertGreater(edited["updated_at"], task["updated_at"])

    def test_an_unknown_task_is_404(self):
        workspace = self.make_workspace()
        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/tasks/99"), 404, "not_found")
        self.assertReply(self.app.call("PATCH", f"/workspaces/{workspace}/tasks/99", {"title": "x"}), 404, "not_found")
        self.assertReply(self.app.call("DELETE", f"/workspaces/{workspace}/tasks/99"), 404, "not_found")


class ListingTasksTests(TaskCase):
    def test_the_list_filters_by_archive_state_and_status(self):
        workspace = self.make_workspace()
        todo = self.make_task(workspace, "todo")
        working = self.make_task(workspace, "working", status="in_progress")
        done = self.make_task(workspace, "done", status="done")
        self.app.patch(f"/workspaces/{workspace}/tasks/{done['number']}", {"archived": True})

        self.assertEqual(sorted(self.numbers(workspace)), [todo["number"], working["number"]])  # active is the default
        self.assertEqual(sorted(self.numbers(workspace, "?archive=active")), [todo["number"], working["number"]])
        self.assertEqual(self.numbers(workspace, "?archive=archived"), [done["number"]])
        self.assertEqual(sorted(self.numbers(workspace, "?archive=all")), [1, 2, 3])
        self.assertEqual(self.numbers(workspace, "?status=in_progress"), [working["number"]])
        self.assertEqual(self.numbers(workspace, "?archive=all&status=done"), [done["number"]])

    def test_a_filter_that_names_nothing_valid_is_refused(self):
        workspace = self.make_workspace()
        for query in (
            "?status=open",
            "?archive=everything",
            "?page=0",
            "?page_size=0",
            "?page_size=abc",
            "?sort=content",
            "?order=up",
        ):
            with self.subTest(query=query):
                self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/tasks{query}"), 400, "invalid_request")

    def test_the_list_can_be_cut_into_pages(self):
        workspace = self.make_workspace()
        for index in range(3):
            self.make_task(workspace, f"task {index}")

        self.assertEqual(len(self.numbers(workspace, "?page_size=2")), 2)

    def test_the_list_is_ordered_by_last_update_and_an_edit_moves_a_task_to_the_top(self):
        workspace = self.make_workspace()
        oldest, middle, newest = (self.make_task(workspace, name) for name in ("oldest", "middle", "newest"))
        self.assertEqual(self.numbers(workspace), [newest["number"], middle["number"], oldest["number"]])

        time.sleep(TICK)
        self.app.patch(f"/workspaces/{workspace}/tasks/{oldest['number']}", {"title": "oldest, edited"})

        self.assertEqual(self.numbers(workspace), [oldest["number"], newest["number"], middle["number"]])


class ArchivingATaskTests(TaskCase):
    def test_archive_and_restore_are_reversible_and_an_archived_task_stays_readable(self):
        workspace = self.make_workspace()
        task = self.make_task(workspace, "Keep me", "content")
        path = f"/workspaces/{workspace}/tasks/{task['number']}"

        archived = self.app.patch(path, {"archived": True})
        self.assertTrue(archived["archived"])
        self.assertEqual(
            (self.task(workspace, task["number"])["title"], self.task(workspace, task["number"])["content"]),
            ("Keep me", "content"),
        )
        self.assertNotIn(task["number"], self.numbers(workspace))

        restored = self.app.patch(path, {"archived": False})
        self.assertFalse(restored["archived"])
        self.assertIn(task["number"], self.numbers(workspace))

    def test_a_task_with_a_job_in_a_queue_cannot_be_archived_and_says_why(self):
        workspace = self.make_workspace(default_job_agent_name="ok-agent")
        task = self.make_task(workspace)
        self.add_job(workspace, task)

        refused = self.assertReply(
            self.app.call("PATCH", f"/workspaces/{workspace}/tasks/{task['number']}", {"archived": True}),
            409,
            "conflict",
        )

        self.assertTrue(refused.data["error"]["message"])
        self.assertFalse(self.task(workspace, task["number"])["archived"])

    def test_an_archived_task_cannot_create_a_job(self):
        workspace = self.make_workspace(default_job_agent_name="ok-agent")
        task = self.make_task(workspace)
        self.app.patch(f"/workspaces/{workspace}/tasks/{task['number']}", {"archived": True})

        self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1}),
            409,
            "conflict",
        )

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs")["items"], [])


class AddingATaskToAQueueTests(TaskCase):
    def test_a_job_is_added_at_the_end_of_the_chosen_queue_and_the_task_shows_it(self):
        workspace = self.make_workspace(default_job_agent_name="ok-agent")
        second_queue = self.app.post(f"/workspaces/{workspace}/queues", {"name": "Second"})
        first, second = self.make_task(workspace, "first"), self.make_task(workspace, "second")

        self.add_job(workspace, first, queue=1)
        job = self.add_job(workspace, second, queue=1)
        elsewhere = self.add_job(workspace, self.make_task(workspace, "third"), queue=second_queue["number"])

        self.assertEqual((job["state"], job["queue_number"], job["queue_position"]), ("queued", 1, 1))
        self.assertEqual((elsewhere["queue_number"], elsewhere["queue_position"]), (second_queue["number"], 0))
        shown = self.task(workspace, second["number"])["latest_job"]
        self.assertEqual(
            (shown["number"], shown["state"], shown["queue_number"], shown["queue_name"], shown["queue_position"]),
            (job["number"], "queued", 1, "Queue", 1),
        )

    def test_a_job_needs_a_known_task_and_queue(self):
        workspace = self.make_workspace(default_job_agent_name="ok-agent")
        task = self.make_task(workspace)
        for body, status in (
            ({"task_number": 99, "queue_number": 1}, 404),
            ({"task_number": task["number"], "queue_number": 99}, 404),
            ({"queue_number": 1}, 400),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.app.call("POST", f"/workspaces/{workspace}/jobs", body).status, status)
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs")["items"], [])

    def test_a_job_without_an_agent_is_accepted_and_refuses_queue_start(self):
        workspace = self.make_workspace()  # no Preset anywhere
        task = self.make_task(workspace)

        job = self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": 1}),
            201,
        ).data
        reply = self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/queues/1/start"),
            409,
            "conflict",
        )
        self.assertIn("Preset", reply.data["error"]["message"])

        self.assertIsNone(job["preset"])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1")["state"], "stopped")
        after = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")
        self.assertEqual(after["state"], "queued")  # preflight leaves Job untouched


class TaskStatusFollowsItsJobsTests(TaskCase):
    def test_a_completed_job_makes_the_task_done(self):
        workspace = self.make_workspace(default_job_agent_name="ok-agent", default_workflow_name="verify")
        task = self.make_task(workspace)
        job = self.add_job(workspace, task)

        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "completed")

        self.assertEqual(self.task(workspace, task["number"])["status"], "done")

    def test_a_status_change_made_by_a_job_moves_the_task_to_the_top_of_the_list(self):
        workspace = self.make_workspace(default_job_agent_name="ok-agent", default_workflow_name="verify")
        first = self.make_task(workspace, "first")
        second = self.make_task(workspace, "second")
        time.sleep(TICK)
        job = self.add_job(workspace, first)

        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "completed")

        self.assertEqual(self.numbers(workspace)[0], first["number"])
        self.assertEqual(self.numbers(workspace)[1], second["number"])

    def test_a_failed_job_leaves_the_task_in_progress(self):
        workspace = self.make_workspace(default_job_agent_name="failing-agent")
        task = self.make_task(workspace)
        job = self.add_job(workspace, task)

        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "failed")

        self.assertEqual(self.task(workspace, task["number"])["status"], "in_progress")

    def test_a_job_that_starts_makes_the_task_in_progress(self):
        workspace = self.make_workspace(default_job_agent_name="asking-agent")
        task = self.make_task(workspace)
        job = self.add_job(workspace, task)
        self.assertEqual(self.task(workspace, task["number"])["status"], "todo")  # queued is not started

        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "user_input_required")

        self.assertEqual(self.task(workspace, task["number"])["status"], "in_progress")

    def test_a_cancelled_job_leaves_the_task_in_progress(self):
        workspace = self.make_workspace(default_job_agent_name="hanging-agent")
        task = self.make_task(workspace)
        job = self.add_job(workspace, task)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        self.addCleanup(self.stop_queue, workspace)
        wait_for_job(self.app, workspace, job["number"], "running")
        self.assertEqual(self.task(workspace, task["number"])["status"], "in_progress")

        self.app.post(f"/workspaces/{workspace}/queues/1/cancel")
        wait_for_job(self.app, workspace, job["number"], "cancelled")

        self.assertEqual(self.task(workspace, task["number"])["status"], "in_progress")

    def test_the_status_can_still_be_changed_by_hand(self):
        workspace = self.make_workspace(default_job_agent_name="failing-agent")
        task = self.make_task(workspace)
        job = self.add_job(workspace, task)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "failed")

        self.assertEqual(
            self.app.patch(f"/workspaces/{workspace}/tasks/{task['number']}", {"status": "todo"})["status"], "todo"
        )


class DeletingATaskTests(TaskCase):
    def test_a_task_is_deleted_and_gone(self):
        workspace = self.make_workspace()
        task = self.make_task(workspace)

        self.assertReply(self.app.call("DELETE", f"/workspaces/{workspace}/tasks/{task['number']}"), 204)

        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/tasks/{task['number']}"), 404, "not_found")
        self.assertEqual(self.numbers(workspace, "?archive=all"), [])

    def test_jobs_that_never_started_are_deleted_with_the_task(self):
        workspace = self.make_workspace(default_job_agent_name="ok-agent")
        task = self.make_task(workspace)
        waiting = self.add_job(workspace, task)
        held = self.add_job(workspace, task)
        self.app.patch(f"/workspaces/{workspace}/jobs/{held['number']}", {"state": "on_hold"})

        self.assertReply(self.app.call("DELETE", f"/workspaces/{workspace}/tasks/{task['number']}"), 204)

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs")["items"], [])
        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/jobs/{waiting['number']}"), 404, "not_found")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"], [])

    def test_deleting_a_task_with_waiting_job_compacts_remaining_queue_positions(self):
        workspace = self.make_workspace(default_job_agent_name="ok-agent")
        t1 = self.make_task(workspace, "t1")
        t2 = self.make_task(workspace, "t2")
        t3 = self.make_task(workspace, "t3")
        j1 = self.add_job(workspace, t1)
        j2 = self.add_job(workspace, t2)
        j3 = self.add_job(workspace, t3)
        self.assertEqual((j1["queue_position"], j2["queue_position"], j3["queue_position"]), (0, 1, 2))

        self.assertReply(self.app.call("DELETE", f"/workspaces/{workspace}/tasks/{t1['number']}"), 204)

        remaining = self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]
        self.assertEqual(
            [(j["number"], j["queue_position"]) for j in remaining],
            [(j2["number"], 0), (j3["number"], 1)],
        )
        j4 = self.add_job(workspace, t3)
        after_append = self.app.get(f"/workspaces/{workspace}/queues/1/jobs")["items"]
        self.assertEqual(
            [(j["number"], j["queue_position"]) for j in after_append],
            [(j2["number"], 0), (j3["number"], 1), (j4["number"], 2)],
        )

    def test_finished_jobs_stay_in_run_history_with_the_task_content_they_started_with(self):
        workspace = self.make_workspace(default_job_agent_name="ok-agent")
        task = self.make_task(workspace, "Finished work", "what was asked")
        job = self.add_job(workspace, task)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "completed")

        self.assertReply(self.app.call("DELETE", f"/workspaces/{workspace}/tasks/{task['number']}"), 204)

        kept = self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")
        self.assertEqual(kept["state"], "completed")
        self.assertIsNone(kept["task_number"])  # no link to a Task any more
        self.assertEqual((kept["task_title"], kept["task_content"]), ("Finished work", "what was asked"))
        self.assertIn(job["number"], [j["number"] for j in self.app.get(f"/workspaces/{workspace}/jobs")["items"]])

    def test_a_task_with_a_job_waiting_for_the_user_cannot_be_deleted(self):
        workspace = self.make_workspace(default_job_agent_name="asking-agent")
        task = self.make_task(workspace)
        job = self.add_job(workspace, task)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        wait_for_job(self.app, workspace, job["number"], "user_input_required")

        refused = self.assertReply(
            self.app.call("DELETE", f"/workspaces/{workspace}/tasks/{task['number']}"), 409, "conflict"
        )

        self.assertTrue(refused.data["error"]["message"])
        self.assertEqual(self.task(workspace, task["number"])["title"], task["title"])  # nothing was lost
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "user_input_required")

    def test_a_task_with_a_running_job_cannot_be_deleted(self):
        workspace = self.make_workspace(default_job_agent_name="hanging-agent")
        task = self.make_task(workspace)
        job = self.add_job(workspace, task)
        self.app.post(f"/workspaces/{workspace}/queues/1/start")
        self.addCleanup(self.stop_queue, workspace)
        wait_for_job(self.app, workspace, job["number"], "running")

        self.assertReply(self.app.call("DELETE", f"/workspaces/{workspace}/tasks/{task['number']}"), 409, "conflict")

        self.assertEqual(self.task(workspace, task["number"])["number"], task["number"])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/jobs/{job['number']}")["state"], "running")


class TaskAccessTests(TaskCase):
    def test_a_token_with_a_role_in_one_workspace_cannot_reach_the_tasks_of_another(self):
        inside, outside = self.make_workspace(), self.make_workspace()
        task = self.make_task(outside)
        secret = self.app.make_token(self.unique("limited"), "user", [inside])

        self.assertReply(self.app.call("GET", f"/workspaces/{inside}/tasks", token=secret), 200)
        self.assertReply(
            self.app.call("POST", f"/workspaces/{inside}/tasks", {"title": "x", "content": ""}, token=secret), 201
        )
        self.assertReply(self.app.call("GET", f"/workspaces/{outside}/tasks", token=secret), 404, "not_found")
        self.assertReply(
            self.app.call("POST", f"/workspaces/{outside}/tasks", {"title": "x", "content": ""}, token=secret), 404
        )
        self.assertReply(
            self.app.call("PATCH", f"/workspaces/{outside}/tasks/{task['number']}", {"title": "x"}, token=secret), 404
        )
        self.assertReply(self.app.call("DELETE", f"/workspaces/{outside}/tasks/{task['number']}", token=secret), 404)
        self.assertEqual(self.task(outside, task["number"])["title"], task["title"])
