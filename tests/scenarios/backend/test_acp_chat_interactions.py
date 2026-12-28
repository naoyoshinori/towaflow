"""ACP Chat interaction scenarios: permission requests, SSE stream ordering, elicitation forms, and agent notices."""

from __future__ import annotations

import json

import pytest

from tests.scenarios.backend._acp_helpers import AcpChatCase
from tests.support.agents import add_acp_agent

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_agent_acl]


class AcpChatInteractionTests(AcpChatCase):
    def test_a_permission_request_keeps_the_chat_busy_until_it_is_answered(self):
        agent = add_acp_agent(
            self.app,
            self.unique("acp-chat-perm"),
            {
                "session_id": "acp_ses_perm_1",
                "steps": [{"text": "before "}, {"permission": {"id": "1"}}, {"text": " after"}],
            },
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]
        self.say(workspace, chat, "list")
        found: list[dict] = []

        def asked() -> bool:
            found[:] = self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"]
            return bool(found)

        self.app.wait_until(asked, "the permission request")
        request = found[0]
        self.assertEqual((request["kind"], request["source"], request["state"]), ("permission", "acp", "pending"))
        self.assertTrue(
            request["payload"]["supports_remember"]
        )  # TowaFlow keeps the rule: the Agent's options do not matter
        self.assertEqual(
            request["payload"]["remember_rule"],
            {"kind": "execute", "tool_name": "run_command", "match_target": "ls", "label": "Run command: ls"},
        )
        reply_path = f"/workspaces/{workspace}/chats/{chat}/requests/{request['id']}/reply"
        self.assertReply(self.say(workspace, chat, "meanwhile"), 409, "conflict")

        answered = self.app.post(reply_path, {"decision": "allow_once"})

        self.assertEqual((answered["state"], answered["response"]["decision"]), ("resolved", "allow_once"))
        self.assertEqual(self.wait_messages(workspace, chat, 2)[1]["content"], "before [perm:allow] after")
        saved = self.app.get(f"/workspaces/{workspace}/permissions")["items"]
        self.assertEqual([r for r in saved if r["kind"] == "execute"], [])  # allowing once keeps nothing

    def test_a_request_that_names_nothing_exactly_cannot_be_remembered(self):
        vague = {"toolCallId": "c1", "title": "do something"}  # no kind, no tool name, no path
        agent = add_acp_agent(
            self.app,
            self.unique("acp-chat-vague"),
            {"session_id": "acp_ses_vague", "steps": [{"permission": {"id": "1", "toolCall": vague}}, {"text": "ok"}]},
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]
        self.say(workspace, chat, "go")
        found: list[dict] = []

        def asked() -> bool:
            found[:] = self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"]
            return bool(found)

        self.app.wait_until(asked, "the permission request")
        self.assertFalse(found[0]["payload"]["supports_remember"])
        self.assertIsNone(found[0]["payload"]["remember_rule"])
        reply_path = f"/workspaces/{workspace}/chats/{chat}/requests/{found[0]['id']}/reply"

        self.assertReply(self.app.call("POST", reply_path, {"decision": "allow_always"}), 400, "invalid_request")

        self.app.post(reply_path, {"decision": "allow_once"})
        self.wait_messages(workspace, chat, 2)

    def test_the_event_stream_tells_the_request_and_its_answer_before_the_end(self):
        agent = add_acp_agent(
            self.app,
            self.unique("acp-chat-sse"),
            {"session_id": "acp_ses_sse_1", "steps": [{"permission": {"id": "1"}}, {"text": "done"}]},
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]
        self.say(workspace, chat, "go")
        found: list[dict] = []

        def asked() -> bool:
            found[:] = self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"]
            return bool(found)

        self.app.wait_until(asked, "the permission request")
        self.app.post(
            f"/workspaces/{workspace}/chats/{chat}/requests/{found[0]['id']}/reply", {"decision": "allow_once"}
        )
        self.wait_messages(workspace, chat, 2)

        frames = self.app.event_stream(f"/workspaces/{workspace}/chats/{chat}/agent-events")

        names = [name for name, _ in frames]
        self.assertEqual(
            [n for n in names if n.startswith("agent.request")], ["agent.request.asked", "agent.request.settled"]
        )
        self.assertLess(names.index("agent.request.settled"), names.index("agent.completed"))
        asked_event = dict(frames)["agent.request.asked"]
        self.assertEqual((asked_event["source"], asked_event["kind"]), ("acp", "permission"))
        self.assertNotIn("acp_ses_sse_1", json.dumps(frames))  # the Agent's own Session ID never leaves the Daemon

    def test_a_question_of_the_agent_is_a_question_card_and_the_choice_goes_back_as_the_form_value(self):
        workspace, chat, calls = self.ask_form("acp-ask", self.FILENAME_FORM)

        request = self.open_request(workspace, chat)

        self.assertEqual((request["kind"], request["source"]), ("question", "acp"))
        question = request["payload"]["questions"][0]
        self.assertEqual(question["question"], "Which output filename do you prefer?")
        self.assertEqual([c["label"] for c in question["choices"]], ["output.txt", "result.txt"])
        self.assertTrue(question["custom"])  # the form has a free-text twin
        self.assertNotIn(
            "header", question
        )  # the form's own "The agent has a question." would repeat on every question
        self.assertFalse(question["multiple"])
        self.assertReply(
            self.app.call(
                "POST",
                f"/workspaces/{workspace}/chats/{chat}/requests/{request['id']}/reply",
                {"answers": [[]]},
            ),
            400,
            "invalid_request",
        )
        answered = self.app.post(
            f"/workspaces/{workspace}/chats/{chat}/requests/{request['id']}/reply", {"answers": [["result.txt"]]}
        )
        self.assertEqual(answered["state"], "resolved")
        self.assertEqual(
            self.wait_messages(workspace, chat, 2)[1]["content"],
            '[elicit:{"action":"accept","content":{"q1":"2"}}] done',
        )
        initialize = json.loads(calls.read_text(encoding="utf-8").splitlines()[0])["params"]
        self.assertEqual(initialize["clientCapabilities"], {"elicitation": {"form": {}}})

    def test_a_typed_answer_goes_back_in_the_free_text_field_of_the_form(self):
        workspace, chat, _ = self.ask_form("acp-ask-typed", self.FILENAME_FORM)
        request = self.open_request(workspace, chat)

        self.app.post(
            f"/workspaces/{workspace}/chats/{chat}/requests/{request['id']}/reply", {"answers": [["mine.txt"]]}
        )

        self.assertEqual(
            self.wait_messages(workspace, chat, 2)[1]["content"],
            '[elicit:{"action":"accept","content":{"q1_other":"mine.txt"}}] done',
        )

    def test_several_fields_of_one_form_are_several_questions_of_one_card(self):
        schema = {
            "type": "object",
            "properties": {
                "tags": {
                    "type": "array",
                    "title": "Tags",
                    "items": {"anyOf": [{"const": "a", "title": "Alpha"}, {"const": "b", "title": "Beta"}]},
                },
                "sure": {"type": "boolean", "title": "Sure?"},
                "count": {"type": "integer", "title": "How many?"},
            },
        }
        workspace, chat, _ = self.ask_form("acp-ask-many", schema)
        request = self.open_request(workspace, chat)

        questions = request["payload"]["questions"]
        self.assertEqual([q["question"] for q in questions], ["Tags", "Sure?", "How many?"])
        self.assertTrue(questions[0]["multiple"])
        self.assertEqual([c["label"] for c in questions[1]["choices"]], ["Yes", "No"])
        self.assertEqual(questions[2]["choices"], [])
        self.app.post(
            f"/workspaces/{workspace}/chats/{chat}/requests/{request['id']}/reply",
            {"answers": [["Alpha", "Beta"], ["No"], ["3"]]},
        )

        self.assertEqual(
            self.wait_messages(workspace, chat, 2)[1]["content"],
            '[elicit:{"action":"accept","content":{"count":3,"sure":false,"tags":["a","b"]}}] done',
        )

    def test_a_form_that_cannot_be_shown_is_declined_and_the_turn_goes_on(self):
        workspace, chat, _ = self.ask_form("acp-ask-url", None, mode="url")

        text = self.wait_messages(workspace, chat, 2)[1]["content"]

        self.assertEqual(text, '[elicit:{"action":"decline"}] done')
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"], [])

    def test_an_agent_notice_of_its_own_trouble_does_not_run_into_the_answer(self):
        agent = add_acp_agent(
            self.app,
            self.unique("acp-notice"),
            {
                "session_id": "acp_notice_1",
                "steps": [
                    {"text": "\u26a0 API error (attempt 1): UNAVAILABLE"},
                    {"text": "\u26a0 API error (attempt 2): UNAVAILABLE"},
                    {"text": "Here is the answer"},
                    {"text": " and more"},
                ],
            },
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.say(workspace, chat, "hi")

        self.assertEqual(
            self.wait_messages(workspace, chat, 2)[1]["content"],
            "\u26a0 API error (attempt 1): UNAVAILABLE\n\n"
            "\u26a0 API error (attempt 2): UNAVAILABLE\n\n"
            "Here is the answer and more",
        )

    def test_a_turn_that_ends_on_a_notice_of_the_agents_trouble_is_a_failed_turn(self):
        quota = "\u26a0 Individual quota reached. Please upgrade your plan."
        workspace, chat = self.notice_chat(
            [
                {"text": "Looking at it."},
                {"tool": {"id": "c1", "name": "read_file", "status": "completed"}},
                {"text": quota},
            ]
        )

        found: list[dict] = []

        def failed() -> bool:
            # the Agent's text is saved while it streams and the failure notice after it, so wait for the notice
            found[:] = self.wait_messages(workspace, chat, 2)
            return found[-1]["role"] == "system"

        self.app.wait_until(failed, f"the failure notice in Chat #{chat}")
        last = found[-1]

        self.assertEqual(last["role"], "system")  # not an answer
        self.assertIn("Individual quota reached", last["content"])
        self.assertIn("Agent failed", last["content"])

    def test_a_notice_that_the_agent_got_past_is_not_a_failure(self):
        for steps in (
            [{"text": "\u26a0 API error (attempt 1)"}, {"text": "Here is the answer"}],  # text after it
            [
                {"text": "\u26a0 API error (attempt 1)"},
                {"tool": {"id": "c1", "name": "read_file", "status": "completed"}},
            ],  # a tool call after it
        ):
            workspace, chat = self.notice_chat(steps)
            self.assertEqual(self.wait_messages(workspace, chat, 2)[-1]["role"], "assistant")

    def test_the_words_of_a_notice_in_an_answer_are_not_taken_for_one(self):
        workspace, chat = self.notice_chat(
            [{"text": "The log says: Individual quota reached."}, {"text": "\n\nThat is the cause."}]
        )

        last = self.wait_messages(workspace, chat, 2)[-1]

        self.assertEqual(last["role"], "assistant")
        self.assertIn("Individual quota reached", last["content"])

    def test_a_form_with_nothing_to_ask_is_declined_instead_of_waiting_forever(self):
        for name, schema in (("empty", {"type": "object", "properties": {}}), ("junk", {"properties": {"a": 1}})):
            workspace, chat, _ = self.ask_form(f"acp-ask-{name}", schema)

            text = self.wait_messages(workspace, chat, 2)[1]["content"]

            self.assertEqual(text, '[elicit:{"action":"decline"}] done', name)

    def test_a_blank_title_falls_back_to_the_field_name_and_a_typed_multi_answer_uses_the_twin_field(self):
        schema = {
            "type": "object",
            "properties": {
                "tags": {
                    "type": "array",
                    "title": "  ",
                    "items": {"oneOf": [{"const": "a", "title": " "}, {"const": "b", "title": "Beta"}]},
                },
                "tags_other": {"type": "string"},
            },
        }
        workspace, chat, _ = self.ask_form("acp-ask-blank", schema)
        request = self.open_request(workspace, chat)

        question = request["payload"]["questions"][0]
        self.assertEqual((question["question"], [c["label"] for c in question["choices"]]), ("tags", ["a", "Beta"]))
        self.app.post(f"/workspaces/{workspace}/chats/{chat}/requests/{request['id']}/reply", {"answers": [["mine"]]})

        self.assertEqual(
            self.wait_messages(workspace, chat, 2)[1]["content"],
            '[elicit:{"action":"accept","content":{"tags_other":"mine"}}] done',
        )

    def test_choices_and_a_typed_answer_to_a_multi_select_go_back_together(self):
        schema = {
            "type": "object",
            "properties": {
                "q2": {
                    "type": "array",
                    "title": "Features",
                    "items": {"anyOf": [{"const": "1", "title": "Logging"}, {"const": "3", "title": "Docs"}]},
                },
                "q2_other": {"type": "string", "title": "Other"},
            },
        }
        workspace, chat, _ = self.ask_form("acp-ask-both", schema)
        request = self.open_request(workspace, chat)

        self.app.post(
            f"/workspaces/{workspace}/chats/{chat}/requests/{request['id']}/reply",
            {"answers": [["Logging", "Docs", "metrics"]]},
        )

        self.assertEqual(
            self.wait_messages(workspace, chat, 2)[1]["content"],
            '[elicit:{"action":"accept","content":{"q2":["1","3"],"q2_other":"metrics"}}] done',
        )
