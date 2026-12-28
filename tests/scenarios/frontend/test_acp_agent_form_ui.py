"""ACP Agent configuration form and job agent picker browser scenarios."""

import sys

import pytest

from tests.support.agents import add_acp_agent
from tests.support.browser import BrowserCase
from tests.support.screens import AgentFormScreen

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_agent_acl]


class AcpAgentFormTests(BrowserCase):
    background_automation = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.app.patch("/workspaces/default", {"work_directory": str(cls.app.work_directory)})

    def open_new_acp_form(self, page) -> AgentFormScreen:
        form = AgentFormScreen(page)
        page.get_by_role("button", name="New", exact=True).click()
        form.display_name_input.wait_for(state="visible")
        form.select_type("acp")
        return form

    def test_the_form_shows_only_the_command_and_its_arguments_and_saves_an_acp_agent(self):
        page = self.open()
        self.open_settings("System settings", "Agents")
        form = self.open_new_acp_form(page)

        self.assertEqual(form.tabs.count(), 0)
        config_section = form.panel.get_by_test_id("agent-config-section")
        connection_section = form.panel.get_by_test_id("agent-connection-section")
        self.assertTrue(config_section.get_by_text("Session configs").is_visible())
        self.assertTrue(connection_section.get_by_text("Connection", exact=True).is_visible())
        self.assertLess(config_section.bounding_box()["y"], connection_section.bounding_box()["y"])
        form.fill(display_name="Antigravity", name="acp-form", command=sys.executable, options="-c 'print(1)'")
        form.submit()

        self.app.wait_until(
            lambda: self.app.call("GET", "/agent-tools/acp-form").status == 200, "the Agent to be saved"
        )
        saved = self.app.get("/agent-tools/acp-form")
        self.assertEqual(
            (saved["type"], saved["config"]["command"], saved["config"]["options"]),
            ("acp", sys.executable, "-c 'print(1)'"),
        )
        self.assertNotIn("resume_command", saved["config"])

    def test_configs_are_added_edited_deleted_saved_and_shown_again(self):
        page = self.open()
        self.open_settings("System settings", "Agents")
        form = self.open_new_acp_form(page)
        form.fill(display_name="Configured", name="acp-config", command=sys.executable)
        self.assertEqual(form.config_rows.count(), 1)
        form.config_rows.first.get_by_text("Default").wait_for()
        self.assertTrue(form.config_rows.first.get_by_test_id("config-delete").is_disabled())

        form.panel.get_by_test_id("config-add").click()  # a bad entry is reported in the dialog and nothing is added
        dialog = page.get_by_role("dialog", name="Add config")
        dialog.get_by_test_id("config-save").click()
        dialog.get_by_test_id("field-error").filter(has_text="Name is required").wait_for()
        dialog.get_by_test_id("config-name").fill("Auto")
        dialog.get_by_test_id("config-settings").fill("{mode: auto}")
        dialog.get_by_test_id("config-save").click()
        dialog.get_by_test_id("field-error").filter(has_text="Not valid JSON").wait_for()
        dialog.get_by_test_id("config-settings").fill('["mode"]')
        dialog.get_by_test_id("config-save").click()
        dialog.get_by_test_id("field-error").filter(has_text="JSON object").wait_for()
        dialog.get_by_test_id("config-settings").fill('{"mode": "auto"}')
        dialog.get_by_test_id("config-save").click()
        dialog.wait_for(state="hidden")
        self.assertEqual(form.config_rows.count(), 2)
        form.config_rows.first.get_by_test_id("config-delete").click()  # remove initial Default
        page.get_by_role("dialog").get_by_role("button", name="Delete", exact=True).click()
        self.assertEqual(form.config_rows.count(), 1)

        form.add_config("Plain", "")
        form.panel.get_by_test_id("config-add").click()  # the same name twice is refused
        page.get_by_test_id("config-name").fill("Plain")
        page.get_by_test_id("config-save").click()
        page.get_by_test_id("field-error").filter(has_text="already exists").wait_for()
        page.get_by_role("dialog", name="Add config").get_by_role("button", name="Cancel").click()
        form.add_config("Third", '{"mode": "plan"}')
        form.config_rows.nth(2).get_by_test_id("config-delete").click()
        page.get_by_role("dialog").get_by_role("button", name="Delete", exact=True).click()
        self.assertEqual(form.config_rows.count(), 2)

        # The inputs remain intact on the unified form after editing configs.
        self.assertEqual(form.display_name_input.input_value(), "Configured")
        form.submit()
        self.app.wait_until(
            lambda: self.app.call("GET", "/agent-tools/acp-config").status == 200, "the Agent to be saved"
        )
        saved = self.app.get("/agent-tools/acp-config")["config"]
        self.assertEqual(
            saved["configs"],
            [{"name": "Auto", "session_settings": {"mode": "auto"}}, {"name": "Plain", "session_settings": {}}],
        )

        page.reload()  # the page stays on the Edit form of the saved Agent Tool
        form = AgentFormScreen(page)
        form.config_rows.first.wait_for()
        self.assertEqual(form.config_rows.count(), 2)
        form.config_rows.first.get_by_test_id("config-edit").click()
        page.get_by_test_id("config-name").fill("Automatic")
        page.get_by_test_id("config-save").click()
        form.config_rows.first.get_by_text("Automatic").wait_for()

    def test_the_last_connection_test_is_saved_with_the_agent_and_shown_when_it_is_edited(self):
        identifier = add_acp_agent(
            self.app,
            "probe-saved",
            {"session_extra": {"modes": {"currentModeId": "default", "availableModes": [{"id": "auto"}]}}},
        )
        command = self.app.get(f"/agent-tools/{identifier}")["config"]["command"]
        page = self.open()
        self.open_settings("System settings", "Agents")
        page.locator("tr[data-key]", has_text=identifier).get_by_role("button", name=f"Edit {identifier}").click()
        form = AgentFormScreen(page)
        probe_details = form.panel.get_by_test_id("agent-probe-details")
        self.assertTrue(probe_details.is_hidden())  # nothing was tested yet

        form.probe_button.click()
        form.panel.get_by_test_id("agent-probe-status").get_by_text("Connected").wait_for()
        self.assertIsNone(probe_details.get_attribute("open"))
        probe_details.locator("summary").click()
        form.probe_result.get_by_text('"currentModeId": "default"').wait_for()
        form.probe_tested.filter(has_text="Last tested:").wait_for()
        # The probe result stays visible on the unified form before saving.
        form.panel.get_by_test_id("agent-probe-status").get_by_text("Connected").wait_for()
        form.probe_result.get_by_text('"currentModeId": "default"').wait_for()
        form.submit()
        self.app.wait_until(
            lambda: (self.app.get(f"/agent-tools/{identifier}")["config"]["probe_result"] or {}).get("ok") is True,
            "the test result to be saved",
        )
        stored = self.app.get(f"/agent-tools/{identifier}")["config"]["probe_result"]
        self.assertTrue(stored["tested_at"])

        page.reload()  # the page stays on the Edit form of the saved Agent Tool
        form = AgentFormScreen(page)
        probe_details = form.panel.get_by_test_id("agent-probe-details")
        form.panel.get_by_test_id("agent-probe-status").get_by_text("Connected").wait_for()
        self.assertIsNone(probe_details.get_attribute("open"))
        probe_details.locator("summary").click()
        form.probe_result.get_by_text('"currentModeId": "default"').wait_for()
        form.probe_tested.filter(has_text="Last tested:").wait_for()
        self.assertEqual(command, self.app.get(f"/agent-tools/{identifier}")["config"]["command"])

    def test_a_command_agent_disables_acp_controls_and_keeps_placeholders_and_variables(self):
        page = self.open()
        self.open_settings("System settings", "Agents")
        form = self.open_new_acp_form(page)
        form.fill(display_name="Kept", command="/some/cli", options="acp")
        self.assertTrue(form.panel.get_by_test_id("agent-connection-section").is_visible())
        self.assertTrue(form.panel.get_by_test_id("agent-config-section").is_visible())
        self.assertFalse(form.probe_button.is_disabled())
        self.assertFalse(form.panel.get_by_test_id("config-add").is_disabled())
        self.assertFalse(form.config_rows.first.get_by_test_id("config-edit").is_disabled())
        acp_placeholder = form.command_input.get_attribute("placeholder")
        self.assertTrue(form.panel.get_by_text("Variables:").is_visible())
        self.assertEqual(
            (form.display_name_input.input_value(), form.command_input.input_value(), form.options_input.input_value()),
            ("Kept", "/some/cli", "acp"),
        )

        form.select_type("command")
        self.assertTrue(form.panel.get_by_test_id("agent-connection-section").is_visible())
        self.assertTrue(form.panel.get_by_test_id("agent-config-section").is_visible())
        self.assertTrue(form.probe_button.is_disabled())
        self.assertTrue(form.panel.get_by_test_id("config-add").is_disabled())
        self.assertTrue(form.config_rows.first.get_by_test_id("config-edit").is_disabled())
        self.assertTrue(form.config_rows.first.get_by_test_id("config-delete").is_disabled())
        self.assertEqual(form.command_input.get_attribute("placeholder"), acp_placeholder)
        self.assertTrue(form.panel.get_by_text("Variables:").is_visible())
        self.assertEqual(form.display_name_input.input_value(), "Kept")
        form.select_type("acp")
        self.assertFalse(form.probe_button.is_disabled())
        self.assertFalse(form.panel.get_by_test_id("config-add").is_disabled())
        self.assertFalse(form.config_rows.first.get_by_test_id("config-edit").is_disabled())

    def test_test_connection_shows_what_the_cli_reports_and_the_button_needs_a_command(self):
        identifier = add_acp_agent(
            self.app,
            "probe-source",
            {"session_extra": {"modes": {"currentModeId": "default", "availableModes": [{"id": "auto"}]}}},
        )
        command = self.app.get(f"/agent-tools/{identifier}")["config"]["command"]
        self.app.call("DELETE", f"/agent-tools/{identifier}")
        page = self.open()
        self.open_settings("System settings", "Agents")
        form = self.open_new_acp_form(page)
        self.assertTrue(form.probe_button.is_disabled())

        form.fill(command=command)
        form.test_connection()

        probe_details = form.panel.get_by_test_id("agent-probe-details")
        form.panel.get_by_test_id("agent-probe-status").get_by_text("Connected").wait_for()
        self.assertIsNone(probe_details.get_attribute("open"))
        probe_details.locator("summary").click()
        form.probe_result.get_by_text('"currentModeId": "default"').wait_for()
        self.assertEqual(self.app.call("GET", "/agent-tools/probe-source").status, 404)  # nothing is stored

        form.fill(command="/no/such/agent-cli")
        form.test_connection()
        form.panel.get_by_test_id("agent-probe-status").get_by_text("Failed").wait_for()
        if probe_details.get_attribute("open") is None:
            probe_details.locator("summary").click()
        form.probe_result.get_by_text("executable not found").wait_for()

    def test_a_template_variable_in_the_arguments_is_reported_in_the_preview(self):
        page = self.open()
        self.open_settings("System settings", "Agents")
        form = self.open_new_acp_form(page)
        form.fill(command=sys.executable, options="{{ prompt }}")

        self.app.wait_until(
            lambda: "bad" in (form.preview.get_attribute("class") or ""), "the preview to report invalid variable"
        )


class AcpJobAgentPickerTests(BrowserCase):
    def test_the_task_modal_offers_the_acp_agent_for_a_job(self):
        agent = add_acp_agent(self.app, "acp-task", {"steps": [{"text": "hi"}]})
        self.workspace()
        page = self.open("#/agents/presets/new")

        page.get_by_role("button", name="Agent", exact=True).click()
        page.get_by_role("menuitem", name=f"{agent} Default").wait_for()
