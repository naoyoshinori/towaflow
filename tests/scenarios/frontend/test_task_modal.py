"""The Task details modal opened from the Tasks panel of the Chat screen.

Without Playwright or Chromium this class is reported as skipped, never as passed.
"""

import itertools

import pytest

from tests.support.agents import add_chat_agent
from tests.support.browser import BrowserCase
from tests.support.screens import ShellScreen

pytestmark = pytest.mark.domain_work

COUNTER = itertools.count(1)


class TaskModalTests(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_chat_agent(cls.app, "echo-agent", "echo")

    def open_chat_with_task(self, title="Write the report", content="Some **bold** content"):
        name = f"modal-{next(COUNTER)}"
        self.app.post(
            "/workspaces",
            {
                "name": name,
                "display_name": name,
                "work_directory": str(self.app.work_directory),
            },
        )
        self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "echo-agent"})
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": title, "content": content})
        page = self.open(f"#/w/{name}/chat/1")
        page.get_by_role("button", name="Expand details").click()  # the right panel starts closed
        ShellScreen(page).right_panel.get_by_role("link").filter(has_text=title).click()
        return name, task, page

    def test_a_click_on_a_task_opens_its_details_in_preview(self):
        _, task, page = self.open_chat_with_task()

        dialog = page.get_by_role("dialog", name="Task details")
        dialog.wait_for()

        self.assertEqual(dialog.get_by_test_id("editor-id").inner_text(), f"TASK#{task['number']}")
        self.assertEqual(dialog.get_by_role("heading", level=2).inner_text(), "Write the report")
        self.assertEqual(dialog.get_by_test_id("editor-content").locator("strong").inner_text(), "bold")
        self.assertEqual(dialog.get_by_role("button", name="Preview").get_attribute("aria-pressed"), "true")
        self.assertEqual(dialog.get_by_role("button", name="Edit").get_attribute("aria-pressed"), "false")
        self.assertIn("To Do", dialog.get_by_test_id("editor-status-bar").inner_text())
        self.assertTrue(dialog.get_by_test_id("editor-scroll").is_visible())

    def test_close_saves_the_changes_and_escape_discards_them(self):
        name, task, page = self.open_chat_with_task()
        dialog = page.get_by_role("dialog", name="Task details")
        dialog.wait_for()

        dialog.get_by_role("button", name="Edit").click()
        self.assertEqual(dialog.get_by_role("button", name="Edit").get_attribute("aria-pressed"), "true")
        dialog.get_by_label("Task content").fill("Unsaved text")
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached")
        self.assertEqual(self.app.get(f"/workspaces/{name}/tasks/{task['number']}")["content"], "Some **bold** content")

        ShellScreen(page).right_panel.get_by_role("link").filter(has_text="Write the report").click()
        dialog.wait_for()
        dialog.get_by_role("button", name="Edit").click()
        dialog.get_by_label("Task content").fill("New text")
        dialog.get_by_role("radio", name="In Progress").click()
        dialog.get_by_role("button", name="Close", exact=True).click()
        dialog.wait_for(state="detached")

        stored = self.app.get(f"/workspaces/{name}/tasks/{task['number']}")
        self.assertEqual((stored["content"], stored["status"]), ("New text", "in_progress"))

    def test_an_empty_title_refuses_to_save_on_close(self):
        name, task, page = self.open_chat_with_task()
        dialog = page.get_by_role("dialog", name="Task details")
        dialog.wait_for()

        dialog.get_by_role("button", name="Edit").click()
        dialog.get_by_label("Task title").fill("")
        dialog.get_by_role("button", name="Close", exact=True).click()

        page.get_by_text("Title is required.").wait_for()
        self.assertTrue(dialog.is_visible())
        self.assertEqual(self.app.get(f"/workspaces/{name}/tasks/{task['number']}")["title"], "Write the report")

    def test_undo_and_redo_step_through_committed_task_edits(self):
        name, task, page = self.open_chat_with_task()
        dialog = page.get_by_role("dialog", name="Task details")
        dialog.wait_for()

        undo_btn = dialog.get_by_role("button", name="Undo", exact=True)
        redo_btn = dialog.get_by_role("button", name="Redo", exact=True)
        self.assertTrue(undo_btn.is_disabled())
        self.assertTrue(redo_btn.is_disabled())

        dialog.get_by_role("button", name="Edit").click()
        area = dialog.get_by_label("Task content")
        area.fill("Draft v2")
        area.blur()
        self.assertFalse(undo_btn.is_disabled())
        undo_btn.click()
        self.assertEqual(area.input_value(), "Some **bold** content")
        redo_btn.click()
        self.assertEqual(area.input_value(), "Draft v2")

        dialog.get_by_role("button", name="Close", exact=True).click()
        dialog.wait_for(state="detached")
        self.assertEqual(self.app.get(f"/workspaces/{name}/tasks/{task['number']}")["content"], "Draft v2")

    def test_escape_and_a_click_outside_close_the_modal(self):
        _, _, page = self.open_chat_with_task()
        dialog = page.get_by_role("dialog", name="Task details")
        dialog.wait_for()

        page.keyboard.press("Escape")
        dialog.wait_for(state="detached")

        ShellScreen(page).right_panel.get_by_role("link").filter(has_text="Write the report").click()
        dialog.wait_for()
        page.mouse.click(5, 5)
        dialog.wait_for(state="detached")

    def test_the_menu_archives_the_task_and_the_edit_switch_is_then_unavailable(self):
        name, task, page = self.open_chat_with_task()
        dialog = page.get_by_role("dialog", name="Task details")
        dialog.wait_for()

        dialog.get_by_role("button", name=f"More actions for TASK#{task['number']}").click()
        page.get_by_role("menuitem", name="Archive").click()

        self.app.wait_until(lambda: self.app.get(f"/workspaces/{name}/tasks/{task['number']}")["archived"], "archived")
        self.app.wait_until(
            lambda: dialog.get_by_role("button", name="Edit").is_disabled(), "the Edit switch to be disabled"
        )

    def test_save_as_template_opens_a_task_template_in_knowledge_and_leaves_the_task_alone(self):
        name, task, page = self.open_chat_with_task("Template source", "The **steps**")
        dialog = page.get_by_role("dialog", name="Task details")
        dialog.wait_for()

        dialog.get_by_role("button", name=f"More actions for TASK#{task['number']}").click()
        page.get_by_role("menuitem", name="Save as template").click()
        knowledge = page.get_by_role("dialog", name="Knowledge details")
        self.assertEqual(
            knowledge.get_by_test_id("editor-id").inner_text(),
            "This will be saved as a Task template in Knowledge.",
        )
        self.assertEqual(
            [
                knowledge.get_by_test_id("editor-footer-actions").get_by_role("button").nth(i).inner_text()
                for i in range(2)
            ],
            ["Cancel", "Save"],
        )
        self.assertEqual(knowledge.get_by_label("Knowledge title").input_value(), "Template source")
        self.assertEqual(knowledge.get_by_label("Knowledge content").input_value(), "The **steps**")
        knowledge.get_by_label("Knowledge title").fill("Template source saved")
        page.mouse.click(5, 5)
        knowledge.wait_for(state="hidden")

        saved = self.app.get("/knowledge?type=task&q=Template%20source%20saved")["items"]
        self.assertEqual([(i["title"], i["excerpt"]) for i in saved], [("Template source saved", "The **steps**")])
        again = self.app.get(f"/workspaces/{name}/tasks/{task['number']}")
        self.assertEqual((again["title"], again["content"]), ("Template source", "The **steps**"))
