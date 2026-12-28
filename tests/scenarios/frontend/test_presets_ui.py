"""Agent Presets in a real browser: the Agents -> Presets tab modal, and what a Preset does on the way into New Chat."""

import pytest
from playwright.sync_api import expect

from tests.support.agents import add_chat_agent
from tests.support.browser import BrowserCase

pytestmark = pytest.mark.domain_catalog


class PresetsUiTests(BrowserCase):
    background_automation = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.app.patch("/workspaces/default", {"work_directory": str(cls.app.work_directory)})
        add_chat_agent(cls.app, "preset-agent", "echo")

    def clear(self):
        for item in self.app.get("/agent-presets")["items"]:
            self.app.call("DELETE", f"/agent-presets/{item['id']}")

    def setUp(self):
        super().setUp()
        self.clear()
        self.addCleanup(self.clear)

    def test_a_preset_is_created_edited_and_deleted_in_agents_screen(self):
        page = self.open("#/agents/presets")
        page.get_by_text("No presets yet.").wait_for()

        page.get_by_role("button", name="New", exact=True).click()
        page.wait_for_url("**#/agents/presets/new")
        page.get_by_placeholder("e.g. Task Agent").fill("Quick review")
        page.get_by_role("button", name="Agent", exact=True).click()
        page.get_by_role("menuitem", name="preset-agent").click()
        page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Preset saved").wait_for()

        (created,) = self.app.get("/agent-presets")["items"]
        self.assertEqual((created["name"], created["agent_tool"]["name"]), ("Quick review", "preset-agent"))
        page.wait_for_url(f"**#/agents/presets/{created['id']}")  # the page stays open as the Edit form

        page.get_by_placeholder("e.g. Task Agent").fill("Quick review 2")
        page.get_by_role("button", name="Save", exact=True).click()
        self.app.wait_until(
            lambda: self.app.get("/agent-presets")["items"][0]["name"] == "Quick review 2", "the rename"
        )

        self.assertTrue(page.get_by_role("button", name="Save", exact=True).is_disabled())
        self.assertTrue(page.get_by_role("button", name="Cancel", exact=True).is_disabled())
        page.get_by_role("button", name="Back", exact=True).click()
        page.wait_for_url("**#/agents/presets")
        page.locator(f'tr[data-key="{created["id"]}"]').get_by_role("button", name="Delete Quick review 2").click()
        dlg = page.get_by_role("dialog", name="Confirm")
        dlg.wait_for()
        self.assertEqual(dlg.locator("header").count(), 0)
        self.assertEqual(dlg.get_by_test_id("confirm-title").inner_text(), "Delete this preset?")
        self.assertEqual(dlg.get_by_test_id("confirm-detail").inner_text(), "This cannot be undone.")
        self.assertEqual([b.inner_text() for b in dlg.get_by_role("button").all()], ["Cancel", "Delete"])
        expect(dlg.get_by_role("button", name="Cancel", exact=True)).to_be_focused()
        dlg.get_by_role("button", name="Delete", exact=True).click()
        page.get_by_text("Preset deleted").wait_for()
        page.wait_for_url("**#/agents/presets")
        self.assertEqual(self.app.get("/agent-presets")["items"], [])

    def test_presets_list_shows_tool_config_drag_handle_and_edit_delete_buttons(self):
        inst1 = self.app.post("/knowledge", {"type": "instruction", "title": "Chat Instructions", "content": "Rule 1"})
        inst2 = self.app.post("/knowledge", {"type": "instruction", "title": "Code Review Rules", "content": "Rule 2"})
        created = self.app.post(
            "/agent-presets",
            {"name": "Echo Preset", "agent_tool_name": "preset-agent"},
        )
        with_inst = self.app.post(
            "/agent-presets",
            {
                "name": "Guided Preset",
                "agent_tool_name": "preset-agent",
                "prompt_knowledge_ids": [inst1["id"], inst2["id"]],
            },
        )
        page = self.open("#/agents/presets")
        headers = [t.strip() for t in page.get_by_role("columnheader").all_inner_texts()]
        self.assertEqual(headers, ["Name", "Settings", "Actions"])

        row = page.locator(f'tr[data-key="{created["id"]}"]')
        row.wait_for()
        self.assertEqual(row.locator("td").count(), 3)
        self.assertEqual(row.get_by_label("Drag to reorder").count(), 1)
        self.assertEqual(row.locator("td").nth(0).inner_text().strip(), "Echo Preset")
        settings_text = row.locator("td").nth(1).inner_text()
        self.assertIn("Agent:", settings_text)
        self.assertIn("preset-agent", settings_text)
        self.assertIn("Instructions:", settings_text)
        self.assertIn("—", settings_text)
        self.assertEqual(row.locator("td").nth(1).locator("li").count(), 0)

        guided_row = page.locator(f'tr[data-key="{with_inst["id"]}"]')
        guided_settings = guided_row.locator("td").nth(1)
        self.assertIn("Agent:", guided_settings.inner_text())
        self.assertIn("Instructions:", guided_settings.inner_text())
        bullets = [" ".join(t.split()) for t in guided_settings.get_by_role("listitem").all_inner_texts()]
        self.assertEqual(bullets, ["- Chat Instructions", "- Code Review Rules"])

        row.locator("td").nth(0).click()  # clicking row text does not navigate
        self.assertTrue(page.url.endswith("#/agents/presets"))
        row.get_by_role("button", name="Edit Echo Preset").click()
        page.wait_for_url(f"**#/agents/presets/{created['id']}")
        page.get_by_role("button", name="Back").click()
        page.wait_for_url("**#/agents/presets")
        row.get_by_role("button", name="Delete Echo Preset").click()
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Delete", exact=True).click()
        page.get_by_text("Preset deleted").wait_for()
        row.wait_for(state="detached")

    def test_back_asks_before_it_drops_what_was_typed(self):
        page = self.open("#/agents/presets/new")
        page.get_by_placeholder("e.g. Task Agent").fill("Draft")
        page.get_by_role("button", name="Back").click()
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Discard", exact=True).click()
        page.wait_for_url("**#/agents/presets")

    def test_new_chat_keeps_the_preset_button_when_no_preset_exists(self):
        name = self.workspace("preset-agent")
        self.clear()  # creating the Workspace with an Agent also creates a Preset
        page = self.open(f"#/w/{name}/chat")
        button = page.get_by_role("button", name="Preset", exact=True)
        button.wait_for()
        button.click()
        page.get_by_role("menuitem", name="No Presets yet").wait_for()
        page.get_by_role("menuitem", name="Create a Preset…").click()
        page.wait_for_url("**#/agents/presets/new")

    def test_a_task_lists_the_presets_in_a_submenu_and_a_choice_only_fills_in_new_chat(self):
        name = self.workspace("preset-agent")
        self.app.post("/agent-presets", {"name": "Echo preset", "agent_tool_name": "preset-agent"})
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Preset task", "content": "Body"})
        page = self.open(f"#/w/{name}/tasks")

        page.get_by_role("button", name=f"More actions for Task #{task['number']}").click()
        page.get_by_role("menuitem", name="New Chat").click()
        preset_item = page.get_by_role("menuitem", name="Echo preset")
        self.assertEqual(preset_item.inner_text().strip(), "Echo preset")
        preset_item.click()

        page.wait_for_url(f"**/#/w/{name}/chat")
        self.assertEqual(self.app.get(f"/workspaces/{name}/chats")["items"], [])  # nothing is sent until Send

        self.app.post("/knowledge", {"type": "instruction", "title": "Instr rule", "content": "Always verify"})
        page.get_by_role("link", name="Knowledge").first.click()
        page.get_by_test_id("knowledge-card").filter(has_text="Instr rule").get_by_role(
            "button", name="More actions"
        ).click()
        page.get_by_role("menuitem", name="New Chat").click()
        page.get_by_role("menuitem", name="Echo preset").wait_for()
        page.get_by_role("menuitem", name="New Preset").click()
        page.wait_for_url("**#/agents/presets/new")

    def test_preset_form_vertical_stack_supports_favorites_search_modal_edit_and_create(self):
        k1 = self.app.post("/knowledge", {"type": "preset", "title": "Base Preset", "content": "Base rule."})
        k2 = self.app.post("/knowledge", {"type": "instruction", "title": "Fav Guide", "content": "Favorite rule."})
        self.app.patch(f"/knowledge/{k2['id']}", {"favorite": True})
        self.app.post("/knowledge", {"type": "instruction", "title": "Fresh Rule", "content": "Third rule."})

        page = self.open("#/agents/presets/new")
        page.get_by_placeholder("e.g. Task Agent").fill("Stacked Preset")

        rows = page.get_by_test_id("preset-inst-row")
        count = page.get_by_test_id("preset-inst-count")
        add_btn = page.get_by_test_id("preset-inst-add")
        self.assertEqual(rows.count(), 0)
        self.assertEqual(count.inner_text().strip(), "(0 / 3)")

        # 1. Clicking + Add instruction opens the unified Add instruction modal directly (no favorites menu)
        add_btn.click()
        self.assertEqual(page.get_by_role("menu").count(), 0)
        picker = page.get_by_role("dialog", name="Select instructions")
        picker.wait_for(state="visible")
        picker.get_by_label("Search title and content").fill("Base Preset")
        picker.get_by_label("Search title and content").press("Enter")
        picker.get_by_role("option").filter(has_text="Base Preset").click()
        picker.get_by_test_id("kpick-add").click()
        picker.wait_for(state="hidden")
        self.assertEqual(rows.count(), 1)
        self.assertEqual(count.inner_text().strip(), "(1 / 3)")
        self.assertEqual(rows.nth(0).get_by_test_id("preset-inst-title").inner_text().strip(), "Base Preset")
        self.assertEqual(page.get_by_test_id("preset-inst-body").count(), 0)  # collapsed by default

        # 2. Re-open picker: Base Preset is marked Added & disabled; multi-select Fav Guide then Fresh Rule in order
        add_btn.click()
        picker = page.get_by_role("dialog", name="Select instructions")
        picker.wait_for(state="visible")
        base_opt = picker.get_by_role("option").filter(has_text="Base Preset")
        base_opt.wait_for(state="visible")
        self.assertTrue(base_opt.is_disabled())
        self.assertEqual(base_opt.get_by_test_id("kpick-added").count(), 1)
        picker.get_by_role("option").filter(has_text="Fav Guide").click()
        picker.get_by_role("option").filter(has_text="Fresh Rule").click()
        self.assertEqual(picker.get_by_test_id("kpick-count").inner_text().strip(), "3 / 3")
        self.assertEqual(picker.get_by_test_id("kpick-add").inner_text().strip(), "Add")
        picker.get_by_test_id("kpick-add").click()
        picker.wait_for(state="hidden")
        self.assertEqual(rows.count(), 3)
        self.assertEqual(count.inner_text().strip(), "(3 / 3)")
        self.assertEqual(add_btn.count(), 0)
        self.assertEqual(
            [rows.nth(i).get_by_test_id("preset-inst-title").inner_text().strip() for i in range(3)],
            ["Base Preset", "Fav Guide", "Fresh Rule"],
        )

        # Exclusive expand/collapse by clicking rows
        rows.nth(0).locator("button[aria-expanded]").click()
        self.assertEqual(page.get_by_test_id("preset-inst-body").count(), 1)
        self.assertIn("Base rule.", rows.nth(0).get_by_test_id("preset-inst-body").inner_text())
        rows.nth(1).locator("button[aria-expanded]").click()
        self.assertEqual(page.get_by_test_id("preset-inst-body").count(), 1)
        self.assertIn("Favorite rule.", rows.nth(1).get_by_test_id("preset-inst-body").inner_text())

        # Save preset and verify all 3 persisted
        page.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Preset saved").wait_for()
        (created,) = self.app.get("/agent-presets")["items"]
        self.assertEqual(len(created["prompt_knowledges"]), 3)
        self.assertEqual(
            [(k["id"], k["title"]) for k in created["prompt_knowledges"][:2]],
            [(k1["id"], "Base Preset"), (k2["id"], "Fav Guide")],
        )

        # 4. Edit existing Knowledge via modal -> updates title & expanded preview immediately
        rows.nth(0).locator("button[aria-expanded]").click()
        rows.nth(0).get_by_role("button", name="Edit Base Preset").click()
        dlg = page.get_by_role("dialog", name="Knowledge details")
        dlg.wait_for()
        dlg.get_by_label("Knowledge title").fill("Base Preset v2")
        dlg.get_by_label("Knowledge content").fill("Updated base rule.")
        dlg.get_by_role("button", name="Close", exact=True).click()
        dlg.wait_for(state="detached")
        self.assertEqual(rows.nth(0).get_by_test_id("preset-inst-title").inner_text().strip(), "Base Preset v2")
        self.assertIn("Updated base rule.", rows.nth(0).get_by_test_id("preset-inst-body").inner_text())

        # 5. Remove row -> count drops and + Add instruction returns
        rows.nth(2).get_by_role("button", name="Remove Fresh Rule").click()
        self.assertEqual(rows.count(), 2)
        self.assertEqual(count.inner_text().strip(), "(2 / 3)")
        add_btn.wait_for(state="visible")

        # 6. Deleting a Knowledge item from its edit modal removes it from the preset list
        rows.nth(0).get_by_role("button", name="Edit Base Preset v2").click()
        dlg = page.get_by_role("dialog", name="Knowledge details")
        dlg.wait_for()
        dlg.get_by_role("button", name="More actions for Base Preset v2").click()
        page.get_by_role("menuitem", name="Delete").click()
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Delete", exact=True).click()
        dlg.wait_for(state="detached")
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.nth(0).get_by_test_id("preset-inst-title").inner_text().strip(), "Fav Guide")
