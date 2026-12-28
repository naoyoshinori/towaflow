"""The Agent session of a Chat or a Job: TowaFlow creates the Session ID, keeps it after the first successful turn and
passes it to subsequent turns through ``{{ session_id }}``. The dummy Agent ``session`` shows the ID it received."""

from __future__ import annotations

import sys

import pytest

from tests.e2e.harness import AGENT
from tests.scenarios.backend.test_chat_turns import ChatCase
from tests.scenarios.backend.test_jobs import JobCase
from tests.support.agents import add_agent, wait_for_job
from tests.support.argline import argline

pytestmark = [pytest.mark.domain_agent_acl, pytest.mark.domain_conversation]


class ChatSessionTests(ChatCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        cls.app.post(
            "/agent-tools",
            {
                "name": "session-agent",
                "display_name": "session-agent",
                "type": "command",
                "config": {
                    "command": sys.executable,
                    "options": argline(str(AGENT), "session", "{{ session_id }}"),
                },
            },
        )

    def chat(self, workspace: str, chat: dict) -> dict:
        return self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")

    def test_the_id_is_kept_after_the_first_reply_and_given_to_the_next_message(self):
        workspace, _ = self.chat_workspace("session-agent")
        chat = self.new_chat(workspace)
        self.assertIsNone(chat["agent_session_id"])
        self.assertNotIn("agent_session_state", chat)

        self.send(workspace, chat, "first")
        first_messages = self.wait_for_reply(workspace, chat)
        stored = self.chat(workspace, chat)["agent_session_id"]
        self.assertReply(self.send(workspace, chat, "second"), 202)
        messages = self.wait_for_reply(workspace, chat, 4)

        self.assertTrue(stored)
        self.assertEqual(first_messages[1]["content"], f"session {stored}")
        self.assertEqual(messages[3]["content"], f"session {stored}")

    def test_a_chat_is_ready_for_the_next_message_as_soon_as_the_reply_is_stored(self):
        workspace, _ = self.chat_workspace("echo-agent")
        chat = self.new_chat(workspace)

        self.send(workspace, chat, "first")
        self.wait_for_reply(workspace, chat)

        self.assertReply(self.send(workspace, chat, "second"), 202)


class JobSessionTests(JobCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_agent(cls.app, "session-ok-agent", "ok")

    def test_a_job_that_completes_keeps_its_session_id(self):
        workspace = self.workspace_with_queues("session-ok-agent")
        job = self.add_job(workspace)

        self.start(workspace)
        done = wait_for_job(self.app, workspace, job["number"], "completed")

        self.assertTrue(done["agent_session_id"])
