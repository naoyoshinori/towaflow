"""The split Command (64 KiB / 16,000 chars) and ACP (256 KiB) Agent input limits."""

import unittest
from pathlib import Path

import pytest

from towaflow.agents.contract import AdapterError, AgentSpec, Turn

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_agent_acl, pytest.mark.quick]


def spec(agent_type: str = "command") -> AgentSpec:
    return AgentSpec(name="a", type=agent_type, command="x", options="")


class TurnLimitTests(unittest.TestCase):
    def refusal(self, prompt: str, own: str | None, *, agent_type: str = "command") -> str:
        with self.assertRaises(AdapterError) as caught:
            Turn(spec(agent_type), prompt, Path("."), None, own_text=own)
        return str(caught.exception)

    def test_the_limit_and_its_wording_stay(self):
        message = self.refusal("x" * 16001, None)
        self.assertIn("16001 characters", message)
        self.assertIn("16000 characters", message)
        self.assertIn("64 KiB", message)
        self.assertIn("ACP Agents allow up to 256 KiB", message)

        acp_message = self.refusal("x" * (256 * 1024 + 1), None, agent_type="acp")
        self.assertIn("262145 bytes", acp_message)
        self.assertIn("256 KiB", acp_message)

    def test_the_message_says_the_instructions_count_when_the_text_alone_would_fit(self):
        message = self.refusal("S" * 3000 + "x" * 14000, "x" * 14000)

        self.assertIn("your text (14000 bytes)", message)
        self.assertIn("Workspace instructions", message)
        self.assertIn("(3000 bytes)", message)

    def test_a_text_that_is_over_the_limit_by_itself_gets_no_instructions_sentence(self):
        message = self.refusal("x" * 20000, "x" * 20000)

        self.assertIn("20000 characters", message)
        self.assertNotIn("Workspace instructions", message)

    def test_an_input_within_the_limit_is_accepted(self):
        Turn(spec("command"), "あ" * 16000, Path("."), None, own_text="あ")
        Turn(spec("acp"), "x" * (256 * 1024), Path("."), None, own_text="x")
