"""Request cards of an ACP Agent, answered in a real browser. Skipped, never passed, without Playwright and Chromium."""

import pytest

from tests.support.agents import add_acp_agent
from tests.support.browser import BrowserCase
from tests.support.screens import ChatScreen, ShellScreen

pytestmark = pytest.mark.domain_conversation


class RequestCardTests(BrowserCase):
    count = 0

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_acp_agent(
            cls.app,
            "card-ask",
            {
                "session_id": "card_ask",
                "steps": [
                    {
                        "elicitation": {
                            "schema": {
                                "type": "object",
                                "properties": {
                                    "colour": {
                                        "type": "string",
                                        "title": "Which colour?",
                                        "oneOf": [
                                            {"const": "red", "title": "red"},
                                            {"const": "blue", "title": "blue"},
                                        ],
                                    }
                                },
                            }
                        }
                    },
                    {"text": " done"},
                ],
            },
        )
        add_acp_agent(
            cls.app,
            "card-free",
            {
                "session_id": "card_free",
                "steps": [
                    {
                        "elicitation": {
                            "schema": {
                                "type": "object",
                                "properties": {"name": {"type": "string", "title": "What is your name?"}},
                            }
                        }
                    },
                    {"text": " done"},
                ],
            },
        )
        add_acp_agent(
            cls.app,
            "card-permission",
            {
                "session_id": "card_permission",
                "steps": [
                    {
                        "permission": {
                            "toolCall": {
                                "toolCallId": "c1",
                                "name": "delete build/",
                                "kind": "delete",
                                "title": "rm -rf",
                                "locations": [{"path": "/tmp/outside-build"}],
                            }
                        }
                    },
                    {"text": " done"},
                ],
            },
        )

    def chat_waiting(self, agent: str) -> tuple[str, int]:
        RequestCardTests.count += 1
        name = f"workspace-{agent}-{RequestCardTests.count}"
        folder = self.app.work_directory / name
        folder.mkdir()
        self.app.post(
            "/workspaces",
            {
                "name": name,
                "display_name": name.upper(),
                "work_directory": str(folder),
            },
        )
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": agent})
        self.app.post(f"/workspaces/{name}/chats/{chat['number']}/messages", {"role": "user", "content": "go"})
        self.app.wait_until(
            lambda: bool(self.app.get(f"/workspaces/{name}/chats/{chat['number']}/requests")["items"]), "the request"
        )
        return name, chat["number"]

    def form_waiting(self, schema: dict) -> tuple[str, int]:
        """A Chat whose Agent asks a form of several fields: one question each (an ACP elicitation)."""
        RequestCardTests.count += 1
        agent = add_acp_agent(
            self.app,
            f"card-form-{RequestCardTests.count}",
            {
                "session_id": f"form_{RequestCardTests.count}",
                "steps": [{"elicitation": {"schema": schema}}, {"text": " done"}],
            },
        )
        name = f"workspace-form-{RequestCardTests.count}"
        folder = self.app.work_directory / name
        folder.mkdir()
        self.app.post(
            "/workspaces",
            {
                "name": name,
                "display_name": name.upper(),
                "work_directory": str(folder),
            },
        )
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": agent})["number"]
        self.app.post(f"/workspaces/{name}/chats/{chat}/messages", {"role": "user", "content": "ask"})
        self.app.wait_until(
            lambda: bool(self.app.get(f"/workspaces/{name}/chats/{chat}/requests")["items"]), "the request"
        )
        return name, chat

    FORM = {  # three questions: several answers (a list), one of two choices (Yes / No), and free text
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
    # one question that takes a choice or a typed answer
    FILENAME_FORM = {
        "type": "object",
        "properties": {
            "q1": {
                "type": "string",
                "title": "Which output filename do you prefer?",
                "oneOf": [{"const": "1", "title": "output.txt"}, {"const": "2", "title": "result.txt"}],
            },
            "q1_other": {"type": "string", "title": "Other"},
        },
    }

    def assistant_text(self, name: str, number: int) -> str:
        messages = self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
        return "\n".join(m["content"] for m in messages if m["role"] == "assistant")

    def test_a_cancelled_question_is_a_block_with_one_line_for_each_question(self):
        name, number = self.form_waiting(
            {
                "type": "object",
                "properties": {
                    "colour": {"type": "string", "title": "Which colour?"},
                    "size": {"type": "string", "title": "Which size?"},
                },
            }
        )
        self.app.post(f"/workspaces/{name}/chats/{number}/cancel", {})
        self.app.wait_until(
            lambda: any(
                r.get("state") == "cancelled"
                for r in self.app.get(f"/workspaces/{name}/chats/{number}/requests")["items"]
            ),
            "the question request to be cancelled",
        )

        page = self.open(f"#/w/{name}/chat/{number}")
        chat_screen = ChatScreen(page)
        block = chat_screen.thread.get_by_test_id("question-log")
        block.wait_for(state="visible")
        self.assertEqual(block.get_by_role("heading").count(), 0)
        self.assertEqual(block.get_by_role("listitem").all_inner_texts(), ["Which colour?", "Which size?"])

    def test_a_question_card_aligns_with_the_message_box(self):
        name, number = self.chat_waiting("card-ask")
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_screen = ChatScreen(page)

        popup = chat_screen.question_popup
        popup.wait_for(state="visible")
        card = popup.bounding_box()
        box = chat_screen.composer_wrap.bounding_box()
        self.assertIsNotNone(card)
        self.assertIsNotNone(box)
        self.assertAlmostEqual(card["x"], box["x"], delta=1)
        self.assertAlmostEqual(card["width"], box["width"], delta=1)
        self.assertAlmostEqual(card["y"] + card["height"], box["y"], delta=1)

        chat_screen.question_cards.get_by_label("blue").click()
        page.get_by_role("button", name="Send answers").click()
        self.app.wait_until(lambda: '"colour":"blue"' in self.assistant_text(name, number), "the Agent to continue")

    def test_a_question_with_choices_is_answered_by_picking_one(self):
        name, number = self.chat_waiting("card-ask")
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_screen = ChatScreen(page)

        card = chat_screen.question_cards
        card.wait_for(state="visible")
        self.assertIn("Which colour?", card.inner_text())
        card.get_by_label("blue").click()  # one answer: the review step opens by itself
        card.get_by_text("Send these answers?").wait_for()
        page.get_by_role("button", name="Send answers").click()

        log = chat_screen.question_logs
        log.wait_for(state="visible")
        done = log.inner_text()
        self.assertEqual(log.get_by_role("heading").count(), 0)
        self.assertEqual(log.get_by_test_id("question-log-text").inner_text(), "Which colour?")
        self.assertEqual(log.get_by_test_id("question-log-answer").inner_text(), "blue")
        self.assertNotIn("→", done)
        self.assertNotIn("Answered", done)
        self.assertNotIn(" / ", done)  # one line each, not a slash-joined sentence
        self.app.wait_until(lambda: '"colour":"blue"' in self.assistant_text(name, number), "the Agent to continue")

    def test_an_answered_question_stays_in_the_conversation_between_the_messages_after_a_reload(self):
        name, number = self.chat_waiting("card-ask")
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_screen = ChatScreen(page)
        card = chat_screen.question_cards
        card.wait_for(state="visible")
        card.get_by_label("blue").click()
        page.get_by_role("button", name="Send answers").click()
        self.app.wait_until(lambda: '"colour":"blue"' in self.assistant_text(name, number), "the Agent to continue")

        page.reload()

        thread = chat_screen.thread
        user_wrap = thread.get_by_test_id("message-wrap-user").first
        q_log = thread.get_by_test_id("question-log").first
        assistant_wrap = (
            thread.get_by_test_id("message-wrap-assistant").or_(thread.get_by_test_id("turn-response")).first
        )
        user_wrap.wait_for(state="visible")
        q_log.wait_for(state="visible")
        assistant_wrap.wait_for(state="visible")
        user_box = user_wrap.bounding_box()
        log_box = q_log.bounding_box()
        assistant_box = assistant_wrap.bounding_box()
        self.assertIsNotNone(user_box)
        self.assertIsNotNone(log_box)
        self.assertIsNotNone(assistant_box)
        self.assertLess(user_box["y"], log_box["y"])
        self.assertLess(log_box["y"], assistant_box["y"])
        self.assertEqual(q_log.get_by_role("heading").count(), 0)
        self.assertEqual(q_log.get_by_test_id("question-log-text").inner_text(), "Which colour?")
        self.assertEqual(q_log.get_by_test_id("question-log-answer").inner_text(), "blue")

    def test_a_question_without_choices_takes_the_answer_typed_in_the_message_box(self):
        name, number = self.chat_waiting("card-free")
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_screen = ChatScreen(page)
        card = chat_screen.question_cards
        card.wait_for(state="visible")
        box = page.get_by_role("textbox")
        next_step = page.get_by_role("button", name="Next", exact=True)

        self.assertTrue(box.is_enabled())  # the message box is the answer's box
        self.assertEqual(box.get_attribute("placeholder"), "Type your answer")
        self.assertTrue(next_step.is_disabled())  # nothing to confirm yet
        box.fill("Ada")
        next_step.click()

        card.get_by_text("Send these answers?").wait_for()
        self.assertIn("Ada", card.inner_text())
        self.assertTrue(box.is_disabled())  # the review step closes the box
        page.get_by_role("button", name="Send answers").click()

        log = chat_screen.question_logs
        log.wait_for(state="visible")
        self.assertEqual(log.get_by_test_id("question-log-answer").inner_text(), "Ada")
        self.app.wait_until(lambda: '"name":"Ada"' in self.assistant_text(name, number), "the Agent to continue")

    def test_several_questions_are_steps_that_keep_their_answers_until_they_are_reviewed_and_sent(self):
        name, number = self.form_waiting(self.FORM)
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_screen = ChatScreen(page)
        card = chat_screen.question_cards
        card.wait_for(state="visible")
        box = page.get_by_role("textbox")
        next_step = page.get_by_role("button", name="Next", exact=True)
        heading = card.get_by_role("heading", level=4)
        progress = card.get_by_test_id("question-progress")

        self.assertEqual(heading.inner_text(), "Tags")
        self.assertEqual(progress.inner_text(), "1 / 3")
        self.assertTrue(card.get_by_role("button", name="Skip", exact=True).is_visible())
        self.assertTrue(box.is_disabled())  # choices only: the box says to choose above
        self.assertEqual(box.get_attribute("placeholder"), "Choose an option above…")
        self.assertTrue(next_step.is_disabled())
        card.get_by_label("Alpha").check()  # several answers: no automatic step
        card.get_by_label("Beta").check()
        self.assertEqual(progress.inner_text(), "1 / 3")
        self.assertTrue(next_step.is_disabled())  # composer button stays disabled when no text input
        self.assertTrue(card.get_by_role("button", name="Continue", exact=True).is_visible())
        card.get_by_role("button", name="Continue", exact=True).click()

        self.assertEqual(heading.inner_text(), "Sure?")
        self.assertEqual(progress.inner_text(), "2 / 3")
        self.assertTrue(card.get_by_role("button", name="Skip", exact=True).is_visible())
        card.get_by_label("No").click()  # one answer: the next step opens by itself
        self.assertEqual(heading.inner_text(), "How many?")
        self.assertEqual(progress.inner_text(), "3 / 3")
        self.assertTrue(card.get_by_role("button", name="Skip", exact=True).is_visible())
        self.assertTrue(box.is_enabled())  # free text
        box.fill("3")
        self.assertTrue(card.get_by_role("button", name="Continue", exact=True).is_visible())
        self.assertTrue(next_step.is_enabled())
        next_step.click()

        card.get_by_text("Send these answers?").wait_for()
        self.assertEqual(heading.inner_text(), "Send these answers?")
        self.assertEqual(progress.inner_text(), "Review")
        self.assertEqual(card.get_by_role("button", name="Skip", exact=True).count(), 0)
        self.assertEqual(card.get_by_role("button", name="Continue", exact=True).count(), 0)
        text = card.inner_text()
        for shown in ("Alpha, Beta", "No", "3"):
            self.assertIn(shown, text)
        card.get_by_role("button", name="Tags").click()  # a row goes back to that question
        self.assertEqual(heading.inner_text(), "Tags")
        self.assertEqual(progress.inner_text(), "1 / 3")
        self.assertTrue(card.get_by_role("button", name="Continue", exact=True).is_visible())
        self.assertTrue(card.get_by_label("Alpha").is_checked())  # what was chosen is still there
        page.get_by_role("button", name="Next question").click()
        page.get_by_role("button", name="Next question").click()
        self.assertEqual(box.input_value(), "3")  # and what was typed
        page.get_by_role("button", name="Next question").click()
        page.get_by_role("button", name="Send answers").click()

        chat_screen.question_logs.wait_for(state="visible")
        self.app.wait_until(
            lambda: '"count":3,"sure":false,"tags":["a","b"]' in self.assistant_text(name, number),
            "the Agent to continue",
        )

    def test_a_question_with_choices_and_free_text_takes_one_of_them(self):
        name, number = self.form_waiting(self.FILENAME_FORM)
        page = self.open(f"#/w/{name}/chat/{number}")
        card = ChatScreen(page).question_cards
        card.wait_for(state="visible")
        box = page.get_by_role("textbox")

        self.assertTrue(box.is_enabled())
        box.fill("mine.txt")
        card.get_by_label("result.txt").wait_for()
        self.assertFalse(card.get_by_label("result.txt").is_checked())
        card.get_by_label("result.txt").click()  # a choice replaces what was typed, and the review opens
        card.get_by_text("Send these answers?").wait_for()
        card.get_by_role("button", name="Which output filename do you prefer?").click()
        self.assertEqual(box.input_value(), "")
        box.fill("mine.txt")
        self.assertFalse(card.get_by_label("result.txt").is_checked())  # typing replaces the choice
        page.get_by_role("button", name="Next", exact=True).click()
        page.get_by_role("button", name="Send answers").click()

        self.app.wait_until(lambda: "q1_other" in self.assistant_text(name, number), "the typed answer to arrive")

    def test_skipped_questions_show_skipped_in_review_and_can_be_sent(self):
        name, number = self.form_waiting(self.FORM)
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_screen = ChatScreen(page)
        card = chat_screen.question_cards
        card.wait_for(state="visible")
        send = page.get_by_role("button", name="Send answers")

        card.get_by_role("button", name="Skip", exact=True).click()
        page.get_by_role("button", name="Next question").click()
        card.get_by_role("button", name="Skip", exact=True).click()
        card.get_by_text("Send these answers?").wait_for()
        self.assertEqual(card.get_by_text("Skipped", exact=True).count(), 3)
        self.assertEqual(card.get_by_role("button", name="Skip", exact=True).count(), 0)
        self.assertEqual(card.get_by_role("button", name="Continue", exact=True).count(), 0)
        self.assertNotIn("The Agent is waiting for your answer.", card.inner_text())
        self.assertTrue(page.get_by_test_id("composer-instructions").is_hidden())
        self.assertTrue(chat_screen.thinking_status.is_visible())
        self.assertTrue(send.is_enabled())
        send.click()

        log = chat_screen.question_logs
        log.wait_for(state="visible")
        self.assertEqual(log.get_by_test_id("question-log-answer").all_inner_texts(), ["Skipped"] * 3)
        self.app.wait_until(lambda: "Skipped" in self.assistant_text(name, number), "skipped answers to arrive")

    def test_a_reply_the_agent_did_not_accept_leaves_the_review_open_to_send_again(self):
        name, number = self.chat_waiting("card-free")
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_screen = ChatScreen(page)
        card = chat_screen.question_cards
        card.wait_for(state="visible")
        refused = []

        def refuse_once(route):
            if refused:
                route.continue_()
            else:
                refused.append(route.request.url)
                route.fulfill(
                    status=502,
                    content_type="application/json",
                    body='{"error": {"code": "delivery_failed", "message": "no"}}',
                )

        page.route("**/requests/*/reply", refuse_once)
        page.get_by_role("textbox").fill("Ada")
        page.get_by_role("button", name="Next", exact=True).click()
        page.get_by_role("button", name="Send answers").click()

        page.get_by_role("alert").filter(
            has_text="The Agent did not accept the reply. You can send it again."
        ).wait_for(state="visible")
        self.problems.clear()  # the 502 the test provoked is reported by the browser as a failed load
        card.get_by_text("Send these answers?").wait_for()  # still the review step
        page.get_by_role("button", name="Send answers").click()

        chat_screen.question_logs.wait_for(state="visible")
        self.app.wait_until(lambda: '"name":"Ada"' in self.assistant_text(name, number), "the Agent to continue")

    def test_the_message_typed_before_a_question_comes_back_when_it_is_answered(self):
        RequestCardTests.count += 1
        name = f"workspace-draft-{RequestCardTests.count}"
        folder = self.app.work_directory / name
        folder.mkdir()
        self.app.post(
            "/workspaces",
            {
                "name": name,
                "display_name": name.upper(),
                "work_directory": str(folder),
            },
        )
        number = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "card-free"})["number"]
        page = self.open(f"#/w/{name}/chat/{number}")
        box = page.get_by_role("textbox")
        box.fill("my own draft")

        self.app.post(
            f"/workspaces/{name}/chats/{number}/messages", {"role": "user", "content": "go"}
        )  # the Agent asks
        ChatScreen(page).question_cards.wait_for(state="visible")
        self.assertEqual(box.input_value(), "")  # the box is the answer's now
        box.fill("Ada")
        page.get_by_role("button", name="Next", exact=True).click()
        page.get_by_role("button", name="Send answers").click()

        self.app.wait_until(lambda: box.is_enabled() and box.input_value() == "my own draft", "the draft to come back")
        self.app.wait_until(lambda: '"name":"Ada"' in self.assistant_text(name, number), "the Agent to continue")

    def test_a_choice_only_question_keeps_the_message_box_closed_until_it_is_answered(self):
        name, number = self.chat_waiting("card-ask")
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_screen = ChatScreen(page)
        box = page.get_by_role("textbox")

        chat_screen.question_cards.wait_for(state="visible")
        # Left panel shows only the running dot (never a '?' badge) while waiting for input.
        left_chat = ShellScreen(page).left_panel.locator(f'a[href="#/w/{name}/chat/{number}"]')
        left_chat.get_by_role("img", name="Running").wait_for(state="visible")
        self.assertNotIn("?", left_chat.inner_text())
        stop_btn = page.get_by_role("button", name="Stop")
        stop_btn.wait_for(state="visible")
        self.assertTrue(stop_btn.is_enabled())
        self.assertTrue(box.is_disabled())
        self.assertEqual(box.get_attribute("placeholder"), "Choose an option above…")
        chat_screen.question_cards.get_by_label("blue").click()
        page.get_by_role("button", name="Send answers").click()

        self.app.wait_until(box.is_enabled, "the message box to open again")
        self.assertEqual(box.get_attribute("placeholder"), "Describe what you want done.")

    def test_a_permission_shows_its_details_and_offers_no_allow_always(self):
        name, number = self.chat_waiting("card-permission")
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_screen = ChatScreen(page)

        card = chat_screen.permission_cards
        card.wait_for(state="visible")
        text = card.inner_text()
        self.assertIn("/tmp/outside-build", text)
        self.assertEqual(card.get_by_role("button", name="Allow always").count(), 0)
        card.get_by_role("button", name="Deny").click()

        card.wait_for(state="detached")  # a decided permission is not kept
        self.assertEqual(chat_screen.question_logs.count(), 0)
        self.app.wait_until(lambda: "[perm:deny]" in self.assistant_text(name, number), "the Agent to continue")

    def test_a_chat_waiting_for_a_decision_cannot_send_until_it_is_decided(self):
        name, number = self.chat_waiting("card-permission")
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_screen = ChatScreen(page)

        card = chat_screen.permission_cards
        card.wait_for(state="visible")
        stop_btn = page.get_by_role("button", name="Stop")
        stop_btn.wait_for(state="visible")  # primary button is Stop until decided
        self.assertTrue(stop_btn.is_enabled())
        page.get_by_role("button", name="Deny").click()

        card.wait_for(state="detached")
        self.app.wait_until(lambda: "[perm:deny]" in self.assistant_text(name, number), "the Agent to continue")
        send = page.get_by_role("button", name="Send (Ctrl+Enter)")
        send.wait_for(state="visible")
        self.assertTrue(send.is_disabled())  # disabled while empty
        chat_screen.message_input.fill("next")
        self.app.wait_until(send.is_enabled, "the Send button to open again")
