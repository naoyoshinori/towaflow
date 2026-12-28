"""A Chat conversation, through the Web API.

A user message starts a turn of the Chat's Agent; the reply arrives later as an assistant message. The dummy Agents
come from ``tests/e2e/agents/agent.py``: ``echo`` answers with what it was given, ``wait`` answers when the scenario
creates a ``release`` file in the Workspace's work directory, and ``big`` writes more than TowaFlow keeps.
"""

from __future__ import annotations

import http.client
from pathlib import Path

import pytest

from tests.support.agents import add_chat_agent
from tests.support.app import BackendCase, RunningApp

pytestmark = pytest.mark.domain_conversation


class ChatCase(BackendCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_chat_agent(cls.app, "echo-agent", "echo")
        add_chat_agent(cls.app, "plain-echo-agent", "echo")
        add_chat_agent(cls.app, "waiting-agent", "wait")
        add_chat_agent(cls.app, "big-agent", "big")
        add_chat_agent(cls.app, "failing-chat-agent", "fail")

    def chat_workspace(self, agent: str | None = "echo-agent") -> tuple[str, Path]:
        """A Workspace with a work directory of its own, so a ``release`` file belongs to this scenario alone."""
        name = self.unique("chat")
        folder = self.app.work_directory / name
        folder.mkdir()
        self.app.post("/workspaces", {"name": name, "display_name": name.upper(), "work_directory": str(folder)})
        if not hasattr(self, "_workspace_agents"):
            self._workspace_agents: dict[str, str | None] = {}
        self._workspace_agents[name] = agent
        return name, folder

    def new_chat(self, workspace: str, **fields) -> dict:
        if "agent_tool_name" not in fields and "agent_name" not in fields:
            default_agent = getattr(self, "_workspace_agents", {}).get(workspace)
            if default_agent is not None:
                fields["agent_tool_name"] = default_agent
        return self.app.post(f"/workspaces/{workspace}/chats", fields)

    def send(self, workspace: str, chat: dict, text: str = "hello"):
        return self.app.call(
            "POST", f"/workspaces/{workspace}/chats/{chat['number']}/messages", {"role": "user", "content": text}
        )

    def messages(self, workspace: str, chat: dict) -> list[dict]:
        return self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}/messages")["items"]

    def wait_for_reply(self, workspace: str, chat: dict, count: int = 2) -> list[dict]:
        found: list[dict] = []

        def arrived() -> bool:
            found[:] = self.messages(workspace, chat)
            return len(found) >= count and found[-1]["role"] != "user"

        self.app.wait_until(arrived, f"{count} messages in Chat #{chat['number']}")
        return found

    def release(self, folder: Path) -> None:
        (folder / "release").write_text("go")


class ConversationTests(ChatCase):
    def test_a_new_chat_has_a_provisional_title_the_default_agent_and_no_messages(self):
        workspace, _ = self.chat_workspace()

        chat = self.new_chat(workspace)

        self.assertEqual((chat["title"], chat["agent_tool"]["name"]), (f"CHAT#{chat['number']}", "echo-agent"))
        self.assertEqual(self.messages(workspace, chat), [])

    def test_a_chat_can_name_its_own_agent_and_an_unknown_agent_is_refused(self):
        workspace, _ = self.chat_workspace()

        chat = self.new_chat(workspace, agent_tool_name="plain-echo-agent")
        refused = self.app.call("POST", f"/workspaces/{workspace}/chats", {"agent_tool_name": "nobody"})

        self.assertEqual(chat["agent_tool"]["name"], "plain-echo-agent")
        self.assertReply(refused, 400, "invalid_request")

    def test_a_message_without_an_agent_is_refused_and_not_stored(self):
        workspace, _ = self.chat_workspace(agent=None)
        chat = self.new_chat(workspace)

        refused = self.assertReply(self.send(workspace, chat), 503, "service_unavailable")

        self.assertTrue(refused.data["error"]["message"])
        self.assertEqual(self.messages(workspace, chat), [])

    def test_the_reply_is_stored_as_an_assistant_message_after_the_users_message(self):
        workspace, _ = self.chat_workspace()
        chat = self.new_chat(workspace)

        self.assertReply(self.send(workspace, chat, "what is two plus two"), 202)
        stored = self.wait_for_reply(workspace, chat)

        self.assertEqual([m["role"] for m in stored], ["user", "assistant"])
        self.assertEqual(stored[0]["content"], "what is two plus two")
        self.assertIn("what is two plus two", stored[1]["content"])  # the Agent was given the user's text
        self.assertLess(stored[0]["id"], stored[1]["id"])

    def test_a_second_message_continues_the_same_conversation_in_order(self):
        workspace, _ = self.chat_workspace("plain-echo-agent")
        chat = self.new_chat(workspace)
        self.send(workspace, chat, "first question")
        self.wait_for_reply(workspace, chat)
        session = self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["agent_session_id"]

        self.assertReply(self.send(workspace, chat, "second question"), 202)
        stored = self.wait_for_reply(workspace, chat, 4)

        self.assertEqual([m["role"] for m in stored], ["user", "assistant", "user", "assistant"])
        self.assertIn("second question", stored[3]["content"])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["agent_session_id"], session)

    def test_the_session_of_the_agent_is_kept_on_the_chat(self):
        workspace, _ = self.chat_workspace()
        chat = self.new_chat(workspace)
        self.assertIsNone(chat["agent_session_id"])

        self.send(workspace, chat)
        self.wait_for_reply(workspace, chat)

        self.assertTrue(self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["agent_session_id"])

    def test_messages_are_listed_after_a_given_message_and_with_a_limit(self):
        workspace, _ = self.chat_workspace()
        chat = self.new_chat(workspace)
        self.send(workspace, chat)
        stored = self.wait_for_reply(workspace, chat)
        path = f"/workspaces/{workspace}/chats/{chat['number']}/messages"

        self.assertEqual(
            [m["id"] for m in self.app.get(f"{path}?after_id={stored[0]['id']}")["items"]], [stored[1]["id"]]
        )
        self.assertEqual(len(self.app.get(f"{path}?limit=1")["items"]), 1)
        self.assertReply(self.app.call("GET", f"{path}?limit=0"), 400, "invalid_request")

    def test_the_end_of_the_event_stream_means_the_chat_can_be_sent_to_again(self):
        workspace, _ = self.chat_workspace()
        chat = self.new_chat(workspace)
        path = f"/api/v1/workspaces/{workspace}/chats/{chat['number']}/agent-events"
        for turn in range(8):  # the order of the end of the stream and the release was a race
            self.assertEqual(self.send(workspace, chat, f"turn {turn}").status, 202)
            connection = http.client.HTTPConnection("127.0.0.1", self.app.daemon.port, timeout=15)
            try:
                connection.request("GET", path, headers={"Authorization": f"Bearer {self.app.daemon.token}"})
                response = connection.getresponse()
                while True:
                    line = response.fp.readline().decode()
                    self.assertTrue(line, "the stream ended without a terminal event")
                    if line.strip() == "event: agent.completed":
                        break
            finally:
                connection.close()

            reply = self.send(workspace, chat, f"again {turn}")  # at once, as a client that has just read the end

            self.assertEqual(reply.status, 202, reply.data)
            self.wait_for_reply(workspace, chat, count=(turn + 1) * 4)

    def test_a_message_to_an_unknown_chat_is_404(self):
        workspace, _ = self.chat_workspace()

        self.assertReply(self.send(workspace, {"number": 99}), 404, "not_found")

    def test_a_client_may_send_only_user_messages(self):
        workspace, _ = self.chat_workspace()
        chat = self.new_chat(workspace)
        path = f"/workspaces/{workspace}/chats/{chat['number']}/messages"

        for body in (
            {"role": "assistant", "content": "pretend reply"},
            {"role": "system", "content": "pretend"},
            {"role": "tool", "content": "pretend"},
            {"role": "User", "content": "x"},
            {"role": None, "content": "x"},
            {"content": "no role"},
        ):
            with self.subTest(body=body):
                self.assertReply(self.app.call("POST", path, body), 400, "invalid_request")

        self.assertEqual(self.messages(workspace, chat), [])  # nothing was stored, and no Agent was run

    def test_a_user_message_is_accepted_and_stored(self):
        workspace, _ = self.chat_workspace()
        chat = self.new_chat(workspace)

        self.assertReply(self.send(workspace, chat, "hello"), 202)

        first = self.messages(workspace, chat)[0]
        self.assertEqual((first["role"], first["content"]), ("user", "hello"))


class OneAtATimeTests(ChatCase):
    """The limit of two waiting Chats is Daemon-wide, so each scenario gets a Daemon of its own: a turn that is still
    ending from another scenario must not take a place."""

    @classmethod
    def setUpClass(cls) -> None:
        # Each test starts a fresh RunningApp of its own in setUp.
        pass

    def setUp(self) -> None:
        self.app = RunningApp()
        self.app.start()
        self.addCleanup(self.app.stop)
        self.app.patch("/system/settings/runtime", {"max_concurrent_runs": 2})
        add_chat_agent(self.app, "waiting-agent", "wait")

    def test_a_second_message_is_refused_while_the_first_has_no_reply_and_is_not_stored(self):
        workspace, folder = self.chat_workspace("waiting-agent")
        chat = self.new_chat(workspace)
        self.addCleanup(self.release, folder)
        self.assertReply(self.send(workspace, chat, "first"), 202)

        refused = self.assertReply(self.send(workspace, chat, "second"), 409, "conflict")

        self.assertTrue(refused.data["error"]["message"])
        self.assertEqual([m["content"] for m in self.messages(workspace, chat)], ["first"])
        self.release(folder)
        stored = self.wait_for_reply(workspace, chat)
        self.assertEqual([m["role"] for m in stored], ["user", "assistant"])
        self.assertReply(self.send(workspace, chat, "second"), 202)  # allowed again once the reply has arrived

    def test_a_third_chat_waiting_for_its_agent_is_refused_and_not_stored(self):
        workspace, folder = self.chat_workspace("waiting-agent")
        first, second, third = (self.new_chat(workspace) for _ in range(3))
        self.addCleanup(self.release, folder)
        self.assertReply(self.send(workspace, first), 202)
        self.assertReply(self.send(workspace, second), 202)

        refused = self.assertReply(self.send(workspace, third), 409, "conflict")

        self.assertTrue(refused.data["error"]["message"])
        self.assertEqual(self.messages(workspace, third), [])
        self.release(folder)
        self.wait_for_reply(workspace, first)
        self.wait_for_reply(workspace, second)
        self.assertReply(self.send(workspace, third), 202)  # once a reply has arrived there is room again

    def test_chats_of_different_workspaces_share_the_limit_of_two(self):
        one, folder_one = self.chat_workspace("waiting-agent")
        two, folder_two = self.chat_workspace("waiting-agent")
        three, folder_three = self.chat_workspace("waiting-agent")
        for folder in (folder_one, folder_two, folder_three):
            self.addCleanup(self.release, folder)
        chats = [(p, self.new_chat(p)) for p in (one, two, three)]
        self.assertReply(self.send(*chats[0]), 202)
        self.assertReply(self.send(*chats[1]), 202)

        self.assertReply(self.send(*chats[2]), 409, "conflict")

        for folder in (folder_one, folder_two):
            self.release(folder)
        for workspace, chat in chats[:2]:
            self.wait_for_reply(workspace, chat)


class LongReplyTests(ChatCase):
    def test_a_reply_over_5_mib_is_cut_with_a_note_not_refused(self):
        workspace, _ = self.chat_workspace("big-agent")
        chat = self.new_chat(workspace)

        self.send(workspace, chat)
        reply = self.wait_for_reply(workspace, chat)[-1]

        self.assertEqual(reply["role"], "assistant")
        self.assertIn("Output truncated", reply["content"])
        self.assertLess(len(reply["content"]), 6 * 1024 * 1024)
        self.assertGreater(len(reply["content"]), 5 * 1024 * 1024 - 1024)


class FailureAndLimitTests(ChatCase):
    def bare_workspace(self, agent: str) -> tuple[str, Path]:
        """A Workspace where a message is the whole input of the turn."""
        return self.chat_workspace(agent)

    def test_an_agent_that_fails_leaves_a_system_message_with_its_error_output(self):
        workspace, _ = self.chat_workspace("failing-chat-agent")
        chat = self.new_chat(workspace)

        self.send(workspace, chat)
        last = self.wait_for_reply(workspace, chat)[-1]

        self.assertEqual(last["role"], "system")
        self.assertIn("could not do it", last["content"])

    def test_a_message_over_16000_chars_is_refused_before_the_agent_runs_and_is_not_stored(self):
        workspace, _ = self.bare_workspace("plain-echo-agent")
        chat = self.new_chat(workspace)

        refused = self.send(workspace, chat, "あ" * 16001)

        self.assertEqual(refused.status, 400)
        self.assertIn("16000", refused.data["error"]["message"])
        self.assertEqual(self.messages(workspace, chat), [])

    def test_a_message_of_exactly_16000_japanese_chars_is_sent_whole(self):
        workspace, _ = self.bare_workspace("plain-echo-agent")
        chat = self.new_chat(workspace)
        text = "あ" * 16000  # 48,000 bytes UTF-8, within Command 64 KiB / 16,000 chars

        self.assertEqual(self.send(workspace, chat, text).status, 202)
        reply = self.wait_for_reply(workspace, chat)[-1]

        self.assertIn(text, reply["content"])

    def test_sending_to_an_archived_chat_without_an_agent_keeps_it_archived(self):
        workspace = self.make_workspace()
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"title": "Archived no agent"})
        self.app.patch(f"/workspaces/{workspace}/chats/{chat['number']}", {"archived": True})

        refused = self.send(workspace, chat, "hello")

        self.assertEqual(refused.status, 503)
        self.assertEqual(refused.data["error"]["code"], "service_unavailable")
        self.assertTrue(self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["archived"])
        self.assertEqual(self.messages(workspace, chat), [])
