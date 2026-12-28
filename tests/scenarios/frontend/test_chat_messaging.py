"""Chat messaging, Markdown/Mermaid rendering, live output, and message actions browser journeys."""

import re

import pytest

from tests.scenarios.frontend._chat_helpers import MARKDOWN, ChatJourneyCase
from tests.support.screens import ChatScreen

pytestmark = pytest.mark.domain_conversation


class ChatMessagingJourneyTests(ChatJourneyCase):
    def test_the_first_message_creates_the_chat_and_the_reply_appears(self):
        name = self.workspace("echo-agent")
        page = self.open(f"#/w/{name}/chat")

        page.get_by_role("button", name="Preset", exact=True).click()
        page.get_by_role("menuitem", name="Preset: echo-agent").click()
        page.get_by_label("Message to the agent").fill("hello there")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()

        page.get_by_label("Conversation").get_by_text("echo: hello there").wait_for()
        chats = self.app.get(f"/workspaces/{name}/chats")["items"]
        self.assertEqual(len(chats), 1)
        self.assertIn(f"/chat/{chats[0]['number']}", page.url)
        self.app.wait_until(
            lambda: (
                [m["content"] for m in self.app.get(f"/workspaces/{name}/chats/{chats[0]['number']}/messages")["items"]]
                == ["hello there", "echo: hello there"]
            ),
            "the chat reply to be saved in the database",
        )

    def test_a_reply_is_markdown_and_raw_html_is_sanitized(self):
        name = self.workspace("echo-agent")
        number = self.chat_with_reply(name, MARKDOWN)
        page = self.open(f"#/w/{name}/chat/{number}")
        conversation = page.get_by_label("Conversation")

        conversation.get_by_role("heading", name="Big heading").last.wait_for()
        self.assertTrue(conversation.get_by_role("table").last.is_visible())
        self.assertTrue(conversation.get_by_role("listitem").filter(has_text="first item").last.is_visible())
        link = conversation.get_by_role("link", name="the docs").last
        self.assertEqual(link.get_attribute("target"), "_blank")
        self.assertIn("noopener", link.get_attribute("rel"))
        bad = conversation.locator("img:not([src])")  # the image of the raw HTML keeps no source and no event attribute
        bad.last.wait_for(state="attached")
        self.assertEqual(bad.last.evaluate("el => el.getAttributeNames().filter(n => n.startsWith('on'))"), [])
        self.assertIsNone(page.evaluate("window.__xss"))  # nothing in the message ran

    def test_markdown_renders_heading_hierarchy_and_safe_gfm_task_lists(self):
        name = self.workspace("echo-agent")
        body = (
            "Show:\n\n# H1\n\n## H2\n\n### H3\n\n#### H4\n\n##### H5\n\n###### H6\n\n"
            '- [ ] todo\n- [x] done\n\n<input type="text" value="bad">'
        )
        number = self.chat_with_reply(name, body)
        page = self.open(f"#/w/{name}/chat/{number}")
        md = ChatScreen(page).conversation.get_by_test_id("markdown-body").last
        md.locator("h1").wait_for()

        sizes = [float(md.locator(f"h{i}").evaluate("el => getComputedStyle(el).fontSize")[:-2]) for i in range(1, 7)]
        self.assertTrue(
            all(a > b for a, b in zip(sizes, sizes[1:], strict=False)), f"expected strictly decreasing sizes: {sizes}"
        )

        boxes = md.locator('input[type="checkbox"]')
        self.assertEqual(boxes.count(), 2)
        self.assertEqual(boxes.nth(0).is_disabled(), True)
        self.assertEqual(boxes.nth(0).is_checked(), False)
        self.assertEqual(boxes.nth(1).is_disabled(), True)
        self.assertEqual(boxes.nth(1).is_checked(), True)
        self.assertEqual(md.locator('input[type="text"]').count(), 0)

    def test_a_mermaid_block_in_a_reply_is_drawn_as_a_diagram(self):
        name = self.workspace("echo-agent")
        number = self.chat_with_reply(name, "Plan:\n\n```mermaid\ngraph TD\n  A[Start] --> B[Finish]\n```")
        page = self.open(f"#/w/{name}/chat/{number}")

        page.get_by_label("Conversation").get_by_role("img", name="Diagram").last.wait_for()

    def test_a_code_block_has_a_copy_button_and_a_diagram_does_not(self):
        self.context.grant_permissions(["clipboard-read", "clipboard-write"])
        name = self.workspace("echo-agent")
        text = "Code:\n\n```js\nconst x = 1;\n```\n\n```mermaid\ngraph TD\n  A[Start] --> B[Finish]\n```"
        number = self.chat_with_reply(name, text)
        page = self.open(f"#/w/{name}/chat/{number}")
        conversation = page.get_by_label("Conversation")

        diagram = conversation.get_by_role("img", name="Diagram")
        diagram.last.wait_for()
        blocks = conversation.get_by_test_id("code-block")
        copy = blocks.last.get_by_role("button", name="Copy code")
        self.assertEqual(copy.count(), 1)
        self.assertEqual(blocks.last.locator("pre").count(), 1)
        self.assertEqual(blocks.filter(has=diagram).count(), 0)
        copy.click()
        blocks.last.locator('button[data-copied="true"]').wait_for()
        self.assertEqual(page.locator("body > [role='status'], body > [role='alert']").count(), 0)
        self.assertEqual(page.evaluate("navigator.clipboard.readText()"), "const x = 1;\n")

    def test_live_output_shows_while_the_agent_works_and_the_saved_message_replaces_it(self):
        name = self.workspace("stream-agent")
        release = self.app.work_directory / "release"
        release.unlink(missing_ok=True)
        self.addCleanup(lambda: release.unlink(missing_ok=True))
        number = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "stream-agent"})["number"]
        page = self.open(f"#/w/{name}/chat/{number}")

        page.get_by_label("Message to the agent").fill("go")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()
        live = page.get_by_label("Live output of the Agent")
        live.get_by_text("part one").wait_for()  # the Agent has not finished yet
        self.assertEqual(
            [m["role"] for m in self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]], ["user"]
        )

        release.touch()
        live.wait_for(state="hidden")
        page.get_by_label("Conversation").get_by_text("part two").wait_for()
        reply = self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"][-1]
        self.assertEqual(reply["role"], "assistant")
        self.assertIn("part one", reply["content"])
        self.assertIn("part two", reply["content"])

    def test_the_live_output_stays_until_the_saved_message_is_there_to_replace_it(self):
        name = self.workspace("stream-agent")
        release = self.app.work_directory / "release"
        release.unlink(missing_ok=True)
        self.addCleanup(lambda: release.unlink(missing_ok=True))
        number = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "stream-agent"})["number"]
        page = self.open(f"#/w/{name}/chat/{number}")
        page.get_by_label("Message to the agent").fill("go")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()
        live = page.get_by_label("Live output of the Agent")
        live.get_by_text("part one").wait_for()
        held = []  # the reads of the messages that start from now on wait here
        page.route(re.compile(rf"/chats/{number}/messages"), lambda route: held.append(route))

        with page.expect_request(re.compile(rf"/chats/{number}/messages"), timeout=10_000):
            release.touch()  # the turn ends: the browser reads the saved messages, and the read is held
        page.evaluate("() => undefined")  # flush pending Playwright route delivery after request event
        self.assertTrue(held, "the end of the turn did not make the browser read the messages")
        # Temporal spec: while the post-turn messages read is held in flight, live output
        # must remain visible rather than clearing before saved messages arrive.
        page.wait_for_timeout(300)

        self.assertTrue(live.is_visible(), "the live output went before the saved message was read")
        self.assertIn("part one", live.inner_text())
        for route in held:
            route.continue_()
        page.unroute(re.compile(rf"/chats/{number}/messages"))
        live.wait_for(state="hidden")
        page.get_by_label("Conversation").get_by_text("part two").wait_for()

    def test_a_chat_is_renamed_pinned_and_archived_from_the_screen(self):
        name = self.workspace("echo-agent")
        number = self.chat_with_reply(name)
        path = f"/workspaces/{name}/chats/{number}"
        page = self.open(f"#/w/{name}/chat/{number}")

        page.get_by_title("Edit title").click()
        title = page.get_by_label("Chat title")
        title.fill("Release notes")
        title.press("Enter")
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{name}/chats")["items"][0]["title"] == "Release notes", "the title"
        )

        more = page.get_by_role("button", name=f"More actions for CHAT#{number}")
        more.click()
        page.get_by_role("menuitem", name="Pin").click()
        page.get_by_role("button", name="Pinned", exact=True).wait_for()  # the Pinned section appears
        self.assertIsNotNone(self.app.get(path)["pinned_at"])
        more.click()
        page.get_by_role("menuitem", name="Unpin").click()
        page.get_by_role("button", name="Pinned", exact=True).wait_for(state="hidden")  # and goes with the last pin
        self.assertIsNone(self.app.get(path)["pinned_at"])

        more.click()
        page.get_by_role("menuitem", name="Archive").click()
        page.get_by_role("dialog").get_by_role(
            "button", name="Archive", exact=True
        ).click()  # asked in the screen's own dialog
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{name}/chats?archive=active")["items"] == [], "the Chat to leave"
        )
        self.assertEqual(len(self.app.get(f"/workspaces/{name}/chats?archive=archived")["items"]), 1)

    def test_add_as_task_from_reply_makes_a_task(self):
        name = self.workspace("echo-agent")
        number = self.chat_with_reply(name, "We need a login page")
        page = self.open(f"#/w/{name}/chat/{number}")

        reply_menu = ChatScreen(page).assistant_wraps.last.get_by_role("button", name="More actions")
        reply_menu.wait_for()
        self.assertEqual(self.app.get(f"/workspaces/{name}/tasks")["items"], [])

        reply_menu.click()
        page.get_by_role("menuitem", name="Add as Task").click()
        page.get_by_role("status").get_by_text("Added as task #1").wait_for()
        tasks = self.app.get(f"/workspaces/{name}/tasks")["items"]
        self.assertEqual(len(tasks), 1)
        task_detail = self.app.get(f"/workspaces/{name}/tasks/{tasks[0]['number']}")
        self.assertIn("We need a login page", task_detail["content"])

    def test_your_message_and_the_reply_are_shown_as_markdown_with_copy_then_a_menu_under_them(self):
        name = self.workspace("echo-agent")
        number = self.chat_with_reply(name, "# Plan\n\n- one\n- two")
        page = self.open(f"#/w/{name}/chat/{number}")
        chat = ChatScreen(page)
        chat.assistant_wraps.wait_for()

        user_md = chat.user_wraps.get_by_test_id("markdown-body")
        self.assertEqual(user_md.get_by_role("heading", level=1).all_inner_texts(), ["Plan"])
        self.assertEqual(user_md.get_by_role("listitem").count(), 2)
        self.assertEqual(chat.assistant_wraps.get_by_test_id("markdown-body").count(), 1)
        for role in ("user", "assistant"):
            buttons = chat.message_wraps(role).get_by_test_id("message-actions").get_by_role("button")
            self.assertEqual([b.get_attribute("aria-label") for b in buttons.all()], ["Copy", "More actions"])

    def test_the_menu_under_a_message_adds_a_task_and_saves_to_knowledge_as_any_type(self):
        name = self.workspace("echo-agent")
        number = self.chat_with_reply(name, "Write the release notes")
        page = self.open(f"#/w/{name}/chat/{number}")
        user = ChatScreen(page).user_wraps
        user.get_by_role("button", name="More actions").click()
        page.get_by_role("menuitem", name="Add as Task").click()  # your own message: the text itself becomes the Task
        page.get_by_role("status").get_by_text("Added as task #1").wait_for()
        self.assertEqual(self.app.get(f"/workspaces/{name}/tasks/1")["content"], "Write the release notes")

        user.get_by_role("button", name="More actions").click()
        page.get_by_role("menuitem", name="Save to Knowledge").hover()
        self.assertEqual(
            [
                page.get_by_role("menuitem", name=n, exact=True).count()
                for n in ("Instruction", "Task template", "Preset", "Note")
            ],
            [1, 1, 1, 1],
        )
        page.get_by_role("menuitem", name="Preset", exact=True).click()
        dialog = page.get_by_role("dialog", name="Knowledge details")
        self.assertIn("Write the release notes", dialog.get_by_label("Knowledge content").input_value())
        dialog.get_by_label("Knowledge title").fill("Release notes process")
        page.mouse.click(5, 5)
        dialog.wait_for(state="hidden")
        items = self.app.get("/knowledge?q=Release%20notes%20process")["items"]
        self.assertEqual([(i["type"], i["title"]) for i in items], [("preset", "Release notes process")])

    def test_the_tasks_panel_lists_pinned_and_recent_and_a_new_task_appears_at_once(self):
        name = self.workspace("echo-agent")
        first = self.app.post(f"/workspaces/{name}/tasks", {"title": "First task"})
        number = self.app.post(f"/workspaces/{name}/chats", {})["number"]
        page = self.open(f"#/w/{name}/chat/{number}")
        page.get_by_role("button", name="Expand details").click()  # the right panel starts closed
        panel = page.get_by_label("Tasks", exact=True)
        panel.get_by_text("First task").wait_for()
        self.assertIn("No pinned tasks.", panel.inner_text())

        self.app.post(f"/workspaces/{name}/tasks", {"title": "Second task"})
        panel.get_by_text("Second task").wait_for()  # without reloading the page

        panel.get_by_role("button", name="Pin").first.click()  # the newest Task is on top
        self.app.wait_until(
            lambda: (
                [t["title"] for t in self.app.get(f"/workspaces/{name}/tasks")["items"] if t["pinned_at"]]
                == ["Second task"]
            ),
            "the pin",
        )
        panel.get_by_text("No pinned tasks.").wait_for(state="detached")
        self.assertEqual(first["title"], "First task")

    def test_what_the_agent_registers_shows_itself_once_and_not_again_on_a_reload(self):
        name = self.workspace("work-agent")
        number = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "work-agent"})["number"]
        page = self.open(f"#/w/{name}/chat/{number}")
        page.get_by_label("Message to the agent").fill("register things")
        page.get_by_label("Message to the agent").press("Control+Enter")

        panel = page.get_by_label("Tasks", exact=True)
        panel.get_by_text("Agent task").wait_for()  # the Tasks panel opened by itself, with the new Task
        dialog = page.get_by_role("dialog", name="Knowledge details")
        dialog.get_by_text("Agent proc").first.wait_for()  # the first Knowledge of the turn opens its detail
        self.assertEqual(page.get_by_role("dialog", name="Knowledge details").count(), 1)
        self.app.wait_until(
            lambda: any(
                m["role"] == "assistant" for m in self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
            ),
            "the reply",
        )
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached")
        notice = page.get_by_role("status").filter(
            has_text="Agent note two"
        )  # the second one is a notice, not a window
        notice.wait_for()
        self.assertTrue(notice.get_by_role("link").is_visible())

        page.reload()
        page.get_by_label("Message to the agent").wait_for()
        # Temporal spec: allow reload and SSE reconnection window to verify already-handled
        # Knowledge detail dialogs and notices do not reopen automatically.
        page.wait_for_timeout(1500)
        self.assertEqual(page.get_by_role("dialog", name="Knowledge details").count(), 0)
        self.assertEqual(page.get_by_role("status").filter(has_text="Agent note two").count(), 0)

    def test_what_the_agent_registered_does_not_open_again_when_the_turn_is_reconnected(self):
        name = self.workspace("work-ask-agent")
        number = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "work-ask-agent"})["number"]
        page = self.open(f"#/w/{name}/chat/{number}")
        page.get_by_label("Message to the agent").fill("register and wait")
        page.get_by_label("Message to the agent").press("Control+Enter")
        dialog = page.get_by_role("dialog", name="Knowledge details")
        dialog.get_by_text("Held note").first.wait_for(timeout=30000)  # opened by itself, once
        page.keyboard.press("Escape")
        dialog.wait_for(state="detached")

        page.reload()  # the turn is still open: its events are sent again to the new stream
        page.get_by_text("Keep going?").wait_for()
        # Temporal spec: allow SSE event-replay window on an active turn reconnect to
        # verify previously dismissed Knowledge dialogs and notices do not reopen.
        page.wait_for_timeout(1500)
        self.assertEqual(dialog.count(), 0)
        self.assertEqual(page.get_by_role("status").filter(has_text="Held note").count(), 0)

    def test_a_reply_is_saved_to_knowledge_as_a_note_or_another_type(self):
        name = self.workspace("echo-agent")
        number = self.chat_with_reply(name, "Remember this routine")
        page = self.open(f"#/w/{name}/chat/{number}")

        ChatScreen(page).assistant_wraps.get_by_role("button", name="More actions").click()
        page.get_by_role("menuitem", name="Save to Knowledge").hover()
        page.get_by_role("menuitem", name="Note").click()
        dialog = page.get_by_role("dialog", name="Knowledge details")
        self.assertEqual(dialog.get_by_label("Knowledge type").count(), 0)
        self.assertEqual(dialog.get_by_label("Knowledge title").input_value(), "echo: Remember this routine")
        self.assertIn("Remember this routine", dialog.get_by_label("Knowledge content").input_value())
        dialog.get_by_label("Knowledge title").fill("Routine saved from chat")
        page.mouse.click(5, 5)
        dialog.wait_for(state="hidden")

        items = self.app.get("/knowledge?q=Routine%20saved%20from%20chat")["items"]
        self.assertEqual([(i["type"], i["title"]) for i in items], [("note", "Routine saved from chat")])
        self.assertEqual(
            ChatScreen(page)
            .thread.get_by_test_id("message-actions")
            .get_by_role("button", name="More actions")
            .count(),
            2,
        )
