"""Applying an ACP Agent's session settings to what the Agent reported (session_settings)."""

from __future__ import annotations

import unittest

import pytest

from towaflow.agents.acp.adapter import apply_session_config
from towaflow.agents.acp.client import AcpProtocolError

pytestmark = pytest.mark.domain_agent_acl

THEME = {"id": "theme", "type": "select", "currentValue": "dark", "options": [{"value": "dark"}, {"value": "light"}]}
GROUPED = {
    "id": "model",
    "type": "select",
    "currentValue": "a",
    "options": [{"group": "fast", "options": [{"value": "a"}, {"value": "b"}]}],
}
THINK = {"configId": "think", "type": "boolean", "currentValue": False}
MODES = {"currentModeId": "default", "availableModes": [{"id": "default"}, {"id": "auto"}]}


class FakeClient:
    def __init__(self, answers=None, refuse=None):
        self.calls: list[tuple[str, dict]] = []
        self.answers = answers or {}
        self.refuse = refuse

    def call(self, method, params, *, timeout):
        self.calls.append((method, params))
        if self.refuse:
            from towaflow.agents.acp.client import AcpError

            raise AcpError(self.refuse)
        return self.answers.get(method, {})


def apply(client, response, config, new_session=True):
    apply_session_config(client, response, "s1", config, "Agent 'x'", timeout=1.0, new_session=new_session)


class SessionConfigTests(unittest.TestCase):
    def test_only_a_setting_that_differs_is_sent_and_grouped_choices_and_booleans_are_understood(self):
        client = FakeClient()

        apply(client, {"configOptions": [THEME, GROUPED, THINK]}, {"theme": "dark", "model": "b", "think": True})

        self.assertEqual(
            [(method, params["configId"], params["value"]) for method, params in client.calls],
            [("session/set_config_option", "model", "b"), ("session/set_config_option", "think", True)],
        )

    def test_a_later_setting_sees_what_the_answer_to_an_earlier_one_changed(self):
        changed = {**THEME, "currentValue": "light"}
        client = FakeClient({"session/set_config_option": {"configOptions": [changed]}})

        apply(client, {"configOptions": [THEME]}, {"theme": "light"})
        apply(client, {"configOptions": [THEME]}, {"theme": "light"})

        self.assertEqual(len(client.calls), 2)

    def test_mode_falls_back_to_the_session_modes_only_when_no_option_has_that_name(self):
        client = FakeClient()

        apply(client, {"modes": MODES}, {"mode": "auto"})
        apply(client, {"modes": MODES}, {"mode": "default"})  # already current

        self.assertEqual(client.calls, [("session/set_mode", {"sessionId": "s1", "modeId": "auto"})])

    def test_an_unknown_setting_a_value_not_offered_and_a_wrong_kind_fail_with_the_agent_and_key(self):
        cases = [
            ({"configOptions": [THEME]}, {"colour": "x"}, "is not supported"),
            ({"configOptions": [THEME]}, {"theme": "blue"}, "must be one of: dark, light"),
            ({"configOptions": [THINK]}, {"think": "yes"}, "must be true or false"),
            ({"modes": MODES}, {"mode": "plan"}, "must be one of: default, auto"),
            ({"modes": MODES}, {"theme": "dark"}, "is not supported"),
        ]
        for response, config, why in cases:
            with self.subTest(config=config), self.assertRaises(AcpProtocolError) as caught:
                apply(FakeClient(), response, config)
            self.assertIn("Agent 'x'", str(caught.exception))
            self.assertIn(why, str(caught.exception))

    def test_a_refusal_by_the_agent_fails_the_turn_with_its_message(self):
        with self.assertRaises(AcpProtocolError) as caught:
            apply(FakeClient(refuse="nope"), {"configOptions": [THEME]}, {"theme": "light"})

        self.assertIn("nope", str(caught.exception))

    def test_a_new_session_without_any_settings_fails_but_a_resumed_one_is_skipped(self):
        with self.assertRaises(AcpProtocolError):
            apply(FakeClient(), {"sessionId": "s1"}, {"mode": "auto"})

        client = FakeClient()
        with self.assertLogs("towaflow.agent", "WARNING"):
            apply(client, {"sessionId": "s1"}, {"mode": "auto"}, new_session=False)
        self.assertEqual(client.calls, [])

    def test_a_resumed_session_that_does_report_settings_is_checked_like_a_new_one(self):
        with self.assertRaises(AcpProtocolError):
            apply(FakeClient(), {"modes": MODES}, {"colour": "x"}, new_session=False)


if __name__ == "__main__":
    unittest.main()
