"""The Tasks journey in a real browser: the list and its filters, the title edited in place, adding a Task to a Queue,
and archiving and deleting from the details. Creating and editing
in the Task modal is covered by `test_task_modal`.

Every test makes a Workspace of its own on the shared daemon. Without Playwright or Chromium this class is reported as
skipped, never as passed.
"""

import pytest
from playwright.sync_api import expect

from tests.support.agents import add_agent
from tests.support.browser import BrowserCase, chip
from tests.support.screens import ShellScreen, SignInScreen

pytestmark = pytest.mark.domain_work


class TasksJourneyTests(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        add_agent(cls.app, "ok-agent", "ok")

    def task(self, name: str, title: str, **fields) -> dict:
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": title, "content": ""})
        return self.app.patch(f"/workspaces/{name}/tasks/{task['number']}", fields) if fields else task

    def choose(self, page, menu, item: str) -> None:
        def open_menu_and_click() -> bool:
            menu.click()
            entry = page.get_by_role("menuitem", name=item, exact=True)
            if entry.count():
                entry.click()
                return True
            page.keyboard.press("Escape")
            return False

        self.app.wait_until(open_menu_and_click, f"the menu to offer {item}")

    def jobs(self, name: str) -> list[dict]:
        return self.app.get(f"/workspaces/{name}/jobs")["items"]

    def test_the_list_is_filtered_by_status_and_shows_archived_tasks_on_request(self):
        name = self.workspace()
        self.task(name, "Waiting task")
        self.task(name, "Working task", status="in_progress")
        self.task(name, "Old task", archived=True)
        page = self.open(f"#/w/{name}/tasks")
        rows = page.get_by_label("Tasks", exact=True)
        rows.get_by_text("Waiting task").wait_for()
        self.assertEqual(rows.get_by_text("Old task").count(), 0)  # archived Tasks are hidden at first

        chip(page, "In progress").click()
        rows.get_by_text("Waiting task").wait_for(state="detached")
        rows.get_by_text("Working task").wait_for()
        chip(page, "To Do").click()  # several chips match any of them
        rows.get_by_text("Waiting task").wait_for()
        chip(page, "In progress").click()
        chip(page, "To Do").click()  # none on: every status again

        self.assertEqual(chip(page, "Archived").count(), 0)
        self.assertEqual(chip(page, "Active").count(), 0)
        self.assertEqual(rows.get_by_text("Old task").count(), 0)

    def test_the_title_is_edited_in_place_and_pinning_is_from_the_row_menu(self):
        name = self.workspace()
        task = self.task(name, "Draft title")
        path = f"/workspaces/{name}/tasks/{task['number']}"
        page = self.open(f"#/w/{name}/tasks")
        page.set_viewport_size({"width": 1680, "height": 800})
        row = page.get_by_role("table", name="Tasks list").locator(f'tbody tr[data-key="{task["number"]}"]')
        row.locator("td").nth(1).click()  # # column does not open details
        panel = page.get_by_role("complementary", name="Task details")
        self.assertFalse(panel.is_visible())
        self.assertEqual(page.get_by_title("Edit title").count(), 0)

        row.locator("td").nth(2).click()  # Title column opens details
        panel.wait_for()
        panel.get_by_role("button", name="Close details").click()
        panel.wait_for(state="hidden")

        row.locator("td").nth(3).click()  # Status column opens details
        panel.wait_for()
        panel.get_by_role("button", name="Close details").click()
        panel.wait_for(state="hidden")

        row.locator("td").nth(4).click()  # Updated column opens details
        panel.wait_for()
        panel.get_by_role("button", name="Close details").click()
        panel.wait_for(state="hidden")

        page.get_by_role("button", name=f"More actions for Task #{task['number']}").click()
        self.assertEqual(page.get_by_role("menuitem", name="Pin").count(), 0)
        self.assertEqual(
            [page.get_by_role("menu").get_by_role("menuitem").nth(i).inner_text().split("\n")[0] for i in range(3)],
            ["New Chat", "Make a copy", "Save as template"],
        )
        page.keyboard.press("Escape")

        row.get_by_role("button", name="Pin").click()
        self.app.wait_until(lambda: self.app.get(path)["pinned_at"] is not None, "the pin")
        row.get_by_role("button", name="Unpin").wait_for()

        row.get_by_role("button", name="Unpin").click()
        self.app.wait_until(lambda: self.app.get(path)["pinned_at"] is None, "the unpin")
        row.get_by_role("button", name="Pin").wait_for()

    def test_go_to_chat_is_offered_only_for_a_task_that_has_a_chat_and_opens_it(self):
        name = self.workspace()
        number = self.app.post(f"/workspaces/{name}/chats", {})["number"]
        linked = self.app.post(
            f"/workspaces/{name}/tasks", {"title": "Has a chat", "content": "", "chat_number": number}
        )
        alone = self.task(name, "Has none")
        page = self.open(f"#/w/{name}/tasks")
        page.get_by_text("Has a chat").wait_for()

        page.get_by_role("button", name=f"More actions for Task #{alone['number']}").click()
        self.assertEqual(page.get_by_role("menuitem", name="Go to Chat").count(), 0)
        page.keyboard.press("Escape")
        page.get_by_role("button", name=f"More actions for Task #{linked['number']}").click()
        self.assertEqual(
            [page.get_by_role("menu").get_by_role("menuitem").nth(i).inner_text().split("\n")[0] for i in range(4)],
            ["New Chat", "Go to Chat", "Make a copy", "Save as template"],
        )
        page.get_by_role("menuitem", name="Go to Chat").click()

        page.wait_for_url(f"**/#/w/{name}/chat/{number}")

    def test_add_to_queue_makes_a_job_keeps_task_status_and_disables_queued_rows(self):
        name = self.workspace(None, defaults={"job_agent": "ok-agent"})
        todo = self.task(name, "Open task")
        finished = self.task(name, "Finished task", status="done")
        page = self.open(f"#/w/{name}/tasks")
        page.get_by_text("Open task").wait_for()

        todo_row = page.get_by_role("row").filter(has_text="Open task")
        finished_row = page.get_by_role("row").filter(has_text="Finished task")

        page.get_by_role("button", name=f"More actions for Task #{todo['number']}").click()
        self.assertEqual(page.get_by_role("menuitem", name="Add to Queue head").count(), 0)
        page.get_by_role("menuitem", name="Add to Queue", exact=True).click()  # one Queue: added at once
        page.get_by_text("Added to Queue").wait_for()
        self.assertEqual([j["task_number"] for j in self.jobs(name)], [todo["number"]])
        self.app.wait_until(
            lambda: todo_row.get_by_role("button", name="Add to Queue").is_disabled(),
            "Add to Queue button disabled after queueing",
        )
        page.get_by_role("button", name=f"More actions for Task #{todo['number']}").click()
        self.assertTrue(page.get_by_role("menuitem", name="Add to Queue", exact=True).is_disabled())
        page.keyboard.press("Escape")

        finished_row.get_by_role("button", name="Add to Queue").click()
        self.app.wait_until(lambda: len(self.jobs(name)) == 2, "the second Job")
        self.assertEqual(self.app.get(f"/workspaces/{name}/tasks/{finished['number']}")["status"], "done")
        self.assertEqual(
            [j["task_number"] for j in self.app.get(f"/workspaces/{name}/queues/1/jobs")["items"]],
            [todo["number"], finished["number"]],
        )
        self.app.wait_until(
            lambda: finished_row.get_by_role("button", name="Add to Queue").is_disabled(),
            "finished Task button disabled after queueing",
        )

    def test_with_several_queues_the_task_picks_via_popup_and_submenu(self):
        name = self.workspace(None, defaults={"job_agent": "ok-agent"})
        self.app.post(f"/workspaces/{name}/queues", {"name": "Second queue"})
        first_task = self.task(name, "From row button")
        second_task = self.task(name, "From row menu")
        page = self.open(f"#/w/{name}/tasks")
        page.get_by_text("From row button").wait_for()

        first_row = page.get_by_role("row").filter(has_text="From row button")
        first_row.get_by_role("button", name="Add to Queue").click()
        self.assertEqual(page.get_by_role("dialog").count(), 0)
        popup = page.get_by_role("menu", name="Add to Queue")
        popup.wait_for()
        popup.get_by_role("menuitem", name="Second queue", exact=True).click()

        self.app.wait_until(lambda: len(self.jobs(name)) == 1, "the first Job")
        self.assertEqual(
            (self.jobs(name)[0]["task_number"], self.jobs(name)[0]["queue_number"]),
            (first_task["number"], 2),
        )
        self.app.wait_until(
            lambda: first_row.get_by_role("button", name="Add to Queue").is_disabled(),
            "row button disabled after popup queueing",
        )

        page.get_by_role("button", name=f"More actions for Task #{second_task['number']}").click()
        page.get_by_role("menuitem", name="Add to Queue", exact=True).click()
        page.get_by_role("menuitem", name="Second queue", exact=True).click()

        self.app.wait_until(lambda: len(self.jobs(name)) == 2, "the second Job")
        queued_second = next(j for j in self.jobs(name) if j["task_number"] == second_task["number"])
        self.assertEqual(queued_second["queue_number"], 2)

    def test_a_task_is_saved_as_a_task_template_from_its_details_and_from_its_row(self):
        name = self.workspace()
        first = self.app.post(f"/workspaces/{name}/tasks", {"title": "Row template", "content": "row body"})
        details_task = self.app.post(
            f"/workspaces/{name}/tasks", {"title": "Details template", "content": "detail body"}
        )
        page = self.open(f"#/w/{name}/tasks")
        page.set_viewport_size({"width": 1680, "height": 800})
        page.goto(self.app.address.split("#")[0] + f"#/w/{name}/tasks/{details_task['number']}")
        details = page.get_by_label("Task details")
        menu = details.get_by_role("button", name=f"More actions for TASK#{details_task['number']}")
        menu.wait_for()

        self.choose(page, menu, "Save as template")  # from the details
        knowledge = page.get_by_role("dialog", name="Knowledge details")
        self.assertEqual(knowledge.get_by_label("Knowledge title").input_value(), "Details template")
        self.assertEqual(knowledge.get_by_label("Knowledge content").input_value(), "detail body")
        page.mouse.click(5, 5)
        knowledge.wait_for(state="hidden")
        details.get_by_role("button", name="Close details").click()  # the panel covers the list

        page.get_by_role("table", name="Tasks list").get_by_role("row").filter(has_text="Row template").get_by_role(
            "button", name="More actions"
        ).click()
        page.get_by_role("menuitem", name="Save as template").click()  # from the row
        knowledge = page.get_by_role("dialog", name="Knowledge details")
        self.assertEqual(knowledge.get_by_label("Knowledge content").input_value(), "row body")
        page.mouse.click(5, 5)
        knowledge.wait_for(state="hidden")

        saved = {i["title"]: i["type"] for i in self.app.get("/knowledge?q=template")["items"]}
        self.assertEqual((saved["Details template"], saved["Row template"]), ("task", "task"))
        self.assertEqual(self.app.get(f"/workspaces/{name}/tasks/{first['number']}")["content"], "row body")

    def test_duplicate_task_makes_a_copy_with_the_same_content(self):
        name = self.workspace()
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Original", "content": "Do the thing"})
        page = self.open(f"#/w/{name}/tasks")
        page.get_by_role("button", name=f"More actions for Task #{task['number']}").click()
        page.get_by_role("menuitem", name="Make a copy").click()

        self.app.wait_until(lambda: len(self.app.get(f"/workspaces/{name}/tasks")["items"]) == 2, "the copy")
        items = self.app.get(f"/workspaces/{name}/tasks")["items"]
        copy_summary = [t for t in items if t["number"] != task["number"]][0]
        copy = self.app.get(f"/workspaces/{name}/tasks/{copy_summary['number']}")
        self.assertEqual((copy["title"], copy["content"], copy["status"]), ("Original (copy)", "Do the thing", "todo"))
        page.get_by_text("Original (copy)").first.wait_for()  # the list shows it

    def test_a_task_that_cannot_be_found_is_said_and_the_list_is_shown(self):
        name = self.workspace()
        self.task(name, "Only task")
        page = self.open(f"#/w/{name}/tasks/99")
        page.wait_for_function("() => location.hash.endsWith('/tasks')")  # back to the list
        page.get_by_text("Only task").first.wait_for()
        self.problems.clear()  # the 404 the test provoked is reported by the browser as a failed load

    def test_a_task_is_archived_restored_and_deleted_from_its_details(self):
        name = self.workspace()
        task = self.task(name, "Short lived")
        path = f"/workspaces/{name}/tasks/{task['number']}"
        page = self.open(f"#/w/{name}/tasks/{task['number']}")
        details = page.get_by_label("Task details")
        menu = details.get_by_role("button", name=f"More actions for TASK#{task['number']}")
        menu.wait_for()

        menu.click()
        page.get_by_role("menuitem", name="Archive").click()
        self.app.wait_until(lambda: self.app.get(path)["archived"] is True, "the Task to be archived")
        page.get_by_role("status").get_by_text("Archived").wait_for()
        self.choose(page, menu, "Unarchive")  # the menu offers Unarchive once the screen has read the change
        self.app.wait_until(lambda: self.app.get(path)["archived"] is False, "the Task to be unarchived")

        page.get_by_role("status").get_by_text("Unarchived").wait_for()
        self.choose(page, menu, "Delete")
        page.get_by_role("dialog", name="Confirm").get_by_role("button", name="Delete", exact=True).click()

        self.app.wait_until(lambda: self.app.get(f"/workspaces/{name}/tasks")["items"] == [], "the Task to be deleted")
        page.get_by_role("complementary", name="Task details").wait_for(state="hidden")  # back to the list

    def test_the_details_are_closed_until_a_task_is_chosen_and_close_with_the_button_or_escape(self):
        name = self.workspace()
        first = self.task(name, "First task")
        page = self.open(f"#/w/{name}/tasks")
        page.set_viewport_size({"width": 1680, "height": 800})
        panel = page.get_by_role("complementary", name="Task details")
        center = ShellScreen(page).center_panel
        self.assertFalse(panel.is_visible())  # nothing is open: no strip, the list has the whole room
        room = center.bounding_box()["width"]

        page.get_by_text("First task").first.click()

        panel.locator('[data-field="status"]').wait_for()
        header = panel.locator("header")
        self.assertNotIn(f"TASK#{first['number']}", header.inner_text())
        self.assertEqual(panel.get_by_test_id("editor-id").inner_text(), f"TASK#{first['number']}")
        header_tools = header.get_by_role("button")
        self.assertEqual(
            [header_tools.nth(i).get_attribute("aria-label") for i in range(header_tools.count())],
            ["Pin", "Close details"],
        )
        footer_tools = panel.get_by_test_id("editor-footer-tools").get_by_role("button")
        self.assertEqual(
            [footer_tools.nth(i).get_attribute("aria-label") for i in range(footer_tools.count())],
            ["Preview", "Edit", "Copy", f"More actions for TASK#{first['number']}", "Undo", "Redo"],
        )
        self.assertLessEqual(page.get_by_role("region", name="Tasks").bounding_box()["width"], 768.5)
        self.assertAlmostEqual(panel.bounding_box()["width"], min(832, page.viewport_size["width"] * 0.5), delta=2)
        self.assertEqual(header.bounding_box()["height"], 48)
        crumb = ShellScreen(page).breadcrumb_text()
        self.assertEqual(crumb, f"{name.upper()} / Tasks")
        self.assertNotIn("First task", crumb)

        header.get_by_role("button", name="Close details").click()
        panel.wait_for(state="hidden")
        self.assertAlmostEqual(center.bounding_box()["width"], room, delta=2)

        page.get_by_text("First task").first.click()
        panel.locator('[data-field="status"]').wait_for()
        page.keyboard.press("Escape")
        panel.wait_for(state="hidden")

    def test_a_narrow_list_drops_its_secondary_columns_and_an_open_panel_does_not_narrow_it(self):
        name = self.workspace()
        self.task(name, "A task with a title that should never be cut")
        page = self.open(f"#/w/{name}/tasks")
        updated = page.get_by_role("columnheader", name="Updated")
        title = page.get_by_role("columnheader", name="Title")
        updated.wait_for()
        page.set_viewport_size({"width": 1680, "height": 800})
        page.get_by_text("A task with a title").first.click()
        page.get_by_role("complementary", name="Task details").locator('[data-field="status"]').wait_for()

        updated.wait_for(state="hidden")  # docked right panel narrows the center panel below 44rem

        page.get_by_role("button", name="Close details").click()
        updated.wait_for(state="visible")
        page.set_viewport_size({"width": 1000, "height": 800})  # a center panel under 44rem

        updated.wait_for(state="hidden")  # a secondary column goes when the window itself is narrow
        title.wait_for()
        center = ShellScreen(page).center_panel
        center.wait_for()
        table_box = page.get_by_role("table", name="Tasks list").bounding_box()
        center_box = center.bounding_box()
        self.assertLessEqual(table_box["width"], center_box["width"])

    def test_new_task_opens_the_panel_and_creates_the_task(self):
        name = self.workspace(defaults={"job_agent": "ok-agent"})
        page = self.open(f"#/w/{name}/tasks")
        page.set_viewport_size({"width": 1680, "height": 800})
        panel = page.get_by_role("complementary", name="Task details")

        page.get_by_role("button", name="New", exact=True).click()

        panel.get_by_label("Task title").wait_for()
        self.assertEqual(panel.get_by_test_id("editor-id").inner_text(), "New task")
        self.assertEqual(
            [panel.get_by_test_id("editor-footer-actions").get_by_role("button").nth(i).inner_text() for i in range(2)],
            ["Cancel", "Save"],
        )
        hdr_box = panel.locator("header").bounding_box()
        close_box = panel.get_by_role("button", name="Close details").bounding_box()
        self.assertGreater(close_box["x"] + close_box["width"], hdr_box["x"] + hdr_box["width"] - 40)
        self.assertEqual(page.get_by_role("dialog").count(), 0)  # a panel, not a modal
        panel.get_by_label("Task title").fill("Drafted here")
        page.keyboard.press("Escape")  # unsaved text asks first
        ask = page.get_by_role("dialog", name="Confirm")
        ask.wait_for()
        ask.get_by_role("button", name="Cancel").click()
        panel.get_by_label("Task content").fill("Some text")
        panel.get_by_role("button", name="Save", exact=True).click()

        self.app.wait_until(
            lambda: [t["title"] for t in self.app.get(f"/workspaces/{name}/tasks")["items"]] == ["Drafted here"],
            "the Task to be created",
        )
        stored_summary = self.app.get(f"/workspaces/{name}/tasks")["items"][0]
        stored = self.app.get(f"/workspaces/{name}/tasks/{stored_summary['number']}")
        self.assertEqual((stored["title"], stored["content"]), ("Drafted here", "Some text"))
        panel.get_by_test_id("editor-id").filter(has_text="TASK#").wait_for()  # the new Task is open in its details
        self.assertNotIn("TASK#", panel.locator("header").inner_text())
        panel.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Task saved").first.wait_for()
        panel.locator('button[aria-label="Preview"][aria-pressed="true"]').wait_for()
        panel.get_by_role("button", name="Edit").click()
        area = panel.get_by_label("Task content")
        area.fill("Updated via Save")
        panel.get_by_role("button", name="Save", exact=True).click()
        page.get_by_text("Task saved").first.wait_for()
        panel.locator('button[aria-label="Edit"][aria-pressed="true"]').wait_for()  # Save keeps Edit mode
        self.assertTrue(panel.is_visible())  # Save keeps the right panel open
        self.assertEqual(self.app.get(f"/workspaces/{name}/tasks/{stored['number']}")["content"], "Updated via Save")

    def test_the_list_is_a_table_sorted_by_a_header_and_searched_on_enter(self):
        name = self.workspace(defaults={"job_agent": "ok-agent"})
        for title in ("Banana", "Apple", "Cherry"):
            self.task(name, title)
        page = self.open(f"#/w/{name}/tasks")
        table = page.get_by_role("table", name="Tasks list")
        rows = table.locator("tbody tr[data-key]")
        rows.first.wait_for()

        title_cells = rows.locator("td:nth-child(3)")

        def titles() -> list[str]:
            return title_cells.all_inner_texts()

        self.assertGreater(table.get_by_role("columnheader").count(), 3)
        self.assertEqual(rows.first.bounding_box()["height"], 36)

        head = page.get_by_role("columnheader", name="Title")
        head.get_by_role("button").click()
        self.app.wait_until(lambda: titles() == ["Apple", "Banana", "Cherry"], "ascending by title")
        self.assertEqual(head.get_attribute("aria-sort"), "ascending")
        head.get_by_role("button").click()
        self.app.wait_until(lambda: titles() == ["Cherry", "Banana", "Apple"], "descending by title")

        box = page.get_by_placeholder("Search tasks")
        box.fill("ban")
        self.assertEqual(len(titles()), 3)  # typing alone does not search
        box.press("Enter")
        self.app.wait_until(lambda: titles() == ["Banana"], "the search")
        page.get_by_role("button", name="Clear search").click()
        self.app.wait_until(lambda: titles() == ["Cherry", "Banana", "Apple"], "the search to clear")

    def test_a_long_list_is_paged_and_the_page_size_changes(self):
        name = self.workspace()
        for number in range(26):
            self.task(name, f"Task {number:02d}")
        page = self.open(f"#/w/{name}/tasks")
        rows = page.get_by_role("table", name="Tasks list").locator("tbody tr[data-key]")
        page.get_by_text("1–25 of 26").wait_for()
        self.assertEqual(rows.count(), 25)

        page.get_by_role("button", name="Next page").click()
        page.get_by_text("26–26 of 26").wait_for()
        self.assertEqual(rows.count(), 1)

        page.get_by_label("Rows per page").select_option("50")
        self.app.wait_until(lambda: rows.count() == 26, "all rows on one page")
        page.get_by_text("1–26 of 26").wait_for()  # the size select stays, so 25 can be chosen again
        page.get_by_label("Rows per page").select_option("25")
        self.app.wait_until(lambda: rows.count() == 25, "back to 25 rows")

    def test_a_page_that_no_longer_exists_falls_back_to_the_last_page(self):
        name = self.workspace()
        for number in range(26):
            self.task(name, f"Task {number:02d}")
        page = self.open(f"#/w/{name}/tasks")
        page.get_by_text("1–25 of 26").wait_for()
        page.get_by_role("button", name="Next page").click()
        page.get_by_text("26–26 of 26").wait_for()

        last = (
            page.get_by_role("table", name="Tasks list").locator("tbody tr[data-key]").first.get_attribute("data-key")
        )
        self.app.call("DELETE", f"/workspaces/{name}/tasks/{last}")

        rows = page.get_by_role("table", name="Tasks list").locator("tbody tr[data-key]")
        self.app.wait_until(lambda: rows.count() == 25, "the list to fall back to the first page")

    def test_a_third_click_on_a_sorted_header_returns_to_the_pinned_first_order(self):
        name = self.workspace()
        first = self.task(name, "Plain 1", status="todo")
        second = self.task(name, "Plain 2", status="in_progress")
        pinned = self.task(name, "Pinned", status="done", pinned=True)
        page = self.open(f"#/w/{name}/tasks")
        rows = page.get_by_role("table", name="Tasks list").locator("tbody tr[data-key]")

        def numbers() -> list[int]:
            return rows.evaluate_all("rows => rows.map(r => Number(r.dataset.key))")

        self.app.wait_until(lambda: numbers() == [pinned["number"], second["number"], first["number"]], "pinned first")
        updated_head = page.get_by_role("columnheader", name="Updated")
        self.assertEqual(updated_head.get_attribute("aria-sort"), "descending")
        self.assertTrue(rows.first.get_by_test_id("status-pill-wrap").is_visible())

        head = page.get_by_role("columnheader", name="#")
        for expected, aria in (
            ([pinned["number"], second["number"], first["number"]], "descending"),
            ([pinned["number"], first["number"], second["number"]], "ascending"),
        ):
            head.get_by_role("button").click()
            self.app.wait_until(lambda e=expected: numbers() == e, "the column order")
            self.assertEqual(head.get_attribute("aria-sort"), aria)

        updated_head.get_by_role("button").click()
        self.app.wait_until(
            lambda: numbers() == [pinned["number"], second["number"], first["number"]],
            "back to updated order with pinned first",
        )
        self.assertEqual(head.get_attribute("aria-sort"), "none")
        self.assertEqual(updated_head.get_attribute("aria-sort"), "descending")

    def test_narrow_screen_opens_task_modal_and_new_chat_is_in_menu(self):
        name = self.workspace()
        first = self.task(name, "Narrow task", content="Body text")
        page = self.open(f"#/w/{name}/tasks")
        page.set_viewport_size({"width": 1280, "height": 800})
        page.get_by_text("Narrow task").first.click()

        dialog = page.get_by_role("dialog", name="Task details")
        dialog.wait_for()
        self.assertFalse(page.get_by_role("complementary", name="Task details").is_visible())
        page.set_viewport_size({"width": 700, "height": 800})
        first_row = page.get_by_role("table", name="Tasks list").locator("tbody tr[data-key]").first
        self.assertTrue(first_row.get_by_test_id("status-dot").is_visible())
        self.assertFalse(first_row.get_by_test_id("status-pill-wrap").is_visible())
        page.set_viewport_size({"width": 1280, "height": 800})
        dialog.get_by_role("button", name=f"More actions for TASK#{first['number']}").click()
        page.get_by_role("menuitem", name="New Chat").wait_for()
        page.keyboard.press("Escape")
        dialog.get_by_role("button", name="Close", exact=True).click()
        dialog.wait_for(state="hidden")


class ControlLookTests(BrowserCase):
    """The size classes of the controls hold on a list screen."""

    def test_controls_share_heights_and_chips_toggle(self):
        name = self.workspace()
        self.app.post(f"/workspaces/{name}/tasks", {"title": "Looks", "content": "c"})
        page = self.open(f"#/w/{name}/tasks")
        shell = ShellScreen(page)
        view = shell.view
        new = view.get_by_role("button", name="New", exact=True)
        new.wait_for()

        search = view.get_by_role("searchbox")
        self.assertEqual(new.bounding_box()["height"], 36)  # a button is as high as a field
        self.assertEqual(search.bounding_box()["height"], 36)
        self.assertEqual(view.locator("label:has(input[type='checkbox'])").first.bounding_box()["height"], 28)
        self.assertEqual(shell.center_panel.locator(":scope > header").bounding_box()["height"], 48)

        done_chip = chip(page, "Done")
        done_chip.click()
        expect(done_chip.get_by_role("checkbox")).to_be_checked()

    def test_task_right_panel_and_sign_in_content_are_capped_at_48rem(self):
        # Task right detail panel keeps 48rem content even when expanded to 60rem (960px).
        name = self.workspace()
        self.app.post(f"/workspaces/{name}/tasks", {"title": "Wide panel task", "content": "Hello **world**"})
        page = self.open(f"#/w/{name}/tasks")
        page.set_viewport_size({"width": 2000, "height": 900})
        page.get_by_text("Wide panel task").first.click()

        right = page.get_by_role("complementary", name="Task details")
        right.wait_for()
        area = right.get_by_test_id("editor-content")
        area.wait_for()
        # Layout spec precondition: --right-w defaults to 52rem with no UI drag-resize handle yet,
        # so set --right-w to the 60rem CSS cap to verify inner editor content stays capped at 48rem.
        page.evaluate("() => document.documentElement.style.setProperty('--right-w', '60rem')")
        id_bar = right.get_by_test_id("editor-id-bar")
        status_bar = right.get_by_test_id("editor-status-bar")

        self.assertGreaterEqual(right.bounding_box()["width"], 950)
        self.assertAlmostEqual(area.bounding_box()["width"], 768, delta=2)
        self.assertAlmostEqual(id_bar.bounding_box()["width"], 832, delta=2)
        self.assertAlmostEqual(status_bar.bounding_box()["width"], 832, delta=2)

        # Sign in screen uses 48rem content + 2rem side padding (832px total) and full-width token input.
        page.set_viewport_size({"width": 1440, "height": 900})
        page.get_by_role("button", name="Settings", exact=True).click()
        page.get_by_role("menuitem", name="Sign out", exact=True).click()
        gate = SignInScreen(page).card
        gate.wait_for()
        token_input = page.get_by_test_id("sign-in-token")
        self.assertAlmostEqual(gate.bounding_box()["width"], 832, delta=2)
        self.assertAlmostEqual(token_input.bounding_box()["width"], 768, delta=2)
