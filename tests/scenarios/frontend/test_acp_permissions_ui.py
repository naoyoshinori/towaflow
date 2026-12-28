"""ACP permission card and workspace permission rule browser scenarios."""

import pytest

from tests.scenarios.frontend._acp_ui_helpers import OFFER, OFFER_COMMAND, AcpChatUiCase
from tests.support.screens import ChatScreen, ShellScreen

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_agent_acl]


class AcpPermissionCardTests(AcpChatUiCase):
    def test_an_acp_permission_is_a_card_and_allow_always_appears_only_when_offered(self):
        name, number = self.waiting_chat({"steps": [OFFER, {"text": " done"}]})
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_ui = ChatScreen(page)

        card = chat_ui.permission_cards
        card.wait_for(state="visible")
        self.assertEqual(card.get_by_role("button", name="Allow always").count(), 1)
        card.get_by_role("button", name="Allow once").click()

        card.wait_for(state="detached")
        request = self.app.get(f"/workspaces/{name}/chats/{number}/requests")["items"][0]
        self.assertEqual((request["source"], request["state"]), ("acp", "resolved"))
        self.app.wait_until(
            lambda: any(
                "[perm:once_id]" in m["content"]
                for m in self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
            ),
            "the Agent to continue",
        )

    def test_allow_always_saves_a_rule_that_is_listed_in_permissions_and_can_be_deleted(self):
        name, number = self.waiting_chat({"steps": [OFFER_COMMAND, {"text": " done"}]})
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_ui = ChatScreen(page)

        card = chat_ui.permission_cards
        card.wait_for(state="visible")
        allow_always = card.get_by_role("button", name="Allow always")
        self.assertEqual(
            allow_always.get_attribute("title"),
            'Allow always saves "Run command: npm test" to this Workspace\'s Permissions list. '
            "You can remove it anytime in Settings → Permissions.",
        )
        self.assertNotIn("Permissions list", card.inner_text())
        self.assertEqual(card.get_by_role("status").count(), 0)
        allow_always.click()
        card.wait_for(state="detached")
        self.app.wait_until(
            lambda: any(
                "[perm:once_id]" in m["content"]  # the Agent CLI is always told "once"
                for m in self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
            ),
            "the Agent to continue",
        )

        page = self.open(f"#/w/{name}/settings/permissions")
        row = page.get_by_role("table").get_by_role("row").filter(has_text="Run command: npm test")
        row.wait_for()
        self.assertIn("Command", row.inner_text())
        row.get_by_role("button", name="Delete").click()
        page.get_by_role("dialog").get_by_role("button", name="Delete").click()
        row.wait_for(state="detached")
        self.assertFalse(
            [r for r in self.app.get(f"/workspaces/{name}/permissions")["items"] if r["kind"] == "execute"]
        )

    def test_a_request_that_cannot_be_a_rule_offers_only_once_and_deny(self):
        outside = {  # an edit outside the work directory is never remembered
            "permission": {
                "id": "1",
                "toolCall": {"toolCallId": "c1", "name": "edit", "kind": "edit", "locations": [{"path": "/etc/hosts"}]},
            }
        }
        name, number = self.waiting_chat({"steps": [outside, {"text": " done"}]})
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_ui = ChatScreen(page)

        card = chat_ui.permission_cards
        card.wait_for(state="visible")

        self.assertEqual(card.get_by_role("button", name="Allow always").count(), 0)
        card.get_by_role("button", name="Deny").click()
        card.wait_for(state="detached")

    def test_the_message_box_stays_open_while_the_turn_runs_and_closes_while_the_agent_waits(self):
        name, number, page = self.chat_with({"steps": [{"sleep": 5}, OFFER, {"text": " done"}]}, "lock")
        chat_ui = ChatScreen(page)
        box = chat_ui.message_input
        box.wait_for(state="visible")

        self.assertTrue(box.is_enabled())  # the turn runs: a message can be written (only Send waits)
        box.fill("the next thing")
        chat_ui.permission_cards.wait_for(state="visible")

        self.assertTrue(box.is_disabled())
        self.assertEqual(box.get_attribute("placeholder"), "Waiting for your decision…")
        self.assertEqual(box.input_value(), "the next thing")  # the draft is kept
        page.get_by_role("button", name="Stop").wait_for(state="visible")
        chat_ui.permission_cards.get_by_role("button", name="Allow once").click()
        chat_ui.permission_cards.wait_for(state="detached")
        self.app.wait_until(box.is_enabled, "the message box to open again")
        self.assertEqual(box.input_value(), "the next thing")

    def test_the_permission_card_sits_right_above_the_message_box_as_wide_as_it(self):
        name, number = self.waiting_chat({"steps": [OFFER, {"text": " done"}]})
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_ui = ChatScreen(page)
        chat_ui.permission_cards.wait_for(state="visible")

        card, box = chat_ui.permission_popup.bounding_box(), chat_ui.composer_wrap.bounding_box()
        self.assertEqual(chat_ui.permission_popup.evaluate("e => getComputedStyle(e).position"), "static")
        self.assertAlmostEqual(card["x"], box["x"], delta=1)
        self.assertAlmostEqual(card["width"], box["width"], delta=1)
        self.assertGreater(box["y"], card["y"] + card["height"] - 1)  # above the box, not over it
        self.assertLess(box["y"] - (card["y"] + card["height"]), 40)  # and right at it
        chat_ui.permission_cards.get_by_role("button", name="Deny").click()  # leave no Chat waiting
        chat_ui.permission_cards.wait_for(state="detached")

    def test_the_card_names_the_command_and_leaves_out_the_internals(self):
        name, number = self.waiting_chat({"steps": [OFFER_COMMAND, {"text": " done"}]})
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_ui = ChatScreen(page)
        card = chat_ui.permission_cards
        card.wait_for(state="visible")

        self.assertEqual(card.get_by_role("heading", level=4).inner_text(), "Permission requested")
        self.assertEqual(card.locator("pre").inner_text(), "npm test")
        self.assertNotIn("Tool call", card.inner_text())
        self.assertNotIn("c1", card.inner_text())
        self.assertNotIn("Targets", card.inner_text())  # the title it was named by is not repeated
        self.assertIn("Permissions list", card.get_by_role("button", name="Allow always").get_attribute("title") or "")
        self.assertNotIn("Waiting for your decision.", card.inner_text())
        card.get_by_role("button", name="Deny").click()  # leave no Chat waiting
        card.wait_for(state="detached")

    def test_two_requests_at_once_show_one_card_at_a_time_the_oldest_first(self):
        asked = [
            {"id": "1", "toolCall": {"toolCallId": "c1", "kind": "execute", "title": "first command"}},
            {"id": "2", "toolCall": {"toolCallId": "c2", "kind": "execute", "title": "second command"}},
        ]
        name, number, page = self.chat_with({"steps": [{"permissions": asked}, {"text": " done"}]}, "two")
        self.app.wait_until(
            lambda: len(self.app.get(f"/workspaces/{name}/chats/{number}/requests")["items"]) == 2, "both"
        )
        page.reload()
        chat_ui = ChatScreen(page)
        card = chat_ui.permission_cards
        card.wait_for(state="visible")

        self.assertEqual(card.count(), 1)
        self.assertIn("first command", card.inner_text())
        card.get_by_role("button", name="Deny").click()
        card.filter(has_text="second command").wait_for(state="visible")
        self.assertEqual(card.count(), 1)
        self.assertTrue(chat_ui.message_input.is_disabled())  # still waiting: one request is open
        card.get_by_role("button", name="Deny").click()
        card.wait_for(state="detached")

    def test_a_decision_the_agent_did_not_accept_keeps_the_card_and_the_message_box_closed(self):
        name, number = self.waiting_chat({"steps": [OFFER, {"text": " done"}]})
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_ui = ChatScreen(page)
        shell = ShellScreen(page)
        card = chat_ui.permission_cards
        card.wait_for(state="visible")

        page.route(
            "**/requests/*/reply", lambda route: route.fulfill(status=502, content_type="application/json", body="{}")
        )
        card.get_by_role("button", name="Deny").click()
        shell.popup_notices.get_by_text("The Agent did not accept the reply").wait_for(state="visible")
        self.problems.clear()  # the 502 the test provoked is reported by the browser as a failed load
        self.assertTrue(chat_ui.message_input.is_disabled())
        self.assertTrue(card.get_by_role("button", name="Deny").is_enabled())  # it can be sent again

        page.unroute("**/requests/*/reply")
        card.get_by_role("button", name="Deny").click()
        card.wait_for(state="detached")
        self.app.wait_until(chat_ui.message_input.is_enabled, "the message box to open again")
