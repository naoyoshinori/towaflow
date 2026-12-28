"""Background automation in a real browser: what is hidden when off, how it is toggled in Settings -> General, and
running a Task in a new Chat.

Every test makes a Workspace of its own on the shared daemon. Background automation starts off on a new Database;
the other browser tests enable it for their daemon (`BrowserCase.background_automation`).
"""

import pytest

from tests.support.agents import add_chat_agent
from tests.support.browser import BrowserCase
from tests.support.screens import ShellScreen

pytestmark = [pytest.mark.domain_work, pytest.mark.domain_platform]


class BackgroundAutomationTests(BrowserCase):
    background_automation = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_chat_agent(cls.app, "echo-agent", "echo")

    def setUp(self):
        super().setUp()
        self.addCleanup(
            lambda: self.app.patch("/client-preferences/towaflow.web", {"values": {"background_automation": False}})
        )

    def task(self, name: str, title: str, content: str = "") -> dict:
        return self.app.post(f"/workspaces/{name}/tasks", {"title": title, "content": content})

    def test_automation_off_hides_queues_run_history_and_queue_settings(self):
        name = self.workspace("echo-agent")
        page = self.open(f"#/w/{name}/tasks")
        left = ShellScreen(page).left_panel
        left.get_by_role("link", name="Tasks").wait_for()
        self.assertEqual(left.get_by_role("link", name="Run History").count(), 0)
        self.assertEqual(left.get_by_text("Queues", exact=True).count(), 0)

        for area in ("queue/1", "history"):  # their old addresses lead to the Tasks
            page.goto(self.app.address.split("#")[0] + f"#/w/{name}/{area}")
            page.wait_for_url(f"**/#/w/{name}/tasks")

        self.open_settings("Workspace settings")
        nav = page.get_by_role("navigation", name="Settings sections")
        nav.get_by_role("link", name="Instructions (AGENTS.md)", exact=True).wait_for()
        for hidden in ("Queues", "Workflows"):
            self.assertEqual(nav.get_by_role("link", name=hidden, exact=True).count(), 0, hidden)

    def test_background_automation_is_switched_in_general_and_the_screens_follow_without_a_reload(self):
        name = self.workspace("echo-agent")
        page = self.open(f"#/w/{name}/tasks")
        left = ShellScreen(page).left_panel
        left.get_by_role("link", name="Tasks").wait_for()
        self.assertEqual(left.get_by_role("link", name="Run History").count(), 0)

        self.open_settings("System settings", "General")
        switch = page.get_by_role("switch", name="Background automation")
        save_btn = page.get_by_role("button", name="Save", exact=True)
        switch.wait_for()
        self.assertFalse(switch.is_checked())
        self.assertTrue(save_btn.is_disabled())
        switch.check()
        self.assertFalse(save_btn.is_disabled())
        save_btn.click()
        page.get_by_text("Preferences saved").wait_for()
        self.assertTrue(self.app.get("/client-preferences/towaflow.web")["values"]["background_automation"])

        nav = page.get_by_role("navigation", name="Settings sections")
        # the Workspace pages enabled by Background automation
        nav.get_by_role("link", name="Queues", exact=True).wait_for()
        nav.get_by_role("link", name="Back").click()
        ShellScreen(page).left_panel.get_by_role("link", name="Run History").wait_for()

    def test_another_client_switching_the_mode_changes_the_screen_being_shown(self):
        name = self.workspace("echo-agent")
        page = self.open(f"#/w/{name}/tasks")
        ShellScreen(page).left_panel.get_by_role("link", name="Tasks").wait_for()

        self.app.patch("/client-preferences/towaflow.web", {"values": {"background_automation": True}})

        ShellScreen(page).left_panel.get_by_role("link", name="Run History").wait_for()

    def test_a_task_is_run_in_a_new_chat_and_keeps_its_status(self):
        name = self.workspace("echo-agent")
        task = self.task(name, "Write the report", "Two pages.")
        page = self.open(f"#/w/{name}/tasks")

        page.get_by_role("button", name=f"More actions for Task #{task['number']}").click()
        page.get_by_role("menuitem", name="New Chat").click()
        page.get_by_role("menuitem", name="Preset: echo-agent").click()
        page.wait_for_url(f"**/#/w/{name}/chat")  # the New Chat screen, filled in with the Task
        self.assertIn("Write the report", page.get_by_role("textbox").first.input_value())
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()

        page.wait_for_url(f"**/#/w/{name}/chat/*")
        chats = self.app.get(f"/workspaces/{name}/chats")["items"]
        self.assertEqual(len(chats), 1)
        number = chats[0]["number"]
        self.app.wait_until(
            lambda: any(
                m["role"] == "assistant" for m in self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
            ),
            "the Agent's reply",
        )
        messages = self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
        reply = next(m for m in messages if m["role"] == "assistant")["content"]
        self.assertIn("Write the report\n\nTwo pages.", reply)
        self.assertEqual(self.app.get(f"/workspaces/{name}/tasks/{task['number']}")["status"], "todo")
        self.assertEqual(self.app.get(f"/workspaces/{name}/jobs")["items"], [])  # no Job, no Queue

    def test_the_details_of_a_task_offer_new_chat_and_background_automation_adds_the_queue(self):
        name = self.workspace("echo-agent")
        task = self.task(name, "Open task")
        page = self.open(f"#/w/{name}/tasks/{task['number']}")
        page.get_by_role("button", name=f"More actions for Task #{task['number']}").wait_for()
        self.assertEqual(page.get_by_role("button", name="Add to Queue").count(), 0)

        self.app.patch("/client-preferences/towaflow.web", {"values": {"background_automation": True}})

        page.get_by_role("button", name=f"More actions for Task #{task['number']}").wait_for()
        page.get_by_role("button", name="Add to Queue").wait_for()

    def test_a_chat_that_cannot_take_the_message_is_not_left_behind(self):
        name = self.workspace()  # no Chat Agent: the first message is refused
        task = self.task(name, "No agent here")
        page = self.open(f"#/w/{name}/tasks")
        page.get_by_text("No agent here").wait_for()

        page.get_by_role("button", name=f"More actions for Task #{task['number']}").click()
        page.get_by_role("menuitem", name="New Chat").click()
        page.get_by_role("menuitem", name="Chat", exact=True).click()
        page.wait_for_url(f"**/#/w/{name}/chat")
        page.get_by_role("button", name="Agent", exact=True).click()
        page.get_by_role("menuitem", name="No Agent").click()
        with (
            page.expect_response(
                lambda resp: (
                    resp.request.method == "POST"
                    and f"/workspaces/{name}/chats/" in resp.url
                    and resp.url.endswith("/messages")
                    and resp.status == 503
                ),
                timeout=5_000,
            ),
            page.expect_response(
                lambda resp: (
                    resp.request.method == "DELETE" and f"/workspaces/{name}/chats/" in resp.url and resp.status == 204
                ),
                timeout=5_000,
            ),
        ):
            page.get_by_role("button", name="Send (Ctrl+Enter)").click()
        ShellScreen(page).popup_notices.get_by_test_id("popup-notice").wait_for(state="visible", timeout=5_000)
        self.assertEqual(self.app.get(f"/workspaces/{name}/chats")["items"], [])
        self.assertTrue(page.url.endswith(f"/w/{name}/chat"))  # still the New Chat screen, nothing left behind
        # the toast says why; the console error of the refused request is the browser's own report
        self.problems[:] = [p for p in self.problems if "503" not in p and "Failed to load resource" not in p]
