"""Managing Chats and turning them into Tasks, through the Web API.

The left panel's Rename, Pin, Archive and Delete are PATCH and DELETE on a Chat. Chats are ordered by last activity
(a message, a new title or a new Agent); pinning and archiving are not activity. Ordering scenarios advance a
deterministic fake clock between actions instead of sleeping.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.scenarios.backend.test_chat_turns import ChatCase
from towaflow.infra.clock import override_clock

pytestmark = pytest.mark.domain_conversation


class ManagementCase(ChatCase):
    def setUp(self) -> None:
        super().setUp()
        self._now = datetime(2026, 12, 19, 0, 0, 0, tzinfo=UTC)
        self.enterContext(override_clock(lambda: self._now))

    def numbers(self, workspace: str, query: str = "") -> list[int]:
        return [c["number"] for c in self.app.get(f"/workspaces/{workspace}/chats{query}")["items"]]

    def edit(self, workspace: str, chat: dict, **fields):
        return self.app.call("PATCH", f"/workspaces/{workspace}/chats/{chat['number']}", fields)

    def later(self) -> None:
        self._now += timedelta(seconds=2)


class EditingTests(ManagementCase):
    def test_a_chat_is_renamed_and_the_new_title_is_trimmed(self):
        workspace, _ = self.chat_workspace()
        chat = self.new_chat(workspace)

        renamed = self.assertReply(self.edit(workspace, chat, title="  Release plan  "), 200).data

        self.assertEqual(renamed["title"], "Release plan")
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["title"], "Release plan")

    def test_an_empty_title_null_and_unknown_fields_are_refused(self):
        workspace, _ = self.chat_workspace()
        chat = self.new_chat(workspace)

        for body in ({"title": ""}, {"title": "   "}, {"title": None}, {"bogus": 1}, {}):
            with self.subTest(body=body):
                self.assertReply(self.edit(workspace, chat, **body), 400, "invalid_request")

        self.assertEqual(
            self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["title"], f"CHAT#{chat['number']}"
        )

    def test_an_agent_can_be_changed_and_a_cleared_agent_leaves_the_chat_unable_to_answer(self):
        workspace, _ = self.chat_workspace("echo-agent")
        chat = self.new_chat(workspace)

        changed = self.assertReply(self.edit(workspace, chat, agent_tool_name="plain-echo-agent"), 200).data
        self.assertEqual(changed["agent_tool"]["name"], "plain-echo-agent")
        self.assertReply(self.edit(workspace, chat, agent_tool_name="nobody"), 400, "invalid_request")

        # The Workspace default is copied when a Chat is created; it is not followed later.
        cleared = self.assertReply(self.edit(workspace, chat, agent_tool_name=None), 200).data
        self.assertIsNone(cleared["agent_tool"])
        self.assertReply(self.send(workspace, chat), 503, "service_unavailable")
        self.assertEqual(self.messages(workspace, chat), [])

    def field_names(self, reply) -> list[str]:
        return [field["name"] for field in reply.data["error"]["fields"]]

    def test_every_independent_problem_is_reported_together_and_nothing_is_saved(self):
        workspace, _ = self.chat_workspace()
        chat = self.new_chat(workspace)
        before = self.numbers(workspace)
        bad = {"title": " ", "agent_tool_name": "no-such"}

        edited = self.edit(workspace, chat, **bad)
        created = self.app.call("POST", f"/workspaces/{workspace}/chats", bad)

        for reply in (edited, created):
            self.assertReply(reply, 400, "invalid_request")
            self.assertCountEqual(self.field_names(reply), ["title", "agent_tool_name"])
        self.assertEqual(self.numbers(workspace), before)
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["title"], chat["title"])

    def test_pin_and_archive_need_a_real_boolean(self):
        workspace, _ = self.chat_workspace()
        chat = self.new_chat(workspace)

        for body in ({"pinned": "yes"}, {"pinned": 1}, {"archived": "true"}, {"archived": None}):
            with self.subTest(body=body):
                self.assertReply(self.edit(workspace, chat, **body), 400, "invalid_request")

    def test_an_unknown_chat_is_404_for_every_action(self):
        workspace, _ = self.chat_workspace()
        base = f"/workspaces/{workspace}/chats/99"

        for method, body in (("GET", None), ("PATCH", {"title": "x"}), ("DELETE", None)):
            with self.subTest(method=method):
                self.assertReply(self.app.call(method, base, body), 404, "not_found")
        self.assertReply(self.app.call("GET", f"{base}/messages"), 404, "not_found")


class OrderTests(ManagementCase):
    def test_chats_are_ordered_by_last_activity_newest_first(self):
        workspace, _ = self.chat_workspace("plain-echo-agent")
        one, two, three = (self.new_chat(workspace) for _ in range(3))
        self.assertEqual(self.numbers(workspace), [3, 2, 1])

        self.later()
        self.edit(workspace, one, title="Touched first")

        self.assertEqual(self.numbers(workspace), [1, 3, 2])

        self.later()
        self.send(workspace, two)
        self.wait_for_reply(workspace, two)

        self.assertEqual(self.numbers(workspace)[0], 2)

    def test_pinning_is_not_activity_and_unpinning_restores_the_order(self):
        workspace, _ = self.chat_workspace()
        one, two, three = (self.new_chat(workspace) for _ in range(3))
        before = self.app.get(f"/workspaces/{workspace}/chats/{one['number']}")["updated_at"]
        self.later()

        pinned = self.assertReply(self.edit(workspace, one, pinned=True), 200).data

        self.assertTrue(pinned["pinned_at"])
        self.assertEqual(pinned["updated_at"], before)

        unpinned = self.assertReply(self.edit(workspace, one, pinned=False), 200).data

        self.assertIsNone(unpinned["pinned_at"])
        self.assertEqual(self.numbers(workspace), [3, 2, 1])

    def test_archiving_is_reversible_and_is_not_activity(self):
        workspace, _ = self.chat_workspace()
        one, two = self.new_chat(workspace), self.new_chat(workspace)
        before = self.app.get(f"/workspaces/{workspace}/chats/{one['number']}")["updated_at"]
        self.later()

        archived = self.assertReply(self.edit(workspace, one, archived=True), 200).data

        self.assertTrue(archived["archived"])
        self.assertEqual(archived["updated_at"], before)
        self.assertEqual(self.numbers(workspace), [two["number"]])
        self.assertEqual(self.numbers(workspace, "?archive=archived"), [one["number"]])
        self.assertEqual(sorted(self.numbers(workspace, "?archive=all")), [one["number"], two["number"]])
        self.assertEqual(
            self.app.get(f"/workspaces/{workspace}/chats/{one['number']}")["archived"], True
        )  # still readable

        self.assertReply(self.edit(workspace, one, archived=False), 200)

        self.assertEqual(self.numbers(workspace), [2, 1])

    def test_an_archive_filter_outside_the_three_values_and_a_bad_limit_are_refused(self):
        workspace, _ = self.chat_workspace()

        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/chats?archive=bogus"), 400, "invalid_request")
        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/chats?limit=0"), 400, "invalid_request")
        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/chats?limit=201"), 400, "invalid_request")

    def test_a_search_finds_chats_by_title_in_both_sections_whatever_their_archive_state(self):
        workspace, _ = self.chat_workspace()
        names = {"pin": "Alpha Pinned", "pin_old": "alpha archived pin", "plain": "ALPHA plain", "other": "Beta"}
        chats = {key: self.new_chat(workspace) for key in names}
        for key, title in names.items():
            self.assertReply(self.edit(workspace, chats[key], title=title), 200)
        for key in ("pin", "pin_old"):
            self.assertReply(self.edit(workspace, chats[key], pinned=True), 200)
        self.assertReply(self.edit(workspace, chats["pin_old"], archived=True), 200)

        def number(key: str) -> int:
            return chats[key]["number"]

        def got(query: str) -> list[int]:
            return self.numbers(workspace, query)

        # the two sections of the left panel are the same filter with pinned=true and pinned=false
        self.assertEqual(got("?q=alpha&pinned=true"), [number("pin")])
        self.assertEqual(got("?q=alpha&pinned=false"), [number("plain")])
        self.assertEqual(got("?q=alpha&pinned=true&archive=archived"), [number("pin_old")])
        self.assertEqual(got("?q=alpha&pinned=false&archive=archived"), [])
        self.assertEqual(sorted(got("?q=ALPHA&archive=all")), sorted([number(k) for k in ("pin", "pin_old", "plain")]))
        self.assertEqual(got("?q=%20beta%20"), [number("other")])  # the text is trimmed
        self.assertEqual(got("?q="), got(""))  # an empty search is no filter

    def test_a_search_takes_wildcards_literally(self):
        workspace, _ = self.chat_workspace()
        for title in ("100% done", "snake_case", "plain"):
            self.assertReply(self.edit(workspace, self.new_chat(workspace), title=title), 200)

        def titles(query: str) -> list[str]:
            return sorted(
                c["title"] for c in self.app.get(f"/workspaces/{workspace}/chats?archive=all{query}")["items"]
            )

        self.assertEqual(titles("&q=%25"), ["100% done"])
        self.assertEqual(titles("&q=_"), ["snake_case"])
        self.assertEqual(titles("&q=%5C"), [])

    def test_the_list_can_be_limited(self):
        workspace, _ = self.chat_workspace()
        for _ in range(3):
            self.new_chat(workspace)

        self.assertEqual(len(self.app.get(f"/workspaces/{workspace}/chats?limit=2")["items"]), 2)


class ArchivedAndDeletedTests(ManagementCase):
    def test_an_archived_chat_allows_task_creation_and_unarchives_on_new_message(self):
        workspace, _ = self.chat_workspace("plain-echo-agent")
        chat = self.new_chat(workspace)
        self.edit(workspace, chat, archived=True)

        # Creating a Task from an archived Chat succeeds and leaves the Chat archived.
        task_reply = self.assertReply(
            self.app.call(
                "POST", f"/workspaces/{workspace}/chats/{chat['number']}/tasks", {"title": "x", "content": "y"}
            ),
            201,
        )
        self.assertEqual(task_reply.data["title"], "x")
        self.assertTrue(self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")["archived"])

        # Sending a message to an archived Chat automatically unarchives it and records chat.updated in the audit log.
        self.assertReply(self.send(workspace, chat, "hello again"), 202)
        self.wait_for_reply(workspace, chat)
        refreshed = self.app.get(f"/workspaces/{workspace}/chats/{chat['number']}")
        self.assertFalse(refreshed["archived"])
        self.assertIn(chat["number"], self.numbers(workspace))
        audit_items = self.app.get("/audit?q=chat.updated")["items"]
        self.assertTrue(
            any(
                e["kind"] == "chat.updated"
                and e["detail"].get("workspace_name") == workspace
                and e["detail"].get("number") == chat["number"]
                and e["detail"].get("archived") is False
                for e in audit_items
            )
        )

    def test_a_deleted_chat_and_its_messages_are_gone(self):
        workspace, _ = self.chat_workspace("plain-echo-agent")
        chat = self.new_chat(workspace)
        self.send(workspace, chat)
        self.wait_for_reply(workspace, chat)

        self.assertReply(self.app.call("DELETE", f"/workspaces/{workspace}/chats/{chat['number']}"), 204)

        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/chats/{chat['number']}"), 404, "not_found")
        self.assertReply(
            self.app.call("GET", f"/workspaces/{workspace}/chats/{chat['number']}/messages"), 404, "not_found"
        )
        self.assertEqual(self.numbers(workspace), [])

    def test_deleting_a_chat_keeps_the_tasks_made_from_it(self):
        workspace, _ = self.chat_workspace()
        chat = self.new_chat(workspace)
        task = self.app.post(
            f"/workspaces/{workspace}/chats/{chat['number']}/tasks", {"title": "Keep me", "content": "body"}
        )

        self.assertReply(self.app.call("DELETE", f"/workspaces/{workspace}/chats/{chat['number']}"), 204)

        kept = self.app.get(f"/workspaces/{workspace}/tasks/{task['number']}")
        self.assertEqual((kept["title"], kept["chat_number"]), ("Keep me", None))

    def test_numbers_are_not_reused_after_a_delete(self):
        workspace, _ = self.chat_workspace()
        first = self.new_chat(workspace)
        self.app.call("DELETE", f"/workspaces/{workspace}/chats/{first['number']}")

        second = self.new_chat(workspace)

        self.assertGreater(second["number"], first["number"])


class TasksFromAChatTests(ManagementCase):
    def answered_chat(self) -> tuple[str, dict, dict]:
        workspace, _ = self.chat_workspace("plain-echo-agent")
        chat = self.new_chat(workspace)
        self.send(workspace, chat, "plan the release")
        reply = self.wait_for_reply(workspace, chat)[-1]
        return workspace, chat, reply

    def test_add_as_task_makes_a_task_from_an_assistant_message(self):
        workspace, chat, reply = self.answered_chat()

        created = self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/chats/{chat['number']}/tasks", {"message_id": reply["id"]}),
            201,
        ).data

        self.assertEqual(created["content"], reply["content"])
        self.assertEqual((created["chat_number"], created["status"]), (chat["number"], "todo"))
        self.assertTrue(created["title"])

    def test_a_given_title_and_content_win_over_the_message(self):
        workspace, chat, reply = self.answered_chat()

        created = self.app.post(
            f"/workspaces/{workspace}/chats/{chat['number']}/tasks",
            {"message_id": reply["id"], "title": "Mine", "content": "Edited"},
        )

        self.assertEqual((created["title"], created["content"]), ("Mine", "Edited"))

    def test_the_task_may_take_a_status_at_creation_and_rejects_execution_fields(self):
        workspace, chat, _ = self.answered_chat()
        path = f"/workspaces/{workspace}/chats/{chat['number']}/tasks"

        created = self.app.post(path, {"title": "t", "content": "c", "status": "in_progress"})
        refused = self.app.call("POST", path, {"title": "t", "content": "c", "workflow_name": "ghost"})

        self.assertEqual(created["status"], "in_progress")
        self.assertReply(refused, 400, "invalid_request")
        self.assertEqual([f["name"] for f in refused.data["error"]["fields"]], ["workflow_name"])

    def test_the_message_must_be_an_assistant_message_of_the_same_chat(self):
        workspace, chat, reply = self.answered_chat()
        user_message = self.messages(workspace, chat)[0]
        other = self.new_chat(workspace)
        path = f"/workspaces/{workspace}/chats/{other['number']}/tasks"

        self.assertReply(self.app.call("POST", path, {"message_id": reply["id"]}), 400, "invalid_request")
        self.assertReply(
            self.app.call(
                "POST", f"/workspaces/{workspace}/chats/{chat['number']}/tasks", {"message_id": user_message["id"]}
            ),
            400,
            "invalid_request",
        )
        self.assertReply(
            self.app.call("POST", f"/workspaces/{workspace}/chats/{chat['number']}/tasks", {"message_id": 9999}),
            400,
            "invalid_request",
        )

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/tasks")["items"], [])

    def test_a_conversation_creates_no_task_by_itself(self):
        workspace, chat, _ = self.answered_chat()

        self.send(workspace, chat, "Summarize this conversation as a Task proposal")
        self.wait_for_reply(workspace, chat, 4)

        self.assertEqual(self.app.get(f"/workspaces/{workspace}/tasks")["items"], [])

    def test_several_tasks_can_come_from_one_chat_and_the_chat_stays_usable(self):
        workspace, chat, reply = self.answered_chat()
        path = f"/workspaces/{workspace}/chats/{chat['number']}/tasks"

        first = self.app.post(path, {"message_id": reply["id"]})
        second = self.app.post(path, {"message_id": reply["id"]})

        self.assertNotEqual(first["number"], second["number"])
        self.assertReply(self.send(workspace, chat, "go on"), 202)
