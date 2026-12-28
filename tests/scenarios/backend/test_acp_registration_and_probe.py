"""ACP Agent registration, session settings, and connection probe scenarios through the Web API."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from tests.scenarios.backend._acp_helpers import AcpChatCase, read_calls, temporary_file
from tests.support.agents import add_acp_agent
from tests.support.app import BackendCase

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_agent_acl]


class AcpRegistrationTests(BackendCase):
    def agent_body(self, **config_fields) -> dict:
        return {
            "name": self.unique("acp"),
            "display_name": "Antigravity ACP",
            "type": "acp",
            "config": {
                "command": sys.executable,
                "options": "--flag value",
                **config_fields,
            },
        }

    def test_an_acp_agent_is_registered_changed_and_deleted(self):
        body = self.agent_body()
        created = self.assertReply(self.app.call("POST", "/agent-tools", body), 201).data
        self.assertNotIn("id", created)
        self.assertEqual((created["type"], created["config"]["options"]), ("acp", "--flag value"))

        body["config"]["options"] = "--other"
        replaced = self.assertReply(self.app.call("PATCH", f"/agent-tools/{body['name']}", body), 200).data
        self.assertEqual(replaced["config"]["options"], "--other")
        self.assertReply(self.app.call("DELETE", f"/agent-tools/{body['name']}"), 204)

    def test_an_acp_agent_refuses_templates_and_the_command_only_fields(self):
        for fields in (
            {"options": "{{ prompt }}"},
            {"options": "--dir {{ work_directory }}"},
            {"resume_command": sys.executable},
        ):
            with self.subTest(fields=fields):
                self.assertReply(
                    self.app.call("POST", "/agent-tools", self.agent_body(**fields)), 400, "invalid_request"
                )


class AcpSessionSettingsTests(BackendCase):
    """session_settings: the settings are applied before the prompt of every turn."""

    MODES = {"currentModeId": "default", "availableModes": [{"id": "default"}, {"id": "auto"}]}
    THEME = {"id": "theme", "currentValue": "dark", "options": [{"value": "dark"}, {"value": "light"}]}

    def chat_with(self, config: dict, **scenario):
        calls = temporary_file(self, "acp-config")
        agent = add_acp_agent(
            self.app,
            self.unique("acp-config"),
            {"session_id": "acp_ses_cfg_1", "steps": [{"text": "hi"}], **scenario},
            calls_file=calls,
            session_settings=config,
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]
        return calls, workspace, chat

    def sent(self, calls: Path) -> list[tuple[str, dict]]:
        rows = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [(row["method"], row["params"]) for row in rows if row["method"].startswith("session/set_")]

    bare_workspace = AcpChatCase.bare_workspace
    say = AcpChatCase.say
    wait_messages = AcpChatCase.wait_messages

    def say_and_wait(self, workspace, chat, count):
        self.say(workspace, chat, "go")
        return self.wait_messages(workspace, chat, count)

    def test_a_mode_and_an_option_are_set_before_the_prompt_in_the_order_given(self):
        calls, workspace, chat = self.chat_with(
            {"theme": "light", "mode": "auto"}, session_extra={"modes": self.MODES, "configOptions": [self.THEME]}
        )

        messages = self.say_and_wait(workspace, chat, 2)

        self.assertEqual(messages[1]["content"], "hi")
        methods = [json.loads(line)["method"] for line in calls.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(
            methods, ["initialize", "session/new", "session/set_config_option", "session/set_mode", "session/prompt"]
        )
        self.assertEqual([p.get("configId") or p.get("modeId") for _, p in self.sent(calls)], ["theme", "auto"])

    def test_a_value_the_agent_does_not_offer_fails_the_turn_and_names_the_setting(self):
        calls, workspace, chat = self.chat_with({"theme": "blue"}, session_extra={"configOptions": [self.THEME]})

        messages = self.say_and_wait(workspace, chat, 2)

        self.assertEqual(messages[1]["role"], "system")
        self.assertIn("session_settings 'theme' must be one of: dark, light", messages[1]["content"])
        self.assertEqual(self.sent(calls), [])

    def test_a_resumed_session_that_reports_no_settings_is_not_failed(self):
        calls, workspace, chat = self.chat_with({"mode": "auto"}, session_extra={"modes": self.MODES})
        self.say_and_wait(workspace, chat, 2)

        second = self.say_and_wait(workspace, chat, 4)

        self.assertEqual(second[3]["content"], "hi")
        self.assertEqual(len(self.sent(calls)), 1)  # set at the first turn only

    def test_switching_chat_agent_config_name_keeps_session_and_applies_diff_on_next_turn(self):
        calls = temporary_file(self, "acp-config-switch")
        agent = add_acp_agent(
            self.app,
            self.unique("acp-multi-cfg"),
            {"session_id": "acp_ses_multi", "session_extra": {"modes": self.MODES}, "steps": [{"text": "ok"}]},
            calls_file=calls,
        )
        created = self.app.get(f"/agent-tools/{agent}")
        self.app.patch(
            f"/agent-tools/{agent}",
            {
                "display_name": created["display_name"],
                "type": "acp",
                "config": {
                    **created["config"],
                    "configs": [
                        {"name": "Default", "session_settings": {"mode": "default"}},
                        {"name": "Auto", "session_settings": {"mode": "auto"}},
                    ],
                },
            },
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent, "agent_config_name": "Auto"})[
            "number"
        ]
        self.say_and_wait(workspace, chat, 2)
        first_session = self.app.get(f"/workspaces/{workspace}/chats/{chat}")["agent_session_id"]
        self.assertEqual(first_session, "acp_ses_multi")
        self.assertEqual(self.sent(calls), [("session/set_mode", {"sessionId": "acp_ses_multi", "modeId": "auto"})])

        # Switch config mid-chat: session_id stays intact and next turn applies the new config's settings
        patched = self.app.patch(f"/workspaces/{workspace}/chats/{chat}", {"agent_config_name": "Default"})
        self.assertEqual(patched["agent_config_name"], "Default")
        self.assertEqual(patched["agent_session_id"], first_session)

        self.say_and_wait(workspace, chat, 4)
        self.assertEqual(
            self.sent(calls),
            [
                ("session/set_mode", {"sessionId": "acp_ses_multi", "modeId": "auto"}),
                ("session/set_mode", {"sessionId": "acp_ses_multi", "modeId": "default"}),
            ],
        )
        self.assertEqual(read_calls(calls).count("session/new"), 1)


class AcpProbeTests(BackendCase):
    """Test connection: what the CLI reports, without storing anything."""

    SETTINGS = {
        "modes": {"currentModeId": "default", "availableModes": [{"id": "default"}, {"id": "auto"}]},
        "configOptions": [{"id": "theme", "currentValue": "dark", "options": [{"value": "dark"}]}],
    }

    def shim(self, scenario: dict, calls: Path | None = None) -> str:
        identifier = add_acp_agent(self.app, self.unique("acp-probe"), scenario, calls_file=calls)
        command = self.app.get(f"/agent-tools/{identifier}")["config"]["command"]
        self.app.call("DELETE", f"/agent-tools/{identifier}")  # only its command is used: nothing is registered
        return command

    def probe(self, command: str, options: str = ""):
        return self.app.call("POST", "/agent-tools/probe", {"command": command, "options": options})

    def test_it_returns_what_the_agent_reports_and_starts_no_turn(self):
        calls = temporary_file(self, "acp-probe")
        command = self.shim(
            {"session_extra": self.SETTINGS, "capabilities": {"sessionCapabilities": {"close": {}}}}, calls
        )
        before = [agent["name"] for agent in self.app.get("/agent-tools")["items"]]

        reply = self.assertReply(self.probe(command), 200)

        body = reply.data
        self.assertTrue(body["ok"])
        self.assertEqual(body["result"]["modes"], self.SETTINGS["modes"])
        self.assertEqual(body["result"]["configOptions"], self.SETTINGS["configOptions"])
        self.assertEqual(body["result"]["agentInfo"]["name"], "Fake ACP")
        self.assertEqual(read_calls(calls), ["initialize", "session/new", "session/close"])  # declared, so closed
        self.assertEqual([agent["name"] for agent in self.app.get("/agent-tools")["items"]], before)

    def test_a_cli_that_does_not_declare_close_is_never_sent_it(self):
        calls = temporary_file(self, "acp-probe-noclose")
        command = self.shim({"session_extra": self.SETTINGS}, calls)

        self.assertTrue(self.probe(command).data["ok"])

        self.assertEqual(read_calls(calls), ["initialize", "session/new"])

    def test_a_problem_is_in_the_body_with_status_200(self):
        signed_out = self.shim({"auth_error": True, "authMethods": [{"id": "oauth", "name": "Log in with Google"}]})
        cases = [
            (self.probe("/no/such/agent-cli"), "executable not found"),
            (self.probe(""), "command must not be empty"),
            (self.probe(sys.executable, "{{ prompt }}"), "template variables"),
            (self.probe(signed_out), "not signed in"),
        ]
        for reply, text in cases:
            with self.subTest(text=text):
                body = self.assertReply(reply, 200).data
                self.assertFalse(body["ok"])
                self.assertIsNone(body["result"])
                self.assertIn(text, body["message"])
