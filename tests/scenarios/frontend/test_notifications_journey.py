"""Notifications in a real browser: workspace-scoped bell and floating cards under the bell.

Covers the three lifecycles:
1. Ephemeral action toasts (auto-close, excluded from the bell).
2. Persistent state notices (configuration issues, waiting jobs, server disconnect; floating × hides in RAM until reload
   or reconnect, bell keeps DB-backed notices without × until resolved).
3. Async job events (6-second floating popup for newly arrived events only, × on either floating card or bell row
   dismisses on the backend).
"""

import pytest
from playwright.sync_api import expect

from tests.support.agents import add_agent, add_asking_agent, wait_for_job
from tests.support.browser import BrowserCase
from tests.support.screens import ShellScreen

pytestmark = pytest.mark.domain_platform


class NotificationsJourneyTests(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_agent(cls.app, "ok-agent", "ok")
        add_agent(cls.app, "fail-agent", "fail")
        add_asking_agent(cls.app, "asking-agent")

    def job(self, agent: str, title: str = "A job") -> tuple[str, int]:
        name = self.workspace(None, defaults={"job_agent": agent})
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": title, "content": ""})
        number = self.app.post(f"/workspaces/{name}/jobs", {"task_number": task["number"], "queue_number": 1})["number"]
        return name, number

    def kinds(self, name: str) -> list[str]:
        found = self.app.get("/notifications")["items"]
        return [
            n["source"].get("issue") or n["kind"]
            for n in found
            if (n.get("source") or {}).get("workspace_name") == name
        ]

    def open_bell(self, page):
        page.get_by_role("button", name="Notifications").click()
        return page.get_by_role("dialog", name="Notifications")

    def popups(self, page):
        return ShellScreen(page).popup_notices

    def test_the_bell_opens_without_title_header_hides_floating_cards_and_escape_closes(self):
        name = self.workspace(None, work_directory=None)
        page = self.open(f"#/w/{name}/tasks")
        popup = self.popups(page)
        popup.get_by_text("No work directory is configured.").wait_for()

        button = page.get_by_role("button", name="Notifications")
        self.assertEqual(button.get_attribute("aria-expanded"), "false")

        bell = self.open_bell(page)
        bell.wait_for()
        self.assertEqual(button.get_attribute("aria-expanded"), "true")
        self.assertEqual(bell.get_by_role("heading").count(), 0)
        expect(popup).to_be_hidden()

        page.keyboard.press("Escape")
        bell.wait_for(state="detached")
        self.assertEqual(button.get_attribute("aria-expanded"), "false")
        expect(button).to_be_focused()
        expect(popup).to_be_visible()

    def test_a_failed_job_stays_in_the_bell_until_dismissed_and_is_scoped_to_workspace(self):
        name, number = self.job("fail-agent")
        other = self.workspace()
        page = self.open(f"#/w/{name}/queue/1")
        self.app.post(f"/workspaces/{name}/queues/1/start")
        wait_for_job(self.app, name, number, "failed")

        bell = self.open_bell(page)
        row = bell.get_by_role("listitem").filter(has_text=f"Job #{number} failed")
        row.wait_for()
        self.assertTrue(row.get_by_text("Error").is_visible())
        self.assertIn("job_failed", self.kinds(name))

        # Switching to another workspace hides the first workspace's notification from the bell.
        self.open(f"#/w/{other}/tasks")
        other_bell = self.open_bell(page)
        self.assertEqual(other_bell.get_by_text(f"Job #{number} failed").count(), 0)
        page.keyboard.press("Escape")

        # Returning to the original workspace shows it again and dismissing removes it.
        self.open(f"#/w/{name}/queue/1")
        bell = self.open_bell(page)
        row = bell.get_by_role("listitem").filter(has_text=f"Job #{number} failed")
        row.wait_for()
        row.get_by_role("button", name=f"Dismiss: Job #{number} failed").click()
        row.wait_for(state="detached")
        self.assertNotIn("job_failed", self.kinds(name))

    def test_a_completed_job_popup_closes_locally_does_not_replay_on_reload_and_dismisses_from_popup(self):
        name, number = self.job("ok-agent")
        page = self.open(f"#/w/{name}/tasks")
        self.app.post(f"/workspaces/{name}/queues/1/start")

        popup_note = self.popups(page).get_by_test_id("popup-notice").filter(has_text=f"Job #{number} completed")
        popup_note.wait_for()
        popup_note.wait_for(state="detached", timeout=15000)

        # Popup closed locally after 6 s without dismissing on the backend; it remains in the bell.
        self.assertIn("job_completed", self.kinds(name))
        page.reload()
        page.get_by_role("button", name="Notifications").wait_for()
        page.wait_for_timeout(1000)
        self.assertEqual(self.popups(page).get_by_text(f"Job #{number} completed").count(), 0)

        bell = self.open_bell(page)
        row = bell.get_by_role("listitem").filter(has_text=f"Job #{number} completed")
        row.wait_for()
        row.get_by_role("button", name=f"Dismiss: Job #{number} completed").click()
        row.wait_for(state="detached")
        self.assertNotIn("job_completed", self.kinds(name))

    def test_dismissing_a_new_event_from_the_floating_card_dismisses_on_the_backend(self):
        name, number = self.job("fail-agent")
        page = self.open(f"#/w/{name}/tasks")
        self.app.post(f"/workspaces/{name}/queues/1/start")
        wait_for_job(self.app, name, number, "failed")

        popup_note = self.popups(page).get_by_role("alert").filter(has_text=f"Job #{number} failed")
        popup_note.wait_for()
        popup_note.get_by_role("button", name=f"Dismiss: Job #{number} failed").click()

        popup_note.wait_for(state="detached")
        self.app.wait_until(lambda: "job_failed" not in self.kinds(name), "the failed job notification to be dismissed")
        bell = self.open_bell(page)
        self.assertEqual(bell.get_by_text(f"Job #{number} failed").count(), 0)

    def test_a_waiting_job_shows_under_the_bell_and_clears_when_answered(self):
        name, number = self.job("asking-agent")
        page = self.open(f"#/w/{name}/tasks")
        self.app.post(f"/workspaces/{name}/queues/1/start")
        wait_for_job(self.app, name, number, "user_input_required")

        popup = self.popups(page)
        wait_note = popup.get_by_test_id("popup-notice").filter(has_text=f"Job #{number} is waiting for you")
        wait_note.wait_for()
        self.assertTrue(wait_note.get_by_role("link").is_visible())

        bell = self.open_bell(page)
        bell.get_by_role("listitem").filter(has_text=f"Job #{number} is waiting for you").wait_for()
        page.keyboard.press("Escape")

        # Viewing another workspace does not show this workspace's waiting job.
        other = self.workspace()
        elsewhere = self.open(f"#/w/{other}/tasks")
        elsewhere.get_by_role("button", name="Notifications").wait_for()
        elsewhere.wait_for_timeout(1000)
        self.assertEqual(self.popups(elsewhere).get_by_text("is waiting for you").count(), 0)

        request_id = self.app.get(f"/workspaces/{name}/jobs/{number}/requests")["items"][0]["id"]
        self.app.call(
            "POST",
            f"/workspaces/{name}/jobs/{number}/requests/{request_id}/reply",
            {"decision": "allow_once"},
        )
        wait_for_job(self.app, name, number, "completed")
        self.app.wait_until(lambda: "job_user_input_required" not in self.kinds(name), "the waiting notification to go")
        wait_note.wait_for(state="detached")

    def test_a_popup_floats_at_top_right_under_bell_without_shifting_layout(self):
        name, number = self.job("asking-agent")
        page = self.open(f"#/w/{name}/tasks")
        before = ShellScreen(page).view.bounding_box()
        self.app.post(f"/workspaces/{name}/queues/1/start")
        wait_for_job(self.app, name, number, "user_input_required")

        popup = self.popups(page)
        popup.get_by_text(f"Job #{number} is waiting for you").wait_for()

        self.assertEqual(ShellScreen(page).view.bounding_box(), before)
        box, panel = popup.bounding_box(), ShellScreen(page).center_panel.bounding_box()
        self.assertGreater(box["x"] + box["width"] / 2, panel["x"] + panel["width"] / 2)
        self.assertLess(box["y"] + box["height"] / 2, panel["y"] + panel["height"] / 2)
        self.assertLessEqual(box["x"] + box["width"], panel["x"] + panel["width"] + 1)

    def test_closing_a_state_popup_hides_it_until_reload_and_bell_keeps_it(self):
        name = self.workspace(None, work_directory=None)
        page = self.open(f"#/w/{name}/chat")
        popup = self.popups(page)
        note = popup.get_by_role("status").filter(has_text="No work directory is configured.")
        note.wait_for()

        note.get_by_role("button", name="Close").click()
        note.wait_for(state="detached")
        self.assertIn("no_work_directory", self.kinds(name))

        # Navigating within the SPA keeps it closed until reload.
        page.get_by_role("link", name="Tasks", exact=True).click()
        page.get_by_role("heading", name="Tasks").wait_for()
        page.wait_for_timeout(500)
        self.assertEqual(popup.get_by_text("No work directory is configured.").count(), 0)

        # Reloading shows unresolved configuration warnings again.
        page.reload()
        page.get_by_role("button", name="Notifications").wait_for()
        popup.get_by_role("status").filter(has_text="No work directory is configured.").wait_for()
        bell = self.open_bell(page)
        row = bell.get_by_role("listitem").filter(has_text="No work directory is configured.")
        row.wait_for()
        self.assertEqual(row.get_by_role("button").count(), 0)

    def test_action_toast_auto_closes_and_is_not_counted_in_the_bell(self):
        for item in self.app.get("/notifications")["items"]:
            if item.get("dismiss_policy") == "user":
                self.app.post(f"/notifications/{item['id']}/dismiss")
        name = self.workspace()
        page = self.open(f"#/settings/workspaces/{name}")
        bell_btn = page.get_by_role("button", name="Notifications")
        bell_btn.wait_for()
        before_label = bell_btn.get_attribute("aria-label")
        page.get_by_label("Display name", exact=True).fill("Updated Name")
        page.get_by_role("button", name="Save", exact=True).click()

        popup = self.popups(page).get_by_role("status").filter(has_text="Workspace saved")
        popup.wait_for()
        self.assertEqual(bell_btn.get_attribute("aria-label"), before_label)
        popup.wait_for(state="detached", timeout=10000)
        self.assertEqual(page.locator("body > [role='status'], body > [role='alert']").count(), 0)

    def test_a_missing_work_directory_card_closes_on_click_and_clears_when_fixed(self):
        name = self.workspace(None, work_directory=None)
        page = self.open(f"#/w/{name}/chat")
        popup = self.popups(page)
        note = popup.get_by_role("status").filter(has_text="No work directory is configured.")
        note.wait_for()

        note.get_by_role("link").click()
        page.wait_for_url(f"**/#/settings/workspaces/{name}")
        # Clicking the card closes the floating notice immediately while keeping it in the bell until fixed.
        note.wait_for(state="detached")
        self.assertIn("no_work_directory", self.kinds(name))

        page.get_by_label("Work directory", exact=True).fill(str(self.app.work_directory))
        page.get_by_role("button", name="Save").click()

        self.app.wait_until(lambda: "no_work_directory" not in self.kinds(name), "the warning to go")

    def test_navigating_directly_to_target_screen_closes_floating_card_and_keeps_bell_item(self):
        name = self.workspace(None, work_directory=None)
        page = self.open(f"#/w/{name}/tasks")
        popup = self.popups(page)
        note = popup.get_by_role("status").filter(has_text="No work directory is configured.")
        note.wait_for()

        # Navigating directly to Workspaces settings closes the matching floating warning without clicking it.
        self.open(f"#/settings/workspaces/{name}")
        page.get_by_label("Work directory", exact=True).wait_for()
        note.wait_for(state="detached")

        bell = self.open_bell(page)
        bell.get_by_role("listitem").filter(has_text="No work directory is configured.").wait_for()

    def test_the_popup_for_an_unreachable_server_can_be_closed_and_clears_on_reconnect(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/tasks")
        page.get_by_role("button", name="Notifications").wait_for()
        band = self.popups(page)
        server_alert = band.get_by_role("alert").filter(has_text="The server cannot be reached.")
        self.assertEqual(server_alert.count(), 0)

        page.context.set_offline(True)
        self.app.disconnect_event_streams()
        server_alert.wait_for(timeout=60000)
        server_alert.get_by_role("button", name="Close").click()
        server_alert.wait_for(state="detached")

        page.context.set_offline(False)
        page.wait_for_timeout(1500)
        self.assertEqual(server_alert.count(), 0)
        self.addCleanup(
            lambda: self.problems.__setitem__(
                slice(None), [p for p in self.problems if "ERR_INTERNET_DISCONNECTED" not in p]
            )
        )
