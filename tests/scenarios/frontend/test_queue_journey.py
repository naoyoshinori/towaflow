"""The Queue and Job journey in a real browser: Queues in the left panel, ordering and holding waiting Jobs, Start and
Cancel, and the requests of an Agent in the Queue's Chat tab.

The Queue screen has no Move to another Queue or Agent editing today, so none is tested here.
Every test makes a Workspace of its own on the shared daemon. Without Playwright or Chromium this class is reported as
skipped, never as passed.
"""

import sys

import pytest

from tests.support.agents import add_agent, add_asking_agent, wait_for_job, wait_for_queue
from tests.support.browser import BrowserCase
from tests.support.screens import JobDetailScreen, QueueScreen, ShellScreen

pytestmark = pytest.mark.domain_work


class QueueJourneyTests(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_agent(cls.app, "ok-agent", "ok")
        add_agent(cls.app, "hang-agent", "hang")
        add_asking_agent(cls.app, "asking-agent")
        add_asking_agent(  # asks for a name, free text, and goes on once it is answered
            cls.app,
            "questioning-agent",
            {
                "session_id": "queue_form",
                "steps": [
                    {
                        "elicitation": {
                            "schema": {
                                "type": "object",
                                "properties": {"name": {"type": "string", "title": "Your name?"}},
                            }
                        }
                    },
                    {"text": " done"},
                ],
            },
        )

    def queue_workspace(self, agent: str, *titles: str) -> tuple[str, list[int]]:
        """A Workspace whose Queue 1 holds one waiting Job per title; returns the Workspace and the Job numbers."""
        name = self.workspace(None, defaults={"job_agent": agent})
        numbers = []
        for title in titles:
            task = self.app.post(f"/workspaces/{name}/tasks", {"title": title, "content": ""})
            numbers.append(
                self.app.post(f"/workspaces/{name}/jobs", {"task_number": task["number"], "queue_number": 1})["number"]
            )
        return name, numbers

    def waiting_order(self, name: str) -> list[int]:
        return [
            j["number"] for j in self.app.get(f"/workspaces/{name}/queues/1/jobs")["items"] if j["state"] == "queued"
        ]

    def dismiss_floating_notices(self, page, *, wait_for_text: str | None = None) -> None:
        """Close visible floating notices under the bell so top-right row actions can be clicked."""
        popups = ShellScreen(page).popup_notices
        if wait_for_text is not None:
            popups.get_by_test_id("popup-notice").filter(has_text=wait_for_text).wait_for(state="visible")
        for _ in range(10):
            if not popups.is_visible():
                return
            close_btn = popups.get_by_test_id("popup-close").first
            if close_btn.count() == 0 or not close_btn.is_visible():
                return
            close_btn.click()

    def test_the_job_chat_stays_mounted_while_the_queue_changes(self):
        name, (job,) = self.queue_workspace("questioning-agent", "Mounted")
        page = self.open(f"#/w/{name}/queue/1")
        queue = QueueScreen(page)
        shell = ShellScreen(page)
        self.assertEqual(page.get_by_role("tab").count(), 0)
        self.assertEqual(queue.job_row(job).get_by_role("button", name=f"Open Job #{job} Chat").count(), 0)

        queue.start()
        wait_for_job(self.app, name, job, "user_input_required")
        chat_btn = queue.job_row(job).get_by_role("button", name=f"Open Job #{job} Chat")
        self.app.wait_until(chat_btn.is_enabled, "running job chat button to enable")
        self.dismiss_floating_notices(page, wait_for_text=f"Job #{job} is waiting for you")
        chat_btn.click()
        box = page.get_by_label("Message to the agent")
        box.wait_for(state="visible")
        self.app.wait_until(box.is_enabled, "composer input to enable for question")
        box.fill("Draft kept across live queue update")

        self.app.patch(f"/workspaces/{name}/queues/1", {"name": "Renamed queue"})

        shell.breadcrumb.get_by_role("link", name="Renamed queue", exact=True).wait_for()
        self.assertEqual(box.input_value(), "Draft kept across live queue update")
        page.get_by_role("button", name="Stop", exact=True).click()
        wait_for_job(self.app, name, job, "cancelled")

    def test_a_queue_is_added_in_the_settings_and_deleted_from_the_left_panel(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/settings/queues")

        page.get_by_role("button", name="New", exact=True).click()
        form = page.get_by_test_id("queue-form")
        form.wait_for(state="visible")
        form.get_by_label("Name", exact=True).fill("Release train")
        form.get_by_role("button", name="Save").click()
        page.get_by_text("Queue saved").wait_for()
        page.get_by_role("link", name="Back", exact=True).click()

        nav_queues = page.get_by_test_id("nav-queues")
        nav_queues.get_by_role("link", name="Release train").wait_for()
        self.assertEqual(
            [q["name"] for q in self.app.get(f"/workspaces/{name}/queues")["items"]], ["Queue", "Release train"]
        )
        self.assertEqual(page.get_by_role("button", name="New Queue").count(), 0)  # the left panel has no add button

        page.get_by_role("button", name="More actions for Release train").click()
        page.get_by_role("menuitem", name="Delete").click()
        page.get_by_role("button", name="Delete", exact=True).click()

        nav_queues.get_by_role("link", name="Release train").wait_for(state="detached")
        self.assertEqual([q["name"] for q in self.app.get(f"/workspaces/{name}/queues")["items"]], ["Queue"])

    def test_a_job_opens_its_task_in_the_right_panel_or_modal_like_tasks_screen(self):
        name, (first, second) = self.queue_workspace("ok-agent", "First job", "Second job")
        page = self.open(f"#/w/{name}/queue/1")
        page.set_viewport_size({"width": 1680, "height": 800})
        panel = page.get_by_role("complementary", name="Task details")
        self.assertFalse(panel.is_visible())  # nothing is chosen: no strip, no Job picked for the person

        page.locator(f'[data-job="{first}"]').click()

        panel.locator('[data-field="status"]').wait_for()
        self.assertAlmostEqual(panel.bounding_box()["width"], min(832, page.viewport_size["width"] * 0.5), delta=2)
        self.assertEqual(panel.locator("header").inner_text().strip(), "First job")
        self.assertRegex(panel.inner_text(), r"TASK#\d+")

        # Editing and clicking another Job auto-saves and switches the right panel like Tasks.
        panel.get_by_role("button", name="Edit").click()
        panel.get_by_label("Task content").fill("Updated from Queue")
        page.locator(f'[data-job="{second}"]').click()
        panel.locator("header", has_text="Second job").wait_for()
        first_job = self.app.get(f"/workspaces/{name}/jobs/{first}")
        self.assertEqual(
            self.app.get(f"/workspaces/{name}/tasks/{first_job['task_number']}")["content"],
            "Updated from Queue",
        )

        # Deleting a Task from the right panel stays on the Queue screen and closes the panel.
        second_job = self.app.get(f"/workspaces/{name}/jobs/{second}")
        panel.get_by_role("button", name=f"More actions for TASK#{second_job['task_number']}").click()
        page.get_by_role("menuitem", name="Delete").click()
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Delete", exact=True).click()
        panel.wait_for(state="hidden")
        self.assertTrue(page.url.endswith(f"#/w/{name}/queue/1"))
        page.locator(f'[data-job="{second}"]').wait_for(state="detached")

        # Narrower than 82rem workspace width opens the Task modal, matching Tasks.
        page.set_viewport_size({"width": 1280, "height": 800})
        page.locator(f'[data-job="{first}"]').click()
        dialog = page.get_by_role("dialog", name="Task details")
        dialog.wait_for()
        self.assertFalse(panel.is_visible())
        self.assertEqual(dialog.locator("header").inner_text().strip(), "First job")
        dialog.get_by_role("button", name="Close", exact=True).click()
        dialog.wait_for(state="hidden")
        page.locator(f'[data-job="{first}"]').wait_for()

    def test_waiting_jobs_are_reordered_held_and_released(self):
        name, (first, second, third) = self.queue_workspace("ok-agent", "First job", "Second job", "Third job")
        page = self.open(f"#/w/{name}/queue/1")

        def row(number: int):
            return page.locator(f'[data-job="{number}"]')

        row(third).wait_for()

        row(third).get_by_role("button", name="Move up").click()
        self.app.wait_until(lambda: self.waiting_order(name) == [first, third, second], "the new order")

        self.assertEqual(row(third).get_by_label("Drag to reorder").count(), 1)
        self.app.wait_until(
            lambda: row(third).get_by_test_id("queue-job-order").inner_text() == "2",
            "order number to update",
        )

        page.get_by_role("button", name=f"Put on hold Job #{first}").click()
        self.app.wait_until(lambda: self.waiting_order(name) == [third, second], "the Job to be held")
        self.assertEqual(self.app.get(f"/workspaces/{name}/jobs/{first}")["state"], "on_hold")
        held_row = QueueScreen(page).job_row(first, lane="on_hold")
        held_row.wait_for()
        self.assertEqual(held_row.get_by_label("Drag to reorder").count(), 1)
        self.assertEqual(held_row.get_by_test_id("queue-job-order").count(), 0)
        self.assertEqual(held_row.get_by_role("button", name="Move up").count(), 0)
        self.assertEqual(held_row.get_by_role("button", name="Move down").count(), 0)
        self.assertEqual(held_row.get_by_role("button", name=f"Open Job #{first} Chat").count(), 0)
        self.assertAlmostEqual(
            held_row.get_by_test_id("queue-job-task").bounding_box()["x"],
            row(third).get_by_test_id("queue-job-task").bounding_box()["x"],
            delta=2,
        )
        self.assertAlmostEqual(
            held_row.get_by_test_id("queue-job-title").bounding_box()["x"],
            row(third).get_by_test_id("queue-job-title").bounding_box()["x"],
            delta=2,
        )

        page.get_by_role("button", name=f"Move to Waiting Job #{first}").click()
        self.app.wait_until(lambda: first in self.waiting_order(name), "the Job to be moved back to Waiting")
        self.assertEqual(self.app.get(f"/workspaces/{name}/jobs/{first}")["state"], "queued")

    def test_a_narrow_screen_keeps_move_and_hold_buttons_on_the_job_row(self):
        name, (first, second) = self.queue_workspace("ok-agent", "First job", "Second job")
        page = self.open(f"#/w/{name}/queue/1")
        page.set_viewport_size({"width": 800, "height": 720})
        row = page.locator(f'[data-job="{second}"]')
        row.wait_for()
        self.assertEqual(row.get_by_role("button", name=f"More for Job #{second}").count(), 0)
        row.get_by_role("button", name="Move up").click()
        self.app.wait_until(lambda: self.waiting_order(name) == [second, first], "the new order")

        page.locator(f'[data-job="{first}"]').get_by_role("button", name=f"Put on hold Job #{first}").click()
        self.app.wait_until(lambda: self.app.get(f"/workspaces/{name}/jobs/{first}")["state"] == "on_hold", "the hold")

        QueueScreen(page).job_row(first, lane="on_hold").wait_for()
        footer = QueueScreen(page).footer
        footer.wait_for(state="visible")
        footer_box = footer.bounding_box()
        self.assertIsNotNone(footer_box)
        self.assertGreaterEqual(footer_box["x"], 0)
        self.assertLessEqual(footer_box["x"] + footer_box["width"], 800)
        self.assertLessEqual(footer_box["y"] + footer_box["height"], 720)
        QueueScreen(page).preset_button.click()
        menu = page.get_by_role("menu")
        menu.wait_for(state="visible")
        menu_box = menu.bounding_box()
        self.assertIsNotNone(menu_box)
        self.assertGreaterEqual(menu_box["y"], 0)
        self.assertLessEqual(menu_box["y"] + menu_box["height"], 720)
        page.keyboard.press("Escape")

    def test_a_queue_is_renamed_in_place_from_its_heading_and_saved_once(self):
        name, _ = self.queue_workspace("ok-agent", "Rename me")
        page = self.open(f"#/w/{name}/queue/1")
        patches: list[str] = []
        page.on("request", lambda r: patches.append(r.url) if r.method == "PATCH" and "/queues/" in r.url else None)

        page.get_by_title("Rename queue").click()
        field = page.get_by_label("Queue name")
        field.fill("Night shift")
        field.press("Enter")

        self.app.wait_until(lambda: self.app.get(f"/workspaces/{name}/queues/1")["name"] == "Night shift", "the name")
        page.get_by_role("link", name="Night shift").first.wait_for()  # the left panel lists the new name
        self.assertEqual(len(patches), 1)  # Enter saves; the field going away does not save again

    def test_a_waiting_job_is_deleted_by_its_trash_button_and_a_running_one_is_disabled(self):
        name, (first, second, third) = self.queue_workspace("hang-agent", "Runs", "Deleted", "Stays")
        page = self.open(f"#/w/{name}/queue/1")

        def row(number: int):
            return page.locator(f'[data-job="{number}"]')

        row(third).wait_for()

        self.assertEqual(page.get_by_role("button", name=f"More for Job #{second}").count(), 0)
        delete_second = row(second).get_by_role("button", name=f"Delete Job #{second}")
        self.assertTrue(delete_second.is_enabled())
        delete_second.click()
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Delete", exact=True).click()

        row(second).wait_for(state="detached")
        self.assertEqual(self.app.call("GET", f"/workspaces/{name}/jobs/{second}").status, 404)
        positions = [
            (j["number"], j["queue_position"]) for j in self.app.get(f"/workspaces/{name}/queues/1/jobs")["items"]
        ]
        self.assertEqual(positions, [(first, 0), (third, 1)])  # the Job behind it moved up

        page.get_by_role("button", name="Start").click()
        wait_for_job(self.app, name, first, "running")
        row(first).and_(
            page.locator('[data-lane="running"]')
        ).wait_for()  # the screen shows it running, not only the API
        queue = QueueScreen(page)
        self.assertEqual(queue.lanes_region.locator("thead, th").count(), 0)
        self.assertEqual(
            [card.get_attribute("id") for card in queue.lane_cards.all()],
            ["running-section", "queued-lane", "on_hold-lane"],
        )
        first_task = self.app.get(f"/workspaces/{name}/jobs/{first}")["task_number"]
        self.assertEqual(row(first).get_by_test_id("queue-job-task").inner_text().strip(), f"#{first_task}")
        self.assertEqual(row(first).get_by_test_id("queue-job-order").count(), 0)
        self.assertEqual(row(third).get_by_test_id("queue-job-order").inner_text().strip(), "1")
        self.assertEqual(row(first).get_by_role("button", name=f"Delete Job #{first}").count(), 0)
        self.assertEqual(row(first).get_by_role("button", name="Move up").count(), 0)
        self.assertEqual(row(first).get_by_role("button", name="Move down").count(), 0)
        self.assertEqual(row(first).get_by_role("button", name=f"Put on hold Job #{first}").count(), 0)
        self.assertEqual(row(third).get_by_role("button", name=f"Open Job #{third} Chat").count(), 0)
        running_chat = row(first).get_by_role("button", name=f"Open Job #{first} Chat")
        self.assertTrue(running_chat.is_enabled())
        self.assertAlmostEqual(
            row(first).get_by_test_id("queue-job-task").bounding_box()["x"],
            row(third).get_by_test_id("queue-job-task").bounding_box()["x"],
            delta=2,
        )
        self.assertAlmostEqual(
            row(first).get_by_test_id("queue-job-title").bounding_box()["x"],
            row(third).get_by_test_id("queue-job-title").bounding_box()["x"],
            delta=2,
        )
        page.get_by_role("button", name="Stop", exact=True).click()
        wait_for_job(self.app, name, first, "cancelled")

    def test_start_runs_the_waiting_jobs_and_cancel_stops_the_queue(self):
        name, (first, second) = self.queue_workspace("hang-agent", "Hanging job", "Next job")
        page = self.open(f"#/w/{name}/queue/1")

        page.get_by_role("button", name="Start").click()
        wait_for_job(self.app, name, first, "running")
        page.get_by_role("button", name="Stop", exact=True).click()

        wait_for_job(self.app, name, first, "cancelled")
        wait_for_queue(self.app, name, 1, "stopped")
        self.assertEqual(self.app.get(f"/workspaces/{name}/jobs/{second}")["state"], "queued")  # the next one stays
        page.get_by_text("Cancelled").first.wait_for()

    def test_a_permission_in_the_chat_tab_is_decided_and_the_job_goes_on(self):
        name, (job,) = self.queue_workspace("asking-agent", "Needs a decision")
        page = self.open(f"#/w/{name}/queue/1")
        page.get_by_role("button", name="Start").click()
        wait_for_job(self.app, name, job, "user_input_required")

        queue = QueueScreen(page)
        shell = ShellScreen(page)
        status_box = queue.status
        status_box.get_by_text("Waiting", exact=True).wait_for(state="visible")
        running_row = queue.job_row(job, lane="running")
        self.assertEqual(running_row.get_by_test_id("queue-job-spinner").count(), 1)
        shell.queues_nav.get_by_role("img", name="Running").wait_for(state="visible")
        status_box.get_by_role("button", name="Reply needed").click()
        shell.breadcrumb.get_by_role("link").wait_for()
        self.assertEqual(queue.lanes_region.count(), 0)
        cards = page.get_by_test_id("permission-card")
        cards.get_by_role("button", name="Allow once").wait_for()
        self.assertTrue(cards.get_by_role("button", name="Allow always").is_visible())  # an ACP permission
        box = page.get_by_label("Message to the agent")
        self.assertTrue(box.is_disabled())  # the card is the way to answer
        foot = page.get_by_test_id("composer-toolbar")
        self.assertEqual(
            [b.get_attribute("aria-label") for b in foot.locator("button:visible").all()],
            ["Add attachment", "Agent", "Stop"],
        )
        tool = foot.get_by_role("button", name="Agent")
        self.assertTrue(tool.is_disabled())  # the Job runs with the Agent of its Preset
        self.assertIn("asking-agent", tool.inner_text())
        self.assertEqual(tool.get_attribute("title"), tool.inner_text().strip())
        self.assertEqual(foot.get_by_role("button", name="Preset").count(), 0)
        cards.get_by_role("button", name="Allow once").click()

        wait_for_job(self.app, name, job, "completed")
        wait_for_queue(self.app, name, 1, "stopped")
        page.get_by_placeholder("Describe what you want done.").wait_for()  # an ended Job opens for follow-up chat
        self.assertTrue(box.is_enabled())
        self.assertEqual(
            [b.get_attribute("aria-label") for b in foot.locator("button:visible").all()],
            ["Add attachment", "Agent", "Send (Ctrl+Enter)"],
        )

    def test_a_question_in_the_chat_tab_is_answered_in_its_message_box(self):
        name, (job,) = self.queue_workspace("questioning-agent", "Needs a name")
        page = self.open(f"#/w/{name}/queue/1")
        page.get_by_role("button", name="Start").click()
        wait_for_job(self.app, name, job, "user_input_required")
        self.dismiss_floating_notices(page, wait_for_text=f"Job #{job} is waiting for you")
        page.locator(f'[data-job="{job}"]').get_by_role("button", name=f"Open Job #{job} Chat").click()
        box = page.get_by_label("Message to the agent")
        card = page.get_by_test_id("question-card")
        card.wait_for(state="visible")

        self.assertTrue(box.is_enabled())  # a free-text question opens the box
        self.assertTrue(page.get_by_test_id("composer-toolbar").get_by_role("button", name="Stop").is_visible())
        box.fill("Ada")
        page.get_by_role("button", name="Next", exact=True).click()
        card.get_by_text("Send these answers?").wait_for()
        self.assertTrue(box.is_disabled())
        page.get_by_role("button", name="Send answers").click()

        wait_for_job(self.app, name, job, "completed")
        wait_for_queue(self.app, name, 1, "stopped")
        page.get_by_placeholder(
            "Describe what you want done."
        ).wait_for()  # back to the Job's own state (follow-up enabled)
        self.assertTrue(box.is_enabled())

    def test_the_chat_tab_stays_on_its_job_and_offers_the_next_one(self):
        name, (first,) = self.queue_workspace("asking-agent", "Asks first")
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Hangs second", "content": ""})
        second = self.app.post(f"/workspaces/{name}/jobs", {"task_number": task["number"], "queue_number": 1})["number"]
        self.app.patch(f"/workspaces/{name}/jobs/{second}", {"preset_id": self.ensure_preset("hang-agent")})
        page = self.open(f"#/w/{name}/queue/1")
        page.get_by_role("button", name="Start").click()
        wait_for_job(self.app, name, first, "user_input_required")
        self.dismiss_floating_notices(page, wait_for_text=f"Job #{first} is waiting for you")
        page.locator(f'[data-job="{first}"]').get_by_role("button", name=f"Open Job #{first} Chat").click()
        perm_card = page.get_by_test_id("permission-card")
        perm_card.wait_for()

        perm_card.get_by_role("button", name="Allow once").click()
        wait_for_job(self.app, name, second, "running")  # the Queue went on

        page.get_by_placeholder("Describe what you want done.").wait_for()  # the displayed Job did not switch
        self.assertIn(f"/queue/1/job/{first}", page.url)
        self.assertEqual(page.get_by_role("button", name="Next Job").count(), 0)
        ShellScreen(page).breadcrumb.get_by_role("link").click()
        page.get_by_role("button", name="Stop", exact=True).click()  # do not leave a hanging Agent behind
        wait_for_job(self.app, name, second, "cancelled")

    def test_start_and_cancel_are_offered_only_when_they_can_work(self):
        name = self.workspace(None, defaults={"job_agent": "ok-agent"})
        page = self.open(f"#/w/{name}/queue/1")
        start = page.get_by_role("button", name="Start")
        cancel = page.get_by_role("button", name="Stop", exact=True)
        start.wait_for()
        self.assertTrue(start.is_disabled())  # nothing waits
        self.assertTrue(cancel.is_disabled())  # nothing runs

        task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Now there is work", "content": ""})
        self.app.post(f"/workspaces/{name}/jobs", {"task_number": task["number"], "queue_number": 1})

        self.app.wait_until(start.is_enabled, "Start to open for a waiting Job")
        self.assertTrue(cancel.is_disabled())

    def test_a_waiting_job_is_dragged_before_another(self):
        name, (first, second, third) = self.queue_workspace("ok-agent", "First job", "Second job", "Third job")
        page = self.open(f"#/w/{name}/queue/1")
        page.locator(f'[data-job="{third}"]').drag_to(page.locator(f'[data-job="{first}"]'))

        self.app.wait_until(lambda: self.waiting_order(name) == [third, first, second], "the Job to be placed first")

    def test_live_workflow_log_streams_while_verifying_and_cancels(self):
        wf = "live-verifying-wf"
        name = self.workspace(None, defaults={"job_agent": "ok-agent"})
        self.app.post(
            f"/workspaces/{name}/workflows",
            {
                "name": wf,
                "display_name": wf,
                "type": "command",
                "config": {
                    "command": sys.executable,
                    "options": (
                        "-u -c \"import time; print(f'{chr(27)}[32mverifying step 1{chr(27)}[0m', flush=True); "
                        'time.sleep(30)"'
                    ),
                },
            },
        )
        self.app.patch(f"/workspaces/{name}/queues/1", {"workflow_name": wf})
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Verify live", "content": ""})
        job = self.app.post(
            f"/workspaces/{name}/jobs", {"task_number": task["number"], "queue_number": 1, "workflow_name": wf}
        )["number"]
        page = self.open(f"#/w/{name}/queue/1")
        page.get_by_role("button", name="Start").click()
        wait_for_job(self.app, name, job, "verifying")

        page.locator(f'[data-job="{job}"]').get_by_role("button", name=f"Open Job #{job} Chat").click()
        page.get_by_placeholder("Workflow is verifying…").wait_for()
        self.assertTrue(page.get_by_label("Message to the agent").is_disabled())
        self.assertEqual(page.get_by_test_id("job-log").count(), 0)

        page.get_by_test_id("composer-toolbar").get_by_role("button", name="Stop").click()
        wait_for_job(self.app, name, job, "cancelled")
        wait_for_queue(self.app, name, 1, "stopped")
        page.get_by_placeholder("Describe what you want done.").wait_for()
        self.assertTrue(page.get_by_label("Message to the agent").is_enabled())

        # Workflow log remains accessible in Run History
        page = self.open(f"#/w/{name}/history/{job}")
        page.get_by_role("tab", name="Workflow log").click()
        JobDetailScreen(page).log.filter(has_text="[cancelled after").wait_for()

    def test_footer_preset_and_workflow_dropdowns_update_queue_and_lock_while_running(self):
        name, (job,) = self.queue_workspace("hang-agent", "Footer config job")
        preset = self.app.post(
            "/agent-presets",
            {"name": "Footer Preset", "agent_tool_name": "hang-agent"},
        )
        self.app.post(
            f"/workspaces/{name}/workflows",
            {
                "name": "footer-wf",
                "display_name": "footer-wf",
                "type": "command",
                "config": {"command": sys.executable, "options": '-c "print(1)"'},
            },
        )

        page = self.open(f"#/w/{name}/queue/1")
        queue = QueueScreen(page)
        preset_btn = queue.preset_button
        workflow_btn = queue.workflow_button
        status_box = queue.status
        preset_btn.wait_for()
        workflow_btn.wait_for()
        status_box.wait_for()

        # Left-to-right order: Preset -> Workflow -> Status
        self.assertLess(preset_btn.bounding_box()["x"], workflow_btn.bounding_box()["x"])
        self.assertLess(workflow_btn.bounding_box()["x"], status_box.bounding_box()["x"])
        self.assertEqual(status_box.inner_text().strip(), "Stopped")
        self.assertEqual(workflow_btn.inner_text().strip(), "Workflow")
        self.assertEqual(workflow_btn.get_attribute("title"), "No Workflow")

        # Change Preset via dropdown and verify persistence
        preset_btn.click()
        page.get_by_role("menuitem", name="Footer Preset").click()
        self.app.wait_until(
            lambda: (self.app.get(f"/workspaces/{name}/queues/1").get("preset") or {}).get("id") == preset["id"],
            "Queue Preset to be persisted",
        )
        self.app.wait_until(lambda: preset_btn.inner_text().strip() == "Footer Preset", "Preset label update")
        self.assertEqual(preset_btn.get_attribute("title"), "Preset: Footer Preset")

        # Change Workflow via dropdown and verify persistence
        workflow_btn.click()
        page.get_by_role("menuitem", name="footer-wf").click()
        self.app.wait_until(
            lambda: (self.app.get(f"/workspaces/{name}/queues/1").get("workflow") or {}).get("name") == "footer-wf",
            "Queue Workflow to be persisted",
        )
        self.app.wait_until(lambda: workflow_btn.inner_text().strip() == "footer-wf", "Workflow label update")
        self.assertEqual(workflow_btn.get_attribute("title"), "Workflow: footer-wf")

        # Clear Workflow back to None
        workflow_btn.click()
        page.get_by_role("menuitem", name="No Workflow", exact=True).click()
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{name}/queues/1").get("workflow") is None,
            "Queue Workflow to clear",
        )
        self.app.wait_until(lambda: workflow_btn.inner_text().strip() == "Workflow", "Workflow unset label")
        self.assertEqual(workflow_btn.get_attribute("title"), "No Workflow")

        nav_dot = ShellScreen(page).queues_nav.get_by_role("img", name="Running")
        self.assertEqual(nav_dot.count(), 0)

        # Start Queue -> both dropdowns lock while Running, pill switches to Running, and left panel shows dot
        queue.start()
        wait_for_job(self.app, name, job, "running")
        self.app.wait_until(lambda: preset_btn.is_disabled() and workflow_btn.is_disabled(), "Dropdowns to disable")
        self.assertEqual(status_box.inner_text().strip(), "Running")
        nav_dot.wait_for(state="visible")

        # Stop Queue -> both dropdowns re-enable, pill switches back to Stopped, and left panel dot clears
        queue.stop()
        wait_for_job(self.app, name, job, "cancelled")
        wait_for_queue(self.app, name, 1, "stopped")
        self.app.wait_until(lambda: preset_btn.is_enabled() and workflow_btn.is_enabled(), "Dropdowns to re-enable")
        self.assertEqual(status_box.inner_text().strip(), "Stopped")
        nav_dot.wait_for(state="detached")

    def test_finished_job_accepts_followup_message_without_starting_next_queued_job(self):
        name, (first,) = self.queue_workspace("ok-agent", "Finish then follow up")
        page = self.open(f"#/w/{name}/queue/1")
        page.get_by_role("button", name="Start").click()
        wait_for_job(self.app, name, first, "completed")
        wait_for_queue(self.app, name, 1, "stopped")

        # Enqueue a second Job while Queue is idle; follow-up chat on Job #1 must NOT start Job #2.
        second_task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Stay queued", "content": ""})
        second = self.app.post(f"/workspaces/{name}/jobs", {"task_number": second_task["number"], "queue_number": 1})[
            "number"
        ]

        page = self.open(f"#/w/{name}/queue/1/job/{first}")
        box = page.get_by_label("Message to the agent")
        page.get_by_placeholder("Describe what you want done.").wait_for()
        self.assertTrue(box.is_enabled())

        box.fill("Follow-up from Job Chat UI")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()
        page.get_by_text("Follow-up from Job Chat UI").wait_for()
        self.app.wait_until(
            lambda: (
                self.app.get(f"/workspaces/{name}/jobs/{first}")["runtime"]["state"] == "idle"
                and len(self.app.get(f"/workspaces/{name}/jobs/{first}/messages")["items"]) >= 3
            ),
            "follow-up turn on Job to complete",
        )
        self.assertEqual(self.app.get(f"/workspaces/{name}/jobs/{first}")["state"], "completed")
        self.assertEqual(self.app.get(f"/workspaces/{name}/jobs/{second}")["state"], "queued")

    def test_same_number_chat_and_job_conversations_are_independent(self):
        name, (job_num,) = self.queue_workspace("ok-agent", "Independent job #1")
        self.assertEqual(job_num, 1)
        chat = self.app.post(f"/workspaces/{name}/chats", {"title": "Chat One", "agent_tool_name": "ok-agent"})
        self.assertEqual(chat["number"], 1)

        # Send message & edit title on Chat #1
        page = self.open(f"#/w/{name}/chat/1")
        box = page.get_by_label("Message to the agent")
        box.wait_for()
        box.fill("Only in Chat #1")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()
        page.get_by_text("Only in Chat #1").wait_for()
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{name}/chats/1")["runtime"]["state"] == "idle",
            "Chat #1 turn to finish",
        )
        shell = ShellScreen(page)
        shell.breadcrumb.get_by_role("button", name="Chat One").click()
        title_input = page.get_by_label("Chat title")
        title_input.fill("Renamed Chat One")
        title_input.press("Enter")
        shell.breadcrumb.get_by_text("Renamed Chat One", exact=True).wait_for()

        # Run Job #1 to completion, then send a follow-up in Job #1 Chat
        self.app.post(f"/workspaces/{name}/queues/1/start", {})
        wait_for_job(self.app, name, 1, "completed")
        wait_for_queue(self.app, name, 1, "stopped")

        page = self.open(f"#/w/{name}/queue/1/job/1")
        box = page.get_by_label("Message to the agent")
        page.get_by_placeholder("Describe what you want done.").wait_for()
        self.assertEqual(page.get_by_text("Only in Chat #1").count(), 0)
        box.fill("Only in Job #1")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()
        page.get_by_text("Only in Job #1").wait_for()
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{name}/jobs/1")["runtime"]["state"] == "idle",
            "Job #1 follow-up turn to finish",
        )

        # Return to Chat #1 and verify zero cross-talk
        page = self.open(f"#/w/{name}/chat/1")
        ShellScreen(page).breadcrumb.get_by_text("Renamed Chat One", exact=True).wait_for()
        page.get_by_text("Only in Chat #1").wait_for()
        self.assertEqual(page.get_by_text("Only in Job #1").count(), 0)

    def test_queue_settings_form_returns_to_list_when_options_fail_to_load(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/settings/queues")

        def fail_presets(route):
            route.fulfill(
                status=500,
                content_type="application/json",
                body='{"error":{"code":"internal_error","message":"Preset catalog unavailable"}}',
            )

        page.route("**/api/v1/agent-presets", fail_presets)
        try:
            page.get_by_role("button", name="Edit Queue", exact=True).click()
            page.get_by_text("Preset catalog unavailable").wait_for()
            page.wait_for_url(f"**#/w/{name}/settings/queues")
            self.assertEqual(page.get_by_test_id("queue-form").count(), 0)
        finally:
            self.problems[:] = [p for p in self.problems if "500" not in p]
            page.unroute("**/api/v1/agent-presets", fail_presets)
