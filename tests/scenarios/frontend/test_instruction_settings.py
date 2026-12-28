"""Settings → Instructions of a Workspace: reads and edits AGENTS.md of its work directory.
Skipped, never passed, without Playwright and Chromium."""

import tempfile
from pathlib import Path

import pytest

from tests.support.agents import add_agent
from tests.support.browser import BrowserCase

pytestmark = pytest.mark.domain_workspace


class InstructionSettingsTests(BrowserCase):
    count = 0

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_agent(cls.app, "ok-agent", "ok")

    def make_workspace(self, with_directory: bool = True) -> str:
        InstructionSettingsTests.count += 1
        name = f"pmsg-{InstructionSettingsTests.count}"
        body = {"name": name, "display_name": name}
        if with_directory:
            directory = tempfile.TemporaryDirectory()
            self.addCleanup(directory.cleanup)
            body["work_directory"] = directory.name
        self.app.post("/workspaces", body)
        return name

    def confirm(self, button: str):
        self.page.get_by_role("dialog", name="Confirm").get_by_role("button", name=button, exact=True).click()

    def test_instructions_page_edits_agents_md_of_the_work_directory(self):
        workspace = self.make_workspace()
        page = self.open(f"#/w/{workspace}/chat")
        self.open_settings("Workspace settings", "Instructions (AGENTS.md)")

        # Uncreated state: unified 2-tier card with AGENTS.md header, 1-line empty message, and plain text CTA.
        self.assertEqual(page.get_by_test_id("doc-card-title").inner_text().strip(), "AGENTS.md")
        page.get_by_text("AGENTS.md has not been created yet.", exact=True).wait_for()
        area = page.get_by_role("textbox", name="AGENTS.md")
        self.assertEqual(area.count(), 0)
        self.assertEqual(page.get_by_role("button", name="Edit", exact=True).count(), 0)
        self.assertEqual(page.get_by_role("button", name="Save", exact=True).count(), 0)
        agents_path = page.get_by_test_id("agents-md-path")
        self.assertIn("AGENTS.md", agents_path.inner_text())

        create_btn = page.get_by_role("button", name="Create AGENTS.md", exact=True)
        self.assertEqual(create_btn.locator("svg").count(), 0)
        create_btn.click()

        area.wait_for(state="visible")
        save_btn = page.get_by_role("button", name="Save", exact=True)
        cancel_btn = page.get_by_role("button", name="Cancel", exact=True)
        self.assertTrue(save_btn.is_disabled())
        self.assertFalse(cancel_btn.is_disabled())

        # Canceling an untouched new draft returns immediately to the empty state.
        cancel_btn.click()
        page.get_by_text("AGENTS.md has not been created yet.", exact=True).wait_for()
        page.get_by_role("button", name="Create AGENTS.md", exact=True).click()
        area.wait_for(state="visible")
        self.assertTrue(agents_path.inner_text().strip().endswith("AGENTS.md"))
        self.assertNotIn("Creates this file", agents_path.inner_text())
        body_box = page.get_by_test_id("doc-card-body").bounding_box()
        area_box = area.bounding_box()
        self.assertAlmostEqual(area_box["x"] + area_box["width"], body_box["x"] + body_box["width"], delta=1)

        area.fill("# Rules\n\nBe brief.")
        self.assertFalse(save_btn.is_disabled())

        # Switching to Preview keeps draft and Save enabled.
        page.get_by_role("button", name="Preview", exact=True).click()
        page.get_by_role("heading", name="Rules").wait_for()
        self.assertFalse(save_btn.is_disabled())

        save_btn.click()
        dialog = page.get_by_role("dialog", name="Confirm")
        self.assertEqual(dialog.get_by_test_id("confirm-title").inner_text().strip(), "Create AGENTS.md?")
        self.assertEqual(
            dialog.get_by_test_id("confirm-detail").inner_text().strip(),
            "This creates AGENTS.md in the Workspace work directory.",
        )
        self.confirm("Create")
        page.get_by_text("AGENTS.md saved").wait_for()

        # Saved state keeps Preview / Edit / Delete icon buttons and permanent disabled Save button.
        page.get_by_role("heading", name="Rules").wait_for()
        self.assertEqual(page.get_by_role("button", name="Preview", exact=True).get_attribute("aria-pressed"), "true")
        self.assertEqual(page.get_by_role("button", name="Edit", exact=True).get_attribute("aria-pressed"), "false")
        self.assertTrue(page.get_by_role("button", name="Save", exact=True).is_disabled())
        self.assertTrue(page.get_by_role("button", name="Cancel", exact=True).is_disabled())

        # Editing and canceling with unsaved changes prompts and discards back to Preview.
        page.get_by_role("button", name="Edit", exact=True).click()
        area.fill("# Rules\n\nUnsaved edit.")
        page.get_by_role("button", name="Cancel", exact=True).click()
        discard_dialog = page.get_by_role("dialog", name="Confirm")
        self.assertEqual(
            discard_dialog.get_by_test_id("confirm-title").inner_text().strip(), "Discard unsaved changes?"
        )
        self.confirm("Discard")
        page.get_by_role("heading", name="Rules").wait_for()
        self.assertEqual(page.get_by_role("button", name="Preview", exact=True).get_attribute("aria-pressed"), "true")
        self.assertTrue(page.get_by_role("button", name="Save", exact=True).is_disabled())
        self.assertTrue(page.get_by_role("button", name="Cancel", exact=True).is_disabled())
        self.assertTrue(agents_path.inner_text().strip().endswith("AGENTS.md"))
        self.assertNotIn("Saving directly", agents_path.inner_text())
        self.assertNotIn("bytes", page.get_by_test_id("doc-card-head").inner_text())

        document = self.app.get(f"/workspaces/{workspace}/agents-md")
        self.assertEqual(document["content"], "# Rules\n\nBe brief.")
        self.assertTrue(Path(document["path"]).is_file())

        # Delete button removes AGENTS.md from disk after 2-line confirmation and returns to uncreated state.
        delete_btn = page.get_by_role("button", name="Delete AGENTS.md", exact=True)
        self.assertFalse(delete_btn.is_disabled())
        delete_btn.click()
        dialog = page.get_by_role("dialog", name="Confirm")
        self.assertEqual(dialog.get_by_test_id("confirm-title").inner_text().strip(), "Delete AGENTS.md?")
        self.assertEqual(
            dialog.get_by_test_id("confirm-detail").inner_text().strip(),
            "This cannot be undone. This removes AGENTS.md from disk.",
        )
        self.confirm("Delete")
        page.get_by_text("AGENTS.md deleted").wait_for()
        page.get_by_text("AGENTS.md has not been created yet.", exact=True).wait_for()
        self.assertFalse(Path(document["path"]).exists())

    def test_a_workspace_without_a_work_directory_has_no_agents_md_to_edit(self):
        workspace = self.make_workspace(with_directory=False)
        page = self.open(f"#/w/{workspace}/chat")
        self.open_settings("Workspace settings", "Instructions (AGENTS.md)")

        self.assertEqual(page.get_by_test_id("doc-card-title").inner_text().strip(), "AGENTS.md")
        page.get_by_text("Work directory is not configured.", exact=True).wait_for()
        link = page.get_by_role("link", name="Open Workspace settings", exact=True)
        link.wait_for(state="visible")
        self.assertEqual(link.get_attribute("href"), f"#/settings/workspaces/{workspace}")
        self.assertEqual(page.get_by_role("textbox", name="AGENTS.md").count(), 0)

    def test_the_old_addresses_lead_to_the_first_page_of_the_settings(self):
        workspace = self.make_workspace()
        for old in ("messages", "agent-defaults", "workflow-defaults"):
            page = self.open(f"#/w/{workspace}/settings/{old}")
            page.wait_for_url("**/#/settings/general")
        page = self.open("#/settings/prompts")
        page.wait_for_url("**/#/settings/general")
