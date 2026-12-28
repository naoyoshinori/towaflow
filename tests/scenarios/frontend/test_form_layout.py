"""The layout of a form and of a page's name. Skipped, never passed, without
Playwright and Chromium."""

import pytest

from tests.support.agents import add_chat_agent
from tests.support.browser import BrowserCase
from tests.support.screens import ShellScreen

pytestmark = pytest.mark.domain_platform


class FormLayoutTests(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.app.patch("/workspaces/default", {"work_directory": str(cls.app.work_directory)})
        agent = add_chat_agent(cls.app, "layout-agent", "echo")
        task_preset = next((p for p in cls.app.get("/agent-presets")["items"] if p["name"] == "Task"), None)
        if task_preset is not None:
            cls.app.patch(f"/agent-presets/{task_preset['id']}", {"agent_tool_name": agent})

    def test_a_field_label_text_starts_4px_inside_its_field(self):
        page = self.open("#/settings/runtime")
        field = page.get_by_label("Max concurrent runs", exact=True)
        field.wait_for(state="visible")

        text_left = page.evaluate(
            """() => {
                const range = document.createRange();
                range.selectNodeContents(document.querySelector("label[for=sr-max-runs]"));
                return range.getBoundingClientRect().left;
            }"""
        )
        # 4px (--space-xs) of the label's own padding: the label text sits inside the edge of its field
        self.assertAlmostEqual(text_left, field.bounding_box()["x"] + 4, delta=1)

    def test_a_page_is_named_by_a_heading_that_is_not_drawn(self):
        self.workspace()
        page = self.open("#/settings/general")
        heading = page.get_by_role("heading", level=1, name="General", exact=True)
        heading.wait_for(state="attached")

        self.assertEqual(page.get_by_role("heading", level=1).count(), 1)
        self.assertLessEqual(heading.bounding_box()["width"], 1)  # visually hidden: the breadcrumb shows the name

    def test_the_tasks_screen_keeps_its_name_as_a_hidden_heading_and_its_controls(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/tasks")
        heading = page.get_by_role("heading", level=1, name="Tasks", exact=True)
        heading.wait_for(state="attached")

        self.assertLessEqual(heading.bounding_box()["width"], 1)
        new_task = page.get_by_role("button", name="New", exact=True)
        new_task.wait_for(state="visible")
        self.assertTrue(new_task.is_visible())

    def test_the_buttons_of_a_settings_form_follow_its_last_field_as_high_as_a_field(self):
        page = self.open("#/settings/runtime")
        save = page.get_by_role("button", name="Save", exact=True)
        save.wait_for(state="visible")

        box = save.bounding_box()
        last_field = page.locator("[data-field]").last.bounding_box()
        field_box = page.locator('input[type="number"]').first.bounding_box()
        self.assertAlmostEqual(box["height"], field_box["height"], delta=0.5)  # a button is as high as a field
        # 1rem of margin, plus the 4px gap of the block that holds the fields
        self.assertAlmostEqual(box["y"] - (last_field["y"] + last_field["height"]), 20, delta=1)

    def test_a_settings_form_does_not_stretch_across_a_wide_window(self):
        page = self.open("#/settings/runtime")
        title = page.get_by_label("Max concurrent runs", exact=True)
        title.wait_for(state="visible")

        self.assertLessEqual(title.bounding_box()["width"], 768 + 1)  # 48rem

    def test_the_agent_lists_and_the_agent_form_page_keep_the_form_width(self):
        self.workspace()
        self.page.set_viewport_size({"width": 1800, "height": 900})  # wider than a form
        page = self.open("#/agents/tools")
        table = page.get_by_test_id("agents-list")
        table.wait_for(state="visible")
        self.assertLessEqual(table.bounding_box()["width"], 48 * 16 + 1)  # the list keeps the width of its form
        page.goto(page.url.split("#")[0] + "#/agents/presets")
        page.get_by_role("table", name="Presets list").wait_for(state="visible")
        presets = page.get_by_test_id("agents-list")
        self.assertLessEqual(presets.bounding_box()["width"], 48 * 16 + 1)
        page.goto(page.url.split("#")[0] + "#/agents/tools")

        page.get_by_role("button", name="New", exact=True).click()
        form = page.get_by_test_id("page-form")
        form.wait_for(state="visible")
        self.assertLessEqual(form.bounding_box()["width"], 48 * 16 + 1)  # 48rem at most

    def test_an_instruction_has_a_tall_box(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/settings/instructions")
        page.get_by_role("button", name="Create AGENTS.md", exact=True).click()
        area = page.get_by_role("textbox", name="AGENTS.md")
        area.wait_for(state="visible")

        self.assertGreaterEqual(area.bounding_box()["height"], 320 - 1)  # 20rem

    def test_the_resulting_command_sits_under_the_buttons_of_an_agent_or_workflow_form(self):
        name = self.workspace(defaults={"job_agent": "layout-agent"})
        for url, submit_id in (
            ("#/agents/tools", "agent-submit"),
            (f"#/w/{name}/settings/workflows", "workflow-submit"),
        ):
            page = self.open(url)
            page.get_by_role("button", name="New", exact=True).click()
            view = ShellScreen(page).view
            add = view.get_by_test_id(submit_id)
            add.wait_for(state="attached")

            button = add.bounding_box()
            label = view.get_by_text("Resulting command (example values)", exact=True).bounding_box()
            field = view.locator("input[type=text]").first.bounding_box()
            self.assertAlmostEqual(button["height"], field["height"], delta=0.5)
            # 1rem of margin, plus the 4px gap of the block that holds them
            self.assertAlmostEqual(label["y"] - (button["y"] + button["height"]), 20, delta=1)

    def test_a_menu_row_is_as_high_as_a_left_panel_row_and_stays_anchored_to_settings(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/chat")
        row = ShellScreen(page).left_panel.get_by_role("link", name="Tasks", exact=True).bounding_box()["height"]

        settings_btn = page.get_by_role("button", name="Settings", exact=True)
        btn_box = settings_btn.bounding_box()
        settings_btn.click()
        menu = page.get_by_role("menu")
        item = page.get_by_role("menuitem", name="Settings", exact=True)
        item.wait_for()
        menu_box = menu.bounding_box()

        self.assertAlmostEqual(menu_box["x"], btn_box["x"] + btn_box["width"] - 6, delta=2)
        self.assertAlmostEqual(menu_box["y"] + menu_box["height"], btn_box["y"] + btn_box["height"], delta=2)
        self.assertAlmostEqual(item.bounding_box()["height"], row, delta=0.5)  # 2rem, like a nav row

    def test_settings_form_back_button_sits_at_left_of_center_panel_without_overlapping_form(self):
        name = self.workspace()
        self.page.set_viewport_size({"width": 1440, "height": 900})
        page = self.open("#/agents/tools/new")
        back_btn = page.get_by_role("button", name="Back", exact=True)
        back_btn.wait_for()
        agent_back_x = back_btn.bounding_box()["x"]

        for route in (
            f"#/w/{name}/settings/queues/new",
            f"#/w/{name}/settings/workflows/new",
            "#/settings/workspaces/new",
            "#/settings/tokens/new",
        ):
            with self.subTest(route=route):
                page.goto(self.app.address.split("#")[0] + route)
                back_btn = page.get_by_role("button", name="Back", exact=True)
                back_btn.wait_for()
                form_el = page.get_by_test_id("page-form")
                form_el.wait_for()
                back_box = back_btn.bounding_box()
                form_box = form_el.bounding_box()
                self.assertAlmostEqual(back_box["x"], agent_back_x, delta=2)
                self.assertLessEqual(back_box["x"] + back_box["width"], form_box["x"])

    def test_settings_form_back_button_aligns_with_form_in_stacked_layout(self):
        name = self.workspace()
        for viewport in ({"width": 1100, "height": 900}, {"width": 700, "height": 900}):
            with self.subTest(viewport=viewport):
                self.page.set_viewport_size(viewport)
                page = self.open(f"#/w/{name}/settings/queues/new")
                back_row = page.get_by_test_id("page-back-row")
                back_btn = page.get_by_role("button", name="Back", exact=True)
                form_el = page.get_by_test_id("page-form")
                back_btn.wait_for()
                form_el.wait_for()

                row_box = back_row.bounding_box()
                back_box = back_btn.bounding_box()
                form_box = form_el.bounding_box()

                self.assertAlmostEqual(row_box["x"], form_box["x"], delta=1)
                self.assertAlmostEqual(row_box["width"], form_box["width"], delta=1)
                self.assertLessEqual(back_box["y"] + back_box["height"], form_box["y"] + 1)
                self.assertAlmostEqual(form_box["x"] - back_box["x"], 8, delta=1)
                self.assertLessEqual(back_box["height"], 32)
                self.assertEqual(back_btn.inner_text(), "Back")

    def test_composer_instruction_rows_and_insets_stay_aligned(self):
        name = self.workspace()
        self.app.post(
            "/knowledge", {"title": "First rule", "content": "Rule one", "type": "instruction", "favorite": True}
        )
        self.app.post(
            "/knowledge", {"title": "Second rule", "content": "Rule two", "type": "instruction", "favorite": True}
        )
        page = self.open(f"#/w/{name}/chat")
        inst_bar = page.get_by_test_id("composer-instructions")
        # Clear the initial "Chat" preset instruction row so adding two rules keeps "+ Add instruction" visible (< 3).
        inst_bar.get_by_test_id("composer-instructions-row").nth(0).get_by_test_id("context-trigger").click()
        inst_bar.get_by_role("button", name="Remove Instruction").click()
        for title in ("First rule", "Second rule"):
            page.get_by_test_id("composer-add-context").click()
            page.get_by_role("menuitem", name=title).click()
        page.get_by_test_id("composer-instructions-title").filter(has_text="First rule").click()
        page.get_by_test_id("composer-instructions-body").wait_for()

        # Composer controls (instruction rows, add-context row, textarea, send button) stay contained and aligned.
        composer_box = page.get_by_test_id("composer").bounding_box()
        add_box = page.get_by_test_id("composer-add-context").bounding_box()
        textarea_box = page.get_by_label("Message to the agent").bounding_box()
        send_box = page.get_by_role("button", name="Send (Ctrl+Enter)").bounding_box()
        self.assertGreaterEqual(textarea_box["x"], composer_box["x"])
        self.assertLessEqual(textarea_box["x"] + textarea_box["width"], composer_box["x"] + composer_box["width"])
        self.assertGreaterEqual(add_box["y"], composer_box["y"])
        self.assertLessEqual(add_box["y"] + add_box["height"], textarea_box["y"] + 1)
        self.assertLessEqual(send_box["x"] + send_box["width"], composer_box["x"] + composer_box["width"])
        self.assertLessEqual(send_box["y"] + send_box["height"], composer_box["y"] + composer_box["height"])

        for label in ("Add attachment", "Preset", "Agent"):
            with self.subTest(chip=label):
                page.get_by_role("button", name=label, exact=True).click()
                menu = page.get_by_role("menu")
                menu.wait_for(state="visible")
                page.keyboard.press("Escape")
                menu.wait_for(state="detached")
