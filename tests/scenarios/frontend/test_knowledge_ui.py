"""The Knowledge screen in a real browser (docs/knowledge.md). Skipped, never passed, without Playwright and
Chromium. Each scenario narrows the list with a type tab or a search so the shared Daemon's other items do not
disturb it."""

import pytest

from tests.support.agents import add_chat_agent
from tests.support.browser import BrowserCase, chip
from tests.support.screens import KnowledgeModalScreen, KnowledgeScreen

pytestmark = pytest.mark.domain_catalog


class KnowledgeScreenTests(BrowserCase):
    background_automation = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.app.patch("/workspaces/default", {"work_directory": str(cls.app.work_directory)})
        agent = add_chat_agent(cls.app, "kn-default", "echo")
        chat_preset = next((p for p in cls.app.get("/agent-presets")["items"] if p["name"] == "Chat"), None)
        if chat_preset is not None:
            cls.app.patch(f"/agent-presets/{chat_preset['id']}", {"agent_tool_name": agent, "agent_config_name": None})

    def make(self, type_: str, title: str, content: str = "") -> dict:
        return self.app.post("/knowledge", {"type": type_, "title": title, "content": content})

    def test_the_screen_has_type_tabs_and_searches_the_active_tab(self):
        tag = "Every type"
        for kind in ("task", "instruction", "preset", "note"):
            self.make(kind, f"{tag} {kind}")
        page = self.open("#/knowledge")
        screen = KnowledgeScreen(page)

        screen.tablist.wait_for(state="visible")
        self.assertEqual(screen.tabs.all_inner_texts(), ["Instruction", "Task template", "Preset"])
        self.assertEqual(screen.view.get_by_role("group", name="Type").count(), 0)
        self.assertEqual(screen.tab("Instruction").get_attribute("aria-selected"), "true")
        self.assertLess(
            screen.search_input.bounding_box()["y"],
            screen.tablist.bounding_box()["y"],
        )

        box = screen.search_input
        box.fill(tag)
        box.press("Enter")
        self.app.wait_until(lambda: screen.cards.count() == 1, "instruction search narrows to one card")
        self.assertEqual(screen.titles(), [f"{tag} instruction"])

        screen.tab("Preset").click()
        self.app.wait_until(lambda: screen.titles() == [f"{tag} preset"], "preset tab shows matching item")
        self.assertEqual(screen.titles(), [f"{tag} preset"])

        screen.tab("Task template").click()
        self.app.wait_until(lambda: screen.titles() == [f"{tag} task"], "task template tab shows matching item")
        self.assertEqual(screen.titles(), [f"{tag} task"])

        self.assertEqual(page.get_by_role("link", name="Knowledge").first.get_attribute("href"), "#/knowledge")
        self.assertEqual(page.get_by_role("link", name="Notes").first.get_attribute("href"), "#/knowledge?type=note")

        page.get_by_role("link", name="Notes").first.click()
        self.app.wait_until(lambda: screen.tablist.count() == 0, "notes view hides type tabs")
        notes_box = screen.search_input
        notes_box.fill(tag)
        notes_box.press("Enter")
        self.app.wait_until(lambda: screen.cards.count() == 1, "notes search narrows to one card")
        self.assertEqual(screen.titles(), [f"{tag} note"])

    def test_a_card_shows_the_title_and_the_start_of_the_body_and_no_time(self):
        title = "Card shows start"
        self.make("note", title, "# Heading\n\nSome **bold** text with a [link](http://x.test)")
        page = self.open("#/knowledge?type=note")
        screen = KnowledgeScreen(page)

        card = screen.card(title)
        card.wait_for(state="visible")
        pin_btn = card.get_by_role("button", name="Pin", exact=True)
        menu_btn = card.get_by_role("button", name=f"More actions for {title}", exact=True)

        self.assertEqual(card.locator("p").inner_text(), "Heading Some bold text with a link")
        self.assertNotIn("Note", card.inner_text())
        self.assertEqual(
            card.get_by_test_id("knowledge-card-head").get_by_role("button", name="Pin", exact=True).count(), 1
        )
        self.assertEqual(menu_btn.count(), 1)
        pin_box = pin_btn.bounding_box()
        menu_box = menu_btn.bounding_box()
        card_box = card.bounding_box()
        self.assertLess(pin_box["y"], menu_box["y"])
        self.assertGreater(pin_box["x"], card_box["x"] + card_box["width"] / 2)
        self.assertGreater(menu_box["x"], card_box["x"] + card_box["width"] / 2)
        self.assertNotRegex(card.inner_text(), r"20\d\d")  # no update time
        self.assertEqual(pin_btn.evaluate("el => getComputedStyle(el).opacity"), "0")
        self.assertEqual(menu_btn.evaluate("el => getComputedStyle(el).opacity"), "0")
        card.hover()
        self.app.wait_until(
            lambda: pin_btn.evaluate("el => getComputedStyle(el).opacity") == "1",
            "pin button becomes visible on hover",
        )
        self.assertEqual(pin_btn.evaluate("el => getComputedStyle(el).opacity"), "1")
        self.assertEqual(menu_btn.evaluate("el => getComputedStyle(el).opacity"), "1")
        # Verify the hover-revealed action button is actually usable
        menu_btn.click()
        popup = page.get_by_role("menu")
        popup.wait_for(state="visible")
        page.keyboard.press("Escape")
        popup.wait_for(state="detached")

        long_title = "Long card " + ("title " * 12)
        long_body = " ".join(f"line{i}" for i in range(1, 60))
        self.make("note", long_title, long_body)
        page.reload()
        long_card = screen.card(long_title)
        long_card.wait_for(state="visible")
        self.assertEqual(long_card.bounding_box()["height"], card.bounding_box()["height"])
        lc_box = long_card.bounding_box()
        kb_box = long_card.locator("p").bounding_box()
        self.assertLess((lc_box["y"] + lc_box["height"]) - (kb_box["y"] + kb_box["height"]), 16)
        self.assertEqual(
            long_card.get_by_test_id("knowledge-card-head").bounding_box()["height"],
            card.get_by_test_id("knowledge-card-head").bounding_box()["height"],
        )

    def test_twenty_items_at_a_time_newest_first_and_show_more(self):
        for number in range(1, 26):
            self.make("instruction", f"Zebra {number:02d}")
        page = self.open("#/knowledge")
        screen = KnowledgeScreen(page)
        screen.search_input.fill("Zebra")
        screen.search_input.press("Enter")
        screen.cards.nth(19).wait_for(state="visible")
        first = screen.titles()
        page.get_by_role("button", name="Show more").click()
        self.app.wait_until(lambda: screen.cards.count() == 25, "show more loads remaining items")

        self.assertEqual((len(first), first[0], first[-1]), (20, "Zebra 25", "Zebra 06"))
        self.assertEqual(screen.titles()[-1], "Zebra 01")
        self.assertEqual(page.get_by_role("button", name="Show more").count(), 0)

    def test_a_search_runs_on_enter_or_the_icon_and_not_while_typing(self):
        for name in ("alpha", "beta", "gamma"):
            self.make("preset", f"Proc {name}", f"body of {name}")
        page = self.open("#/knowledge")
        screen = KnowledgeScreen(page)
        screen.tab("Preset").click()
        screen.card("Proc beta").wait_for(state="visible")
        before = len(screen.titles())

        box = screen.search_input
        box.fill("alpha")
        # Temporal spec: wait past a typical input debounce window to verify typing
        # alone never auto-triggers search (explicit Enter or Search click is required).
        page.wait_for_timeout(600)
        self.assertEqual(len(screen.titles()), before, "typing alone does not search")
        box.press("Enter")
        self.app.wait_until(lambda: screen.cards.count() == 1, "enter runs search")
        self.assertEqual(screen.titles(), ["Proc alpha"])
        self.assertTrue(screen.empty_note.is_hidden())  # the results speak for themselves

        box.fill("no such words anywhere")
        box.press("Enter")
        screen.empty_note.filter(has_text="No matches.").wait_for(state="visible")
        self.assertEqual(len(screen.titles()), 0)

        box.fill("body of gamma")
        screen.view.get_by_role("button", name="Search", exact=True).click()  # the icon
        self.app.wait_until(lambda: screen.titles() == ["Proc gamma"], "search icon runs query")
        screen.view.get_by_role("button", name="Clear search").click()
        self.app.wait_until(lambda: screen.cards.count() == before, "clear search restores full list")

    def test_a_pinned_card_always_shows_its_pin_and_the_empty_note_only_shows_when_empty(self):
        for title in ("Pinned one", "Pinned two"):  # the daemon is shared: a pinned card must not stay for the others
            item = self.make("note", title)
            self.addCleanup(self.app.call, "DELETE", f"/knowledge/{item['id']}")
        page = self.open("#/knowledge?type=note")
        screen = KnowledgeScreen(page)
        screen.card("Pinned one").wait_for()
        self.assertTrue(screen.empty_note.is_hidden())  # there are cards: no empty note, no gap

        for title in ("Pinned one", "Pinned two"):
            card = screen.card(title)
            card.hover()
            card.get_by_role("button", name="Pin", exact=True).click()
            self.app.wait_until(
                lambda t=title: t in screen.pinned_cards.locator("h3").all_inner_texts(),
                f"{title} becomes pinned",
            )
        page.mouse.move(5, 5)
        self.assertEqual(page.get_by_text("Drag to reorder").count(), 0)  # the cards can still be dragged
        pinned_card = screen.pinned_cards.first
        self.assertEqual(pinned_card.get_attribute("draggable"), "true")

        pin = pinned_card.get_by_role("button", name="Unpin", exact=True)
        self.assertEqual(pin.get_attribute("aria-pressed"), "true")
        self.assertEqual(pin.evaluate("el => getComputedStyle(el).opacity"), "1")  # no hover needed

    def test_the_modal_previews_clicks_to_edit_cancels_on_escape_and_saves_on_close(self):
        item = self.make("instruction", "Modal item", "# Hi\n\nfirst body")
        page = self.open("#/knowledge")
        screen = KnowledgeScreen(page)
        modal = screen.open_card("Modal item")
        dialog = modal.dialog
        modal.markdown.locator("h1").wait_for(state="visible")  # Preview first
        self.assertEqual(dialog.get_by_label("Knowledge type").count(), 0)
        self.assertIn("Modal item", modal.header.inner_text())
        self.assertEqual(modal.header.get_by_role("button", name="Pin").count(), 1)
        self.assertEqual(modal.preview_button.get_attribute("aria-pressed"), "true")
        self.assertEqual(modal.edit_button.get_attribute("aria-pressed"), "false")
        self.assertEqual(
            modal.footer_tools.get_by_role("button", name="More actions for Modal item").count(),
            1,
        )
        self.assertIn("Edited", modal.edited_at.inner_text())
        self.assertEqual(modal.close_button.count(), 1)
        self.assertEqual(modal.save_button.count(), 0)
        self.assertEqual(modal.cancel_button.count(), 0)

        preview_header_h = modal.header.bounding_box()["height"]

        # Clicking the title, the content or empty space never changes the mode: only the footer buttons do
        hdr_box = modal.header.bounding_box()
        page.mouse.click(hdr_box["x"] + hdr_box["width"] - 60, hdr_box["y"] + hdr_box["height"] / 2)
        modal.title_heading.click()
        modal.content_area.click()
        body_box = modal.body.bounding_box()
        page.mouse.click(body_box["x"] + body_box["width"] / 2, body_box["y"] + body_box["height"] - 8)
        self.assertEqual(modal.title_input.count(), 0)
        self.assertEqual(modal.content_input.count(), 0)
        self.assertEqual(modal.edit_button.get_attribute("aria-pressed"), "false")

        # footer: Preview, Edit, Copy, then the menu
        tools = modal.footer_tools.locator("> *")
        self.assertEqual(
            [tools.nth(i).get_attribute("title") for i in range(3)],
            ["Preview", "Edit", "Copy"],
        )
        self.assertEqual(tools.nth(3).get_attribute("aria-label"), "More actions for Modal item")

        modal.edit_button.click()
        area = modal.content_input
        area.wait_for(state="visible")
        edit_header_h = modal.header.bounding_box()["height"]
        self.assertEqual(preview_header_h, edit_header_h)
        self.assertEqual(area.evaluate("el => [el.selectionStart, el.selectionEnd]"), [0, 0])
        # clicking the body, the header or the text does not go back to Preview
        page.mouse.click(body_box["x"] + body_box["width"] / 2, body_box["y"] + body_box["height"] - 8)
        page.mouse.click(hdr_box["x"] + hdr_box["width"] - 60, hdr_box["y"] + hdr_box["height"] / 2)
        self.assertEqual(modal.content_input.count(), 1)
        area.fill("discarded body")
        page.keyboard.press("Escape")  # Escape cancels without saving
        dialog.wait_for(state="hidden")
        self.assertEqual(self.app.get(f"/knowledge/{item['id']}")["content"], "# Hi\n\nfirst body")

        modal = screen.open_card("Modal item")
        modal.edit_button.click()
        modal.content_input.fill("changed body")
        modal.preview_button.click()
        modal.markdown.wait_for(state="visible")
        modal.close_button.click()
        dialog.wait_for(state="hidden")
        self.assertEqual(self.app.get(f"/knowledge/{item['id']}")["content"], "changed body")

    def test_modal_undo_redo_and_pin_match_knowledge_screen(self):
        item = self.make("instruction", "History item", "v1 body")
        self.app.patch(f"/knowledge/{item['id']}", {"pinned": True})
        page = self.open("#/knowledge")
        screen = KnowledgeScreen(page)
        modal = screen.open_card("History item")
        dialog = modal.dialog
        dialog.wait_for()

        pin_btn = modal.header.get_by_role("button", name="Unpin", exact=True)
        self.assertEqual(pin_btn.get_attribute("aria-pressed"), "true")

        undo_btn = dialog.get_by_role("button", name="Undo", exact=True)
        redo_btn = dialog.get_by_role("button", name="Redo", exact=True)
        self.assertTrue(undo_btn.is_disabled())
        self.assertTrue(redo_btn.is_disabled())

        modal.edit_button.click()
        area = modal.content_input
        area.fill("v2 body")
        area.blur()
        self.assertFalse(undo_btn.is_disabled())
        self.assertTrue(redo_btn.is_disabled())

        undo_btn.click()
        self.assertEqual(area.input_value(), "v1 body")
        self.assertTrue(undo_btn.is_disabled())
        self.assertFalse(redo_btn.is_disabled())

        redo_btn.click()
        self.assertEqual(area.input_value(), "v2 body")

        modal.close_button.click()
        dialog.wait_for(state="hidden")
        self.assertEqual(self.app.get(f"/knowledge/{item['id']}")["content"], "v2 body")
        self.app.delete(f"/knowledge/{item['id']}")

    def test_the_footer_copy_button_copies_the_text_that_is_shown(self):
        self.context.grant_permissions(["clipboard-read", "clipboard-write"])
        self.make("instruction", "Copy item", "# Copy me\n\nsome text")
        page = self.open("#/knowledge")
        screen = KnowledgeScreen(page)
        modal = screen.open_card("Copy item")
        modal.copy_button.click()
        modal.dialog.locator('button[data-copied="true"]').wait_for()
        self.assertEqual(page.locator('body > [role="status"], body > [role="alert"]').count(), 0)
        self.assertEqual(page.get_by_test_id("popup-notice").filter(has_text="Copied").count(), 0)
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"), "# Copy me\n\nsome text")
        modal.edit_button.click()
        modal.content_input.fill("edited but not saved")
        modal.copy_button.click()
        page.wait_for_function(
            "async expected => (await navigator.clipboard.readText()) === expected",
            arg="edited but not saved",
            timeout=5_000,
        )
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"), "edited but not saved")

    def test_entering_edit_on_a_long_card_keeps_the_first_line_in_view(self):
        body = "\n".join(f"line {n}" for n in range(1, 121))
        self.make("instruction", "Long item", body)
        page = self.open("#/knowledge")
        screen = KnowledgeScreen(page)
        modal = screen.open_card("Long item")
        modal.edit_button.click()
        area = modal.content_input
        area.wait_for(state="visible")

        self.assertEqual(area.evaluate("el => [el.selectionStart, el.selectionEnd]"), [0, 0])
        self.assertEqual(area.evaluate("el => el.scrollTop"), 0)
        self.assertEqual(modal.body.evaluate("el => el.scrollTop"), 0)
        self.assertGreaterEqual(area.bounding_box()["y"], modal.body.bounding_box()["y"])

    def test_pasting_or_typing_long_text_in_edit_keeps_the_textarea_unscrolled_and_the_panel_in_place(self):
        self.make("instruction", "Pasted item", "\n".join(f"line {n}" for n in range(1, 61)))
        page = self.open("#/knowledge")
        screen = KnowledgeScreen(page)
        modal = screen.open_card("Pasted item")
        modal.edit_button.click()
        area = modal.content_input
        area.wait_for(state="visible")
        panel = modal.body

        area.click()
        page.keyboard.press("Control+End")
        page.keyboard.insert_text("\n".join(f"pasted {n}" for n in range(1, 81)))
        self.assertEqual(area.evaluate("el => el.scrollTop"), 0)

        panel.evaluate("el => { el.scrollTop = 200; }")
        self.assertGreater(panel.evaluate("el => el.scrollTop"), 0)
        page.keyboard.insert_text("\nmore")
        self.assertEqual(area.evaluate("el => el.scrollTop"), 0)
        self.assertGreater(panel.evaluate("el => el.scrollTop"), 0)  # the panel does not jump back to the top

        panel.evaluate("el => { el.scrollTop = 0; }")
        self.assertGreaterEqual(area.bounding_box()["y"], panel.bounding_box()["y"])

    def test_markdown_body_ends_with_space_above_the_footer(self):
        long_body = "\n".join(f"line {n}" for n in range(1, 121))
        self.make("instruction", "Look item", f"[a link](https://example.com)\n\n{long_body}")
        page = self.open("#/knowledge")
        screen = KnowledgeScreen(page)
        modal = screen.open_card("Look item")
        link = modal.dialog.get_by_role("link", name="a link")
        link.wait_for(state="visible")

        def gap_to_footer(target) -> float:
            modal.body.evaluate("el => { el.scrollTop = el.scrollHeight; }")
            bottom = target.evaluate(
                "el => { const r = document.createRange(); r.selectNodeContents(el);"
                " const rects = r.getClientRects(); return rects.length ? rects[rects.length - 1].bottom"
                " : el.getBoundingClientRect().bottom; }"
            )
            return modal.footer.bounding_box()["y"] - bottom

        self.assertGreaterEqual(gap_to_footer(modal.markdown), 64)  # preview
        modal.edit_button.click()
        modal.content_input.wait_for(state="visible")
        self.assertGreaterEqual(gap_to_footer(modal.content_input), 64)  # edit

    def test_a_diagram_and_an_image_are_centred_and_the_page_does_not_scroll(self):
        self.make(
            "instruction",
            "Diagram item",
            "```mermaid\ngraph TD\n  A[Start] --> B[Finish]\n```\n\n![pic](https://example.com/small.svg)",
        )
        page = self.open("#/knowledge")
        page.route(
            "https://example.com/small.svg",
            lambda route: route.fulfill(
                status=200,
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" width="80" height="40"/>',
            ),
        )
        screen = KnowledgeScreen(page)
        modal = screen.open_card("Diagram item")
        diagram = modal.markdown.get_by_role("img", name="Diagram")
        diagram.wait_for(state="visible")
        svg = diagram.locator("svg")
        svg.wait_for(state="visible")
        d_box = diagram.bounding_box()
        s_box = svg.bounding_box()
        left_gap = s_box["x"] - d_box["x"]
        right_gap = (d_box["x"] + d_box["width"]) - (s_box["x"] + s_box["width"])
        self.assertLess(abs(left_gap - right_gap), 2)
        self.assertGreater(left_gap, 10)

        img = modal.markdown.locator("img")
        img.wait_for(state="visible")
        img_box = img.bounding_box()
        parent_box = img.locator("..").bounding_box()
        img_left = img_box["x"] - parent_box["x"]
        img_right = (parent_box["x"] + parent_box["width"]) - (img_box["x"] + img_box["width"])
        self.assertLess(abs(img_left - img_right), 2)
        self.assertGreater(img_left, 10)

        self.assertTrue(page.evaluate("document.documentElement.scrollHeight <= window.innerHeight"))
        self.assertEqual(page.evaluate("getComputedStyle(document.body).overflow"), "hidden")

    def test_new_starts_as_the_active_tab_type_and_as_a_note_in_notes(self):
        page = self.open("#/knowledge")
        screen = KnowledgeScreen(page)
        screen.tablist.wait_for()

        def create_from_tab(title: str) -> str:
            screen.toolbar.get_by_role("button", name="New").click()
            modal = KnowledgeModalScreen(page)
            self.assertEqual(modal.dialog.get_by_label("Knowledge type").count(), 0)
            self.assertEqual(
                [modal.footer_actions.get_by_role("button").nth(i).inner_text() for i in range(2)],
                ["Cancel", "Save"],
            )
            modal.save_button.click()
            page.get_by_text("Title is required.").first.wait_for()
            self.assertTrue(modal.dialog.is_visible())
            modal.title_input.fill(title)
            modal.content_input.fill("body")
            page.mouse.click(5, 5)
            modal.dialog.wait_for(state="hidden")
            return next(i for i in self.app.get(f"/knowledge?q={title}")["items"])["type"]

        self.assertEqual(create_from_tab("TabInstrItem"), "instruction")
        screen.tab("Preset").click()
        self.assertEqual(create_from_tab("TabPresetItem"), "preset")
        screen.tab("Task template").click()
        self.assertEqual(create_from_tab("TabTaskItem"), "task")

        page = self.open("#/knowledge?type=note")
        screen = KnowledgeScreen(page)
        screen.toolbar.get_by_role("button", name="New").click()
        modal = KnowledgeModalScreen(page)
        modal.title_input.fill("Brand new item")
        modal.content_input.fill("written here")
        page.mouse.click(5, 5)
        modal.dialog.wait_for(state="hidden")

        screen.card("Brand new item").wait_for(state="visible")
        made = next(i for i in self.app.get("/knowledge?q=Brand%20new%20item")["items"])
        self.assertEqual(made["type"], "note")

    def test_card_menu_moves_item_and_has_no_edit_while_click_opens_viewer(self):
        self.make("note", "Movable item", "body")
        page = self.open("#/knowledge?type=note")
        screen = KnowledgeScreen(page)
        modal = KnowledgeModalScreen(page)

        screen.open_card_menu("Movable item")
        self.assertEqual(page.get_by_role("menuitem", name="Edit").count(), 0)
        page.get_by_role("menuitem", name="Move to").click()
        page.get_by_role("menuitem", name="Instruction").click()
        page.get_by_text("Moved to Instruction").wait_for()
        screen.card("Movable item").wait_for(state="detached")

        page.goto(f"{self.app.address.split('#')[0].rstrip('/')}/#/knowledge")
        screen.tablist.wait_for(state="visible")
        screen.open_card("Movable item")
        modal.dialog.wait_for()
        self.assertEqual(modal.save_button.count(), 0)

    def test_an_item_made_or_removed_elsewhere_shows_without_a_reload_and_the_filter_stays(self):
        page = self.open("#/knowledge?type=note")
        screen = KnowledgeScreen(page)
        screen.titles()
        other = self.make("task", "Other type made while open", "x")
        made = self.make("note", "Made while open", "x")

        screen.card("Made while open").wait_for()
        # the filter is as it was: an item of another type does not appear
        self.assertEqual(screen.card("Other type made while open").count(), 0)
        self.app.delete(f"/knowledge/{other['id']}")
        self.app.delete(f"/knowledge/{made['id']}")
        screen.card("Made while open").wait_for(state="detached")

    def test_the_card_menu_duplicates_archives_restores_and_deletes(self):
        self.make("note", "Menu item", "x")
        page = self.open("#/knowledge?type=note")
        screen = KnowledgeScreen(page)

        def menu(title: str, action: str):
            screen.open_card_menu(title)
            page.get_by_role("menuitem", name=action).click()

        menu("Menu item", "Make a copy")
        screen.card("Menu item (copy)").wait_for(state="visible")
        self.assertEqual(screen.titles()[0], "Menu item (copy)")  # newest update first
        menu("Menu item (copy)", "Archive")
        self.app.wait_until(
            lambda: "Menu item (copy)" not in screen.card_titles.all_inner_texts(),
            "archived item leaves active list",
        )
        self.assertEqual(chip(page, "Archived").count(), 0)
        self.assertEqual(chip(page, "Active").count(), 0)
        page.goto(f"{self.app.address.split('#')[0].rstrip('/')}/#/settings/archive")
        notes_tab = page.get_by_role("tab", name="Notes")
        notes_tab.wait_for(state="visible")
        notes_tab.click()
        page.get_by_text("Menu item (copy)", exact=True).wait_for()
        page.locator("tr", has_text="Menu item (copy)").get_by_role("button", name="Unarchive").click()
        page.get_by_text("Unarchived", exact=True).wait_for()
        page.goto(f"{self.app.address.split('#')[0].rstrip('/')}/#/knowledge?type=note")
        screen.card("Menu item (copy)").wait_for(state="visible")
        menu("Menu item (copy)", "Delete")
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Delete", exact=True).click()
        self.app.wait_until(
            lambda: "Menu item (copy)" not in screen.card_titles.all_inner_texts(),
            "deleted item leaves list",
        )

        self.assertEqual([i["title"] for i in self.app.get("/knowledge?q=Menu%20item%20(copy)")["items"]], [])

    def test_create_task_is_only_in_the_menu_of_task_items_and_adds_a_task_to_a_workspace(self):
        folder = self.app.work_directory / "kn-workspace"
        folder.mkdir()
        add_chat_agent(self.app, "kn-echo", "echo")
        self.app.post(
            "/workspaces",
            {
                "name": "kn-workspace",
                "display_name": "KN",
                "work_directory": str(folder),
            },
        )
        self.make("task", "Template task", "do the thing")
        self.make("preset", "Not a task template", "x")
        page = self.open("#/w/kn-workspace/tasks")
        screen = KnowledgeScreen(page)
        page.get_by_role("link", name="Knowledge").first.click()
        self.make("instruction", "Instruction template", "follow these rules")
        screen.card("Instruction template").get_by_role("button", name="More actions").click()
        self.assertEqual(page.get_by_role("menuitem", name="New Task").count(), 0)
        self.assertEqual(page.get_by_role("menuitem", name="New Chat").count(), 1)
        page.keyboard.press("Escape")

        screen.tab("Preset").click()
        screen.card("Not a task template").get_by_role("button", name="More actions").click()
        self.assertEqual(page.get_by_role("menuitem", name="New Task").count(), 0)
        root_items = page.get_by_role("menu").get_by_role("group").first.locator("> [role='menuitem']")
        self.assertEqual(
            root_items.all_inner_texts(),
            ["New Chat\n›", "Make a copy", "Move to\n›", "Add to favorites", "Archive", "Delete"],
        )
        page.get_by_role("menuitem", name="New Chat").hover()
        page.get_by_role("menuitem", name="Chat", exact=True).click()
        page.wait_for_url(
            f"{self.app.address.split('#')[0].rstrip('/')}/#/w/kn-workspace/chat"
        )  # the New Chat screen, filled in
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()
        page.wait_for_url(f"{self.app.address.split('#')[0].rstrip('/')}/#/w/kn-workspace/chat/1")
        self.assertEqual(page.get_by_role("dialog").count(), 0)
        self.assertEqual(
            [
                m["content"]
                for m in self.app.get("/workspaces/kn-workspace/chats/1/messages")["items"]
                if m["role"] == "user" and m["kind"] == "text"
            ],
            ["x"],
        )

        page.get_by_role("link", name="Knowledge").first.click()
        screen.tab("Task template").click()
        screen.card("Template task").get_by_role("button", name="More actions").click()
        self.assertEqual(
            root_items.all_inner_texts(),
            ["New Task", "Make a copy", "Move to\n›", "Archive", "Delete"],
        )
        page.get_by_role("menuitem", name="New Task").click()
        page.wait_for_url(f"{self.app.address.split('#')[0].rstrip('/')}/#/w/kn-workspace/tasks/1")
        self.assertEqual(page.get_by_role("dialog").count(), 0)
        tasks = self.app.get("/workspaces/kn-workspace/tasks")["items"]
        details = [self.app.get(f"/workspaces/kn-workspace/tasks/{t['number']}") for t in tasks]
        self.assertEqual([(t["title"], t["content"]) for t in details], [("Template task", "do the thing")])
        self.assertEqual(
            len(self.app.get("/knowledge?type=task&q=Template%20task")["items"]), 1
        )  # the item is unchanged

    def test_popup_menu_opens_at_click_point_and_flips_when_near_edges(self):
        self.make("note", "Popup position item", "body")
        page = self.open("#/knowledge?type=note")
        screen = KnowledgeScreen(page)
        btn = screen.card("Popup position item").get_by_role(
            "button", name="More actions for Popup position item", exact=True
        )
        btn_box = btn.bounding_box()
        cx, cy = btn_box["x"] + btn_box["width"] / 2, btn_box["y"] + btn_box["height"] / 2
        page.mouse.click(cx, cy)
        menu = page.get_by_role("menu")
        menu.wait_for(state="visible")
        mbox = menu.bounding_box()
        self.assertAlmostEqual(mbox["x"], cx, delta=2)
        self.assertAlmostEqual(mbox["y"], cy, delta=2)
        page.keyboard.press("Escape")
        menu.wait_for(state="detached")

        # Near bottom-right edge: move button via modal footer or resize viewport so button is near bottom/right
        modal = screen.open_card("Popup position item")
        modal_btn = modal.footer.get_by_role("button", name="More actions for Popup position item", exact=True)
        modal_btn.wait_for(state="visible")
        m_btn_box = modal_btn.bounding_box()
        mcx, mcy = m_btn_box["x"] + m_btn_box["width"] / 2, m_btn_box["y"] + m_btn_box["height"] / 2
        page.mouse.click(mcx, mcy)
        menu.wait_for(state="visible")
        bottom_box = menu.bounding_box()
        self.assertAlmostEqual(bottom_box["y"] + bottom_box["height"], mcy, delta=2)

    NESTED_MENU = """async ([x, y]) => {
        const { openPopupMenu } = await import("/js/ui/dom.js");
        const anchor = document.createElement("button");
        anchor.textContent = "anchor";
        document.body.append(anchor);
        window.__hit = null;
        const leaf = (text) => ({ text, onclick: () => { window.__hit = text; } });
        openPopupMenu(anchor, [
            leaf("Plain"),
            { text: "Branch", children: [leaf("Child leaf"), { text: "Deeper", children: [leaf("Grandchild leaf")] }] },
        ], { point: { x, y } });
    }"""

    def open_nested_menu(self, page, x, y):
        page.evaluate(self.NESTED_MENU, [x, y])
        page.get_by_role("menu").wait_for(state="visible")

    def test_a_menu_opened_at_the_right_edge_is_one_column_wide_and_flips_left_of_the_click(self):
        self.make("note", "Edge item", "body")
        page = self.open("#/knowledge?type=note")
        width = page.viewport_size["width"]
        self.open_nested_menu(page, width - 6, 200)
        box = page.get_by_role("menu").bounding_box()
        self.assertLess(box["width"], 20 * 16)  # one column, not the two a submenu could need
        self.assertAlmostEqual(box["x"] + box["width"], width - 6, delta=2)  # its right edge is the click

    def test_opening_and_closing_submenus_never_moves_the_menus_that_are_open(self):
        self.make("note", "Stay item", "body")
        page = self.open("#/knowledge?type=note")
        self.open_nested_menu(page, 300, 200)
        menu = page.get_by_role("menu")
        groups = menu.get_by_role("group")
        root = menu.bounding_box()
        page.get_by_role("menuitem", name="Branch").hover()
        groups.nth(1).wait_for(state="visible")
        self.assertEqual(menu.bounding_box(), root)
        first = groups.nth(1).bounding_box()
        self.assertAlmostEqual(first["x"], root["x"] + root["width"], delta=2)  # beside its parent list
        branch_box = page.get_by_role("menuitem", name="Branch").bounding_box()
        child_box = page.get_by_role("menuitem", name="Child leaf").bounding_box()
        self.assertAlmostEqual(child_box["y"], branch_box["y"], delta=2)
        page.get_by_role("menuitem", name="Deeper").hover()
        self.assertEqual(groups.count() - 1, 2)
        self.assertEqual(menu.bounding_box(), root)
        self.assertEqual(groups.nth(1).bounding_box(), first)
        page.get_by_role("menuitem", name="Plain").hover()
        self.app.wait_until(lambda: groups.count() == 1, "the submenus close")
        self.assertEqual(menu.bounding_box(), root)

    def test_a_submenu_opens_on_the_left_when_there_is_no_room_on_the_right(self):
        self.make("note", "Flip item", "body")
        page = self.open("#/knowledge?type=note")
        width = page.viewport_size["width"]
        self.open_nested_menu(page, width - 260, 200)
        menu = page.get_by_role("menu")
        groups = menu.get_by_role("group")
        root = menu.bounding_box()
        page.get_by_role("menuitem", name="Branch").hover()
        page.get_by_role("menuitem", name="Deeper").hover()
        groups.nth(2).wait_for(state="visible")
        first, second = groups.nth(1).bounding_box(), groups.nth(2).bounding_box()
        for box in (first, second):
            self.assertGreaterEqual(box["x"], 8 - 1)
            self.assertLessEqual(box["x"] + box["width"], width - 8 + 1)
        self.assertLessEqual(first["x"] + first["width"], root["x"] + 1)  # left of the root list: no room on its right

    def test_a_menu_nests_three_levels_deep_by_mouse_and_by_keyboard(self):
        self.make("note", "Deep item", "body")
        page = self.open("#/knowledge?type=note")
        menu = page.get_by_role("menu")
        groups = menu.get_by_role("group")
        self.open_nested_menu(page, 300, 200)
        page.get_by_role("menuitem", name="Branch").hover()
        page.get_by_role("menuitem", name="Deeper").hover()
        page.get_by_role("menuitem", name="Grandchild leaf").click()
        self.assertEqual(page.evaluate("window.__hit"), "Grandchild leaf")
        menu.wait_for(state="detached")

        self.open_nested_menu(page, 300, 200)
        page.keyboard.press("ArrowDown")  # Branch
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowDown")  # Deeper
        page.keyboard.press("ArrowRight")
        self.assertEqual(groups.count() - 1, 2)
        self.assertEqual(page.evaluate("document.activeElement.textContent"), "Grandchild leaf")
        page.keyboard.press("ArrowLeft")
        self.assertEqual(groups.count() - 1, 1)
        self.assertEqual(page.evaluate("document.activeElement.textContent"), "Deeper›")
        page.keyboard.press("ArrowLeft")
        self.assertEqual(groups.count() - 1, 0)
        self.assertEqual(page.evaluate("document.activeElement.textContent"), "Branch›")
        page.keyboard.press("Escape")
        menu.wait_for(state="detached")

    def test_a_pinned_card_moves_to_the_top_and_stays_after_unpinning_by_recency(self):
        older = self.make("note", "Pin older")
        self.make("note", "Pin newer")
        page = self.open("#/knowledge?type=note")
        screen = KnowledgeScreen(page)
        screen.card("Pin newer").wait_for()

        card = screen.card("Pin older")
        card.hover()
        card.get_by_role("button", name="Pin", exact=True).click()
        self.app.wait_until(lambda: screen.pinned_cards.count() >= 1, "card becomes pinned")
        self.assertEqual(screen.card_titles.first.inner_text(), "Pin older")
        self.assertTrue(self.app.get(f"/knowledge/{older['id']}")["pinned_at"])

        screen.pinned_cards.get_by_role("button", name="Unpin", exact=True).click()
        self.app.wait_until(lambda: screen.pinned_cards.count() == 0, "card is unpinned")
        self.assertIsNone(self.app.get(f"/knowledge/{older['id']}")["pinned_at"])

    def test_new_knowledge_modal_pasting_long_text_keeps_first_line_visible(self):
        page = self.open("#/knowledge")
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        page.get_by_role("button", name="New").click()
        modal = KnowledgeModalScreen(page)
        dialog = modal.dialog
        area = modal.content_input
        area.wait_for(state="visible")
        long_text = "FIRST_LINE_MARKER\n" + ("あいうえおかきくけこさしすせそたちつてと" * 200)
        area.click()
        page.evaluate("t => navigator.clipboard.writeText(t)", long_text)
        page.keyboard.press("Control+v")
        self.app.wait_until(
            lambda: area.input_value().startswith("FIRST_LINE_MARKER"),
            "pasted text appears in textarea",
        )
        self.app.wait_until(
            lambda: area.evaluate("el => el.clientHeight >= el.scrollHeight - 1"),
            "textarea grows to fit pasted text",
        )

        # Narrowing the viewport increases wrapping; ResizeObserver must grow the textarea so its top is never clipped.
        page.set_viewport_size({"width": 700, "height": 700})
        self.app.wait_until(
            lambda: (
                page.viewport_size["width"] == 700 and area.evaluate("el => el.clientHeight >= el.scrollHeight - 1")
            ),
            "textarea stays expanded after viewport resize",
        )

        body = modal.body
        body.evaluate("el => { el.scrollTop = 0; }")
        self.app.wait_until(
            lambda: body.evaluate(
                "el => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => {"
                " resolve(el.scrollTop === 0);"
                "})))"
            ),
            "modal body remains scrolled to top after layout frames",
        )

        metrics = dialog.evaluate("""d => {
            const b = d.querySelector('[data-testid="editor-modal-body"]');
            const a = d.querySelector('textarea[aria-label="Knowledge content"]');
            const bRect = b.getBoundingClientRect();
            const aRect = a.getBoundingClientRect();
            return {
                bodyScrollTop: b.scrollTop,
                areaScrollTop: a.scrollTop,
                areaTopOffset: aRect.top - bRect.top,
                areaClientHeight: a.clientHeight,
                areaScrollHeight: a.scrollHeight,
                gutter: getComputedStyle(b).scrollbarGutter,
            };
        }""")
        self.assertEqual(metrics["bodyScrollTop"], 0)
        self.assertEqual(metrics["areaScrollTop"], 0)
        self.assertGreaterEqual(metrics["areaTopOffset"], 0)
        self.assertGreaterEqual(metrics["areaClientHeight"], metrics["areaScrollHeight"] - 1)
        self.assertEqual(metrics["gutter"], "stable")


class MarkdownImagesUnderCspTests(BrowserCase):
    bypass_csp = False  # the Content-Security-Policy of the Daemon applies in this page

    def test_an_https_image_in_a_card_loads_and_fits_the_dialog(self):
        self.app.post(
            "/knowledge",
            {
                "type": "instruction",
                "title": "Image item",
                "content": "![pic](https://example.com/pic.png)",
            },
        )
        page = self.open("#/knowledge")
        page.route(
            "https://example.com/pic.png",
            lambda route: route.fulfill(
                status=200,
                content_type="image/svg+xml",
                body='<svg xmlns="http://www.w3.org/2000/svg" width="4000" height="100"/>',
            ),
        )
        screen = KnowledgeScreen(page)
        modal = screen.open_card("Image item")
        img = modal.markdown.locator("img").first
        img.wait_for(state="attached")
        self.assertEqual(img.get_attribute("loading"), "lazy")
        self.assertEqual(img.get_attribute("referrerpolicy"), "no-referrer")
        img.scroll_into_view_if_needed()
        img_handle = img.element_handle()
        self.assertIsNotNone(img_handle)
        page.wait_for_function(
            "el => el.complete && el.naturalWidth > 0",
            arg=img_handle,
            timeout=5_000,
        )
        self.assertTrue(img.evaluate("el => el.complete && el.naturalWidth > 0"))  # the CSP lets the https image in
        img_box = img.bounding_box()
        body_box = modal.body.bounding_box()
        self.assertLessEqual(img_box["x"] + img_box["width"], body_box["x"] + body_box["width"])
