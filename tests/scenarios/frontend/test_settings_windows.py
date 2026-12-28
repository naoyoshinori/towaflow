"""The settings screen: Workspace settings and System settings are routed pages drawn by the shared shell
(logo, breadcrumb, left and right panels). Skipped, never passed, without Playwright and Chromium."""

import pytest

from tests.support.agents import add_agent
from tests.support.browser import BrowserCase
from tests.support.screens import ShellScreen

pytestmark = pytest.mark.domain_platform

SETTINGS_PAGES_ORDER = [
    "Instructions (AGENTS.md)",
    "Permissions",
    "Queues",
    "Workflows",
    "General",
    "Runtime",
    "Workspaces",
    "Container Profiles",
    "Archive",
    "Personal access tokens",
    "Security log",
]


class SettingsScreenTests(BrowserCase):
    count = 0

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_agent(cls.app, "baseline-agent", "ok")
        cls.app.patch("/workspaces/default", {"work_directory": str(cls.app.work_directory)})

    def make_workspace(self) -> str:
        SettingsScreenTests.count += 1
        name = f"swin-{SettingsScreenTests.count}"
        self.app.post(
            "/workspaces",
            {
                "name": name,
                "display_name": f"Window {SettingsScreenTests.count}",
                "work_directory": str(self.app.work_directory),
            },
        )
        return name

    def nav(self, page):
        return page.get_by_role("navigation", name="Settings sections")

    def current(self, page, expected: str | None = None) -> str:
        """The page marked current in the navigation; with `expected`, wait for it to be drawn first."""
        marked = self.nav(page).locator("a[aria-current=page]")
        if expected is not None:
            marked.filter(has_text=expected).wait_for()
        return marked.inner_text().strip()

    def test_the_menu_opens_the_workspace_settings_at_its_own_address(self):
        workspace = self.make_workspace()
        page = self.open(f"#/w/{workspace}/chat")

        self.open_settings()

        page.wait_for_url("**/#/settings/general")
        self.assertEqual(self.current(page, "General"), "General")
        self.assertEqual(
            self.nav(page).get_by_test_id("nav-section-title").all_inner_texts(),
            ["Current workspace", "App", "Data", "Security"],
        )
        pages = self.nav(page).get_by_role("listitem").all_inner_texts()
        self.assertEqual([t.strip() for t in pages], SETTINGS_PAGES_ORDER)
        self.assertEqual(page.get_by_role("button", name="Settings", exact=True).count(), 0)  # no footer here
        shell = ShellScreen(page)
        shell.breadcrumb.filter(has_text="General").wait_for()
        self.assertEqual(shell.breadcrumb_text(), "Settings / General")

    def test_a_page_is_reached_by_its_address_and_an_unknown_one_falls_back_to_the_first(self):
        workspace = self.make_workspace()
        page = self.open(f"#/w/{workspace}/settings/queues")
        self.nav(page).wait_for()
        self.assertEqual(self.current(page, "Queues"), "Queues")

        page.goto(page.url.split("#")[0] + f"#/w/{workspace}/settings/nonsense")
        page.wait_for_url("**/settings/general")
        self.assertEqual(self.current(page, "General"), "General")

        page.goto(page.url.split("#")[0] + f"#/w/{workspace}/settings/workflows")
        self.nav(page).wait_for()
        self.assertEqual(self.current(page, "Workflows"), "Workflows")

        page.goto(page.url.split("#")[0] + "#/settings/workflows")  # Workflows have no System page
        page.wait_for_url("**/settings/general")
        self.assertEqual(self.current(page, "General"), "General")

    def test_the_addresses_of_the_old_pages_are_gone(self):
        workspace = self.make_workspace()
        page = self.open("#/settings/general")
        self.nav(page).wait_for()

        for old in ("agent-defaults", "workflow-defaults", "messages", "prompts", "appearance", "advanced"):
            page.goto(page.url.split("#")[0] + f"#/w/{workspace}/settings/{old}")
            page.wait_for_url("**/settings/general")
            self.assertEqual(self.current(page, "General"), "General")
        page.goto(page.url.split("#")[0] + f"#/w/{workspace}/memory")  # not redirected into the settings any more
        page.wait_for_url(f"**/w/{workspace}/chat")

    def test_back_and_escape_return_to_the_screen_the_person_came_from(self):
        workspace = self.make_workspace()
        page = self.open(f"#/w/{workspace}/tasks")
        self.open_settings()
        page.get_by_role("link", name="Back", exact=True).click()
        page.wait_for_url(f"**/w/{workspace}/tasks")

        self.open_settings()
        page.keyboard.press("Escape")
        page.wait_for_url(f"**/w/{workspace}/tasks")

    def test_the_current_workspace_menu_switches_workspaces(self):
        first = self.make_workspace()
        second = self.make_workspace()
        page = self.open(f"#/w/{first}/tasks")

        self.switch_workspace(f"Window {SettingsScreenTests.count}")

        page.wait_for_url(f"**/w/{second}/tasks")

    def test_workspace_settings_saves_and_stays_on_the_page(self):
        workspace = self.make_workspace()
        page = self.open("#/settings/workspaces")
        self.assertEqual(page.get_by_role("columnheader", name="Display name").get_attribute("aria-sort"), "ascending")
        self.assertEqual(
            page.locator(f'tr[data-key="{workspace}"] td').first.inner_text(), f"Window {SettingsScreenTests.count}"
        )
        page.locator(f'tr[data-key="{workspace}"]').get_by_role("button", name="Edit", exact=False).click()
        page.wait_for_url(f"**/#/settings/workspaces/{workspace}")
        page.get_by_label("Display name", exact=True).fill("Renamed in the screen")
        page.get_by_role("button", name="Save").click()
        page.get_by_text("Workspace saved").wait_for()

        self.assertEqual(self.app.get(f"/workspaces/{workspace}")["display_name"], "Renamed in the screen")
        self.assertIn(f"/settings/workspaces/{workspace}", page.url)

    def test_the_permissions_page_lists_the_saved_rules_and_deletes_one(self):
        workspace = self.make_workspace()
        page = self.open(f"#/w/{workspace}/settings/permissions")
        self.nav(page).wait_for()

        table = page.get_by_role("table")
        table.wait_for()
        self.assertEqual(
            [h.split("\n")[0] for h in page.get_by_role("columnheader").all_inner_texts()],
            ["Type", "Permission", "Added", "Actions"],
        )
        self.assertEqual(page.get_by_role("columnheader", name="Added").get_attribute("aria-sort"), "descending")
        self.assertEqual(table.locator("tbody tr").count(), 8)  # the built-in tools of TowaFlow
        self.assertEqual(page.get_by_role("checkbox").count(), 0)  # no switches

        # Search filters the list via the backend endpoint.
        search = page.get_by_placeholder("Search permissions")
        search.fill("task")
        search.press("Enter")
        self.app.wait_until(lambda: table.locator("tbody tr").count() == 4, "filtered permissions")
        page.get_by_role("button", name="Clear search").click()
        self.app.wait_until(lambda: table.locator("tbody tr").count() == 8, "restored permissions")

        table.locator("tbody tr").first.get_by_role("button", name="Delete").click()
        page.get_by_role("dialog").get_by_role("button", name="Delete").click()
        page.get_by_text("Permission deleted").wait_for()

        self.assertEqual(len(self.app.get(f"/workspaces/{workspace}/permissions")["items"]), 7)
        self.assertEqual(table.locator("tbody tr").count(), 7)

    def test_an_empty_permissions_list_says_how_to_add_a_rule(self):
        workspace = self.make_workspace()
        for rule in self.app.get(f"/workspaces/{workspace}/permissions")["items"]:
            self.app.delete(f"/workspaces/{workspace}/permissions/{rule['id']}")
        page = self.open(f"#/w/{workspace}/settings/permissions")

        page.get_by_text('No saved permission rules. Choose "Allow always" on a permission card to add one.').wait_for()

    def test_long_permission_labels_wrap_instead_of_truncating(self):
        workspace = self.make_workspace()
        long_label = "Run command: /workspace/" + ("very-long-segment/" * 10) + "deploy.sh"
        page = self.open(f"#/w/{workspace}/settings/permissions")

        def serve_long_rule(route):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=(
                    '{"items":[{"id":999,"kind":"execute","tool_name":"execute","match_target":"cmd",'
                    f'"label":"{long_label}","created_by":"local","created_at":"2026-01-15T09:30:00Z"}}],'
                    '"total":1,"page":1,"page_size":50,"total_pages":1}'
                ),
            )

        page.route(f"**/api/v1/workspaces/{workspace}/permissions*", serve_long_rule)
        try:
            page = self.open(f"#/w/{workspace}/settings/permissions")
            cell = page.get_by_role("cell", name=long_label, exact=True)
            cell.wait_for(state="visible")
            self.assertEqual(cell.inner_text(), long_label)
            metrics = cell.evaluate(
                """(el) => {
                    const style = getComputedStyle(el);
                    return {
                        whiteSpace: style.whiteSpace,
                        textOverflow: style.textOverflow,
                        scrollWidth: el.scrollWidth,
                        clientWidth: el.clientWidth,
                        height: el.getBoundingClientRect().height,
                    };
                }"""
            )
            self.assertEqual(metrics["whiteSpace"], "normal")
            self.assertEqual(metrics["textOverflow"], "clip")
            self.assertLessEqual(metrics["scrollWidth"], metrics["clientWidth"] + 1)
            self.assertGreater(metrics["height"], 48)
        finally:
            page.unroute(f"**/api/v1/workspaces/{workspace}/permissions*", serve_long_rule)

    def test_the_queues_page_follows_the_queues_of_its_workspace(self):
        workspace = self.make_workspace()
        page = self.open(f"#/w/{workspace}/settings/queues")
        self.nav(page).wait_for()
        page.get_by_text("Queue", exact=True).first.wait_for()

        self.app.post(f"/workspaces/{workspace}/queues", {"name": "Added elsewhere"})

        page.get_by_text("Added elsewhere").wait_for()  # without a reload

        self.assertFalse(ShellScreen(page).right_panel.is_visible())

    def test_list_pages_have_a_right_panel_that_is_closed_until_an_item_is_chosen(self):
        workspace = self.make_workspace()
        page = self.open(f"#/w/{workspace}/chat")

        self.open_settings("Workspace settings", "Workflows")
        page.wait_for_url(f"**/#/w/{workspace}/settings/workflows")
        page.get_by_role("button", name="New", exact=True).wait_for()
        self.assertEqual(page.get_by_role("columnheader", name="Display name").get_attribute("aria-sort"), "ascending")
        empty_box = page.get_by_role("table").locator("tbody tr").first.bounding_box()
        self.assertAlmostEqual(empty_box["height"], 36, delta=1)
        self.assertFalse(ShellScreen(page).right_panel.is_visible())  # closed: no strip
        self.assertEqual(
            ShellScreen(page).breadcrumb_text(),
            f"Window {SettingsScreenTests.count} / Settings / Workflows",
        )

        self.open_settings("Workspace settings", "Queues")  # a list page too
        page.get_by_role("button", name="New", exact=True).wait_for()
        self.assertFalse(ShellScreen(page).right_panel.is_visible())
        self.assertEqual(
            ShellScreen(page).breadcrumb_text(),
            f"Window {SettingsScreenTests.count} / Settings / Queues",
        )

        self.open_settings("System settings", "General")  # a form page has no details
        page.get_by_role("button", name="Save", exact=True).wait_for()
        self.assertFalse(ShellScreen(page).right_panel.is_visible())

    def test_the_workspace_is_chosen_in_the_navigation_and_the_page_stays(self):
        first = self.make_workspace()
        second = self.make_workspace()
        page = self.open(f"#/w/{first}/settings/queues")
        self.nav(page).wait_for()

        page.get_by_role("button", name="Choose the Workspace").click()
        page.get_by_role("menuitem", name=f"Window {SettingsScreenTests.count}").click()

        page.wait_for_url(f"**/w/{second}/settings/queues")
        self.assertEqual(self.current(page, "Queues"), "Queues")

        self.open_settings("Workspace settings", "Workspaces")  # a System page has no Workspace in its address
        page.get_by_role("button", name="Choose the Workspace").click()
        page.get_by_role("menuitem", name=f"Window {SettingsScreenTests.count - 1}").click()
        page.get_by_role("button", name="Choose the Workspace").filter(
            has_text=f"Window {SettingsScreenTests.count - 1}"
        ).wait_for()
        self.assertIn("/settings/workspaces", page.url)

    def test_a_folded_left_panel_keeps_the_pages_reachable_by_their_icons(self):
        workspace = self.make_workspace()
        page = self.open(f"#/w/{workspace}/tasks")
        self.open_settings("System settings", "General")
        self.nav(page).wait_for()

        page.get_by_role("button", name="Collapse sidebar").click()
        page.get_by_role("link", name="Queues", exact=True).click()  # a click in the folded strip opens the panel first
        page.get_by_role("button", name="Collapse sidebar").wait_for()
        self.assertIn("/settings/general", page.url)

        page.get_by_role("link", name="Queues", exact=True).click()
        page.wait_for_url(f"**/w/{workspace}/settings/queues")

    def test_the_details_of_a_list_page_open_with_new_and_close_with_the_button_or_escape(self):
        workspace = self.make_workspace()
        page = self.open(f"#/w/{workspace}/settings/workflows")
        panel = ShellScreen(page).right_panel
        page.get_by_role("button", name="New", exact=True).wait_for()
        self.assertFalse(panel.is_visible())

        page.get_by_role("button", name="New", exact=True).click()
        page.wait_for_url(f"**/#/w/{workspace}/settings/workflows/new")
        form = page.get_by_test_id("workflow-form")
        form.wait_for(state="visible")
        self.assertFalse(panel.is_visible())  # no right panel; full-page form in center

        page.get_by_role("button", name="Back", exact=True).click()
        page.wait_for_url(f"**/#/w/{workspace}/settings/workflows")
        page.get_by_role("button", name="New", exact=True).wait_for()

        page.get_by_role("button", name="New", exact=True).click()
        form.wait_for(state="visible")
        form.get_by_label("Name", exact=True).fill("Half typed")
        page.keyboard.press("Escape")  # unsaved text asks first; the settings screen does not go back
        ask = page.get_by_role("dialog", name="Confirm")
        ask.wait_for()
        ask.get_by_role("button", name="Cancel").click()
        self.assertTrue(form.is_visible())
        page.keyboard.press("Escape")
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Discard", exact=True).click()
        page.wait_for_url(f"**/#/w/{workspace}/settings/workflows")
        self.assertIn(f"/w/{workspace}/settings/workflows", page.url)

    def test_archive_page_tabs_list_click_unarchive_and_delete(self):
        workspace = self.make_workspace()
        chat_keep = self.app.post(f"/workspaces/{workspace}/chats", {"title": "Archived Chat One"})["number"]
        self.app.patch(f"/workspaces/{workspace}/chats/{chat_keep}", {"archived": True})
        chat_del = self.app.post(f"/workspaces/{workspace}/chats", {"title": "Archived Chat Delete"})["number"]
        self.app.patch(f"/workspaces/{workspace}/chats/{chat_del}", {"archived": True})
        task_num = self.app.post(f"/workspaces/{workspace}/tasks", {"title": "Archived Task", "content": "x"})["number"]
        self.app.patch(f"/workspaces/{workspace}/tasks/{task_num}", {"archived": True})
        kn = self.app.post("/knowledge", {"type": "preset", "title": "Archived Preset", "content": "x"})
        self.app.patch(f"/knowledge/{kn['id']}", {"archived": True})
        nt = self.app.post("/knowledge", {"type": "note", "title": "Archived Note", "content": "x"})
        self.app.patch(f"/knowledge/{nt['id']}", {"archived": True})

        page = self.open(f"#/w/{workspace}/tasks")
        self.open_settings("System settings", "Archive")
        chat_row = page.locator("tbody tr", has_text="Archived Chat One")
        chat_row.wait_for()
        self.assertEqual(chat_row.locator("a").count(), 0)
        chat_row.get_by_text("Archived Chat One", exact=True).click()
        page.wait_for_url(f"**/#/w/{workspace}/chat/{chat_keep}")

        self.open_settings("System settings", "Archive")
        chat_row = page.locator("tbody tr", has_text="Archived Chat One")
        chat_row.wait_for()
        chat_row.get_by_role("button", name="Unarchive").click()
        page.get_by_text("Chat unarchived").wait_for()

        del_row = page.locator("tbody tr", has_text="Archived Chat Delete")
        del_row.wait_for()
        del_row.get_by_role("button", name="Delete").click()
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Delete", exact=True).click()
        page.get_by_text("Chat deleted").wait_for()
        del_row.wait_for(state="detached")

        page.get_by_role("tab", name="Tasks", exact=True).click()
        task_row = page.locator("tbody tr", has_text="Archived Task")
        task_row.wait_for()
        self.assertEqual(task_row.locator("a").count(), 0)
        task_row.get_by_text("Archived Task", exact=True).click()
        task_dialog = page.get_by_role("dialog", name="Task details")
        task_dialog.wait_for()
        task_dialog.get_by_text("This task is archived.").wait_for()
        task_dialog.get_by_role("button", name="Close", exact=True).click()
        task_dialog.wait_for(state="detached")

        page.get_by_role("tab", name="Knowledge", exact=True).click()
        kn_row = page.locator("tbody tr", has_text="Archived Preset")
        kn_row.wait_for()
        self.assertEqual(kn_row.locator("a").count(), 0)
        self.assertIn("Preset", kn_row.inner_text())
        kn_row.get_by_text("Archived Preset", exact=True).click()
        kn_dialog = page.get_by_role("dialog", name="Knowledge details")
        kn_dialog.wait_for()
        kn_dialog.get_by_text("This item is archived.").wait_for()
        kn_dialog.get_by_role("button", name="Close", exact=True).click()
        kn_dialog.wait_for(state="detached")

        page.get_by_role("tab", name="Notes", exact=True).click()
        nt_row = page.locator("tbody tr", has_text="Archived Note")
        nt_row.wait_for()
        self.assertEqual(nt_row.locator("a").count(), 0)
        nt_row.get_by_text("Archived Note", exact=True).click()
        kn_dialog = page.get_by_role("dialog", name="Knowledge details")
        kn_dialog.wait_for()
        kn_dialog.get_by_role("button", name="Close", exact=True).click()
        kn_dialog.wait_for(state="detached")

    def test_settings_sidebar_back_alignment_divider_and_workspace_picker_toggle(self):
        workspace = self.workspace()
        page = self.open(f"#/w/{workspace}/settings/instructions")
        nav = self.nav(page)
        back = nav.get_by_role("link", name="Back", exact=True)
        picker = nav.get_by_role("button", name="Choose the Workspace")
        back.wait_for()
        picker.wait_for()

        # Back label aligns vertically with the picker label while the chevron SVG shifts -4px optically.
        back_lbl_x = back.get_by_text("Back", exact=True).bounding_box()["x"]
        picker_lbl_x = picker.get_by_text(workspace.upper(), exact=True).bounding_box()["x"]
        self.assertAlmostEqual(back_lbl_x, picker_lbl_x, delta=1)
        back_svg_x = back.locator("svg").bounding_box()["x"]
        picker_svg_x = picker.locator("svg").first.bounding_box()["x"]
        self.assertAlmostEqual(picker_svg_x - back_svg_x, 4, delta=1)

        # Workspace picker opens a menu with aria-expanded state and closes on re-click.
        picker.click()
        menu = page.get_by_role("menu")
        menu.wait_for()
        self.assertEqual(picker.get_attribute("aria-expanded"), "true")

        picker.click()
        menu.wait_for(state="detached")
        self.assertEqual(picker.get_attribute("aria-expanded"), "false")


class NoWorkspaceTests(BrowserCase):
    def test_without_a_workspace_the_home_screen_leads_to_the_workspaces_page(self):
        # a new Database has one Workspace; none is left active
        self.app.patch("/workspaces/default", {"archived": True})
        self.addCleanup(self.app.patch, "/workspaces/default", {"archived": False})
        page = self.open()

        page.set_viewport_size({"width": 1440, "height": 900})
        home = page.get_by_role("region", name="Home")
        home.wait_for()
        self.assertAlmostEqual(home.bounding_box()["width"], 768, delta=2)
        page.get_by_role("button", name="Open System settings").click()

        page.wait_for_url("**/#/settings/workspaces")
        self.assertEqual(self.current(page, "Workspaces"), "Workspaces")
        self.assertEqual(
            self.nav(page).get_by_text("Current workspace").count(), 0
        )  # no Workspace: no pages of its own
        self.assertEqual(self.nav(page).get_by_role("link", name="Queues", exact=True).count(), 0)

    def nav(self, page):
        return page.get_by_role("navigation", name="Settings sections")

    def current(self, page, expected: str | None = None) -> str:
        """The page marked current in the navigation; with `expected`, wait for it to be drawn first."""
        marked = self.nav(page).locator("a[aria-current=page]")
        if expected is not None:
            marked.filter(has_text=expected).wait_for()
        return marked.inner_text().strip()
