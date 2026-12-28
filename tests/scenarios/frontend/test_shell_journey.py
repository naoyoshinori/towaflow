"""Signing in and the shell in a real browser: the launch address, a pasted token, sign-out, a revoked token, and
switching Workspace while keeping the area. Opening Settings from the menu is covered by `test_settings_windows`.

Without Playwright or Chromium this class is reported as skipped, never as passed.
"""

import pytest

from tests.support.agents import add_chat_agent
from tests.support.browser import BrowserCase
from tests.support.screens import ShellScreen, SignInScreen

pytestmark = pytest.mark.domain_platform

GRANTS = ("workspaces:create", "definitions", "knowledge", "audit", "tokens")  # a token that opens every screen
EVERYWHERE = {"*": "manage"}


class ShellJourneyTests(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_chat_agent(cls.app, "echo-agent", "echo")

    def _goto_hash(self, page, hash_route: str) -> None:
        page.goto(self.app.address.split("#")[0] + hash_route)

    def sign_in_page(self):
        """The sign-in page, reached with no session at all."""
        self.page.context.clear_cookies()
        self.page.goto(self.app.address.split("#")[0])
        SignInScreen(self.page).wait_ready()
        return self.page

    def test_the_settings_menu_presents_workspace_settings_and_sign_out_in_order(self):
        page = self.open()

        page.get_by_role("button", name="Settings", exact=True).click()

        items = page.get_by_role("menu", name="Settings").get_by_role("group").first.get_by_role("menuitem")
        self.assertEqual([t.split("\n")[0] for t in items.all_inner_texts()], ["Workspace", "Settings", "Sign out"])

    def test_the_launch_address_signs_in_and_leaves_no_token_in_the_address_bar(self):
        page = self.open(via_token=True)
        page.get_by_role("button", name="Settings", exact=True).wait_for()

        self.assertNotIn("token", page.url)
        self.assertEqual(page.get_by_label("Token").count(), 0)  # no sign-in page

    def test_a_workspace_created_through_the_api_is_offered_by_the_ui(self):
        self.app.post(
            "/workspaces",
            {"name": "seen", "display_name": "Seen Workspace", "work_directory": str(self.app.work_directory)},
        )
        page = self.open()
        page.get_by_role("button", name="Settings", exact=True).click()
        page.get_by_role("menuitem", name="Workspace", exact=True).click()
        page.get_by_role("menuitem", name="Seen Workspace").wait_for()
        page.keyboard.press("Escape")

    def test_a_pasted_token_signs_in_and_a_wrong_one_is_refused(self):
        secret = self.app.make_token("pasted", "admin", ["*"])
        page = self.sign_in_page()
        sign_in = SignInScreen(page)

        sign_in.sign_in("not-a-token")
        sign_in.error_banner.wait_for()
        self.assertTrue(sign_in.token_input.is_visible())  # still on the sign-in page
        self.assertEqual(sign_in.token_input.input_value(), "")  # the page did not keep what was typed

        sign_in.sign_in(secret)

        page.get_by_role("button", name="Settings", exact=True).wait_for()
        self.problems[:] = [p for p in self.problems if "401" not in p]  # the refusal is the 401 the browser logs

    def test_signing_out_returns_to_the_sign_in_page_and_a_reload_stays_there(self):
        page = self.open()
        sign_in = SignInScreen(page)
        self.sign_out()

        sign_in.token_input.wait_for()
        page.reload()
        sign_in.token_input.wait_for()
        self.problems[:] = [p for p in self.problems if "401" not in p]

    def test_a_revoked_token_ends_the_session_and_shows_the_sign_in_page(self):
        secret = self.app.make_token("short-lived", "admin", ["*"])
        page = self.sign_in_page()
        sign_in = SignInScreen(page)
        sign_in.sign_in(secret)
        page.get_by_role("button", name="Settings", exact=True).wait_for()

        self.app.post("/tokens/short-lived/revoke")
        page.reload()

        sign_in.token_input.wait_for()
        self.problems[:] = [p for p in self.problems if "401" not in p]

    def test_the_left_panel_is_kept_between_workspace_screens(self):
        name = self.workspace("echo-agent")
        for _ in range(20):
            self.app.post(f"/workspaces/{name}/chats", {})
        page = self.open(f"#/w/{name}/chat")
        page.set_viewport_size({"width": 1280, "height": 500})
        shell = ShellScreen(page)
        left = shell.left_panel
        body = shell.left_body
        left.get_by_role("link", name="CHAT#20").wait_for()
        for _ in range(3):
            left.get_by_role("button", name="Show more", exact=True).click()
        left.get_by_role("link", name="CHAT#1", exact=True).wait_for()
        scrolled = body.evaluate("el => { el.scrollTop = 120; return el.scrollTop; }")
        self.assertGreater(scrolled, 0)

        left.get_by_role("link", name="Tasks", exact=True).click()
        page.get_by_label("Tasks", exact=True).wait_for()
        self.assertEqual(left.get_by_role("link", name="Tasks", exact=True).get_attribute("aria-current"), "page")
        self.assertEqual(body.evaluate("el => el.scrollTop"), scrolled)

        left.get_by_role("link", name="Run History", exact=True).click()
        page.get_by_label("Run History", exact=True).wait_for()
        self.assertEqual(left.get_by_role("link", name="Run History", exact=True).get_attribute("aria-current"), "page")
        self.assertEqual(body.evaluate("el => el.scrollTop"), scrolled)

    def test_switching_workspace_keeps_the_area(self):
        first, second = self.workspace(), self.workspace()
        page = self.open(f"#/w/{first}/chat")
        for area, text in (("chat", "chat"), ("tasks", "tasks"), ("history", "history")):
            self._goto_hash(page, f"#/w/{first}/{area}")
            self.switch_workspace(second.upper())

            page.wait_for_url(f"**/#/w/{second}/{area}")
            self.assertIn(f"/w/{second}/{text}", page.url)
            self.switch_workspace(first.upper())
            page.wait_for_url(f"**/#/w/{first}/{area}")

    def test_a_queue_screen_falls_back_to_chat_when_the_workspace_changes(self):
        first, second = self.workspace(), self.workspace()
        page = self.open(f"#/w/{first}/queue/1")

        self.switch_workspace(second.upper())

        page.wait_for_url(f"**/#/w/{second}/chat")

    def test_the_new_chat_link_opens_the_new_chat_screen_and_makes_no_chat(self):
        name = self.workspace("echo-agent")
        page = self.open(f"#/w/{name}/tasks")

        page.get_by_role("link", name="New Chat").click()

        page.get_by_label("Message to the agent").wait_for()
        self.assertEqual(
            self.app.get(f"/workspaces/{name}/chats")["items"], []
        )  # a Chat exists only once a message is sent

    def test_chat_and_queue_rows_show_their_menu_alike_and_settings_pages_are_the_same_rows(self):
        name = self.workspace("echo-agent")
        self.app.post(f"/workspaces/{name}/chats", {})
        page = self.open(f"#/w/{name}/tasks")
        shell = ShellScreen(page)
        chat = shell.nav_items.filter(has_text="CHAT#1")
        queue = shell.nav_items.filter(has_text="Queue")
        chat.wait_for()
        queue.wait_for()

        def more(row):
            return row.get_by_role("button", name="More actions")

        opacity = "e => getComputedStyle(e).opacity"

        self.assertEqual(more(chat).evaluate(opacity), "0")  # only faded: it stays in the accessibility tree
        self.assertEqual(more(queue).evaluate(opacity), "0")
        chat.hover()
        self.app.wait_until(lambda: more(chat).evaluate(opacity) == "1", "the chat menu button")
        more(chat).click()
        page.get_by_role("menu").wait_for(state="visible")
        page.keyboard.press("Escape")
        queue.hover()
        self.app.wait_until(lambda: more(queue).evaluate(opacity) == "1", "the queue menu button")
        self.assertEqual(more(chat).bounding_box()["width"], more(queue).bounding_box()["width"])
        self.assertEqual(chat.bounding_box()["height"], queue.bounding_box()["height"])  # one row height

        row_height = chat.bounding_box()["height"]
        self._goto_hash(page, "#/settings/general")
        settings_row = page.get_by_role("navigation", name="Settings sections").get_by_role("listitem").first
        settings_row.wait_for()
        self.assertAlmostEqual(settings_row.bounding_box()["height"], row_height, delta=1)

    def test_pinned_chats_are_listed_apart_and_a_section_folds_by_its_label(self):
        name = self.workspace("echo-agent")
        kept = self.app.post(f"/workspaces/{name}/chats", {})["number"]
        self.app.post(f"/workspaces/{name}/chats", {})
        self.app.patch(f"/workspaces/{name}/chats/{kept}", {"pinned": True})
        page = self.open(f"#/w/{name}/tasks")
        shell = ShellScreen(page)

        pinned = page.get_by_role("button", name="Pinned", exact=True)
        pinned.wait_for()
        chats = page.get_by_role("button", name="Recent", exact=True)
        in_pinned = shell.nav_group("Pinned")
        in_chats = shell.nav_group("Recent")
        pinned_rows = in_pinned.get_by_role("listitem").filter(has=page.get_by_role("button", name="More actions"))
        chat_rows = in_chats.get_by_role("listitem").filter(has=page.get_by_role("button", name="More actions"))
        self.assertEqual(pinned_rows.count(), 1)
        self.assertEqual(chat_rows.count(), 1)  # a pinned Chat is not listed twice

        chats.click()  # clicking the label folds the section
        chat_rows.wait_for(state="hidden")
        self.assertEqual(chats.get_attribute("aria-expanded"), "false")
        page.reload()
        chats.wait_for()
        self.assertFalse(chat_rows.is_visible())  # and it stays folded

    def drag_left_edge(self, page, to_x):
        box = ShellScreen(page).left_grip.bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, 300)
        page.mouse.down()
        page.mouse.move(to_x, 300, steps=10)
        page.mouse.up()

    def test_the_left_panel_is_20rem_wide_and_dragging_it_under_10rem_folds_it(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/tasks")
        panel = ShellScreen(page).left_panel
        panel.wait_for()
        self.assertAlmostEqual(panel.bounding_box()["width"], 320, delta=1)

        self.drag_left_edge(page, 100)  # narrower than 10rem

        page.get_by_role("button", name="Expand sidebar").wait_for()
        self.assertAlmostEqual(panel.bounding_box()["width"], 64, delta=1)
        page.get_by_role("button", name="Expand sidebar").click()
        page.get_by_role("button", name="Collapse sidebar").wait_for()
        self.assertGreaterEqual(panel.bounding_box()["width"], 160)
        page.reload()
        page.get_by_role("button", name="Collapse sidebar").wait_for()
        self.assertGreaterEqual(panel.bounding_box()["width"], 160)

    def test_the_left_panel_width_stays_between_10rem_and_30rem(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/tasks")
        panel = ShellScreen(page).left_panel
        panel.wait_for()

        self.drag_left_edge(page, 900)
        self.assertAlmostEqual(panel.bounding_box()["width"], 480, delta=1)
        self.drag_left_edge(page, 200)
        self.assertAlmostEqual(panel.bounding_box()["width"], 200, delta=2)

    def test_a_click_in_the_folded_left_panel_opens_it_instead_of_following_the_link(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/tasks")
        page.get_by_role("button", name="Collapse sidebar").click()
        page.get_by_role("button", name="Expand sidebar").wait_for()

        page.get_by_role("link", name="Run History", exact=True).click()

        page.get_by_role("button", name="Collapse sidebar").wait_for()
        self.assertIn("/tasks", page.url)  # the click only opened the panel
        self.assertGreaterEqual(ShellScreen(page).left_panel.bounding_box()["width"], 160)

    def test_section_heads_are_never_selected_and_the_caret_sits_beside_the_text(self):
        name = self.workspace()
        self.app.post(f"/workspaces/{name}/chats", {})
        page = self.open(f"#/w/{name}/tasks")
        shell = ShellScreen(page)
        chats = page.get_by_role("button", name="Recent", exact=True)
        chats.wait_for()
        chats.click()
        chats.click()
        page.mouse.move(0, 0)
        heads = shell.nav_groups.locator("button[aria-expanded]").all()
        self.assertGreater(len(heads), 0)
        for head in heads:
            self.assertIsNone(head.get_attribute("aria-current"))
        text_end = chats.get_by_test_id("nav-label").evaluate(
            "e => { const r = document.createRange(); r.selectNodeContents(e); return r.getBoundingClientRect().right }"
        )
        caret = chats.get_by_test_id("fold-arrow").bounding_box()
        self.assertLess(caret["x"] - text_end, 12)  # right beside the text, not at the end of the row

    def test_the_icons_and_labels_of_the_left_rows_line_up(self):
        name = self.workspace()
        self.app.post(f"/workspaces/{name}/chats", {})
        page = self.open(f"#/w/{name}/tasks")
        page.get_by_role("button", name="Recent", exact=True).wait_for()
        wanted = (
            ("link", "Knowledge"),
            ("link", "Notes"),
            ("link", "New Chat"),
            ("link", "Tasks"),
            ("button", "Queues"),
            ("link", "Run History"),
            ("button", "Pinned"),
            ("button", "Recent"),
        )
        rows = [ShellScreen(page).left_panel.get_by_role(role, name=text, exact=True) for role, text in wanted]
        xs = set()
        for row in rows:
            if not row.count():
                continue
            icon = row.locator("svg").first.bounding_box()
            label = row.get_by_test_id("nav-label").first.bounding_box()
            xs.add((round(icon["x"]), round(label["x"])))
        self.assertEqual(len(xs), 1, xs)  # one icon column and one label column

    def test_the_more_button_of_a_chat_shows_on_hover_and_on_the_open_one_only(self):
        name = self.workspace()
        first = self.app.post(f"/workspaces/{name}/chats", {})["number"]
        self.app.post(f"/workspaces/{name}/chats", {})
        page = self.open(f"#/w/{name}/chat/{first}")
        shell = ShellScreen(page)
        recent = shell.nav_group("Recent")
        rows = recent.get_by_role("listitem").filter(has=page.get_by_role("button", name="More actions"))
        rows.nth(1).wait_for()
        page.mouse.move(700, 600)
        open_row = rows.filter(has=page.locator('[aria-current="page"]'))
        open_more = open_row.get_by_role("button", name="More actions")
        self.assertEqual(float(open_more.evaluate("e => getComputedStyle(e).opacity")), 1.0)
        other = rows.filter(has_not=page.locator('[aria-current="page"]')).first
        other_more = other.get_by_role("button", name="More actions")
        self.app.wait_until(
            lambda: other_more.evaluate("e => getComputedStyle(e).opacity") == "0",
            "other row more button hidden",
        )
        other.hover()
        self.assertEqual(float(other_more.evaluate("e => getComputedStyle(e).opacity")), 1.0)
        other_more.click()
        page.get_by_role("menu").wait_for(state="visible")
        page.keyboard.press("Escape")

    def test_the_left_panel_is_folded_and_stays_folded_after_a_reload(self):
        name = self.workspace()
        page = self.open(f"#/w/{name}/tasks")
        fold = page.get_by_role("button", name="Collapse sidebar")
        self.assertEqual(fold.get_attribute("aria-expanded"), "true")

        fold.click()
        page.get_by_role("button", name="Expand sidebar").wait_for()
        page.reload()

        expand = page.get_by_role("button", name="Expand sidebar")
        expand.wait_for()
        self.assertEqual(expand.get_attribute("aria-expanded"), "false")
        self.assertAlmostEqual(ShellScreen(page).left_panel.bounding_box()["width"], 64, delta=1)

    def test_the_chat_right_panel_starts_closed_and_is_folded_by_one_button_at_its_right_end(self):
        name = self.workspace()
        number = self.app.post(f"/workspaces/{name}/chats", {})["number"]
        page = self.open(f"#/w/{name}/chat/{number}")
        shell_ui = ShellScreen(page)
        header = shell_ui.center_header
        bell = header.get_by_role("button", name="Notifications")
        expand = header.get_by_role("button", name="Expand details")
        expand.wait_for()
        self.assertGreater(expand.bounding_box()["x"], bell.bounding_box()["x"])  # beside the bell, at the right end
        self.assertFalse(shell_ui.right_panel.is_visible())  # closed: no rail is left
        center = shell_ui.center_panel
        shell = shell_ui.root.bounding_box()
        self.assertAlmostEqual(
            center.bounding_box()["x"] + center.bounding_box()["width"], shell["x"] + shell["width"], delta=1
        )

        expand.click()

        panel = shell_ui.right_panel
        panel.wait_for(state="visible")
        self.assertEqual(header.get_by_role("button", name="Collapse details").count(), 0)  # one button, not two
        fold = shell_ui.right_header.get_by_role("button", name="Collapse details")
        buttons = shell_ui.right_header.get_by_role("button")
        self.assertEqual(buttons.last.get_attribute("aria-label"), "Collapse details")  # at the right end of its header
        self.assertAlmostEqual(panel.bounding_box()["width"], min(832, page.viewport_size["width"] * 0.5), delta=2)

        fold.click()

        header.get_by_role("button", name="Expand details").wait_for()
        self.assertFalse(panel.is_visible())
        header.get_by_role("button", name="Expand details").click()
        panel.wait_for(state="visible")
        page.reload()
        header.get_by_role(
            "button", name="Expand details"
        ).wait_for()  # a reload closes it: the state is not remembered

    def test_the_chat_right_panel_stays_open_between_chats_and_is_closed_again_after_another_screen(self):
        name = self.workspace()
        first = self.app.post(f"/workspaces/{name}/chats", {"title": "First chat"})["number"]
        second = self.app.post(f"/workspaces/{name}/chats", {"title": "Second chat"})["number"]
        page = self.open(f"#/w/{name}/chat/{first}")
        page.get_by_role("button", name="Expand details").click()
        panel = ShellScreen(page).right_panel
        panel.wait_for(state="visible")

        with page.expect_response(
            lambda resp: resp.request.method == "GET" and resp.url.endswith(f"/chats/{second}") and resp.ok,
            timeout=5_000,
        ):
            self._goto_hash(page, f"#/w/{name}/chat/{second}")
        page.wait_for_url(f"**/#/w/{name}/chat/{second}", timeout=5_000)
        page.get_by_title("Edit title").filter(has_text="Second chat").wait_for(state="visible", timeout=5_000)
        self.assertTrue(panel.is_visible())  # a Chat to another Chat keeps it

        self._goto_hash(page, f"#/w/{name}/tasks")
        page.get_by_role("heading", level=1, name="Tasks", exact=True).wait_for(state="attached")
        self._goto_hash(page, f"#/w/{name}/chat/{first}")
        page.get_by_role("button", name="Expand details").wait_for()  # back from another screen: closed
        self.assertFalse(panel.is_visible())

    def test_a_right_panel_is_a_drawer_over_the_center_panel_in_one_header_row_at_every_wide_width(self):
        name = self.workspace()
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Beside"})
        for width in (1680, 1920):
            page = self.open(f"#/w/{name}/tasks")
            page.set_viewport_size({"width": width, "height": 800})
            self._goto_hash(page, f"#/w/{name}/tasks/{task['number']}")
            panel = page.get_by_role("complementary", name="Details")
            panel.wait_for(state="visible")
            center = ShellScreen(page).center_panel.bounding_box()
            right = panel.bounding_box()
            self.assertAlmostEqual(center["x"] + center["width"], right["x"], delta=1)
            self.assertAlmostEqual(right["x"] + right["width"], width, delta=1)
            self.assertAlmostEqual(right["y"], center["y"], delta=1)
            self.assertAlmostEqual(right["width"], min(832, width * 0.5), delta=2)

    def test_dragging_the_edge_of_a_right_panel_resizes_it_and_past_its_minimum_closes_it(self):
        name = self.workspace()
        number = self.app.post(f"/workspaces/{name}/chats", {})["number"]
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Drag"})
        page = self.open(f"#/w/{name}/tasks")
        shell = ShellScreen(page)
        page.set_viewport_size({"width": 1680, "height": 800})
        self._goto_hash(page, f"#/w/{name}/tasks/{task['number']}")
        panel = page.get_by_role("complementary", name="Details")
        panel.wait_for(state="visible")

        start = panel.bounding_box()["width"]
        self.drag_edge(page, panel.get_by_role("separator"), lambda box: box["x"] + 120)  # narrower, above 18rem
        self.assertAlmostEqual(panel.bounding_box()["width"], start - 120, delta=4)
        center = shell.center_panel.bounding_box()
        self.drag_edge(page, panel.get_by_role("separator"), lambda _: center["x"] + 8)
        self.assertAlmostEqual(panel.bounding_box()["width"], page.viewport_size["width"] * 0.5, delta=2)
        self.drag_edge(
            page,
            panel.get_by_role("separator"),
            lambda _: panel.bounding_box()["x"] + panel.bounding_box()["width"] - 20,
        )  # past the minimum

        panel.wait_for(state="hidden")  # the same as the close button
        self._goto_hash(page, f"#/w/{name}/tasks/{task['number']}")
        panel.wait_for(state="visible")
        self.assertGreaterEqual(panel.bounding_box()["width"], 480)  # the kept width fitted, not the dragged-past width
        page.reload()
        panel.wait_for(state="visible")
        self.assertGreaterEqual(panel.bounding_box()["width"], 480)
        self._goto_hash(page, f"#/w/{name}/tasks")
        panel.wait_for(state="hidden")

        self._goto_hash(page, f"#/w/{name}/chat/{number}")
        page.get_by_role("button", name="Expand details").click()
        chat_panel = shell.right_panel
        chat_panel.wait_for(state="visible")
        self.drag_edge(
            page,
            shell.right_grip,
            lambda _: chat_panel.bounding_box()["x"] + chat_panel.bounding_box()["width"] - 20,
        )
        page.get_by_role("button", name="Expand details").wait_for()  # a Chat panel folds
        page.get_by_role("button", name="Expand details").click()
        chat_panel.wait_for(state="visible")
        self.assertGreaterEqual(chat_panel.bounding_box()["width"], 288)
        page.reload()
        page.get_by_role("button", name="Expand details").click()
        chat_panel.wait_for(state="visible")
        self.assertGreaterEqual(chat_panel.bounding_box()["width"], 288)

    def drag_edge(self, page, grip, target_x):
        box = grip.bounding_box()
        x = target_x(box)
        page.mouse.move(box["x"] + box["width"] / 2, 300)
        page.mouse.down()
        page.mouse.move(x, 300, steps=10)
        page.mouse.up()

    def test_the_agents_button_opens_a_menu_to_its_screens(self):
        name = self.workspace("echo-agent")
        page = self.open(f"#/w/{name}/tasks")
        shell = ShellScreen(page)
        button = shell.left_panel.get_by_role("button", name="Agents", exact=True)
        button.click()
        self.assertEqual(button.get_attribute("aria-expanded"), "true")
        menu = page.get_by_role("menu", name="Agents")
        menu_items = menu.get_by_role("menuitem")
        self.assertEqual(menu_items.all_inner_texts(), ["Agent Tools", "Presets", "New Agent Tool", "New Preset"])
        self.assertEqual(menu_items.count(), 4)
        for idx in range(4):
            self.assertTrue((menu_items.nth(idx).get_attribute("href") or "").startswith("#/"))
        self.assertEqual(
            menu.get_by_role("menuitem", name="Agent Tools", exact=True).get_attribute("href"),
            "#/agents/tools",
        )
        box, menu_box = button.bounding_box(), menu.bounding_box()
        # The menu overlaps the right `>` arrow slightly to anchor visually to the sidebar edge.
        self.assertLess(menu_box["x"], box["x"] + box["width"])
        self.assertGreater(menu_box["x"], box["x"] + box["width"] - 16)

        page.get_by_role("menuitem", name="Agent Tools", exact=True).click()
        page.wait_for_url("**#/agents/tools")
        self.app.wait_until(lambda: button.get_attribute("aria-current") == "page", "Agents to be the current screen")
        button.click()
        self.assertEqual(
            page.get_by_role("menuitem", name="Agent Tools", exact=True).get_attribute("aria-current"),
            "true",
        )
        page.get_by_role("menuitem", name="New Preset", exact=True).click()
        page.wait_for_url("**#/agents/presets/new")

        # Fold headers remain buttons (not links), and Settings menu's Settings item carries an `#/` href link.
        recent_btn = shell.left_panel.get_by_role("button", name="Recent", exact=True)
        self.assertIsNone(recent_btn.get_attribute("href"))
        shell.left_panel.get_by_role("button", name="Settings", exact=True).click()
        settings_item = page.get_by_role("menu", name="Settings").get_by_role("menuitem", name="Settings", exact=True)
        self.assertTrue((settings_item.get_attribute("href") or "").startswith("#/"))
        page.keyboard.press("Escape")

    def test_left_panel_section_spacing_and_chat_list_show_more_and_show_all(self):
        name = self.workspace("echo-agent")
        pinned_num = self.app.post(f"/workspaces/{name}/chats", {"title": "Pinned topic"})["number"]
        self.app.patch(f"/workspaces/{name}/chats/{pinned_num}", {"pinned": True})
        for idx in range(22):
            self.app.post(f"/workspaces/{name}/chats", {"title": f"Topic {idx + 1}"})
        page = self.open(f"#/w/{name}/tasks")
        shell = ShellScreen(page)
        left = shell.left_panel
        left.get_by_role("button", name="Pinned", exact=True).wait_for()

        # Verify 16px above Knowledge (from header bottom) and 16px between visible sections
        head_box = shell.left_header.bounding_box()
        head_bottom = head_box["y"] + head_box["height"]
        knowledge_top = left.get_by_role("link", name="Knowledge", exact=True).bounding_box()["y"]
        self.assertAlmostEqual(knowledge_top - head_bottom, 16, delta=2)

        agents_box = left.get_by_role("button", name="Agents", exact=True).bounding_box()
        new_chat_box = left.get_by_role("link", name="New Chat", exact=True).bounding_box()
        self.assertAlmostEqual(new_chat_box["y"] - (agents_box["y"] + agents_box["height"]), 16, delta=2)

        history_box = left.get_by_role("link", name="Run History", exact=True).bounding_box()
        pinned_box = left.get_by_role("button", name="Pinned", exact=True).bounding_box()
        self.assertAlmostEqual(pinned_box["y"] - (history_box["y"] + history_box["height"]), 16, delta=2)

        pinned_group = shell.nav_group("Pinned")
        pinned_item = (
            pinned_group.get_by_role("listitem").filter(has=page.get_by_role("button", name="More actions")).first
        )
        pinned_item.wait_for(state="visible")
        pinned_item_box = pinned_item.bounding_box()
        chats_box = left.get_by_role("button", name="Recent", exact=True).bounding_box()
        self.assertGreaterEqual(chats_box["y"] - (pinned_item_box["y"] + pinned_item_box["height"]), 4)

        # Chats shows 5 initially, +5 per Show more up to 20, then Show all opens center list
        in_chats = shell.nav_group("Recent")
        chat_rows = in_chats.get_by_role("listitem").filter(has=page.get_by_role("button", name="More actions"))
        self.assertEqual(chat_rows.count(), 5)
        for expected in (10, 15, 20):
            in_chats.get_by_role("button", name="Show more", exact=True).click()
            self.assertEqual(chat_rows.count(), expected)
        self.assertEqual(in_chats.get_by_role("button", name="Show more", exact=True).count(), 0)

        in_chats.get_by_role("link", name="Show all", exact=True).click()
        page.wait_for_url(f"**/#/w/{name}/chats")
        page.get_by_label("Search chats").wait_for(state="visible")
        chats_table = shell.view.get_by_role("table")
        chats_table.wait_for(state="visible")
        headers = chats_table.get_by_role("columnheader").all_inner_texts()
        self.assertEqual([h.strip() for h in headers], ["Title", "Updated", "Actions"])
        self.assertEqual(shell.view.get_by_role("button", name="Filter").count(), 0)
        search = page.get_by_label("Search chats")
        search.fill("Topic 22")
        search.press("Enter")
        body_rows = chats_table.locator("tbody").get_by_role("row")
        self.app.wait_until(lambda: body_rows.count() == 1, "filtered chats table row")
        self.assertIn("Topic 22", body_rows.first.inner_text())

    def test_chats_list_shows_text_rows_unified_menu_and_inline_rename(self):
        name = self.workspace("echo-agent")
        chat_num = self.app.post(f"/workspaces/{name}/chats", {"title": "Alpha discussion"})["number"]
        other_num = self.app.post(f"/workspaces/{name}/chats", {"title": "Beta notes"})["number"]
        page = self.open(f"#/w/{name}/chats")
        shell = ShellScreen(page)
        chats_table = shell.view.get_by_role("table", name="Chats list")
        chats_table.wait_for(state="visible")

        # Title cells are plain text (no <a> links inside the table).
        self.assertEqual(chats_table.get_by_role("link").count(), 0)
        more_btn = page.get_by_role("button", name=f"More actions for CHAT#{chat_num}")
        row = chats_table.get_by_role("row").filter(has=more_btn)
        row.wait_for(state="visible")
        self.assertIn("Alpha discussion", row.inner_text())

        # Action menu matches the left panel: Pin, Rename, Archive, Delete.
        more = row.get_by_role("button", name=f"More actions for CHAT#{chat_num}")
        more.click()
        menu = page.get_by_role("menu")
        self.assertEqual(
            [t.strip() for t in menu.get_by_role("menuitem").all_inner_texts()],
            ["Pin", "Rename", "Archive", "Delete"],
        )

        # Pin updates both the left panel Pinned section and the row menu label.
        menu.get_by_role("menuitem", name="Pin", exact=True).click()
        shell.nav_group("Pinned").get_by_role("link", name="Alpha discussion", exact=True).wait_for()
        more.click()
        self.assertEqual(
            [t.strip() for t in page.get_by_role("menu").get_by_role("menuitem").all_inner_texts()],
            ["Unpin", "Rename", "Archive", "Delete"],
        )

        # Inline Rename keeps the Actions menu visible, keeps row height unchanged,
        # has no focus ring, and supports Escape and Enter.
        row_height_before = row.bounding_box()["height"]
        page.get_by_role("menuitem", name="Rename", exact=True).click()
        textbox = row.get_by_role("textbox", name="Chat title")
        textbox.wait_for(state="visible")
        self.assertTrue(more.is_visible())
        self.assertAlmostEqual(row.bounding_box()["height"], row_height_before, delta=0.5)
        style = textbox.evaluate(
            "el => ({ outline: getComputedStyle(el).outlineStyle, shadow: getComputedStyle(el).boxShadow })"
        )
        self.assertEqual(style["outline"], "none")
        self.assertEqual(style["shadow"], "none")
        textbox.fill("Discarded title")
        textbox.press("Escape")
        textbox.wait_for(state="detached")
        self.assertIn("Alpha discussion", row.inner_text())

        more.click()
        page.get_by_role("menuitem", name="Rename", exact=True).click()
        textbox = row.get_by_role("textbox", name="Chat title")
        textbox.wait_for(state="visible")
        textbox.fill("Alpha renamed")
        textbox.press("Enter")
        textbox.wait_for(state="detached")
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{name}/chats/{chat_num}")["title"] == "Alpha renamed",
            "chat title saved",
        )
        shell.nav_group("Pinned").get_by_role("link", name="Alpha renamed", exact=True).wait_for()

        # Clicking the row navigates to the Chat screen.
        chats_table.get_by_role("row").filter(has_text="Beta notes").click()
        page.wait_for_url(f"**/#/w/{name}/chat/{other_num}")

    def test_left_panel_chat_menu_supports_inline_rename_and_hides_actions_while_editing(self):
        name = self.workspace("echo-agent")
        chat_num = self.app.post(f"/workspaces/{name}/chats", {"title": "Sidebar topic"})["number"]
        page = self.open(f"#/w/{name}/chat/{chat_num}")
        shell = ShellScreen(page)
        in_recent = shell.nav_group("Recent")
        more_btn = page.get_by_role("button", name=f"More actions for CHAT#{chat_num}")
        item = in_recent.get_by_role("listitem").filter(has=more_btn)
        more = item.get_by_role("button", name=f"More actions for CHAT#{chat_num}")
        item.wait_for(state="visible")

        more.click()
        menu = page.get_by_role("menu")
        self.assertEqual(
            [t.strip() for t in menu.get_by_role("menuitem").all_inner_texts()],
            ["Pin", "Rename", "Archive", "Delete"],
        )

        # Rename hides the left-panel more button while editing, keeps row height unchanged, and Escape restores it.
        item_height_before = item.bounding_box()["height"]
        menu.get_by_role("menuitem", name="Rename", exact=True).click()
        textbox = in_recent.get_by_role("textbox", name="Chat title")
        textbox.wait_for(state="visible")
        self.assertFalse(more.is_visible())
        editing_item = in_recent.get_by_role("listitem").filter(has=page.get_by_role("textbox", name="Chat title"))
        self.assertAlmostEqual(editing_item.bounding_box()["height"], item_height_before, delta=0.5)
        textbox.fill("Cancelled sidebar title")
        textbox.press("Escape")
        textbox.wait_for(state="detached")
        item.get_by_role("link", name="Sidebar topic", exact=True).wait_for()

        # Enter saves the new title and updates both the left panel and the open Chat heading.
        more.click()
        page.get_by_role("menuitem", name="Rename", exact=True).click()
        textbox = in_recent.get_by_role("textbox", name="Chat title")
        textbox.wait_for(state="visible")
        textbox.fill("Renamed from sidebar")
        textbox.press("Enter")
        textbox.wait_for(state="detached")
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{name}/chats/{chat_num}")["title"] == "Renamed from sidebar",
            "sidebar rename persisted",
        )
        in_recent.get_by_role("link", name="Renamed from sidebar", exact=True).wait_for()
        self.app.wait_until(lambda: "Renamed from sidebar" in shell.breadcrumb_text(), "breadcrumb updated")

    def test_left_panel_keyboard_focus_frames_whole_row_and_more_button_inset(self):
        name = self.workspace("echo-agent")
        chat_num = self.app.post(f"/workspaces/{name}/chats", {"title": "Focus check chat"})["number"]
        page = self.open(f"#/w/{name}/history")
        shell = ShellScreen(page)

        def focus_outline(locator):
            return locator.evaluate(
                "el => ({ style: getComputedStyle(el).outlineStyle, offset: getComputedStyle(el).outlineOffset })"
            )

        # Top-level nav row uses a 2px inset focus outline on keyboard focus.
        history_link = page.locator("nav").get_by_role("link", name="Run History", exact=True)
        history_link.click()
        page.keyboard.press("F2")
        self.assertEqual(focus_outline(history_link), {"style": "solid", "offset": "-2px"})

        # Child item row frames the outer .nav-row instead of drawing an outline on the inner .nav-row-link.
        in_recent = shell.nav_group("Recent")
        more_btn = page.get_by_role("button", name=f"More actions for CHAT#{chat_num}")
        item = in_recent.get_by_role("listitem").filter(has=more_btn)
        chat_link = item.get_by_role("link", name="Focus check chat", exact=True)
        chat_link.click()
        page.wait_for_url(f"**/#/w/{name}/chat/{chat_num}")
        page.keyboard.press("F2")
        self.assertEqual(focus_outline(chat_link)["style"], "none")
        self.assertEqual(focus_outline(item), {"style": "solid", "offset": "-2px"})

        # Tabbing to the trailing more button moves the inset outline onto the button itself.
        page.keyboard.press("Tab")
        self.assertEqual(focus_outline(item)["style"], "none")
        self.assertEqual(focus_outline(more_btn), {"style": "solid", "offset": "-2px"})

    def test_left_panel_queue_menu_supports_inline_rename_and_keeps_row_height(self):
        name = self.workspace("echo-agent")
        page = self.open(f"#/w/{name}/queue/1")
        shell = ShellScreen(page)
        shell.breadcrumb.filter(has_text="Queue").wait_for()
        in_queues = shell.nav_group("Queues")
        more_btn = page.get_by_role("button", name="More actions for Queue")
        item = in_queues.get_by_role("listitem").filter(has=more_btn)
        more = item.get_by_role("button", name="More actions for Queue")
        item.wait_for(state="visible")
        box_before: list[dict | None] = [None]

        def _capture_box(locator) -> bool:
            box = locator.bounding_box()
            if box is not None:
                box_before[0] = box
                return True
            return False

        self.app.wait_until(lambda: _capture_box(item), "left-panel queue row bounding box")
        assert box_before[0] is not None
        item_height_before = box_before[0]["height"]

        more.click()
        menu = page.get_by_role("menu")
        self.assertEqual(
            [t.strip() for t in menu.get_by_role("menuitem").all_inner_texts()],
            ["Rename", "Delete"],
        )

        # Rename hides the left-panel more button, keeps row height unchanged, and Escape restores it.
        menu.get_by_role("menuitem", name="Rename", exact=True).click()
        textbox = in_queues.get_by_role("textbox", name="Queue name")
        textbox.wait_for(state="visible")
        self.assertFalse(more.is_visible())
        editing_item = in_queues.get_by_role("listitem").filter(has=page.get_by_role("textbox", name="Queue name"))
        box_before[0] = None
        self.app.wait_until(lambda: _capture_box(editing_item), "editing queue row bounding box")
        assert box_before[0] is not None
        self.assertAlmostEqual(box_before[0]["height"], item_height_before, delta=0.5)
        textbox.fill("Cancelled queue name")
        textbox.press("Escape")
        textbox.wait_for(state="detached")
        item.get_by_role("link", name="Queue", exact=True).wait_for()

        # Enter saves the new queue name and updates both the left panel and the open Queue breadcrumb.
        more.click()
        page.get_by_role("menuitem", name="Rename", exact=True).click()
        textbox = in_queues.get_by_role("textbox", name="Queue name")
        textbox.wait_for(state="visible")
        textbox.fill("Primary queue")
        textbox.press("Enter")
        textbox.wait_for(state="detached")
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{name}/queues")["items"][0]["name"] == "Primary queue",
            "queue rename persisted",
        )
        in_queues.get_by_role("link", name="Primary queue", exact=True).wait_for()
        self.app.wait_until(lambda: "Primary queue" in shell.breadcrumb_text(), "queue breadcrumb updated")
