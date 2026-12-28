"""Pinned items first, and the cursor that pages the others (docs/design/web-api.md).

Tasks and Chats share the pinning rule; only the Chats are paged by the cursor (the Tasks list is paged by page number,
see test_list_paging.py). Items made within one second share an update time, so these tests meet the tie the cursor
must break (by number) without waiting.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.support.agents import add_agent
from towaflow.infra.clock import override_clock
from tests.support.app import BackendCase

pytestmark = pytest.mark.domain_platform


class PagingCase(BackendCase):
    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        add_agent(cls.app, "agent", "ok")

    KINDS = ("tasks", "chats")

    def make(self, workspace: str, kind: str, count: int) -> list[int]:
        body = {"title": "t", "content": "c"} if kind == "tasks" else {}
        return [self.app.post(f"/workspaces/{workspace}/{kind}", body)["number"] for _ in range(count)]

    def listed(self, path: str) -> list[dict]:
        """The items of a list."""
        return self.app.get(path)["items"]

    def page(self, workspace: str, kind: str, cursor: str | None, limit: int = 1) -> dict:
        token = f"&cursor={cursor}" if cursor else ""
        return self.app.get(f"/workspaces/{workspace}/{kind}?pinned=false&limit={limit}{token}")


class PinningTests(PagingCase):
    def test_pinned_items_come_first_newest_pin_first_and_pinned_true_lists_only_them(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                workspace = self.make_workspace()
                now = [datetime(2026, 12, 19, 0, 0, 0, tzinfo=UTC)]

                with override_clock(lambda current=now: current[0]):
                    one, two, three, four = self.make(workspace, kind, 4)
                    self.app.patch(f"/workspaces/{workspace}/{kind}/{one}", {"pinned": True})
                    now[0] += timedelta(seconds=2)
                    self.app.patch(f"/workspaces/{workspace}/{kind}/{three}", {"pinned": True})

                numbers = [i["number"] for i in self.listed(f"/workspaces/{workspace}/{kind}")]
                only = [i["number"] for i in self.listed(f"/workspaces/{workspace}/{kind}?pinned=true")]

                self.assertEqual(numbers[:2], [three, one])
                self.assertEqual(only, [three, one])
                self.app.patch(f"/workspaces/{workspace}/{kind}/{three}", {"pinned": False})
                self.assertEqual(
                    [i["number"] for i in self.listed(f"/workspaces/{workspace}/{kind}?pinned=true")], [one]
                )

    def test_archiving_keeps_the_pin_and_the_archived_list_is_separate(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                workspace = self.make_workspace()
                number = self.make(workspace, kind, 1)[0]
                base = f"/workspaces/{workspace}/{kind}"
                self.app.patch(f"{base}/{number}", {"pinned": True})

                archived = self.app.patch(f"{base}/{number}", {"archived": True})

                self.assertIsNotNone(archived["pinned_at"])
                self.assertEqual(self.listed(base), [])
                self.assertEqual([i["number"] for i in self.listed(f"{base}?archive=archived")], [number])


class CursorTests(PagingCase):
    KINDS = ("chats",)  # the Tasks are paged by page number

    def test_the_cursor_pages_the_unpinned_items_without_repeats_or_gaps_even_with_equal_times(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                workspace = self.make_workspace()
                numbers = self.make(workspace, kind, 7)
                self.app.patch(f"/workspaces/{workspace}/{kind}/{numbers[-1]}", {"pinned": True})
                everything = [i["number"] for i in self.listed(f"/workspaces/{workspace}/{kind}?pinned=false")]

                seen: list[int] = []
                cursor: str | None = None
                while True:
                    envelope = self.page(workspace, kind, cursor)
                    seen += [i["number"] for i in envelope["items"]]
                    page_info = envelope["page_info"]
                    if not page_info["has_more"]:
                        self.assertIsNone(page_info["next_cursor"])
                        break
                    cursor = page_info["next_cursor"]
                    self.assertIsNotNone(cursor)

                self.assertEqual(seen, everything)
                self.assertEqual(sorted(seen), numbers[:-1])

    def test_the_cursor_needs_a_valid_token_and_pinned_false(self):
        for kind in self.KINDS:
            with self.subTest(kind=kind):
                workspace = self.make_workspace()
                self.make(workspace, kind, 2)
                base = f"/workspaces/{workspace}/{kind}"
                token = self.page(workspace, kind, None, limit=1)["page_info"]["next_cursor"]
                self.assertIsNotNone(token)
                for query in (
                    f"?cursor={token}",
                    f"?pinned=true&cursor={token}",
                    "?pinned=false&cursor=not-a-valid-cursor",
                    "?pinned=false&cursor=",
                    "?pinned=false&cursor=e30",
                    "?pinned=false&cursor=eyJ1IjoiMjAyNi0xMS0xMyIsImsiOjJ9",  # a time needs a zone
                ):
                    with self.subTest(query=query):
                        self.assertReply(self.app.call("GET", base + query), 400, "invalid_request")
