"""The title of an ACP session (`session_info_update`) is read only from a live turn of this session."""

from __future__ import annotations

import queue
import types
import unittest

import pytest

from towaflow.agents.acp.adapter import AcpAdapter
from towaflow.agents.acp.client import AcpClient
from towaflow.agents.acp.mapper import AcpTurnState, clean_title

pytestmark = [pytest.mark.domain_agent_acl, pytest.mark.domain_conversation, pytest.mark.quick]


def info(title, session="s1"):
    update = {"sessionUpdate": "session_info_update", "title": title}
    return {"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": session, "update": update}}


class TitleTests(unittest.TestCase):
    def test_the_first_non_empty_line_is_the_title_and_control_characters_are_gaps(self):
        self.assertEqual(clean_title("\n  First line  \nsecond"), "First line")
        self.assertEqual(clean_title("a\tb\x07c"), "a b c")
        for odd in (None, "", " \n\t ", 5, ["x"]):
            self.assertIsNone(clean_title(odd))

    def test_a_replayed_history_gives_no_title(self):
        state = AcpTurnState("s1")
        state.replay_mode = True

        self.assertIsNone(state.feed_title(info("Old title")))

        state.replay_mode = False
        self.assertEqual(state.feed_title(info("New title")), "New title")

    def test_another_session_gives_no_title_and_the_same_title_is_given_once(self):
        state = AcpTurnState("s1")

        self.assertIsNone(state.feed_title(info("Other", session="s2")))
        self.assertEqual(state.feed_title(info("Same")), "Same")
        self.assertIsNone(state.feed_title(info("Same")))
        self.assertEqual(state.feed_title(info("Changed")), "Changed")

    def test_a_title_changes_neither_the_text_nor_the_events_of_the_turn(self):
        state = AcpTurnState("s1")

        self.assertEqual(state.feed_notification(info("Title")), [])
        self.assertEqual(state.text, "")


class LateTitleTests(unittest.TestCase):
    def test_a_title_already_waiting_in_the_inbox_when_the_answer_ends_the_turn_is_taken_not_awaited(self):
        client = AcpClient.__new__(AcpClient)
        client._inbox = queue.Queue()
        client._inbox.put(("msg", info("Late title")))
        client._inbox.put(("msg", info("Other", session="s2")))
        client._inbox.put(("eof", None))
        given: list[str] = []
        observer = types.SimpleNamespace(title=given.append)

        AcpAdapter()._take_late_titles(client, AcpTurnState("s1"), observer)

        self.assertEqual(given, ["Late title"])
        self.assertTrue(client._inbox.empty())  # it reads what is there and stops: no waiting for more

    def test_a_title_that_arrives_after_the_inbox_is_read_is_not_awaited(self):
        client = AcpClient.__new__(AcpClient)
        client._inbox = queue.Queue()
        given: list[str] = []

        AcpAdapter()._take_late_titles(client, AcpTurnState("s1"), types.SimpleNamespace(title=given.append))

        self.assertEqual(given, [])


if __name__ == "__main__":
    unittest.main()
