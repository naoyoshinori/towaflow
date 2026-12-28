"""Chat message folding, auto-scroll, and floating composer layout browser journeys."""

import pytest

from tests.scenarios.frontend._chat_helpers import ChatJourneyCase
from tests.support.screens import ChatScreen

pytestmark = pytest.mark.domain_conversation


class ChatLayoutJourneyTests(ChatJourneyCase):
    def test_a_long_message_of_yours_is_folded_with_a_toggle_and_a_short_one_is_not(self):
        name = self.workspace("echo-agent")
        long_number = self.chat_with_reply(name, "\n\n".join(f"paragraph {n}" for n in range(1, 31)))
        short_number = self.chat_with_reply(name, "short")
        page = self.open(f"#/w/{name}/chat/{long_number}")
        chat = ChatScreen(page)
        user_wrap = chat.user_wraps
        bubble = user_wrap.get_by_test_id("chat-message")
        bubble.wait_for()
        toggle = bubble.get_by_role("button", name="Show more")  # a button inside the frame, after the text
        toggle.wait_for()
        self.assertIn("is-collapsed", bubble.get_attribute("class"))
        body = bubble.get_by_test_id("message-body")
        body_box = body.bounding_box()
        self.assertIsNotNone(body_box)
        folded = body_box["height"]
        self.assertLessEqual(folded, 12 * 16 + 2)
        self.assertEqual(toggle.get_attribute("aria-expanded"), "false")
        toggle_box = toggle.bounding_box()
        self.assertIsNotNone(toggle_box)
        self.assertGreaterEqual(toggle_box["y"], body_box["y"] + body_box["height"] - 1)
        actions_box = user_wrap.get_by_test_id("message-actions").bounding_box()
        bubble_box = bubble.bounding_box()
        self.assertIsNotNone(actions_box)
        self.assertIsNotNone(bubble_box)
        gap = actions_box["y"] - (bubble_box["y"] + bubble_box["height"])
        self.assertAlmostEqual(gap, 16, delta=1)

        toggle.click()
        self.assertNotIn("is-collapsed", bubble.get_attribute("class"))
        expanded_box = body.bounding_box()
        self.assertIsNotNone(expanded_box)
        self.assertGreater(expanded_box["height"], folded)
        self.assertEqual(bubble.get_by_role("button", name="Show less").get_attribute("aria-expanded"), "true")
        bubble.get_by_role("button", name="Show less").click()
        self.assertIn("is-collapsed", bubble.get_attribute("class"))

        page.goto(page.url.replace(f"/chat/{long_number}", f"/chat/{short_number}"))
        chat.user_wraps.get_by_test_id("chat-message").wait_for()
        # Temporal spec: allow conversation.js foldObserver (ResizeObserver) measurement
        # window after render to verify short messages never receive a "Show more" toggle.
        page.wait_for_timeout(300)
        self.assertEqual(chat.user_wraps.get_by_role("button", name="Show more").count(), 0)

    def test_existing_chat_auto_scrolls_on_open_and_new_replies_until_user_scrolls_up(self):
        name = self.workspace()
        number = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "echo-agent"})["number"]
        long_block = "\n".join(f"Line {i:02d}: " + "auto scroll verification " * 4 for i in range(1, 21))
        for idx in range(3):
            self.app.post(
                f"/workspaces/{name}/chats/{number}/messages",
                {"role": "user", "content": f"Seed turn {idx + 1}\n{long_block}"},
            )
            self.app.wait_until(
                lambda n=idx + 1: (
                    len(
                        [
                            m
                            for m in self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
                            if m["role"] == "assistant"
                        ]
                    )
                    >= n
                ),
                f"seed turn {idx + 1} finished",
            )

        page = self.open(f"#/w/{name}/chat/{number}")
        page.get_by_test_id("chat-message").last.wait_for(state="visible")
        scroller = ChatScreen(page).scroller
        at_latest_js = (
            "el => Math.abs((el.scrollHeight - (parseFloat(getComputedStyle(el, '::after').height) || 0)"
            " - el.clientHeight) - el.scrollTop) < 48"
        )
        self.app.wait_until(
            lambda: scroller.evaluate("el => el.scrollHeight > el.clientHeight + 200"),
            "existing chat overflows vertically",
        )
        self.app.wait_until(
            lambda: scroller.evaluate(at_latest_js),
            "existing chat opens scrolled to logical bottom above minimal composer",
        )

        # Sending a new long message keeps the viewport pinned to the bottom through the reply.
        page.get_by_label("Message to the agent").fill(f"Follow-up turn\n{long_block}")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()
        self.app.wait_until(
            lambda: (
                len(
                    [
                        m
                        for m in self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
                        if m["role"] == "assistant"
                    ]
                )
                >= 4
            ),
            "follow-up turn finished",
        )
        self.app.wait_until(
            lambda: scroller.evaluate(at_latest_js),
            "scrolled to logical bottom after reply arrives",
        )

        # Scrolling up manually pauses auto-scroll and shows the Scroll to latest button.
        scroller.evaluate("el => { el.scrollTop = 0; el.dispatchEvent(new Event('scroll')); }")
        scroll_btn = page.get_by_role("button", name="Scroll to latest")
        scroll_btn.wait_for(state="visible")
        self.assertLess(scroller.evaluate("el => el.scrollTop"), 50)
        # Clicking Scroll to latest returns to the minimal-composer position (not the bottom of the overscroll tail).
        scroll_btn.click()
        self.app.wait_until(
            lambda: scroller.evaluate(at_latest_js),
            "Scroll to latest lands above minimal composer",
        )

    def test_floating_composer_aligns_with_active_scrollbar_and_expands_without_moving_thread(self):
        name = self.workspace()
        k = self.app.post(
            "/knowledge",
            {
                "type": "instruction",
                "title": "Alignment Check Rule",
                "content": "Line 1\nLine 2\nLine 3\nLine 4\nLine 5",
                "favorite": True,
            },
        )
        try:
            number = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "echo-agent"})["number"]
            long_block = "\n".join(f"Line {i:02d}: " + "alignment verification " * 4 for i in range(1, 21))
            for idx in range(3):
                self.app.post(
                    f"/workspaces/{name}/chats/{number}/messages",
                    {"role": "user", "content": f"Turn {idx + 1}\n{long_block}"},
                )
                self.app.wait_until(
                    lambda n=idx + 1: (
                        len(
                            [
                                m
                                for m in self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
                                if m["role"] == "assistant"
                            ]
                        )
                        >= n
                    ),
                    f"turn {idx + 1} finished",
                )

            page = self.open(f"#/w/{name}/chat/{number}")
            page.set_viewport_size({"width": 1400, "height": 700})
            page.get_by_test_id("chat-message").last.wait_for(state="visible")
            scroller = ChatScreen(page).scroller
            at_latest_js = (
                "el => Math.abs((el.scrollHeight"
                " - (parseFloat(getComputedStyle(el, '::after').height) || 0)"
                " - el.clientHeight) - el.scrollTop) < 48"
            )
            self.app.wait_until(
                lambda: scroller.evaluate("el => el.scrollHeight > el.clientHeight + 200"),
                "chat overflows vertically",
            )
            self.app.wait_until(
                lambda: scroller.evaluate(at_latest_js),
                "chat opens scrolled to logical bottom",
            )

            # With an active vertical scrollbar, thread and floating composer share the exact same x and width.
            for vp in ({"width": 1400, "height": 700}, {"width": 760, "height": 700}):
                page.set_viewport_size(vp)
                thread_box = ChatScreen(page).thread.bounding_box()
                composer_box = ChatScreen(page).composer_wrap.bounding_box()
                self.assertAlmostEqual(composer_box["x"], thread_box["x"], delta=1)
                self.assertAlmostEqual(composer_box["width"], thread_box["width"], delta=1)

            page.set_viewport_size({"width": 1400, "height": 700})
            scroller.evaluate("el => { el.scrollTop = el.scrollHeight; }")
            last_actions = page.get_by_test_id("message-actions").last.bounding_box()
            composer_frame = ChatScreen(page).composer.bounding_box()
            self.assertLessEqual(last_actions["y"] + last_actions["height"], composer_frame["y"] + 1)

            # Expanding the composer (multiline text + expanded Instruction) overlays upward without moving scrollTop.
            scroller.evaluate("el => { el.scrollTop = 120; el.dispatchEvent(new Event('scroll')); }")
            scroll_before = scroller.evaluate("el => el.scrollTop")
            before_box = ChatScreen(page).composer_wrap.bounding_box()

            page.get_by_label("Message to the agent").fill("line 1\nline 2\nline 3\nline 4\nline 5")
            page.get_by_test_id("composer-add-context").click()
            page.get_by_role("menu").get_by_role("menuitem", name="Alignment Check Rule").click()
            page.get_by_test_id("composer-instructions-row").first.get_by_test_id("context-trigger").click()

            after_box = ChatScreen(page).composer_wrap.bounding_box()
            scroll_after = scroller.evaluate("el => el.scrollTop")
            self.assertGreater(after_box["height"], before_box["height"] + 60)
            self.assertLess(after_box["y"], before_box["y"] - 60)
            self.assertEqual(scroll_after, scroll_before)

            # Even with the composer maximized (multiline + expanded Instruction), scrolling into the fixed
            # bottom tail lets the reader bring the last message cleanly above the composer.
            page.get_by_label("Message to the agent").fill("\n".join(f"Draft line {i}" for i in range(1, 18)))
            scroller.evaluate("el => { el.scrollTop = el.scrollHeight; el.dispatchEvent(new Event('scroll')); }")
            last_actions_max = page.get_by_test_id("message-actions").last.bounding_box()
            max_composer_frame = ChatScreen(page).composer.bounding_box()
            self.assertLessEqual(last_actions_max["y"] + last_actions_max["height"], max_composer_frame["y"] + 1)
        finally:
            self.app.delete(f"/knowledge/{k['id']}")
