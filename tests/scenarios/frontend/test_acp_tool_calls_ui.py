"""ACP tool call grouping, interleaving, stop/followup, and run-history browser scenarios."""

import pytest

from tests.scenarios.frontend._acp_ui_helpers import AcpChatUiCase
from tests.support.agents import add_acp_agent, wait_for_job
from tests.support.browser import BrowserCase
from tests.support.screens import ChatScreen, JobDetailScreen, ShellScreen

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_agent_acl]


class AcpToolCallsUiTests(AcpChatUiCase):
    def test_tool_calls_stay_in_the_conversation_between_the_messages_after_the_turn_and_a_reload(self):
        scenario = {
            "steps": [
                {
                    "tool": {
                        "id": "c1",
                        "name": "read_file",
                        "title": "a.txt",
                        "status": "completed",
                        "rawInput": {"path": "a.txt"},
                        "rawOutput": "hello from a.txt",
                    }
                },
                {"text": "all done"},
            ]
        }
        AcpChatUiCase.count += 1
        agent = add_acp_agent(self.app, f"acp-log-{AcpChatUiCase.count}", scenario)
        name = self.workspace(agent=agent)
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": agent})
        self.app.post(f"/workspaces/{name}/chats/{chat['number']}/messages", {"role": "user", "content": "go"})
        self.app.wait_until(
            lambda: (
                len(self.app.get(f"/workspaces/{name}/chats/{chat['number']}/messages?role=assistant")["items"]) == 1
            ),
            "the answer",
        )

        for reload in (False, True):
            page = self.open(f"#/w/{name}/chat/{chat['number']}")
            if reload:
                page.reload()
            chat_ui = ChatScreen(page)
            thread = chat_ui.thread
            group = thread.get_by_test_id("tool-group")
            group.wait_for(state="visible")
            self.assertEqual(thread.locator(":scope > *").count(), 2)
            self.assertEqual(chat_ui.assistant_wraps.count(), 1)
            turn_body = thread.get_by_test_id("turn-body")
            turn_items = turn_body.locator(":scope > *").evaluate_all("els => els.map((e) => e.dataset.testid || '')")
            self.assertEqual(turn_items, ["tool-group", "chat-message"])
            self.assertTrue(group.get_by_text("Used tools (1)", exact=True).is_visible())  # one call is a group too
            group.locator("summary").first.click()
            row = group.get_by_test_id("tool-row")
            row_summary = row.locator("summary")
            self.assertTrue(row_summary.get_by_text("read_file", exact=True).is_visible())
            self.assertTrue(row_summary.get_by_text("a.txt", exact=True).is_visible())
            req_box = row.get_by_test_id("tool-io-request")
            res_box = row.get_by_test_id("tool-io-response")
            self.assertFalse(req_box.is_visible())  # closed until opened
            row.locator("summary").click()
            self.assertTrue(req_box.get_by_text("Request", exact=True).is_visible())
            self.assertTrue(req_box.get_by_text("a.txt", exact=True).is_visible())  # unwrapped JSON request
            self.assertTrue(res_box.get_by_text("Response", exact=True).is_visible())
            self.assertTrue(res_box.get_by_text("hello from a.txt", exact=True).is_visible())  # Output

    def test_the_thread_and_the_message_box_share_one_centered_column_and_the_thread_scrolls_at_the_edge(
        self,
    ):
        AcpChatUiCase.count += 1
        agent = add_acp_agent(self.app, f"acp-column-{AcpChatUiCase.count}", {"steps": [{"text": "all done"}]})
        name = self.workspace(agent=agent)
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": agent})
        self.app.post(f"/workspaces/{name}/chats/{chat['number']}/messages", {"role": "user", "content": "go"})
        self.app.wait_until(
            lambda: (
                len(self.app.get(f"/workspaces/{name}/chats/{chat['number']}/messages?role=assistant")["items"]) == 1
            ),
            "the answer",
        )

        page = self.open(f"#/w/{name}/chat/{chat['number']}")
        page.set_viewport_size({"width": 2400, "height": 900})  # wider than the column
        shell = ShellScreen(page)
        chat_ui = ChatScreen(page)
        chat_ui.assistant_wraps.wait_for(state="visible")
        self.assertEqual(chat_ui.assistant_wraps.count(), 1)
        self.assertEqual(
            chat_ui.thread.get_by_test_id("message-wrap-assistant").count()
            + chat_ui.thread.get_by_test_id("turn-response").count(),
            1,
        )
        thread = chat_ui.thread.bounding_box()
        composer = chat_ui.composer_wrap.bounding_box()
        scroll = chat_ui.scroller.bounding_box()
        view = shell.view.bounding_box()

        self.assertAlmostEqual(thread["width"], 768, delta=1)  # 48rem
        self.assertAlmostEqual(composer["width"], thread["width"], delta=1)
        self.assertAlmostEqual(composer["x"], thread["x"], delta=1)  # the same centered column
        self.assertAlmostEqual(
            scroll["x"] + scroll["width"], view["x"] + view["width"], delta=1
        )  # the scrollbar's edge
        # the message box floats in the conversation stage's dock rather than the panel footer
        self.assertEqual(chat_ui.dock.get_by_test_id("composer-wrap").count(), 1)
        self.assertEqual(shell.center_panel.get_by_test_id("composer-wrap").count(), 1)

    def test_a_long_conversation_scrolls_in_the_thread_and_the_message_box_stays_at_the_bottom(self):
        long_answer = "\n\n".join(f"paragraph {n}" for n in range(1, 121))
        AcpChatUiCase.count += 1
        agent = add_acp_agent(self.app, f"acp-scroll-{AcpChatUiCase.count}", {"steps": [{"text": long_answer}]})
        name = self.workspace(agent=agent)
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": agent})
        self.app.post(f"/workspaces/{name}/chats/{chat['number']}/messages", {"role": "user", "content": "go"})
        self.app.wait_until(
            lambda: (
                len(self.app.get(f"/workspaces/{name}/chats/{chat['number']}/messages?role=assistant")["items"]) == 1
            ),
            "the answer",
        )

        page = self.open(f"#/w/{name}/chat/{chat['number']}")
        page.set_viewport_size({"width": 1400, "height": 700})
        shell = ShellScreen(page)
        chat_ui = ChatScreen(page)
        chat_ui.assistant_wraps.wait_for(state="visible")
        scroll = chat_ui.scroller
        self.assertTrue(scroll.evaluate("e => e.scrollHeight > e.clientHeight"))  # the thread is what scrolls
        self.assertFalse(shell.view.evaluate("e => e.scrollHeight > e.clientHeight"))
        self.assertFalse(page.evaluate("() => document.documentElement.scrollHeight > window.innerHeight"))

        before = chat_ui.composer_wrap.bounding_box()
        scroll.evaluate("e => { e.scrollTop = 0; }")
        after = chat_ui.composer_wrap.bounding_box()
        self.assertEqual(before["y"], after["y"])  # the message box does not move with the thread
        self.assertLessEqual(after["y"] + after["height"], 700)  # and is inside the window
        self.assertGreater(after["y"] + after["height"], 600)  # at its bottom
        self.assertTrue(chat_ui.message_input.is_visible())

    def test_calls_in_a_row_are_one_group_that_names_the_failed_ones(self):
        scenario = {
            "steps": [
                {"tool": {"id": "c1", "name": "read_file", "title": "a.txt", "status": "completed"}},
                {"tool": {"id": "c2", "name": "bash", "title": "npm test", "status": "failed"}},
                {"text": "all done"},
            ]
        }
        AcpChatUiCase.count += 1
        agent = add_acp_agent(self.app, f"acp-group-{AcpChatUiCase.count}", scenario)
        name = self.workspace(agent=agent)
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": agent})
        self.app.post(f"/workspaces/{name}/chats/{chat['number']}/messages", {"role": "user", "content": "go"})
        self.app.wait_until(
            lambda: (
                len(self.app.get(f"/workspaces/{name}/chats/{chat['number']}/messages?role=assistant")["items"]) == 1
            ),
            "the answer",
        )

        page = self.open(f"#/w/{name}/chat/{chat['number']}")
        group = ChatScreen(page).thread.get_by_test_id("tool-group")
        group.wait_for(state="visible")
        self.assertTrue(group.get_by_text("Used tools (2)", exact=True).is_visible())
        self.assertTrue(group.get_by_text("1 failed", exact=True).is_visible())
        rows = group.get_by_test_id("tool-row")
        self.assertFalse(rows.first.is_visible())  # folded until opened
        group.locator("summary").first.click()
        self.assertEqual(rows.count(), 2)
        self.assertTrue(rows.filter(has_text="npm test").get_by_text("failed", exact=True).is_visible())

    def test_a_group_the_person_opened_stays_the_same_open_group_when_the_next_call_is_added(self):
        scenario = {
            "steps": [
                {"tool": {"id": "c1", "name": "read_file", "title": "a.txt", "status": "completed"}},
                {"sleep": 5},
                {"tool": {"id": "c2", "name": "bash", "title": "npm test", "status": "completed"}},
                {"sleep": 3},
                {"text": "all done"},
            ]
        }
        AcpChatUiCase.count += 1
        agent = add_acp_agent(self.app, f"acp-open-{AcpChatUiCase.count}", scenario)
        name = self.workspace(agent=agent)
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": agent})
        page = self.open(f"#/w/{name}/chat/{chat['number']}")
        self.app.post(f"/workspaces/{name}/chats/{chat['number']}/messages", {"role": "user", "content": "go"})

        group = ChatScreen(page).thread.get_by_test_id("tool-group")
        group.wait_for(state="attached")
        self.assertEqual(group.get_by_test_id("tool-row").count(), 1)
        group.locator("summary").first.click()
        self.assertIsNotNone(group.get_attribute("open"))
        page.get_by_text("all done").first.wait_for(timeout=30000)

        self.assertEqual(group.count(), 1)  # one group, the second call went into it
        rows = group.get_by_test_id("tool-row")
        self.assertEqual(rows.count(), 2)
        self.assertIsNotNone(group.get_attribute("open"))  # stays open across live updates
        self.assertTrue(rows.nth(0).is_visible())
        self.assertTrue(rows.nth(1).is_visible())

    def test_a_finished_tool_call_of_a_running_turn_shows_once_and_the_chat_still_waits(self):
        scenario = {
            "steps": [
                {"tool": {"id": "c1", "name": "read_file", "title": "a.txt", "status": "completed"}},
                {"sleep": 6},
                {"text": "all done"},
            ]
        }
        AcpChatUiCase.count += 1
        agent = add_acp_agent(self.app, f"acp-once-{AcpChatUiCase.count}", scenario)
        name = self.workspace(agent=agent)
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": agent})
        page = self.open(f"#/w/{name}/chat/{chat['number']}")
        chat_ui = ChatScreen(page)

        chat_ui.message_input.fill("go")
        page.get_by_role("button", name="Send").click()  # waits until the Chat is ready to take it
        thread = chat_ui.thread
        thread.get_by_test_id("tool-group").wait_for(state="visible")  # saved while the turn goes on

        self.assertEqual(thread.get_by_test_id("tool-group").count(), 1)
        self.assertEqual(page.get_by_test_id("tool-row").count(), 1)  # not shown a second time as live output
        page.get_by_role("button", name="Stop").wait_for(state="visible")  # the tool call is not an answer
        thread.get_by_text("all done").wait_for(state="visible")
        send = page.get_by_role("button", name="Send (Ctrl+Enter)")
        send.wait_for(state="visible")
        self.assertTrue(send.is_disabled())  # disabled while empty
        chat_ui.message_input.fill("follow up")
        self.assertFalse(send.is_disabled())

    def test_the_agent_picked_before_the_first_message_is_saved_or_goes_back(self):
        agent = add_acp_agent(self.app, "acp-pick-saved", {"steps": [{"text": "hi"}]})
        name = self.workspace()
        number = self.app.post(f"/workspaces/{name}/chats", {})["number"]
        page = self.open(f"#/w/{name}/chat/{number}")
        chat_ui = ChatScreen(page)
        chip_btn = page.get_by_role("button", name="Agent", exact=True)
        chip_btn.wait_for()

        page.route(
            "**/chats/*",
            lambda route: (
                route.fulfill(status=500, body="{}") if route.request.method == "PATCH" else route.continue_()
            ),
        )
        chip_btn.click()
        with page.expect_response(
            lambda resp: resp.request.method == "PATCH" and f"/chats/{number}" in resp.url and resp.status == 500,
            timeout=5_000,
        ):
            page.get_by_role("menuitem", name=agent).click()
        self.app.wait_until(lambda: chip_btn.inner_text().strip() == "No Agent", "agent chip reverted")
        self.assertEqual(chip_btn.inner_text().strip(), "No Agent")
        page.unroute("**/chats/*")
        self.problems[:] = [p for p in self.problems if "500" not in p]  # the refused save is what this test causes

        chip_btn.click()
        page.get_by_role("menuitem", name=agent).click()
        self.app.wait_until(
            lambda: (self.app.get(f"/workspaces/{name}/chats/{number}")["agent_tool"] or {}).get("name") == agent,
            "the Agent saved",
        )
        chat_ui.message_input.fill("hello")
        page.get_by_role("button", name="Send").click()
        chat_ui.assistant_wraps.wait_for()
        chip = page.get_by_role("button", name="Agent", exact=True)  # ACP Agent keeps Configs chip
        chip.wait_for(state="visible")

        agent_name = self.app.get(f"/workspaces/{name}/chats/{number}")["agent_tool"]["name"]
        self.assertIn(agent_name, chip.inner_text().strip())
        self.assertNotEqual(chip.inner_text().strip(), "Tool")
        self.problems[:] = [p for p in self.problems if "500" not in p]

    def test_a_new_chat_offers_the_acp_agent_to_pick(self):
        agent = add_acp_agent(self.app, "acp-pick", {"steps": [{"text": "hi"}]})
        name = self.workspace()

        page = self.open(f"#/w/{name}/chat")

        page.get_by_role("button", name="Agent", exact=True).click()
        page.get_by_role("menuitem", name=agent).wait_for()

    def test_stopping_during_tool_call_shows_stopped_badge_only_when_interrupted_in_tool(self):
        # 1. Stop while a tool call is in progress: group summary shows "Stopped" badge, row has no "ended" badge.
        _, _, page = self.chat_with(
            {
                "steps": [
                    {"tool": {"id": "t1", "name": "read_file", "title": "a.py", "status": "completed"}},
                    {"tool": {"id": "t2", "name": "bash", "title": "pytest", "status": "in_progress"}},
                    {"sleep": 30},
                ]
            },
            "stop-in-tool",
        )
        chat_ui = ChatScreen(page)
        page.get_by_test_id("tool-group").wait_for(state="visible")
        page.get_by_text("pytest").wait_for(state="attached")
        page.get_by_role("button", name="Stop").click()
        stopped = page.get_by_test_id("msg-turn-stopped")
        stopped.wait_for(state="visible")
        self.assertEqual(stopped.inner_text().strip(), "Agent stopped.")
        group = page.get_by_test_id("tool-group").first
        self.assertEqual(
            group.locator(":scope > summary").get_by_test_id("tool-stop-badge").inner_text().strip(), "Stopped"
        )
        self.assertEqual(group.get_by_test_id("tool-row").get_by_test_id("tool-badge").count(), 0)
        self.assertEqual(chat_ui.system_wraps.count(), 0)

        # 2. Stop during text generation after tools completed: no "Stopped" badge on Used tools.
        _, _, page2 = self.chat_with(
            {
                "steps": [
                    {"tool": {"id": "t3", "name": "read_file", "title": "b.py", "status": "completed"}},
                    {"text": "summarizing..."},
                    {"sleep": 30},
                ]
            },
            "stop-after-tool",
        )
        page2.get_by_text("summarizing...").wait_for(state="visible")
        page2.get_by_role("button", name="Stop").click()
        page2.get_by_test_id("msg-turn-stopped").wait_for(state="visible")
        group2 = page2.get_by_test_id("tool-group").first
        self.assertEqual(group2.locator(":scope > summary").get_by_test_id("tool-stop-badge").count(), 0)
        self.assertEqual(page2.get_by_test_id("turn-response").get_by_test_id("message-actions").count(), 0)

    def test_system_error_message_has_no_copy_action(self):
        _, _, page = self.chat_with({"steps": [{"exit": 1, "stderr": "boom"}]}, "error-style")
        err = ChatScreen(page).system_wraps
        err.wait_for(state="visible")
        self.assertEqual(err.get_by_test_id("message-actions").count(), 0)

    def test_stop_button_cancels_a_running_chat_turn_and_background_wait_sends_auto_followup(self):
        # 1. Cancel while a turn is actively running: primary button switches Send -> Stop and restores Send.
        name, number, page = self.chat_with({"steps": [{"text": "working..."}, {"sleep": 30}]}, "stop-turn")
        chat_ui = ChatScreen(page)
        stop_btn = page.get_by_role("button", name="Stop")
        stop_btn.wait_for(state="visible")
        chat_ui.thinking_status.wait_for(state="visible")
        stop_btn.click()

        stopped = page.get_by_test_id("msg-turn-stopped")
        stopped.wait_for(state="visible")
        self.assertEqual(stopped.inner_text().strip(), "Agent stopped.")
        self.assertEqual(chat_ui.system_wraps.count(), 0)
        self.assertEqual(stopped.get_by_test_id("message-actions").count(), 0)
        self.assertEqual(page.get_by_test_id("turn-response").get_by_test_id("message-actions").count(), 0)
        page.get_by_role("button", name="Send (Ctrl+Enter)").wait_for(state="visible")

        # 2. A Chat with a long background process waits in waiting_background and can be stopped cleanly.
        AcpChatUiCase.count += 1
        bg_agent = add_acp_agent(
            self.app,
            f"acp-bg-ui-{AcpChatUiCase.count}",
            {"steps": [{"spawn_bg": {"seconds": 60}}, {"text": "background started"}]},
        )
        ws = self.workspace(agent=bg_agent)
        bg_chat = self.app.post(f"/workspaces/{ws}/chats", {"agent_tool_name": bg_agent})["number"]
        self.app.post(f"/workspaces/{ws}/chats/{bg_chat}/messages", {"role": "user", "content": "start"})
        bg_page = self.open(f"#/w/{ws}/chat/{bg_chat}")
        bg_status = bg_page.get_by_role("status", name="Waiting for background command…")
        bg_status.wait_for(state="visible")
        bg_stop = bg_page.get_by_role("button", name="Stop")
        bg_stop.wait_for(state="visible")
        bg_stop.click()
        bg_page.get_by_role("button", name="Send (Ctrl+Enter)").wait_for(state="visible")
        ChatScreen(bg_page).thinking_status.wait_for(state="hidden")
        bg_status.wait_for(state="hidden")

        # 3. When a short background process finishes, TowaFlow records a collapsed auto_followup and continues.
        AcpChatUiCase.count += 1
        eval_agent = add_acp_agent(
            self.app,
            f"acp-bg-eval-ui-{AcpChatUiCase.count}",
            {
                "turn_steps": [
                    [{"spawn_bg": {"seconds": 0.8}}, {"text": "started"}],
                    [{"text": "reply to the follow-up"}],
                ]
            },
        )
        ws_eval = self.workspace(agent=eval_agent)
        eval_chat = self.app.post(f"/workspaces/{ws_eval}/chats", {"agent_tool_name": eval_agent})["number"]
        eval_page = self.open(f"#/w/{ws_eval}/chat/{eval_chat}")
        eval_page.get_by_label("Message to the agent").fill("run")
        eval_page.get_by_role("button", name="Send (Ctrl+Enter)").click()
        eval_page.get_by_text("reply to the follow-up").wait_for(state="visible")
        eval_page.get_by_role("button", name="Send (Ctrl+Enter)").wait_for(state="visible")
        eval_page.get_by_text("started", exact=True).wait_for(state="visible")
        self.assertEqual(eval_page.get_by_role("status", name="Waiting for background command…").count(), 0)
        turn = eval_page.get_by_test_id("turn-response").first
        followup = turn.get_by_test_id("msg-auto-followup")
        followup.wait_for(state="visible")
        self.assertEqual(
            followup.inner_text().strip(),
            "Background process finished. Check the output/results and continue.",
        )
        turn_items = (
            turn.get_by_test_id("turn-body")
            .locator(":scope > *")
            .evaluate_all("els => els.map(el => el.dataset.testid)")
        )
        self.assertEqual(turn_items, ["chat-message", "msg-auto-followup", "chat-message"])
        self.assertEqual(turn.get_by_test_id("message-actions").count(), 1)

    def test_used_tools_render_between_assistant_messages_in_order(self):
        AcpChatUiCase.count += 1
        agent = add_acp_agent(
            self.app,
            f"acp-interleaved-ui-{AcpChatUiCase.count}",
            {
                "steps": [
                    {"tool": {"id": "t1", "name": "write_file", "title": "hello.py", "status": "completed"}},
                    {"text": "Waiting for script to finish."},
                    {"tool": {"id": "t2", "name": "run_command", "title": "python3 hello.py", "status": "in_progress"}},
                    {"sleep": 2},
                    {
                        "tool": {
                            "id": "t2",
                            "update": "tool_call_update",
                            "name": "run_command",
                            "title": "python3 hello.py",
                            "status": "completed",
                        }
                    },
                    {"text": "Script execution complete."},
                ]
            },
        )
        ws = self.workspace(agent=agent)
        chat = self.app.post(f"/workspaces/{ws}/chats", {"agent_tool_name": agent})["number"]
        page = self.open(f"#/w/{ws}/chat/{chat}")
        chat_ui = ChatScreen(page)
        chat_ui.message_input.fill("run script")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()

        # While the turn is running, interim text is shown in the turn body WITHOUT any action bar.
        thread = chat_ui.thread
        turn = thread.get_by_test_id("turn-response")
        turn.get_by_text("Waiting for script to finish.").wait_for(state="visible")
        self.assertEqual(turn.get_by_test_id("message-actions").count(), 0)

        thread.get_by_text("Script execution complete.").wait_for(state="visible")
        page.get_by_role("button", name="Send (Ctrl+Enter)").wait_for(state="visible")

        # After completion: 1 user bubble + 1 turn-response, with interleaved tools & text inside turn-body.
        self.assertEqual(thread.locator(":scope > *").count(), 2)
        self.assertEqual(chat_ui.assistant_wraps.count(), 1)
        children = (
            turn.get_by_test_id("turn-body")
            .locator(":scope > *")
            .evaluate_all(
                "els => els.map(el => el.dataset.testid === 'tool-group' "
                "? 'tools:' + el.querySelector('summary').textContent.trim() "
                ": el.textContent.trim())"
            )
        )
        self.assertEqual(len(children), 4)
        self.assertTrue(children[0].startswith("tools:Used tools (1)"))
        self.assertIn("Waiting for script to finish.", children[1])
        self.assertTrue(children[2].startswith("tools:Used tools (1)"))
        self.assertIn("Script execution complete.", children[3])

        # Exactly one action bar at the bottom of the turn, targeting the combined assistant text (excluding tools).
        self.assertEqual(turn.get_by_test_id("message-actions").count(), 1)
        turn.get_by_test_id("message-actions").get_by_role("button", name="More actions").click()
        page.get_by_role("menuitem", name="Add as Task").click()
        self.app.wait_until(
            lambda: len(self.app.get(f"/workspaces/{ws}/tasks")["items"]) == 1,
            "turn action to create a task",
        )
        task_num = self.app.get(f"/workspaces/{ws}/tasks")["items"][0]["number"]
        task = self.app.get(f"/workspaces/{ws}/tasks/{task_num}")
        self.assertIn("Waiting for script to finish.", task["content"])
        self.assertIn("Script execution complete.", task["content"])
        self.assertNotIn("write_file", task["content"])

    def test_consecutive_tools_unify_with_single_spinner_clean_rows_and_sidebar_dot(self):
        AcpChatUiCase.count += 1
        agent = add_acp_agent(
            self.app,
            f"acp-unified-tools-{AcpChatUiCase.count}",
            {
                "steps": [
                    {
                        "tool": {
                            "id": "c1",
                            "name": "read_file",
                            "title": "a.txt",
                            "status": "completed",
                            "rawInput": {"path": "a.txt"},
                            "rawOutput": "ok",
                        }
                    },
                    {"tool": {"id": "c2", "name": "run_command", "title": "pytest", "status": "in_progress"}},
                    {"sleep": 4},
                    {
                        "tool": {
                            "id": "c2",
                            "update": "tool_call_update",
                            "name": "run_command",
                            "title": "pytest",
                            "status": "failed",
                            "rawOutput": "exit 1",
                        }
                    },
                    {"sleep": 2},
                    {"text": "All finished."},
                ]
            },
        )
        ws = self.workspace(agent=agent)
        chat = self.app.post(f"/workspaces/{ws}/chats", {"agent_tool_name": agent})["number"]
        page = self.open(f"#/w/{ws}/chat/{chat}")
        shell = ShellScreen(page)
        chat_ui = ChatScreen(page)
        chat_ui.message_input.fill("check")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()

        # While c2 is running after c1 finished, both live in ONE unified "Using tools (2)" group.
        unified = chat_ui.thread.get_by_test_id("tool-group")
        unified.get_by_test_id("tool-group-label").filter(has_text="Using tools (2)").wait_for(state="visible")
        self.assertEqual(page.get_by_test_id("tool-group").count(), 1)
        self.assertEqual(page.get_by_label("Tool activity").get_by_test_id("tool-group").count(), 0)
        # Collapsed by default until user opens it, and summary omits the running tool name.
        self.assertIsNone(unified.get_attribute("open"))
        self.assertNotIn("pytest", unified.locator("> summary").inner_text())
        # Only one spinner in the main conversation: the group header spinner. Bottom thinking indicator is hidden.
        self.assertEqual(unified.get_by_test_id("tool-running-state").count(), 1)
        self.assertEqual(unified.get_by_test_id("tool-row").get_by_test_id("tool-running-state").count(), 0)
        chat_ui.thinking_status.wait_for(state="hidden")
        # Sidebar shows a right-aligned subtle dot (not a spinner) after the chat title.
        nav_link = shell.left_panel.locator(f'a[href="#/w/{ws}/chat/{chat}"]')
        nav_title = nav_link.locator("span").first
        running_dot = nav_link.get_by_role("img", name="Running")
        nav_title.wait_for(state="visible")
        running_dot.wait_for(state="visible")
        boxes = {}

        def _nav_boxes_ready():
            tb, db = nav_title.bounding_box(), running_dot.bounding_box()
            if tb is not None and db is not None:
                boxes["title"], boxes["dot"] = tb, db
                return True
            return False

        self.app.wait_until(_nav_boxes_ready, "sidebar title and running dot bounding boxes")
        self.assertLess(boxes["title"]["x"], boxes["dot"]["x"])

        # Even after c2 fails (during the 2s gap before assistant text), Using tools keeps spinning and stays collapsed.
        unified.get_by_test_id("tool-fail-badge").filter(has_text="1 failed").wait_for(state="visible")
        self.assertEqual(unified.get_by_test_id("tool-group-label").inner_text().strip(), "Using tools (2)")
        self.assertEqual(unified.get_by_test_id("tool-running-state").count(), 1)
        self.assertIsNone(unified.get_attribute("open"))
        chat_ui.thinking_status.wait_for(state="hidden")

        # After completion, the same single group flips to "Used tools (2)" with clean rows.
        chat_ui.thread.get_by_text("All finished.").wait_for(state="visible")
        unified.get_by_test_id("tool-group-label").filter(has_text="Used tools (2)").wait_for(state="visible")
        self.assertEqual(page.get_by_test_id("tool-group").count(), 1)
        self.assertEqual(unified.get_by_test_id("tool-running-state").count(), 0)
        self.assertIsNone(unified.get_attribute("open"))
        unified.locator("summary").first.click()
        # Expandable rows place chevron directly after text, and failed row ends with "failed" badge.
        row1 = unified.get_by_test_id("tool-row").nth(0)
        row1_head = row1.locator("summary")
        row1_name = row1_head.locator("code")
        row1_title = row1_head.get_by_text("a.txt", exact=True)
        row1_chevron = row1_head.locator("svg")
        row1_name.wait_for(state="visible")
        row1_title.wait_for(state="visible")
        row1_chevron.wait_for(state="visible")
        self.assertLess(row1_name.bounding_box()["x"], row1_title.bounding_box()["x"])
        self.assertLess(row1_title.bounding_box()["x"], row1_chevron.bounding_box()["x"])
        self.assertEqual(row1.get_by_test_id("tool-badge").count(), 0)

        row2 = unified.get_by_test_id("tool-row").nth(1)
        row2_head = row2.locator("summary")
        row2_name = row2_head.locator("code")
        row2_title = row2_head.get_by_text("pytest", exact=True)
        row2_chevron = row2_head.locator("svg")
        row2_badge = row2_head.get_by_test_id("tool-badge")
        row2_name.wait_for(state="visible")
        row2_title.wait_for(state="visible")
        row2_chevron.wait_for(state="visible")
        row2_badge.wait_for(state="visible")
        self.assertLess(row2_name.bounding_box()["x"], row2_title.bounding_box()["x"])
        self.assertLess(row2_title.bounding_box()["x"], row2_chevron.bounding_box()["x"])
        self.assertLess(row2_chevron.bounding_box()["x"], row2_badge.bounding_box()["x"])
        self.assertEqual(row2_badge.inner_text().strip(), "failed")
        # Normal thinking label stays empty (spinner-only indicator).
        self.assertEqual(
            (page.get_by_role("status", name="Thinking…", include_hidden=True).text_content() or "").strip(), ""
        )

    def test_ask_question_tool_call_is_hidden_unless_failed(self):
        scenario = {
            "steps": [
                {"tool": {"id": "q1", "name": "ask_question", "title": "Run ask_question", "status": "completed"}},
                {"tool": {"id": "q2", "name": "ask_question", "title": "Run ask_question", "status": "failed"}},
                {"text": "done"},
            ]
        }
        AcpChatUiCase.count += 1
        agent = add_acp_agent(self.app, f"acp-asktool-{AcpChatUiCase.count}", scenario)
        name = self.workspace(agent=agent)
        chat = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": agent})
        self.app.post(f"/workspaces/{name}/chats/{chat['number']}/messages", {"role": "user", "content": "go"})
        self.app.wait_until(
            lambda: (
                len(self.app.get(f"/workspaces/{name}/chats/{chat['number']}/messages?role=assistant")["items"]) == 1
            ),
            "the answer",
        )
        page = self.open(f"#/w/{name}/chat/{chat['number']}")
        ChatScreen(page).assistant_wraps.wait_for(state="visible")
        group = page.get_by_test_id("tool-group")
        self.assertEqual(group.count(), 1)
        self.assertIn("Used tools (1)", group.locator("> summary").inner_text())
        self.assertIn("1 failed", group.locator("> summary").inner_text())


class AcpJobHistoryTests(BrowserCase):
    def test_a_cancelled_job_keeps_its_tool_calls_in_the_run_history_chat(self):
        agent = add_acp_agent(
            self.app,
            "acp-job-log",
            {
                "steps": [
                    {"tool": {"id": "c1", "name": "read_file", "title": "a.txt", "status": "completed"}},
                    {"permission": {"id": "p1"}},
                    {"text": "never"},
                ]
            },
        )
        name = self.workspace(None, defaults={"job_agent": agent})
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Cancel me", "content": "x"})
        job = self.app.post(f"/workspaces/{name}/jobs", {"task_number": task["number"], "queue_number": 1})
        self.app.post(f"/workspaces/{name}/queues/1/start")
        wait_for_job(self.app, name, job["number"], "user_input_required")
        self.app.post(f"/workspaces/{name}/queues/1/cancel")
        wait_for_job(self.app, name, job["number"], "cancelled")

        page = self.open(f"#/w/{name}/history/{job['number']}")
        job_detail = JobDetailScreen(page)
        job_detail.open_tab("Chat")  # the Job's tabs
        job_chat = ChatScreen(job_detail.root)

        group = job_chat.thread.get_by_test_id("tool-group")
        group.wait_for(state="visible")
        group.locator("summary").first.click()
        self.assertIn("read_file", group.inner_text())
        self.assertIn("a.txt", group.inner_text())

    def test_the_run_history_chat_shows_markdown_messages_with_a_menu_that_adds_a_task_and_saves_to_knowledge(self):
        agent = add_acp_agent(self.app, "acp-job-md", {"steps": [{"text": "# Done\n\n- first\n- second"}]})
        name = self.workspace(None, defaults={"job_agent": agent})
        task = self.app.post(f"/workspaces/{name}/tasks", {"title": "Markdown job", "content": "**bold** request"})
        job = self.app.post(f"/workspaces/{name}/jobs", {"task_number": task["number"], "queue_number": 1})
        self.app.post(f"/workspaces/{name}/queues/1/start")
        wait_for_job(self.app, name, job["number"], "completed")

        page = self.open(f"#/w/{name}/history/{job['number']}")
        job_detail = JobDetailScreen(page)
        job_detail.open_tab("Chat")
        job_chat = ChatScreen(job_detail.root)
        reply = job_chat.assistant_wraps
        reply.wait_for()
        self.assertEqual(reply.count(), 1)
        self.assertEqual(
            job_chat.thread.get_by_test_id("message-wrap-assistant").count()
            + job_chat.thread.get_by_test_id("turn-response").count(),
            1,
        )

        self.assertEqual(reply.get_by_role("heading", level=1).all_inner_texts(), ["Done"])
        self.assertEqual(job_chat.user_wraps.locator("strong").all_inner_texts(), ["bold"])
        self.assertEqual(
            [
                b.get_attribute("aria-label")
                for b in reply.get_by_test_id("message-actions").get_by_role("button").all()
            ],
            ["Copy", "More actions"],
        )
        reply.get_by_role("button", name="More actions").click()
        page.get_by_role("menuitem", name="Add as Task").click()
        page.get_by_role("status").get_by_text("Added as task #2").wait_for()
        self.assertIn("first", self.app.get(f"/workspaces/{name}/tasks/2")["content"])

        reply.get_by_role("button", name="More actions").click()
        page.get_by_role("menuitem", name="Save to Knowledge").hover()
        page.get_by_role("menuitem", name="Instruction", exact=True).click()
        dialog = page.get_by_role("dialog", name="Knowledge details")
        self.assertIn("first", dialog.get_by_label("Knowledge content").input_value())
