"""The Knowledge library, through the Web API (docs/design/web-api.md).

System-wide items with a type, a title and a whole Markdown body. The daemon of a test class is shared, so every
test uses titles of its own and finds its items by a text only they contain.
"""

from __future__ import annotations

import time

import pytest

from tests.support.app import BackendCase

pytestmark = pytest.mark.domain_catalog

TICK = 1.1  # the timestamps of the API have a resolution of one second


class KnowledgeCase(BackendCase):
    def make(self, stem: str, type: str = "task", content: str = "") -> dict:
        return self.app.post("/knowledge", {"type": type, "title": self.unique(stem), "content": content})

    def titles(self, tag: str, query: str = "") -> list[str]:
        return [i["title"] for i in self.app.get(f"/knowledge?q={tag}{query}")["items"]]


class LibraryTests(KnowledgeCase):
    def test_an_item_keeps_its_whole_markdown_body_and_a_trimmed_title(self):
        body = "# Heading\n\n- one\n- two\n\n```py\nprint(1)\n```\n" * 50
        title = self.unique("knw")

        item = self.app.post("/knowledge", {"type": "preset", "title": f"  {title}  ", "content": body})

        self.assertEqual((item["title"], item["content"], item["archived"]), (title, body, False))
        self.assertEqual(self.app.get(f"/knowledge/{item['id']}")["content"], body)

    def test_the_body_is_optional(self):
        self.assertEqual(self.make("empty")["content"], "")

    def test_invalid_input_is_refused_and_creates_nothing(self):
        tag = self.unique("refused")
        for body in (
            {"type": "nope", "title": tag},
            {"type": "task", "title": "  "},
            {"type": "task", "title": tag, "content": 3},
            {"type": "task", "title": tag, "extra": 1},
        ):
            with self.subTest(body=body):
                self.assertReply(self.app.call("POST", "/knowledge", body), 400, "invalid_request")
        self.assertEqual(self.titles(tag), [])

    def test_the_list_shows_only_the_start_of_the_body(self):
        long = "あ" * 299 + "いう" + "x" * 5000
        short = self.make("short", content="short body")
        item = self.make("long", content=long)

        listed = {i["id"]: i for i in self.app.get(f"/knowledge?q={item['title']}")["items"]}

        self.assertEqual(listed[item["id"]]["excerpt"], "あ" * 299 + "い")  # 300 characters, not bytes
        self.assertNotIn("content", listed[item["id"]])
        self.assertEqual(self.app.get(f"/knowledge/{item['id']}")["content"], long)
        self.assertEqual(self.app.get(f"/knowledge?q={short['title']}")["items"][0]["excerpt"], "short body")
        self.assertEqual(self.make("empty")["content"], "")

    def test_the_list_has_no_body_and_filters_by_type_and_text(self):
        tag = self.unique("filter")
        self.app.post("/knowledge", {"type": "task", "title": f"{tag} Add tests", "content": "write unit tests"})
        self.app.post("/knowledge", {"type": "instruction", "title": f"{tag} Style", "content": "Use 日本語 comments"})

        listed = self.app.get(f"/knowledge?q={tag}")["items"]

        self.assertEqual(len(listed), 2)
        self.assertTrue(all("content" not in item for item in listed))
        self.assertEqual(self.titles(tag, "&type=task"), [f"{tag} Add tests"])
        self.assertEqual(self.titles(f"{tag}%20ADD%20TESTS"), [f"{tag} Add tests"])  # title or body, ASCII case ignored
        self.assertIn(f"{tag} Style", [i["title"] for i in self.app.get("/knowledge?q=COMMENTS")["items"]])  # the body
        self.assertIn(f"{tag} Style", [i["title"] for i in self.app.get("/knowledge?q=%E6%97%A5%E6%9C%AC")["items"]])
        self.app.post("/knowledge", {"type": "task", "title": f"{tag} numbers", "content": "1000 items"})
        self.assertEqual(self.app.get("/knowledge?q=100%25")["items"], [])  # % is text, not a wildcard
        self.assertReply(self.app.call("GET", "/knowledge?type=nope"), 400, "invalid_request")

    def test_the_four_types_and_a_list_of_types_that_keeps_any_of_them(self):
        tag = self.unique("types")
        for kind in ("task", "instruction", "preset", "note"):
            self.app.post("/knowledge", {"type": kind, "title": f"{tag} {kind}"})
        for gone in ("process", "artifact", "quality_criteria", "execution_configuration"):
            self.assertReply(self.app.call("POST", "/knowledge", {"type": gone, "title": "x"}), 400, "invalid_request")

        self.assertEqual(
            sorted(self.titles(tag, "&type=preset&type=note")), [f"{tag} note", f"{tag} preset"]
        )  # any of them
        self.assertEqual(self.titles(tag, "&type=note&type=note"), [f"{tag} note"])  # a repeat counts once
        self.assertEqual(len(self.titles(tag)), 4)  # none given: every type
        self.assertReply(self.app.call("GET", "/knowledge?type=note&type=nope"), 400, "invalid_request")

    def test_archive_restore_and_the_filter_for_archived_items(self):
        item = self.make("archive", type="note", content="body")
        tag = item["title"]

        archived = self.app.patch(f"/knowledge/{item['id']}", {"archived": True})

        self.assertTrue(archived["archived"])
        self.assertEqual(self.titles(tag), [])
        self.assertEqual(self.titles(tag, "&archive=archived"), [tag])
        self.assertEqual(self.titles(tag, "&archive=all"), [tag])
        self.assertReply(
            self.app.call("PATCH", f"/knowledge/{item['id']}", {"archived": "yes"}), 400, "invalid_request"
        )
        self.app.patch(f"/knowledge/{item['id']}", {"archived": False})
        self.assertEqual(self.titles(tag), [tag])

    def test_a_copy_is_a_separate_item(self):
        item = self.make("copy", type="note", content="body")

        copy = self.app.post(f"/knowledge/{item['id']}/duplicate")

        self.assertEqual(
            (copy["title"], copy["type"], copy["content"], copy["archived"]),
            (f"{item['title']} (copy)", "note", "body", False),
        )
        self.app.patch(f"/knowledge/{copy['id']}", {"content": "changed"})
        self.assertEqual(self.app.get(f"/knowledge/{item['id']}")["content"], "body")

    def test_a_deleted_item_is_gone_and_deleting_again_is_404(self):
        item = self.make("delete")

        self.assertEqual(self.app.call("DELETE", f"/knowledge/{item['id']}").status, 204)

        self.assertReply(self.app.call("GET", f"/knowledge/{item['id']}"), 404, "not_found")
        self.assertReply(self.app.call("DELETE", f"/knowledge/{item['id']}"), 404, "not_found")
        self.assertReply(self.app.call("GET", "/knowledge/0"), 400, "invalid_request")


class OrderAndPagingTests(KnowledgeCase):
    def test_the_most_recently_updated_item_comes_first_and_a_cursor_pages_without_gaps(self):
        tag = self.unique("page")
        items = [self.app.post("/knowledge", {"type": "task", "title": f"{tag}-{n}"}) for n in "abcde"]
        time.sleep(TICK)
        self.app.patch(f"/knowledge/{items[1]['id']}", {"title": f"{tag}-b2"})  # an edit moves it to the top

        seen: list[str] = []
        cursor: str | None = None
        while True:
            url = f"/knowledge?q={tag}&limit=2" + (f"&cursor={cursor}" if cursor else "")
            page = self.app.get(url)
            seen += [i["title"] for i in page["items"]]
            if not page["page_info"]["has_more"]:
                self.assertIsNone(page["page_info"]["next_cursor"])
                break
            cursor = page["page_info"]["next_cursor"]
            self.assertIsNotNone(cursor)

        self.assertEqual(seen[0], f"{tag}-b2")
        self.assertEqual(seen[1:], [f"{tag}-{n}" for n in "edca"])  # equal times are ordered by id, newest first
        self.assertReply(self.app.call("GET", "/knowledge?cursor=not-a-valid-cursor"), 400, "invalid_request")


class AuditAndAccessTests(KnowledgeCase):
    def test_changes_are_audited_without_the_body(self):
        marker = self.app.get("/audit?page_size=1")["items"][0]["id"]
        item = self.app.post("/knowledge", {"type": "task", "title": self.unique("audit"), "content": "secret body"})
        self.app.patch(f"/knowledge/{item['id']}", {"title": self.unique("audit2")})
        self.app.post(f"/knowledge/{item['id']}/duplicate")
        self.app.call("DELETE", f"/knowledge/{item['id']}")

        entries = [
            e for e in reversed(self.app.get("/audit?page_size=500")["items"]) if e["id"] > marker
        ]  # oldest first

        self.assertEqual(
            [e["kind"] for e in entries],
            ["knowledge.created", "knowledge.updated", "knowledge.created", "knowledge.deleted"],
        )
        self.assertTrue(all("content" not in e["detail"] for e in entries))
        self.assertNotIn("secret body", str(entries))
