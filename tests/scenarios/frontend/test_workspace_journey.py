"""The Workspace journey in a real browser: creating a Workspace in System settings, editing its title and work
directory there, and the tabs of its Workspace settings: Agents, Workflows, Instructions and Queues.

Every test makes a Workspace of its own on the shared daemon. Without Playwright or Chromium this class is reported as
skipped, never as passed.
"""

import pytest

from tests.support.agents import add_agent
from tests.support.browser import BrowserCase
from tests.support.screens import ShellScreen

pytestmark = pytest.mark.domain_workspace


class WorkspaceJourneyTests(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        agent = add_agent(cls.app, "ok-agent", "ok")
        cls.app.patch("/workspaces/default", {"work_directory": str(cls.app.work_directory)})
        task_preset = next((p for p in cls.app.get("/agent-presets")["items"] if p["name"] == "Task"), None)
        if task_preset is not None:
            cls.app.patch(f"/agent-presets/{task_preset['id']}", {"agent_tool_name": agent})

    def new_name(self) -> str:
        BrowserCase._workspaces += 1
        return f"made-{BrowserCase._workspaces}"

    def test_a_workspace_is_created_in_system_settings_with_one_queue(self):
        name = self.new_name()
        page = self.open("")
        self.open_settings("System settings", "Workspaces")

        page.get_by_role("button", name="New", exact=True).click()
        page.get_by_text("Unique ID (lowercase letters, numbers, hyphens). Fixed after creation.").wait_for()
        self.assertEqual(page.get_by_label("Display name", exact=True).get_attribute("placeholder"), "e.g. My Project")
        self.assertEqual(page.get_by_label("Name", exact=True).get_attribute("placeholder"), "e.g. my-project")
        self.assertEqual(
            page.get_by_label("Work directory", exact=True).get_attribute("placeholder"),
            "e.g. /path/to/my-project",
        )
        self.fill_form(
            page,
            {"Name": name, "Display name": "Made in the window", "Work directory": str(self.app.work_directory)},
        )
        page.get_by_role("button", name="Save", exact=True).click()

        self.app.wait_until(lambda: name in [p["name"] for p in self.app.get("/workspaces")["items"]], "the Workspace")
        workspace = self.app.get(f"/workspaces/{name}")
        self.assertEqual(
            (workspace["display_name"], workspace["work_directory"]),
            ("Made in the window", str(self.app.work_directory)),
        )
        self.assertEqual([q["name"] for q in self.app.get(f"/workspaces/{name}/queues")["items"]], ["Queue"])

    def test_a_form_being_filled_in_is_not_wiped_when_another_workspace_appears(self):
        name = self.new_name()
        page = self.open("")
        self.open_settings("System settings", "Workspaces")
        page.get_by_role("button", name="New", exact=True).click()
        page.get_by_text("Unique ID (lowercase letters, numbers, hyphens). Fixed after creation.").wait_for()
        page.get_by_label("Name", exact=True).fill(name)

        self.workspace()
        # Temporal spec: allow SSE workspace-created notification delivery window to
        # verify an external workspace change does not redraw and wipe an open form.
        page.wait_for_timeout(500)

        self.assertEqual(page.get_by_label("Name", exact=True).input_value(), name)

    def open_workspace_panel(self, page, name: str):
        """Open the Edit page of a Workspace in System settings → Workspaces."""
        self.open_settings("System settings", "Workspaces")
        page.locator(f'tr[data-key="{name}"]').get_by_role("button", name=f"Edit {name}").click()
        page.get_by_label("Display name", exact=True).wait_for()

    def test_a_workspace_without_a_work_directory_is_saved_and_a_missing_folder_is_refused(self):
        name = self.new_name()
        page = self.open("")
        self.open_settings("System settings", "Workspaces")
        page.get_by_role("button", name="New", exact=True).click()
        page.get_by_text("Unique ID (lowercase letters, numbers, hyphens). Fixed after creation.").wait_for()
        self.fill_form(page, {"Name": name})
        page.get_by_role("button", name="Save", exact=True).click()
        self.app.wait_until(lambda: name in [p["name"] for p in self.app.get("/workspaces")["items"]], "the Workspace")
        self.assertIsNone(self.app.get(f"/workspaces/{name}")["work_directory"])
        self.assertTrue(page.get_by_role("button", name="Save", exact=True).is_disabled())
        self.assertTrue(page.get_by_role("button", name="Cancel", exact=True).is_disabled())
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("table").get_by_text("—", exact=True).first.wait_for()

        page.get_by_role("button", name="Close: Workspace saved", exact=True).click()
        self.open_workspace_panel(page, name)
        self.fill_form(page, {"Work directory": str(self.app.work_directory / "no-such-folder")})
        page.get_by_role("button", name="Save", exact=True).click()

        self.assertEqual(page.get_by_text("Workspace saved").count(), 0)
        page.locator('[data-field="work_directory"]').get_by_role("alert").first.wait_for()
        self.assertIsNone(self.app.get(f"/workspaces/{name}")["work_directory"])
        self.problems[:] = [p for p in self.problems if "400" not in p]  # the refusal is the 400 the browser logs

    def test_the_title_changes_and_the_name_does_not(self):
        name = self.workspace()
        page = self.open("")
        self.open_workspace_panel(page, name)
        name_input = page.get_by_label("Name", exact=True)
        self.assertTrue(name_input.is_disabled())
        self.assertEqual(name_input.input_value(), name)
        page.get_by_text(
            "Unique ID (lowercase letters, numbers, hyphens). Fixed after creation.", exact=True
        ).wait_for()
        page.get_by_text(
            "Absolute path to an existing host folder where Agents and Workflows run (optional in Docker mode).",
            exact=True,
        ).wait_for()
        self.assertEqual(page.get_by_role("link", name="Workspace settings", exact=True).count(), 0)
        save_btn = page.get_by_role("button", name="Save", exact=True)
        cancel_btn = page.get_by_role("button", name="Cancel", exact=True)
        self.assertTrue(save_btn.is_disabled())
        self.assertTrue(cancel_btn.is_disabled())

        original_title = page.get_by_label("Display name", exact=True).input_value()
        self.fill_form(page, {"Display name": "Temporary title"})
        self.assertFalse(save_btn.is_disabled())
        self.assertFalse(cancel_btn.is_disabled())
        cancel_btn.click()
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Discard", exact=True).click()
        self.assertEqual(page.get_by_label("Display name", exact=True).input_value(), original_title)
        self.assertTrue(save_btn.is_disabled())
        self.assertTrue(cancel_btn.is_disabled())

        self.fill_form(page, {"Display name": "A better title"})
        save_btn.click()

        page.get_by_text("Workspace saved").wait_for()
        self.assertTrue(save_btn.is_disabled())
        self.assertTrue(cancel_btn.is_disabled())
        self.assertEqual(self.app.get(f"/workspaces/{name}")["display_name"], "A better title")

    def test_a_workspace_can_be_archived_and_restored_from_settings_archive(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/chat")
        self.open_settings("System settings", "Workspaces")

        # Status column and Active/Archived filter chips are removed; only active workspaces are shown.
        self.assertEqual(page.get_by_role("columnheader", name="Status").count(), 0)
        self.assertEqual(page.locator("label:has(input[type='checkbox'])").count(), 0)

        row = page.locator(f'tr[data-key="{name}"]')
        row.wait_for()
        self.assertEqual(row.get_by_role("button", name=f"Edit {name}").count(), 1)
        row.get_by_role("button", name=f"Archive {name}").click()
        page.get_by_role("dialog").get_by_role("button", name="Archive", exact=True).click()
        page.get_by_text("Workspace archived").wait_for()
        row.wait_for(state="detached")
        self.assertTrue(self.app.get(f"/workspaces/{name}")["archived"])

        # Unarchive from Settings > Archive > Workspaces tab (no Delete button, non-clickable static table).
        self.open_settings("System settings", "Archive")
        page.get_by_role("tab", name="Workspaces").click()
        archived_row = page.locator("tbody tr", has_text=name)
        archived_row.wait_for()
        self.assertEqual(archived_row.locator("a").count(), 0)
        self.assertEqual(archived_row.get_by_role("button", name="Delete").count(), 0)
        archived_row.get_by_role("button", name="Unarchive").click()
        page.get_by_text("Workspace unarchived").wait_for()
        archived_row.wait_for(state="detached")
        self.assertFalse(self.app.get(f"/workspaces/{name}")["archived"])

        self.open_settings("System settings", "Workspaces")
        page.locator(f'tr[data-key="{name}"]').wait_for()

    def test_queues_are_added_renamed_and_deleted_from_a_list_and_its_panel_and_the_last_one_stays(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/chat")
        self.open_settings("Workspace settings", "Queues")

        def queues() -> list[str]:
            return [q["name"] for q in self.app.get(f"/workspaces/{name}/queues")["items"]]

        def row(number: int):
            return page.get_by_role("table").locator(f'tbody tr[data-key="{number}"]')

        self.assertTrue(row(1).get_by_role("button", name="Delete Queue").is_disabled())  # one Queue must remain

        page.get_by_role("button", name="New", exact=True).click()
        self.assertEqual(page.get_by_label("Name", exact=True).get_attribute("placeholder"), "e.g. Main Queue")
        self.assertEqual(
            page.get_by_label("Work directory", exact=True).get_attribute("placeholder"),
            "e.g. /workspace/my-project",
        )
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "No Preset")
        self.assertEqual(page.get_by_role("button", name="Workflow", exact=True).inner_text().strip(), "No Workflow")
        page.get_by_text(
            "Absolute path, or path relative to the Workspace work directory. "
            "Leave empty to use the Workspace work directory.",
            exact=True,
        ).wait_for()
        page.get_by_label("Name", exact=True).fill("Nightly")
        page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Queue saved").wait_for()
        self.assertEqual(queues(), ["Queue", "Nightly"])
        page.wait_for_url(f"**#/w/{name}/settings/queues/2")  # the new Queue stays open as Edit page

        page.get_by_label("Name", exact=True).fill("Weekly")
        page.get_by_label("Work directory").fill("sub")
        with page.expect_response(
            lambda r: r.request.method == "PATCH" and f"/api/v1/workspaces/{name}/queues/2" in r.url and r.status == 200
        ):
            page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Queue saved").wait_for()
        self.assertEqual(queues(), ["Queue", "Weekly"])
        self.assertEqual(self.app.get(f"/workspaces/{name}/queues")["items"][1]["work_directory"], "sub")
        self.assertTrue(page.get_by_role("button", name="Save", exact=True).is_disabled())
        self.assertTrue(page.get_by_role("button", name="Cancel", exact=True).is_disabled())
        page.get_by_role("button", name="Back", exact=True).click()
        row(2).wait_for()
        headers = [h.strip() for h in page.get_by_role("table").get_by_role("columnheader").all_inner_texts()]
        self.assertEqual(headers, ["Name", "Settings", "Actions"])
        row2_text = row(2).inner_text()
        self.assertIn("Preset:", row2_text)
        self.assertIn("Workflow:", row2_text)
        self.assertIn("Work directory:", row2_text)
        self.assertIn("sub", row2_text)  # the list shows it

        row(2).get_by_role("button", name="Delete Weekly").click()
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Delete").click()
        page.get_by_text("Queue deleted").wait_for()
        self.assertEqual(queues(), ["Queue"])

    def test_a_queue_form_shows_its_problems_under_the_input(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/chat")
        self.open_settings("Workspace settings", "Queues")

        page.get_by_role("button", name="New", exact=True).click()
        self.assertTrue(page.get_by_role("button", name="Save", exact=True).is_disabled())
        self.assertTrue(page.get_by_role("button", name="Cancel", exact=True).is_disabled())
        page.get_by_label("Work directory").fill("sub")
        page.get_by_role("button", name="Save", exact=True).click()
        page.locator('[data-field="name"]').get_by_test_id("field-error").wait_for()
        page.get_by_role("button", name="Cancel", exact=True).click()
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Discard", exact=True).click()
        self.assertEqual(page.locator('[data-field="name"]').get_by_test_id("field-error").count(), 0)
        page.get_by_role("button", name="Back", exact=True).click()
        page.get_by_role("table").locator('tbody tr[data-key="1"]').get_by_role("button", name="Edit Queue").click()
        page.get_by_label("Name", exact=True).fill("")
        page.get_by_role("button", name="Save", exact=True).click()
        page.locator('[data-field="name"]').get_by_test_id("field-error").wait_for()

        self.assertEqual([q["name"] for q in self.app.get(f"/workspaces/{name}/queues")["items"]], ["Queue"])
        self.problems[:] = [p for p in self.problems if "400" not in p]  # the refusal is the 400 the browser logs

    def test_queues_can_be_reordered_by_drag_and_reflected_in_left_panel(self):
        name = self.workspace()
        second = self.app.post(f"/workspaces/{name}/queues", {"name": "Beta"})
        third = self.app.post(f"/workspaces/{name}/queues", {"name": "Gamma"})

        page = self.open(f"#/w/{name}/settings/queues")
        page.locator(f'tr[data-key="{third["number"]}"]').wait_for()
        self.assertEqual(page.get_by_label("Drag to reorder").count(), 3)

        page.locator(f'tr[data-key="{third["number"]}"]').get_by_label("Drag to reorder").drag_to(
            page.locator('tr[data-key="1"]')
        )
        page.wait_for_function(
            """() => [...document.querySelectorAll('.data-table tbody tr')]
                .map((r) => r.dataset.key).join(',') === '3,1,2'"""
        )
        self.assertEqual(
            [q["number"] for q in self.app.get(f"/workspaces/{name}/queues")["items"]],
            [third["number"], 1, second["number"]],
        )

        # Left panel reflects the new queue order.
        page = self.open(f"#/w/{name}/tasks")
        queue_links = ShellScreen(page).queues_nav.get_by_role("link")
        queue_links.first.wait_for()
        self.assertEqual(
            [el.inner_text().strip() for el in queue_links.all()],
            ["Gamma", "Queue", "Beta"],
        )
