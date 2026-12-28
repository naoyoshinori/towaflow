"""The Run History list in a real browser: finished Jobs only, newest first, the state filters, full-page Job Detail
navigation with unified follow-up Chat, and deleting a finished Job from its row action.
The full-page Job Detail view is covered in depth by `test_job_details`.

Without Playwright or Chromium this class is reported as skipped, never as passed.
"""

import re

import pytest

from tests.support.agents import add_agent, add_workflow, wait_for_job, wait_for_queue
from tests.support.browser import BrowserCase, chip
from tests.support.screens import JobDetailScreen, ShellScreen

pytestmark = pytest.mark.domain_work


class RunHistoryListTests(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_agent(cls.app, "ok-agent", "ok")
        add_agent(cls.app, "fail-agent", "fail")
        add_agent(cls.app, "hang-agent", "hang")

    def finished(self, name: str, title: str, agent: str, *, cancel: bool = False, workflow: str | None = None) -> int:
        """Run one Job to its end in a Queue of its own and return its number."""
        preset_id = self.ensure_preset(agent)
        queue = self.app.post(
            f"/workspaces/{name}/queues",
            {"name": f"Queue for {title}", "preset_id": preset_id},
        )["number"]
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": title, "content": ""})
        body: dict[str, object] = {"task_number": task["number"], "queue_number": queue}
        if workflow is not None:
            body["workflow_name"] = workflow
        job = self.app.post(f"/workspaces/{name}/jobs", body)
        self.app.call("POST", f"/workspaces/{name}/queues/{queue}/start")
        if cancel:
            wait_for_job(self.app, name, job["number"], "running")
            self.app.call("POST", f"/workspaces/{name}/queues/{queue}/cancel")
        ends = {"ok-agent": "completed", "fail-agent": "failed"}
        wait_for_job(self.app, name, job["number"], "cancelled" if cancel else ends[agent])
        wait_for_queue(self.app, name, queue, "stopped")
        return job["number"]

    def history_rows(self, page):
        return page.get_by_role("table").locator("tbody tr[data-key]")

    def history_row(self, page, job_number: int):
        return page.get_by_role("table").locator(f'tbody tr[data-key="{job_number}"]')

    def test_a_job_opens_full_page_with_task_chat_and_log_tabs_and_no_right_panel(self):
        name = self.workspace(None, defaults={"job_agent": "ok-agent"})
        add_workflow(self.app, name, "verify")
        job = self.finished(name, "Three tabs", "ok-agent", workflow="verify")
        page = self.open(f"#/w/{name}/history")
        self.history_rows(page).first.wait_for()

        self.assertEqual(page.get_by_role("tab").count(), 0)  # the list screen has no tabs
        self.assertNotIn("null", ShellScreen(page).center_panel.inner_text())  # no stray text
        self.history_row(page, job).click()

        detail = JobDetailScreen(page)
        detail.task_title.filter(has_text="Three tabs").wait_for()
        self.assertFalse(page.get_by_role("complementary", name="Job details").is_visible())
        self.assertTrue(page.url.endswith(f"#/w/{name}/history/{job}/task"), page.url)
        self.assertEqual(detail.tabs.all_inner_texts(), ["Task", "Chat", "Workflow log"])
        self.assertEqual(detail.tab("Task").get_attribute("aria-selected"), "true")
        self.assertNotIn("null", detail.root.inner_text())

    def test_the_list_has_finished_jobs_only_and_the_filters_narrow_it_and_persist_across_detail(self):
        name = self.workspace(None, defaults={"job_agent": "ok-agent"})
        passed = self.finished(name, "Passes", "ok-agent")
        failed = self.finished(name, "Fails", "fail-agent")
        cancelled = self.finished(name, "Cancelled", "hang-agent", cancel=True)
        waiting_task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Still waiting", "content": ""})
        self.app.post(f"/workspaces/{name}/jobs", {"task_number": waiting_task["number"], "queue_number": 1})
        page = self.open(f"#/w/{name}/history")
        rows = self.history_rows(page)

        def shown() -> list[int]:
            return rows.evaluate_all("rows => rows.map(r => Number(r.dataset.key))")

        self.app.wait_until(lambda: shown() == [cancelled, failed, passed], "the finished Jobs, newest first")
        for label, _value, expected in (
            ("Completed", "completed", [passed]),
            ("Failed", "failed", [failed]),
            ("Cancelled", "cancelled", [cancelled]),
        ):
            chip(page, label).click()
            self.app.wait_until(lambda e=expected: shown() == e, f"the {label} filter")
            chip(page, label).click()
        chip(page, "Failed").click()
        chip(page, "Cancelled").click()  # several chips match any of them
        self.app.wait_until(lambda: shown() == [cancelled, failed], "the Failed and Cancelled filters")

        # Open a Job and return via < Back: active filters remain intact
        self.history_row(page, failed).click()
        detail = JobDetailScreen(page)
        detail.root.wait_for()
        detail.go_back()
        self.app.wait_until(lambda: shown() == [cancelled, failed], "filters kept after returning from detail")

        chip(page, "Failed").click()
        chip(page, "Cancelled").click()
        self.app.wait_until(
            lambda: shown() == [cancelled, failed, passed], "all finished Jobs again"
        )  # not the waiting one

    def test_a_row_has_no_order_and_shows_how_long_ago_the_job_finished(self):
        name = self.workspace(None, defaults={"job_agent": "ok-agent"})
        job = self.finished(name, "Just done", "ok-agent")
        page = self.open(f"#/w/{name}/history")
        row = self.history_row(page, job)
        row.wait_for()

        head = [
            re.sub(r"[▲▼]", "", text).strip()
            for text in page.get_by_role("table").get_by_role("columnheader").all_inner_texts()
        ]

        self.assertEqual([h for h in head if h][:4], ["Job", "Title", "Status", "Completed"])  # no Order column
        finished = row.get_by_role("cell").nth(3).locator("span")
        self.assertRegex(finished.inner_text(), r"^(just now|\d+ minutes? ago)$")
        self.assertNotEqual(finished.get_attribute("title"), "")  # the exact time on hover

    def test_the_chat_tab_of_a_finished_job_allows_followup_messages(self):
        name = self.workspace(None, defaults={"job_agent": "ok-agent"})
        job = self.finished(name, "Follow up later", "ok-agent")
        page = self.open(f"#/w/{name}/history/{job}")
        detail = JobDetailScreen(page)
        detail.task_title.filter(has_text="Follow up later").wait_for()
        self.assertTrue(detail.tab("Workflow log").is_hidden())
        self.assertEqual(detail.tabs.all_inner_texts(), ["Task", "Chat"])
        self.assertEqual(detail.task_panel.locator('[data-field="workflow"]').inner_text(), "Workflow")

        detail.open_tab("Chat")
        box = detail.root.get_by_label("Message to the agent")
        box.wait_for()
        self.assertTrue(box.is_enabled())
        agent_btn = detail.chat_panel.get_by_role("button", name="Agent")
        self.assertIn("ok-agent", agent_btn.inner_text())
        self.assertTrue(agent_btn.is_disabled())

        box.fill("Follow up from Run History")
        detail.root.get_by_role("button", name="Send (Ctrl+Enter)").click()
        detail.root.get_by_text("Follow up from Run History").wait_for()
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{name}/jobs/{job}")["runtime"]["state"] == "idle",
            "follow-up turn to finish",
        )
        self.assertEqual(self.app.get(f"/workspaces/{name}/jobs/{job}")["state"], "completed")

    def test_a_finished_job_is_deleted_from_its_row_action_and_the_task_keeps_its_status(self):
        name = self.workspace(None, defaults={"job_agent": "ok-agent"})
        kept = self.finished(name, "Kept", "ok-agent")
        deleted = self.finished(name, "Deleted", "ok-agent")
        page = self.open(f"#/w/{name}/history")
        rows = self.history_rows(page)

        def shown() -> list[int]:
            return rows.evaluate_all("rows => rows.map(r => Number(r.dataset.key))")

        self.app.wait_until(lambda: shown() == [deleted, kept], "the finished Jobs")
        self.history_row(page, deleted).get_by_role("button", name=f"Delete Job #{deleted}").click()
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Delete", exact=True).click()

        self.app.wait_until(lambda: shown() == [kept], "the Job to leave the list")
        self.assertEqual(self.app.call("GET", f"/workspaces/{name}/jobs/{deleted}").status, 404)
        task = self.app.get(
            f"/workspaces/{name}/tasks/{self.app.get(f'/workspaces/{name}/jobs/{kept}')['task_number']}"
        )
        self.assertEqual((task["status"], task["latest_job"]["number"]), ("done", kept))

    def test_run_history_list_matches_48rem_width_and_renders_status_pills(self):
        name = self.workspace(None, defaults={"job_agent": "ok-agent"})
        job = self.finished(name, "Pill check", "ok-agent")
        queues = self.app.get(f"/workspaces/{name}/queues")["items"]
        queue_name = queues[0]["name"]

        page = self.open(f"#/w/{name}/history")
        page.set_viewport_size({"width": 1440, "height": 900})
        history_view = page.get_by_test_id("run-history-view")
        history_view.wait_for(state="visible")
        self.assertAlmostEqual(history_view.bounding_box()["width"], 768, delta=1)
        pill = self.history_row(page, job).get_by_test_id("status-pill-wrap")
        pill.wait_for(state="visible")
        self.assertEqual(pill.inner_text(), "Completed")
        self.assertEqual(history_view.get_by_text("Finished Jobs of the Workspace").count(), 0)

        ShellScreen(page).left_panel.get_by_role("link", name=queue_name, exact=True).click()
        queue_view = page.get_by_test_id("queue-view")
        queue_view.wait_for(state="visible")
        self.assertAlmostEqual(queue_view.bounding_box()["width"], 768, delta=1)
