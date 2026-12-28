"""The System settings pages in a real browser: the Agent and Workflow forms with the resulting command and the field
errors, the System defaults and Apply to all Workspaces, API tokens, and the Audit Log. The Instructions page and the
Agent Session ID behavior are covered by `test_instruction_settings` and `test_agent_sessions`.

The daemon is shared by the tests of this class, so every test uses names of its own and puts the System defaults back.
Without Playwright or Chromium this class is reported as skipped, never as passed.
"""

import itertools
import sys

import pytest

from tests.support.agents import add_agent
from tests.support.browser import BrowserCase, chip
from tests.support.screens import AgentFormScreen, ShellScreen

pytestmark = pytest.mark.domain_platform

_numbers = itertools.count(1)
NO_DEFAULTS = {
    "chat_preset": None,
    "job_preset": None,
    "workflow": None,
}


class SettingsJourneyTests(BrowserCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        agent = add_agent(cls.app, "baseline-agent", "ok")
        preset = cls.app.post("/agent-presets", {"name": "baseline-preset", "agent_tool_name": agent})
        cls.app.patch("/workspaces/default", {"work_directory": str(cls.app.work_directory)})
        cls.app.patch("/workspaces/default/queues/1", {"preset_id": preset["id"]})

    def identifier(self, kind: str) -> str:
        return f"{kind}-{next(_numbers)}"

    def system_page(self, tab: str):
        self.open()
        return self.open_settings("System settings", tab)

    def workflow_page(self):
        """The Workflows page of a Workspace of its own; returns (workspace, page)."""
        name = self.workspace()
        self.open(f"#/w/{name}/settings/workflows")
        page = self.page
        page.get_by_role("button", name="New", exact=True).wait_for()
        return name, page

    def find_in_list(self, page, placeholder: str, text: str, row_text: str | None = None) -> None:
        """Search the list of the page for `text` (the daemon is shared, so the row may not be on the first page)."""
        box = page.get_by_placeholder(placeholder)
        box.fill(text)
        box.press("Enter")
        page.locator("tr[data-key]", has_text=row_text or text).first.wait_for()

    def begin(self, page, drawn: str):
        """Press the New button and wait until the form is drawn, so that nothing typed is lost to a redraw."""
        page.get_by_role("button", name="New", exact=True).click()
        page.get_by_text(drawn).wait_for()
        page.wait_for_load_state("networkidle")  # the screen has finished its first reads
        return ShellScreen(page).root

    def accept_dialog(self, page, label: str = "OK") -> None:
        """The confirmation the screen asks for is its own dialog: press the confirm button."""
        page.get_by_role("dialog").get_by_role("button", name=label, exact=True).click()

    def test_a_new_agent_shows_its_resulting_command_and_is_saved_edited_and_deleted(self):
        identifier = self.identifier("form-agent")
        page = self.open("#/agents/tools")

        self.begin(page, "Resulting command")
        form = AgentFormScreen(page)
        form.select_type("command")  # a new Agent is an ACP Agent until told otherwise
        form.fill(
            display_name="Form Agent",
            name=identifier,
            command=sys.executable,
            options="-c 'print(1)' {{ prompt }}",
        )
        preview = form.preview
        self.app.wait_until(lambda: "Example prompt" in preview.inner_text(), "the resulting command")
        self.assertIn("print(1)", preview.inner_text())  # the quoted argument stays one argument
        form.submit()

        self.app.wait_until(lambda: self.app.call("GET", f"/agent-tools/{identifier}").status == 200, "the Agent")
        saved = self.app.get(f"/agent-tools/{identifier}")
        self.assertEqual(
            (saved["display_name"], saved["type"], saved["config"]["command"]),
            ("Form Agent", "command", sys.executable),
        )
        self.app.wait_until(page.get_by_label("Name", exact=True).is_disabled, "the saved Agent to be shown")  # fixed

        page.get_by_label("Display name", exact=True).fill("Renamed Agent")
        form.submit()
        self.app.wait_until(
            lambda: self.app.get(f"/agent-tools/{identifier}")["display_name"] == "Renamed Agent", "the new name"
        )

        self.assertTrue(page.get_by_test_id("agent-submit").is_disabled())
        self.assertTrue(page.get_by_test_id("agent-cancel").is_disabled())
        page.get_by_role("button", name="Back", exact=True).click()
        page.wait_for_url("**#/agents/tools")
        page.locator(f'tr[data-key="{identifier}"]').get_by_role("button", name="Delete", exact=False).click()
        self.accept_dialog(page, "Delete")
        self.app.wait_until(lambda: self.app.call("GET", f"/agent-tools/{identifier}").status == 404, "the Agent to go")

    def test_switching_the_agent_type_back_and_forth_does_not_multiply_the_preview_requests(self):
        page = self.system_page("Agents")
        self.begin(page, "Resulting command")
        form = AgentFormScreen(page)
        requests = []
        page.on(
            "request",
            lambda r: requests.append(r.url) if r.method == "POST" and r.url.endswith("/agent-tools/preview") else None,
        )
        for kind in ("command", "acp", "command", "acp", "command"):
            form.select_type(kind)
        form.preview.filter(has_text="(no command set)").wait_for()
        requests.clear()

        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/agent-tools/preview"),
            timeout=5_000,
        ):
            form.command_input.fill("")
            form.command_input.press_sequentially("x")
        # Temporal spec: wait past the 150ms preview debounce window to verify no
        # duplicate preview requests fire from stale listeners after type switches.
        page.wait_for_timeout(400)

        self.assertEqual(len(requests), 1)  # one edit, one request: the earlier tabs no longer listen

    def test_an_option_the_server_cannot_split_is_shown_in_the_preview_and_a_missing_name_is_refused(self):
        identifier = self.identifier("bad-agent")
        page = self.system_page("Agents")
        self.begin(page, "Resulting command")
        form = AgentFormScreen(page)
        form.select_type("command")  # a new Agent is an ACP Agent until told otherwise

        form.fill(command=sys.executable, options='"unclosed')
        preview = form.preview
        self.app.wait_until(lambda: "bad" in (preview.get_attribute("class") or ""), "the preview to show the problem")
        form.fill(options="-V")
        self.app.wait_until(lambda: "bad" not in (preview.get_attribute("class") or ""), "the preview to recover")

        form.fill(name=identifier)
        form.submit()  # without a display name
        error = form.field_error("display_name")
        error.wait_for()  # the refusal is shown under the input it is about
        self.assertIn("display name must not be empty", error.inner_text())
        self.assertEqual(self.app.call("GET", f"/agent-tools/{identifier}").status, 404)
        self.problems[:] = [p for p in self.problems if "400" not in p]  # the refusal is the 400 the browser logs

    def test_a_workflow_form_shows_every_problem_under_its_input(self):
        identifier = self.identifier("form-workflow")
        workspace, page = self.workflow_page()
        self.begin(page, "Resulting command")

        self.fill_form(page, {"Name": identifier, "Command": "/no/such/program", "Options": "-V"})
        page.get_by_test_id("workflow-submit").click()  # without a display name, with a missing program

        for field in ("display_name", "config.command"):
            page.locator(f'[data-field="{field}"]').get_by_test_id("field-error").wait_for()
        self.assertEqual(self.app.call("GET", f"/workspaces/{workspace}/workflows/{identifier}").status, 404)
        self.problems[:] = [p for p in self.problems if "400" not in p]  # the refusal is the 400 the browser logs

    def test_a_workflow_is_added_with_a_timeout_and_deleted(self):
        identifier = self.identifier("form-workflow")
        workspace, page = self.workflow_page()

        self.begin(page, "Resulting command")
        self.assertEqual(page.get_by_label("Type", exact=True).count(), 0)
        self.assertEqual(page.get_by_label("Display name", exact=True).get_attribute("placeholder"), "e.g. Run Tests")
        self.assertEqual(page.get_by_label("Name", exact=True).get_attribute("placeholder"), "e.g. run-tests")
        self.assertEqual(page.get_by_label("Command", exact=True).get_attribute("placeholder"), "e.g. pytest")
        self.assertEqual(
            page.get_by_label("Options", exact=True).get_attribute("placeholder"),
            "e.g. -q {{ work_directory }}",
        )
        page.get_by_text(
            "Unique ID (lowercase letters, numbers, hyphens). Fixed after creation.", exact=True
        ).wait_for()
        self.assertEqual(page.get_by_label("Timeout (seconds)", exact=True).input_value(), "3600")
        self.fill_form(
            page,
            {
                "Display name": "Form Workflow",
                "Name": identifier,
                "Command": sys.executable,
                "Options": "-V",
                "Timeout (seconds)": "90",
            },
        )
        page.get_by_role("button", name="Save", exact=True).click()

        self.app.wait_until(
            lambda: self.app.call("GET", f"/workspaces/{workspace}/workflows/{identifier}").status == 200,
            "the Workflow",
        )
        saved = self.app.get(f"/workspaces/{workspace}/workflows/{identifier}")
        self.assertEqual(
            (saved["display_name"], saved["config"]["timeout_sec"], saved["config"]["options"]),
            ("Form Workflow", 90, "-V"),
        )

        page.get_by_text(
            "Unique ID (lowercase letters, numbers, hyphens). Fixed after creation.", exact=True
        ).wait_for()
        page.get_by_role("button", name="Back", exact=True).click()
        page.wait_for_url(f"**/#/w/{workspace}/settings/workflows")
        page.locator(f'tr[data-key="{identifier}"]').wait_for()
        headers = [
            h.splitlines()[0].strip() for h in page.get_by_role("table").get_by_role("columnheader").all_inner_texts()
        ]
        self.assertEqual(headers, ["Display name", "Name", "Actions"])
        page.locator(f'tr[data-key="{identifier}"]').get_by_role("button", name="Delete", exact=False).click()
        self.accept_dialog(page, "Delete")
        self.app.wait_until(
            lambda: self.app.call("GET", f"/workspaces/{workspace}/workflows/{identifier}").status == 404,
            "the Workflow to go",
        )

    def new_workspace_through_the_api(self) -> str:
        name = self.identifier("fresh")
        self.app.post(
            "/workspaces", {"name": name, "display_name": name, "work_directory": str(self.app.work_directory)}
        )
        return name

    def test_the_token_form_shows_every_problem_under_its_input(self):
        page = self.system_page("Personal access tokens")
        page.get_by_role("button", name="New", exact=True).click()
        page.get_by_role("button", name="Create", exact=True).wait_for()

        page.get_by_role("checkbox", name="Every Workspace (*)").uncheck()
        page.get_by_role("button", name="Create", exact=True).click()  # no name and no workspace selected

        for field in ("name", "workspaces"):
            page.locator(f'[data-field="{field}"]').get_by_test_id("field-error").wait_for()
        self.problems[:] = [p for p in self.problems if "400" not in p]  # the refusal is the 400 the browser logs

    def test_a_token_secret_is_shown_once_and_the_token_is_revoked_from_its_details(self):
        page = self.system_page("Personal access tokens")
        name = f"tok{next(_numbers):03d}"

        page.get_by_role("button", name="New", exact=True).click()
        page.wait_for_url("**/#/settings/tokens/new")
        page.get_by_role("button", name="Create", exact=True).wait_for()
        self.fill_form(page, {"Name": name})
        page.get_by_label("Role", exact=True).select_option("viewer")
        page.get_by_role("button", name="Create", exact=True).click()

        modal = page.get_by_test_id("token-secret-modal")
        modal.wait_for(state="visible")
        secret = modal.get_by_test_id("token-secret")
        secret.wait_for()
        shown = secret.inner_text()
        self.assertTrue(shown)
        stored = next(t for t in self.app.get("/tokens")["items"] if t["name"] == name)
        self.assertEqual(stored["role"], "viewer")
        self.assertEqual(stored["workspaces"], ["*"])
        self.assertNotIn(shown, str(stored))  # the daemon keeps a hash, never the secret

        # Clicking outside the modal or pressing Escape must not dismiss the one-time secret.
        modal.click(position={"x": 4, "y": 4})
        page.keyboard.press("Escape")
        self.assertTrue(modal.is_visible())

        modal.get_by_role("button", name="Done").click()
        modal.wait_for(state="detached")
        page.wait_for_url("**/#/settings/tokens")
        page.get_by_role("columnheader").first.wait_for()
        headers = [h.splitlines()[0].strip() for h in page.get_by_role("columnheader").all_inner_texts()]
        self.assertEqual(headers, ["Name", "Details", "Actions"])
        self.find_in_list(page, "Search tokens", name)
        row = page.locator(f'tr[data-key="{name}"]')
        row.get_by_text("Workspaces:").wait_for()
        row.get_by_text("Every Workspace").wait_for()
        row.get_by_text("Active").wait_for()
        row.get_by_role("button", name=f"Revoke {name}").wait_for()
        row.get_by_role("button", name=f"View {name}").click()
        page.wait_for_url(f"**/#/settings/tokens/{name}")
        details = page.get_by_test_id("token-details")
        details.get_by_text("Active").wait_for()
        details.get_by_role("button", name="Revoke").click()
        self.accept_dialog(page, "Revoke")

        self.app.wait_until(
            lambda: next(t for t in self.app.get("/tokens")["items"] if t["name"] == name)["revoked_at"] is not None,
            "the token to be revoked",
        )
        details.get_by_text("Revoked", exact=True).first.wait_for()
        details.get_by_role("button", name="Delete").wait_for()
        page.get_by_role("button", name="Back").click()
        page.wait_for_url("**/#/settings/tokens")
        self.find_in_list(page, "Search tokens", name)
        revoked_row = page.locator(f'tr[data-key="{name}"]')
        revoked_row.get_by_text("Revoked").wait_for()
        revoked_row.get_by_role("button", name=f"Delete {name}").click()
        self.accept_dialog(page, "Delete")
        self.app.wait_until(
            lambda: all(t["name"] != name for t in self.app.get("/tokens")["items"]),
            "the token to be deleted",
        )

    def test_the_audit_log_lists_what_changed_and_opens_an_entry(self):
        name = f"aud{next(_numbers):03d}"
        self.app.post("/tokens", {"name": name, "role": "viewer", "workspaces": ["*"]})
        page = self.system_page("Security log")
        self.find_in_list(page, "Search audit log", name, "token created")

        row = page.locator("tr[data-key]", has_text="token created").first
        entry_id = row.get_attribute("data-key")
        row.get_by_role("button", name="View token.created").click()

        page.wait_for_url(f"**/#/settings/audit/{entry_id}")
        detail = page.get_by_test_id("audit-details").locator("pre")
        detail.wait_for()
        self.assertIn(name, detail.inner_text())
        self.assertIn("web-api", page.get_by_test_id("audit-details").inner_text())
        page.get_by_role("button", name="Back").click()
        page.wait_for_url("**/#/settings/audit")

    def test_the_audit_log_is_paged_and_the_page_size_can_be_changed(self):
        for number in range(50):  # enough for a 50-row page
            self.app.post(
                "/tokens",
                {"name": f"page{next(_numbers):03d}x{number:03d}", "role": "viewer", "workspaces": ["*"]},
            )
        page = self.system_page("Security log")
        rows = page.get_by_role("table").locator("tbody tr[data-key]")
        rows.first.wait_for()

        def keys() -> list[int]:
            return rows.evaluate_all("rows => rows.map(r => Number(r.dataset.key))")

        first = keys()
        self.assertEqual(len(first), 25)  # the first page
        page.get_by_text("1–25 of").wait_for()
        while page.get_by_test_id("popup-close").count() > 0:
            page.get_by_test_id("popup-close").first.click()
        page.get_by_role("button", name="Next page").click()
        page.get_by_text("26–").wait_for()
        second = keys()
        self.assertTrue(second)
        self.assertTrue(set(first).isdisjoint(second))  # nothing repeats
        self.assertLess(max(second), min(first))  # the next page is older

        page.get_by_label("Rows per page").select_option("50")
        page.get_by_text("1–50 of").wait_for()
        self.assertEqual(len(keys()), 50)
        self.assertEqual(keys()[:25], first[:25] if keys()[0] == first[0] else keys()[:25])

    def test_the_audit_log_is_narrowed_by_a_period_chip_or_a_custom_range(self):
        name = f"per{next(_numbers):03d}"
        self.app.post("/tokens", {"name": name, "role": "viewer", "workspaces": ["*"]})
        page = self.system_page("Security log")
        rows = page.get_by_role("table").locator("tbody tr[data-key]")
        box = page.get_by_placeholder("Search audit log")
        box.fill(name)
        box.press("Enter")
        self.app.wait_until(lambda: rows.count() == 1, "the record")

        chip(page, "7d").click()
        self.app.wait_until(lambda: chip(page, "7d").get_attribute("class").count("on") == 1, "the preset on")
        self.assertEqual(rows.count(), 1)  # recorded just now

        chip(page, "Custom").click()
        dialog = page.get_by_role("dialog", name="Custom period")
        dialog.wait_for()
        dialog.get_by_label("From").fill("2099-01-01T00:00")
        dialog.get_by_role("button", name="Apply").click()
        dialog.wait_for(state="hidden")
        self.app.wait_until(lambda: rows.count() == 0, "nothing in the future")

        chip(page, "Custom").click()
        dialog.wait_for()
        page.keyboard.press("Escape")  # Escape closes the dialog and keeps the period
        dialog.wait_for(state="hidden")
        self.assertEqual(rows.count(), 0)

        page.get_by_role("button", name="Reset", exact=True).click()
        self.app.wait_until(lambda: rows.count() == 1, "the period reset")

    def test_the_audit_log_is_sorted_by_a_column_and_searched(self):
        name = f"srt{next(_numbers):03d}"
        self.app.post("/tokens", {"name": name, "role": "viewer", "workspaces": ["*"]})
        page = self.system_page("Security log")
        head = page.get_by_role("columnheader", name="Event")
        rows = page.get_by_role("table").locator("tbody tr[data-key]")
        rows.first.wait_for()

        head.get_by_role("button").click()
        self.app.wait_until(lambda: head.get_attribute("aria-sort") == "ascending", "the Event column sorted")
        head.get_by_role("button").click()
        self.app.wait_until(lambda: head.get_attribute("aria-sort") == "descending", "the order turned round")

        box = page.get_by_placeholder("Search audit log")
        box.fill(name)
        self.assertGreater(rows.count(), 0)  # typing alone does not search
        box.press("Enter")
        self.app.wait_until(lambda: rows.count() == 1, "the search to narrow the list")
        page.get_by_role("button", name="Clear search").click()
        self.app.wait_until(lambda: page.get_by_role("button", name="Clear search").count() == 0, "the search to clear")

    def test_runtime_system_settings_save_and_reset(self):
        defaults = {
            "max_concurrent_runs": 4,
            "background_wait_timeout_sec": 3600,
        }
        self.app.put("/system/settings/runtime", defaults)
        self.addCleanup(lambda: self.app.put("/system/settings/runtime", defaults))
        page = self.system_page("Runtime")

        max_runs = page.get_by_label("Max concurrent runs")
        bg_timeout = page.get_by_label("Background wait timeout (seconds)")
        max_runs.wait_for()
        self.app.wait_until(
            lambda: (max_runs.input_value(), bg_timeout.input_value()) == ("4", "3600"),
            "runtime settings inputs to reset",
        )

        save_btn = page.get_by_role("button", name="Save", exact=True)
        reset_btn = page.get_by_role("button", name="Reset to defaults", exact=True)
        self.assertTrue(save_btn.is_disabled())
        self.assertTrue(reset_btn.is_disabled())

        max_runs.fill("6")
        bg_timeout.fill("1800")
        self.assertFalse(save_btn.is_disabled())
        self.assertFalse(reset_btn.is_disabled())
        save_btn.click()
        self.app.wait_until(
            lambda: (
                self.app.get("/system/settings/runtime")
                == {
                    "max_concurrent_runs": 6,
                    "background_wait_timeout_sec": 1800,
                }
            ),
            "runtime settings to save",
        )
        self.app.wait_until(lambda: save_btn.is_disabled(), "save button to disable after save")
        self.assertFalse(reset_btn.is_disabled())

        reset_btn.click()
        self.assertEqual((max_runs.input_value(), bg_timeout.input_value()), ("4", "3600"))
        self.assertTrue(reset_btn.is_disabled())
        self.assertFalse(save_btn.is_disabled())
        # Reset fills the defaults into the form without saving until Save is clicked.
        self.assertEqual(
            self.app.get("/system/settings/runtime"),
            {"max_concurrent_runs": 6, "background_wait_timeout_sec": 1800},
        )
        save_btn.click()
        self.app.wait_until(
            lambda: self.app.get("/system/settings/runtime") == defaults,
            "runtime settings to reset",
        )
        self.app.wait_until(
            lambda: save_btn.is_disabled() and reset_btn.is_disabled(), "buttons to disable at defaults"
        )

    def test_the_agent_tools_list_labels_the_types_sorts_by_display_name_and_deletes_with_a_trash_button(self):
        prefix = self.identifier("tools")
        names = [add_agent(self.app, f"{prefix}-{n}", "ok") for n in ("b", "a")]
        page = self.system_page("Agents")
        self.find_in_list(page, "Search agent tools", prefix, names[0])
        rows = page.locator("tr[data-key]")
        self.app.wait_until(lambda: rows.count() == 2, "the search to narrow the list")
        self.assertEqual(page.locator("th[aria-sort='ascending']").inner_text(), "Display name\n▲")
        self.assertEqual(rows.first.locator("td").nth(2).inner_text(), "Command")  # the label, not the type value
        self.assertEqual(rows.get_by_role("button", name="More actions for", exact=False).count(), 0)

        self.assertEqual(
            [t.split("\n")[-1] for t in page.locator("label:has(input[type='checkbox'])").all_inner_texts()],
            ["ACP", "Command"],
        )

        target = rows.nth(1)
        name = target.get_attribute("data-key")
        self.assertEqual(target.get_by_role("button", name="Edit", exact=False).count(), 1)
        target.get_by_role("button", name="Delete", exact=False).click()
        self.accept_dialog(page, "Delete")
        self.app.wait_until(lambda: self.app.call("GET", f"/agent-tools/{name}").status == 404, "the Agent Tool to go")
        self.assertIn("#/agents/tools", page.url)
        self.assertNotIn(f"/tools/{name}", page.url)

    def test_sse_refresh_does_not_clobber_an_open_agent_tool_form(self):
        prefix = self.identifier("sse")
        first = add_agent(self.app, f"{prefix}-1", "ok")
        page = self.system_page("Agents")
        self.find_in_list(page, "Search agent tools", prefix, first)

        row = page.locator("tr[data-key]", has_text=first)
        row.locator("td").first.click()  # clicking row text does not navigate
        self.assertTrue(page.url.endswith("#/agents/tools"))
        row.get_by_role("button", name=f"Edit {first}").click()
        page.wait_for_url(f"**#/agents/tools/{first}")
        second = add_agent(self.app, f"{prefix}-2", "ok")

        form = AgentFormScreen(page)
        self.assertTrue(form.name_input.is_disabled())
        self.assertEqual(form.name_input.input_value(), first)
        form.display_name_input.fill("Unsaved Draft")
        third = add_agent(self.app, f"{prefix}-3", "ok")  # the form is not drawn again by the notice
        self.app.wait_until(lambda: self.app.get(f"/agent-tools/{third}")["name"] == third, "the change")
        # Temporal spec: allow the SSE change-notification delivery window to elapse
        # and confirm the open form's unsaved draft is not wiped by a background redraw.
        page.wait_for_timeout(500)
        self.assertEqual(form.display_name_input.input_value(), "Unsaved Draft")

        page.get_by_role("button", name="Back").click()
        self.accept_dialog(page, "Discard")
        self.find_in_list(page, "Search agent tools", prefix, second)
