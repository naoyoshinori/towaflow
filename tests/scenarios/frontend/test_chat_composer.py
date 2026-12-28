"""Chat composer controls, presets, instructions bar, drafts, and context attachment browser journeys."""

import uuid

import pytest

from tests.scenarios.frontend._chat_helpers import ChatJourneyCase
from tests.support.agents import add_chat_agent
from tests.support.screens import ChatScreen

pytestmark = pytest.mark.domain_conversation


class ChatComposerJourneyTests(ChatJourneyCase):
    def test_the_send_button_stays_at_the_bottom_of_a_box_of_several_lines_on_both_chat_screens(self):
        name = self.workspace("echo-agent")
        number = self.chat_with_reply(name)

        for path in ("chat", f"chat/{number}"):
            page = self.open(f"#/w/{name}/{path}")
            box = page.get_by_label("Message to the agent")
            send = page.get_by_role("button", name="Send (Ctrl+Enter)")

            box.fill("one\ntwo\nthree\nfour")

            send_box, text_box = send.bounding_box(), box.bounding_box()
            self.assertGreater(text_box["height"], 2 * send_box["height"])  # the box really spans several lines
            self.assertGreater(send_box["y"] + send_box["height"], text_box["y"] + text_box["height"] - 12, path)

    def test_a_long_text_pasted_into_the_box_stops_at_its_maximum_height_and_scrolls(self):
        name = self.workspace("echo-agent")
        number = self.chat_with_reply(name, "hello")
        page = self.open(f"#/w/{name}/chat/{number}")
        box = ChatScreen(page).message_input
        box.wait_for()
        box.click()
        page.keyboard.insert_text("\n".join(f"line {n}" for n in range(1, 101)))

        limit = box.evaluate("el => parseFloat(getComputedStyle(el).maxHeight)")
        box_rect = box.bounding_box()
        self.assertIsNotNone(box_rect)
        self.assertLessEqual(box_rect["height"], limit + 1)
        self.assertEqual(box.evaluate("el => getComputedStyle(el).overflowY"), "auto")
        self.assertGreater(box.evaluate("el => el.scrollHeight"), box.evaluate("el => el.clientHeight"))

    def test_new_chat_has_attach_agent_template_and_insert_under_the_box_as_popup_menus(self):
        name = self.workspace("echo-agent")
        add_chat_agent(self.app, "second-agent", "echo")
        page = self.open(f"#/w/{name}/chat")
        chat = ChatScreen(page)
        toolbar = chat.composer_toolbar
        toolbar.wait_for()

        self.assertEqual(chat.composer.get_by_role("combobox").count(), 0)
        self.assertEqual(page.get_by_role("button", name="Chat options").count(), 0)
        controls = chat.composer_toolbar_left.locator("button:visible")
        self.assertEqual(
            [b.get_attribute("aria-label") for b in controls.all()],
            ["Add attachment", "Preset", "Agent"],
        )
        self.assertTrue(page.get_by_test_id("composer-instructions").is_visible())

        page.get_by_role("button", name="Add attachment").click()
        upload = page.get_by_role("menuitem", name="Upload file")
        self.assertTrue(upload.is_disabled())
        page.keyboard.press("Escape")

        chip = page.get_by_role("button", name="Agent", exact=True)
        self.assertEqual(chip.inner_text().strip(), "No Agent")
        chip.click()
        self.assertEqual(page.get_by_role("menuitem", name="No Agent").get_attribute("aria-current"), "true")
        page.get_by_role("menuitem", name="second-agent").click()
        self.assertIn("second-agent", chip.inner_text())
        page.get_by_label("Message to the agent").fill("hello")
        page.get_by_role("button", name="Send").click()
        page.wait_for_url("**/chat/*")
        chats = self.app.get(f"/workspaces/{name}/chats")["items"]
        self.assertEqual(chats[0]["agent_tool"]["name"], "second-agent")

    def test_new_chat_initial_selection_uses_chat_preset_or_falls_back_to_no_agent(self):
        # 1. When the "Chat" preset has a valid ACP Agent + Config + Instruction, first visit applies all three.
        acp_name = "chat-default-acp"
        self.app.post(
            "/agent-tools",
            {
                "name": acp_name,
                "display_name": "Chat Default ACP",
                "type": "acp",
                "config": {
                    "command": "agy",
                    "options": "acp",
                    "configs": [
                        {"name": "Gemini Neon High", "session_settings": {"model": "gemini-4-neon"}},
                        {"name": "Gemini Helium Medium", "session_settings": {"model": "gemini-helium"}},
                    ],
                },
            },
        )
        chat_preset = next(p for p in self.app.get("/agent-presets")["items"] if p["name"] == "Chat")
        self.app.patch(
            f"/agent-presets/{chat_preset['id']}",
            {"agent_tool_name": acp_name, "agent_config_name": "Gemini Helium Medium"},
        )
        try:
            name1 = self.workspace()
            page = self.open(f"#/w/{name1}/chat")
            self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Chat")
            self.assertEqual(
                page.get_by_role("button", name="Agent", exact=True).inner_text().strip(),
                "Chat Default ACP Gemini Helium Medium",
            )
            self.assertEqual(
                page.get_by_test_id("composer-instructions-title").inner_text().strip(),
                "Chat Instructions",
            )

            # 2. When the "Chat" preset has no agent tool, first visit keeps No Agent instead of agents[0].
            self.app.patch(f"/agent-presets/{chat_preset['id']}", {"agent_tool_name": None})
            name2 = self.workspace("echo-agent")
            page = self.open(f"#/w/{name2}/chat")
            self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Chat")
            self.assertEqual(page.get_by_role("button", name="Agent", exact=True).inner_text().strip(), "No Agent")
            self.assertEqual(
                page.get_by_test_id("composer-instructions-title").inner_text().strip(),
                "Chat Instructions",
            )

            # 3. When no "Chat" preset exists at all, first visit uses No Agent and no preset/instructions.
            self.app.patch(f"/agent-presets/{chat_preset['id']}", {"name": "Chat Renamed"})
            name3 = self.workspace("echo-agent")
            page = self.open(f"#/w/{name3}/chat")
            self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Preset")
            self.assertEqual(page.get_by_role("button", name="Agent", exact=True).inner_text().strip(), "No Agent")
            self.assertEqual(page.get_by_test_id("composer-instructions-row").count(), 0)
        finally:
            self.app.patch(f"/agent-presets/{chat_preset['id']}", {"name": "Chat", "agent_tool_name": None})
            self.app.call("DELETE", f"/agent-tools/{acp_name}")

    def test_a_chat_with_messages_keeps_all_controls_and_greys_out_a_tool_config_without_configs(self):
        name = self.workspace("echo-agent")
        number = self.chat_with_reply(name)
        page = self.open(f"#/w/{name}/chat/{number}")
        chat = ChatScreen(page)
        toolbar = chat.composer_toolbar
        toolbar.wait_for()
        page.get_by_test_id("composer-instructions").wait_for(state="visible")

        self.assertEqual(
            [b.get_attribute("aria-label") for b in chat.composer_toolbar_left.locator("button:visible").all()],
            ["Add attachment", "Agent"],
        )
        tool = toolbar.get_by_role("button", name="Agent", exact=True)
        tool.filter(has_text="echo-agent").wait_for()
        self.assertTrue(tool.is_disabled())  # a Tool without Configs: nothing to switch
        self.assertIn("echo-agent", tool.inner_text())
        self.assertEqual(toolbar.get_by_role("button", name="Preset").count(), 0)
        inst_bar = page.get_by_test_id("composer-instructions")
        self.assertTrue(inst_bar.is_visible())
        self.assertFalse(inst_bar.get_by_test_id("composer-add-context").is_disabled())

    def test_an_instruction_chosen_in_a_chat_goes_with_that_message_only(self):
        name = self.workspace("echo-agent")
        title = f"Once {uuid.uuid4().hex[:8]}"
        self.app.post("/knowledge", {"type": "instruction", "title": title, "content": "Answer in one word."})
        number = self.chat_with_reply(name)
        page = self.open(f"#/w/{name}/chat/{number}")
        inst_bar = page.get_by_test_id("composer-instructions")
        inst_bar.wait_for(state="visible")
        self.assertEqual(inst_bar.get_by_test_id("composer-instructions-row").count(), 0)

        inst_bar.get_by_test_id("composer-add-context").click()
        page.get_by_role("menuitem", name="Search instructions…").click()
        picker = page.get_by_role("dialog", name="Select instructions")
        picker.get_by_label("Search title and content").fill(title)
        picker.get_by_label("Search title and content").press("Enter")
        picker.get_by_role("option").filter(has_text=title).click()
        picker.get_by_test_id("kpick-add").click()
        picker.wait_for(state="hidden")
        self.assertEqual(inst_bar.get_by_test_id("composer-instructions-title").inner_text().strip(), title)
        page.get_by_label("Message to the agent").fill("second question")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()

        def instructions():
            items = self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
            return [m for m in items if m["kind"] == "instruction"]

        self.app.wait_until(instructions, "the Instruction saved with the message")
        (instruction,) = instructions()
        self.assertIn("Answer in one word.", instruction["content"])
        self.app.wait_until(
            lambda: inst_bar.get_by_test_id("composer-instructions-row").count() == 0,
            "the Instruction bar to reset",
        )

    def test_insert_from_knowledge_puts_a_process_or_instruction_into_the_instructions_bar(self):
        name = self.workspace("echo-agent")
        tag = "Pick"
        for kind, body in (
            ("preset", "Step one\nStep two"),
            ("instruction", "Always answer briefly"),
            ("note", "A note body"),
            ("task", "A task body"),
        ):
            self.app.post("/knowledge", {"type": kind, "title": f"{tag} {kind}", "content": body})
        number = self.chat_with_reply(name)
        page = self.open(f"#/w/{name}/chat/{number}")
        box = page.get_by_label("Message to the agent")
        box.fill("My own words")

        inst_bar = page.get_by_test_id("composer-instructions")
        inst_bar.get_by_test_id("composer-add-context").click()
        page.get_by_role("menuitem", name="Search instructions…").click()
        picker = page.get_by_role("dialog", name="Select instructions")
        picker.get_by_label("Search title and content").fill(tag)
        picker.get_by_label("Search title and content").press("Enter")
        rows = picker.get_by_role("option")
        rows.filter(has_text=f"{tag} preset").wait_for()
        self.app.wait_until(lambda: rows.count() == 2, "the search has been applied")
        self.assertEqual(rows.filter(has_text=f"{tag} instruction").count(), 1)
        self.assertEqual(rows.filter(has_text=f"{tag} preset").count(), 1)  # only Instruction & Preset
        self.assertEqual(rows.filter(has_text=f"{tag} note").count(), 0)
        self.assertEqual(rows.filter(has_text=f"{tag} task").count(), 0)
        type_group = picker.get_by_role("group", name="Filter by type")
        self.assertEqual(type_group.get_by_text("Note").count(), 0)
        type_group.get_by_text("Preset").click()
        self.app.wait_until(lambda: rows.count() == 1, "preset filter applied")
        rows.filter(has_text=f"{tag} preset").click()
        picker.get_by_test_id("kpick-add").click()

        picker.wait_for(state="hidden")
        self.assertEqual(box.input_value(), "My own words")  # message input is untouched
        self.assertEqual(inst_bar.get_by_test_id("composer-instructions-title").inner_text().strip(), f"{tag} preset")
        self.assertEqual(
            inst_bar.get_by_test_id("context-kind").get_attribute("data-kind"), "knowledge"
        )  # preset -> file icon

        page = self.open(f"#/w/{name}/chat")  # New Chat: Add context -> Search Knowledge…
        self.assertEqual(page.get_by_role("button", name="Chat options").count(), 0)
        inst_bar = page.get_by_test_id("composer-instructions")
        inst_bar.get_by_test_id("composer-add-context").click()
        page.get_by_role("menuitem", name="Search instructions…").click()
        picker = page.get_by_role("dialog", name="Select instructions")
        picker.get_by_label("Search title and content").fill(f"{tag} instruction")
        picker.get_by_label("Search title and content").press("Enter")
        picker.get_by_role("option").filter(has_text=f"{tag} instruction").click()
        picker.get_by_test_id("kpick-add").click()
        picker.wait_for(state="hidden")
        added_row = inst_bar.get_by_test_id("composer-instructions-row").last
        self.assertEqual(
            added_row.get_by_test_id("composer-instructions-title").inner_text().strip(), f"{tag} instruction"
        )
        self.assertEqual(
            added_row.get_by_test_id("context-kind").get_attribute("data-kind"), "knowledge"
        )  # instruction -> knowledge book icon

    def test_new_chat_send_requires_input_preset_controls_instructions_and_state_persists(self):
        name = self.workspace("echo-agent")
        add_chat_agent(self.app, "preset-ui-agent", "echo")
        inst = self.app.post(
            "/knowledge",
            {"type": "instruction", "title": "Chat Instructions", "content": "Follow **these** rules."},
        )
        self.app.post(
            "/agent-presets",
            {"name": "Alpha Preset", "agent_tool_name": "preset-ui-agent", "prompt_knowledge_ids": [inst["id"]]},
        )

        page = self.open(f"#/w/{name}/chat")
        box = page.get_by_label("Message to the agent")
        send = page.get_by_role("button", name="Send (Ctrl+Enter)")
        preset_btn = page.get_by_role("button", name="Preset", exact=True)
        agent_btn = page.get_by_role("button", name="Agent", exact=True)
        inst_bar = page.get_by_test_id("composer-instructions")
        inst_body = page.get_by_test_id("composer-instructions-body")

        # 1. Send button is disabled while empty or whitespace-only, enabled when text is entered.
        self.assertTrue(send.is_disabled())
        box.fill("   ")
        self.assertTrue(send.is_disabled())
        box.fill("hello")
        self.assertFalse(send.is_disabled())
        box.fill("")
        self.assertTrue(send.is_disabled())

        # 2. First visit applies the seeded "Chat" preset (with its instruction row and "+ Add instruction").
        self.assertTrue(inst_bar.is_visible())
        self.assertEqual(preset_btn.inner_text().strip(), "Chat")
        self.assertEqual(agent_btn.inner_text().strip(), "No Agent")
        self.assertEqual(inst_bar.get_by_test_id("composer-instructions-row").count(), 1)
        self.assertTrue(inst_bar.get_by_test_id("composer-add-context").is_visible())
        self.assertEqual(inst_bar.get_by_test_id("composer-add-context").inner_text().strip(), "Add instruction")
        preset_btn.click()
        menu_items = [el.inner_text().strip() for el in page.get_by_role("menuitem").all()]
        self.assertIn("Alpha Preset", menu_items)
        self.assertEqual(menu_items[-1], "No Preset")
        self.assertNotIn("preset-ui-agent", "\n".join(menu_items))

        # 3. Picking a Preset sets its label, Agent, and collapsed context row with hover/expanded
        # Preview/Edit/Remove icons.
        page.get_by_role("menuitem", name="Alpha Preset").click()
        self.assertEqual(preset_btn.inner_text().strip(), "Alpha Preset")
        self.assertIn("preset-ui-agent", agent_btn.inner_text())
        self.assertTrue(inst_bar.is_visible())
        self.assertEqual(page.get_by_test_id("composer-instructions-title").inner_text().strip(), "Chat Instructions")
        self.assertEqual(
            [
                b.get_attribute("aria-label")
                for b in inst_bar.get_by_test_id("context-actions").get_by_role("button").all()
            ],
            ["Preview Instruction", "Edit Instruction", "Remove Instruction"],
        )
        self.assertFalse(inst_body.is_visible())
        inst_bar.get_by_test_id("context-trigger").click()
        inst_body.wait_for(state="visible")
        inst_body.get_by_text("Follow these rules.").wait_for(state="visible")
        self.assertEqual(
            [
                b.get_attribute("aria-label")
                for b in inst_bar.get_by_test_id("context-actions").get_by_role("button").all()
            ],
            ["Preview Instruction", "Edit Instruction", "Remove Instruction"],
        )

        # 4. Navigating to another screen and back preserves input text, Preset, Agent, and Instructions.
        box.fill("draft message")
        page.get_by_role("link", name="Tasks", exact=True).click()
        page.get_by_role("heading", name="Tasks").wait_for()
        page.get_by_role("link", name="New Chat", exact=True).click()
        page.get_by_role("button", name="Preset", exact=True).wait_for()
        self.assertEqual(page.get_by_label("Message to the agent").input_value(), "draft message")
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Alpha Preset")
        self.assertIn("preset-ui-agent", page.get_by_role("button", name="Agent", exact=True).inner_text())
        self.assertEqual(page.get_by_test_id("composer-instructions-title").inner_text().strip(), "Chat Instructions")

        # 5. Selecting None keeps Agent and Instructions, resetting only the Preset label.
        page.get_by_role("button", name="Preset", exact=True).click()
        page.get_by_role("menuitem", name="No Preset").click()
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Preset")
        self.assertIn("preset-ui-agent", page.get_by_role("button", name="Agent", exact=True).inner_text())
        self.assertEqual(page.get_by_test_id("composer-instructions-title").inner_text().strip(), "Chat Instructions")

        # 6. Picking Alpha Preset again, then changing Agent clears Preset back to "Preset".
        page.get_by_role("button", name="Preset", exact=True).click()
        page.get_by_role("menuitem", name="Alpha Preset").click()
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Alpha Preset")
        page.get_by_role("button", name="Agent", exact=True).click()
        page.get_by_role("menuitem", name="echo-agent").click()
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Preset")

        # 7. Removing the Instruction removes the row (leaving "+ Add context") and clears Preset if active.
        page.get_by_role("button", name="Preset", exact=True).click()
        page.get_by_role("menuitem", name="Alpha Preset").click()
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Alpha Preset")
        self.assertIn("preset-ui-agent", page.get_by_role("button", name="Agent", exact=True).inner_text())
        self.assertEqual(page.get_by_test_id("composer-instructions-title").inner_text().strip(), "Chat Instructions")
        page.get_by_test_id("composer-instructions-row").nth(0).get_by_test_id("context-trigger").click()
        page.get_by_role("button", name="Remove Instruction").click()
        self.assertTrue(page.get_by_test_id("composer-instructions").is_visible())
        self.assertEqual(page.get_by_test_id("composer-instructions-row").count(), 0)
        self.assertTrue(page.get_by_test_id("composer-add-context").is_visible())
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Preset")

        # 8a. Sending on New Chat with a Preset clears text while preserving Preset/Agent and re-applying
        # the Preset's default single instruction row across navigation and reload.
        page.get_by_role("button", name="Preset", exact=True).click()
        page.get_by_role("menuitem", name="Alpha Preset").click()
        page.get_by_label("Message to the agent").fill("First message")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()
        page.wait_for_url("**/chat/1")
        page.get_by_role("link", name="New Chat", exact=True).click()
        page.get_by_role("button", name="Preset", exact=True).wait_for()
        self.assertEqual(page.get_by_label("Message to the agent").input_value(), "")
        self.assertIn("preset-ui-agent", page.get_by_role("button", name="Agent", exact=True).inner_text())
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Alpha Preset")
        self.assertEqual(page.get_by_test_id("composer-instructions-row").count(), 1)
        self.assertEqual(page.get_by_test_id("composer-instructions-title").inner_text().strip(), "Chat Instructions")
        page.reload()
        page.get_by_role("button", name="Preset", exact=True).wait_for()
        self.assertEqual(page.get_by_label("Message to the agent").input_value(), "")
        self.assertIn("preset-ui-agent", page.get_by_role("button", name="Agent", exact=True).inner_text())
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Alpha Preset")
        self.assertEqual(page.get_by_test_id("composer-instructions-row").count(), 1)
        self.assertEqual(page.get_by_test_id("composer-instructions-title").inner_text().strip(), "Chat Instructions")

        # 8b. Editing the instruction manually clears Preset; sending then clears the custom instruction
        # completely while still preserving Agent across navigation and reload.
        page.get_by_test_id("composer-instructions-row").nth(0).get_by_test_id("context-trigger").click()
        page.get_by_role("button", name="Edit Instruction").click()
        editor = page.get_by_test_id("composer-instructions-body").locator("textarea")
        editor.wait_for(state="visible")
        editor.fill("One-off custom rule.")
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Preset")
        page.get_by_label("Message to the agent").fill("Second message")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()
        page.wait_for_url("**/chat/2")
        page.get_by_role("link", name="New Chat", exact=True).click()
        page.get_by_role("button", name="Preset", exact=True).wait_for()
        self.assertEqual(page.get_by_label("Message to the agent").input_value(), "")
        self.assertIn("preset-ui-agent", page.get_by_role("button", name="Agent", exact=True).inner_text())
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Preset")
        self.assertEqual(page.get_by_test_id("composer-instructions-row").count(), 0)
        self.assertTrue(page.get_by_test_id("composer-add-context").is_visible())
        page.reload()
        page.get_by_role("button", name="Preset", exact=True).wait_for()
        self.assertEqual(page.get_by_label("Message to the agent").input_value(), "")
        self.assertIn("preset-ui-agent", page.get_by_role("button", name="Agent", exact=True).inner_text())
        self.assertEqual(page.get_by_role("button", name="Preset", exact=True).inner_text().strip(), "Preset")
        self.assertEqual(page.get_by_test_id("composer-instructions-row").count(), 0)
        self.assertTrue(page.get_by_test_id("composer-add-context").is_visible())

    def test_instructions_bar_multi_row_exclusive_expand_local_edit_and_per_chat_draft(self):
        name = self.workspace("echo-agent")
        k1 = self.app.post("/knowledge", {"type": "instruction", "title": "Rule One", "content": "Original rule one."})
        self.app.post("/knowledge", {"type": "instruction", "title": "Rule Two", "content": "Original rule two."})
        self.app.post(
            "/agent-presets",
            {"name": "Rule1 Preset", "agent_tool_name": "echo-agent", "prompt_knowledge_ids": [k1["id"]]},
        )

        number = self.chat_with_reply(name)
        page = self.open(f"#/w/{name}/chat/{number}")
        inst_bar = page.get_by_test_id("composer-instructions")
        rows = inst_bar.get_by_test_id("composer-instructions-row")
        add_btn = inst_bar.get_by_test_id("composer-add-context")
        self.assertEqual(rows.count(), 0)
        self.assertTrue(add_btn.is_visible())

        def add_from_search(query: str):
            add_btn.click()
            page.get_by_role("menuitem", name="Search instructions…").click()
            picker = page.get_by_role("dialog", name="Select instructions")
            picker.get_by_label("Search title and content").fill(query)
            picker.get_by_label("Search title and content").press("Enter")
            picker.get_by_role("option").filter(has_text=query).click()
            picker.get_by_test_id("kpick-add").click()
            picker.wait_for(state="hidden")

        # Add 3 context rows: "+ Add context" stays visible for 1..2 rows and hides at max (3).
        add_from_search("Rule One")
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.nth(0).get_by_test_id("context-kind").get_attribute("data-kind"), "knowledge")
        self.assertTrue(add_btn.is_visible())

        add_from_search("Rule Two")
        self.assertEqual(rows.count(), 2)
        self.assertTrue(add_btn.is_visible())

        add_btn.click()
        page.get_by_role("menuitem", name="Retrospective Instructions").click()
        rows.nth(2).wait_for(state="visible")
        self.assertEqual(rows.count(), 3)
        self.assertEqual(add_btn.count(), 0)  # hidden at max 3

        # Removing the 3rd row brings "+ Add context" back.
        rows.nth(2).get_by_test_id("context-trigger").click()
        rows.nth(2).get_by_role("button", name="Remove Instruction").click()
        self.assertEqual(rows.count(), 2)
        self.assertTrue(add_btn.is_visible())

        # Exclusive accordion expand: opening row 1 closes row 0.
        rows.nth(0).get_by_test_id("context-trigger").click()
        self.assertEqual(inst_bar.get_by_test_id("composer-instructions-body").count(), 1)
        inst_bar.get_by_text("Original rule one.").wait_for(state="visible")
        rows.nth(1).get_by_test_id("context-trigger").click()
        self.assertEqual(inst_bar.get_by_test_id("composer-instructions-body").count(), 1)
        inst_bar.get_by_text("Original rule two.").wait_for(state="visible")

        # Inline edit updates local state without modifying Knowledge DB.
        rows.nth(0).get_by_test_id("context-trigger").click()
        rows.nth(0).get_by_role("button", name="Edit Instruction").click()
        editor = rows.nth(0).get_by_label("Instruction content")
        editor.fill("Locally edited rule one.")
        self.assertEqual(rows.nth(0).get_by_test_id("context-kind").get_attribute("data-kind"), "knowledge")
        self.assertEqual(self.app.get(f"/knowledge/{k1['id']}")["content"], "Original rule one.")

        # Draft text + instructions persist across reload for this chat.
        box = page.get_by_label("Message to the agent")
        box.fill("Multi instruction prompt")
        page.reload()
        page.get_by_test_id("composer-instructions").wait_for(state="visible")
        self.assertEqual(page.get_by_label("Message to the agent").input_value(), "Multi instruction prompt")
        self.assertEqual(page.get_by_test_id("composer-instructions-row").count(), 2)

        # Sending stores both instructions (with the local edit) and clears the draft.
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()

        def inst_msgs():
            items = self.app.get(f"/workspaces/{name}/chats/{number}/messages")["items"]
            return [m for m in items if m["kind"] == "instruction"]

        self.app.wait_until(lambda: len(inst_msgs()) == 2, "two instruction messages")
        self.assertEqual(
            [m["content"] for m in inst_msgs()],
            ["Rule One\n\nLocally edited rule one.", "Rule Two\n\nOriginal rule two."],
        )
        self.assertEqual([m["payload"] for m in inst_msgs()], [None, None])
        self.assertEqual(self.app.get(f"/knowledge/{k1['id']}")["content"], "Original rule one.")
        self.app.wait_until(lambda: page.get_by_test_id("composer-instructions-row").count() == 0, "rows reset")
        self.assertTrue(page.get_by_test_id("composer-add-context").is_visible())

        # On New Chat, textarea starts at 1 row; Add context marks already-added favorites checked & disabled.
        page = self.open(f"#/w/{name}/chat")
        self.assertEqual(page.get_by_label("Message to the agent").get_attribute("rows"), "1")
        rows = page.get_by_test_id("composer-instructions-row")
        page.get_by_test_id("composer-add-context").click()
        menu = page.get_by_role("menu")
        menu.wait_for(state="visible")
        self.assertEqual(menu.get_by_role("menuitem", name="Search instructions…").locator("svg").count(), 1)
        menu.get_by_role("menuitem", name="Retrospective Instructions").click()
        retro_row = rows.filter(has_text="Retrospective Instructions")
        retro_row.wait_for(state="visible")
        self.assertEqual(
            retro_row.get_by_test_id("composer-instructions-title").inner_text().strip(),
            "Retrospective Instructions",
        )

        # Re-opening Add context shows Retrospective Instructions checked & disabled; editing it re-enables selection.
        page.get_by_test_id("composer-add-context").click()
        added_item = page.get_by_role("menu").get_by_role("menuitem", name="Retrospective Instructions")
        self.assertEqual(added_item.get_attribute("aria-current"), "true")
        self.assertTrue(added_item.is_disabled())
        page.keyboard.press("Escape")

        retro_row.get_by_test_id("context-trigger").click()
        retro_row.get_by_role("button", name="Edit Instruction").click()
        retro_row.get_by_label("Instruction content").fill("Custom edited retrospective.")
        page.get_by_test_id("composer-add-context").click()
        re_enabled = page.get_by_role("menu").get_by_role("menuitem", name="Retrospective Instructions")
        self.assertIsNone(re_enabled.get_attribute("aria-current"))
        self.assertFalse(re_enabled.is_disabled())
        page.keyboard.press("Escape")

        page.get_by_role("button", name="Preset", exact=True).click()
        page.get_by_role("menuitem", name="Rule1 Preset").click()
        self.assertEqual(rows.count(), 1)
        self.assertEqual(rows.nth(0).get_by_test_id("composer-instructions-title").inner_text().strip(), "Rule One")

    def test_add_context_opens_picker_directly_when_no_favorites_exist(self):
        name = self.workspace("echo-agent")
        favs = self.app.get("/knowledge?favorite=true&archive=active&limit=50")["items"]
        for item in favs:
            self.app.patch(f"/knowledge/{item['id']}", {"favorite": False})
        try:
            page = self.open(f"#/w/{name}/chat")
            page.get_by_test_id("composer-add-context").click()
            picker = page.get_by_role("dialog", name="Select instructions")
            picker.wait_for(state="visible")
            page.keyboard.press("Escape")
        finally:
            for item in favs:
                self.app.patch(f"/knowledge/{item['id']}", {"favorite": True})

    def test_sent_message_contexts_render_integrated_two_tier_card(self):
        name = self.workspace("echo-agent", defaults={"job_agent": "echo-agent"})
        k1 = self.app.post(
            "/knowledge",
            {
                "type": "instruction",
                "title": "First Guideline",
                "content": "- Follow rule A\n- Keep it short",
                "favorite": True,
            },
        )
        k2 = self.app.post(
            "/knowledge",
            {"type": "preset", "title": "Second Guideline", "content": "Always include tests.", "favorite": True},
        )
        number = self.app.post(f"/workspaces/{name}/chats", {"agent_tool_name": "echo-agent"})["number"]
        page = self.open(f"#/w/{name}/chat/{number}")

        # Attach two instructions and send a short message ("OK") in an existing chat.
        for title in ("First Guideline", "Second Guideline"):
            page.get_by_test_id("composer-add-context").click()
            page.get_by_role("menu").get_by_role("menuitem", name=title).click()
        page.get_by_label("Message to the agent").fill("OK")
        page.get_by_role("button", name="Send (Ctrl+Enter)").click()

        # Immediately (without reload), the user message is rendered as a 2-tier card with both contexts integrated.
        chat = ChatScreen(page)
        user_card = chat.user_wraps.get_by_test_id("chat-message").filter(has=page.get_by_test_id("msg-contexts")).first
        user_card.wait_for(state="visible")
        self.assertEqual(chat.user_wraps.count(), 1)
        rows = user_card.get_by_test_id("msg-context-row")
        self.assertEqual(rows.count(), 2)
        self.assertEqual(
            [rows.nth(i).get_by_test_id("msg-context-title").inner_text().strip() for i in range(2)],
            ["First Guideline", "Second Guideline"],
        )
        self.assertEqual(user_card.get_by_test_id("message-body").inner_text().strip(), "OK")

        # Context rows use the unified knowledge (book) icon and have no copy button inside the row,
        # while the user message copy button in .msg-actions below the card remains intact.
        first_row = rows.nth(0)
        self.assertEqual(first_row.get_by_test_id("context-kind").get_attribute("data-kind"), "knowledge")
        self.assertEqual(first_row.get_by_role("button", name="Copy instruction").count(), 0)
        user_wrap = chat.user_wraps.first
        self.assertEqual(
            user_wrap.get_by_test_id("message-actions").get_by_role("button", name="Copy", exact=True).count(), 1
        )

        # Expanding opens the white preview card and widens the short-text card (.has-open-context).
        collapsed_w = user_card.bounding_box()["width"]
        first_row.get_by_test_id("context-trigger").click()
        self.assertEqual(first_row.get_by_test_id("context-trigger").get_attribute("aria-expanded"), "true")
        first_row.get_by_test_id("context-preview-card").get_by_text("Follow rule A").wait_for(state="visible")
        self.assertIn("context-list--flat", user_card.get_by_test_id("msg-contexts").get_attribute("class") or "")
        self.assertIn("has-open-context", user_card.get_attribute("class") or "")
        expanded_w = user_card.bounding_box()["width"]
        self.assertGreater(expanded_w, collapsed_w)

        # Reloading renders the exact same integrated 2-tier card from persisted messages.
        page.reload()
        reloaded_card = (
            chat.user_wraps.get_by_test_id("chat-message").filter(has=page.get_by_test_id("msg-contexts")).first
        )
        reloaded_card.wait_for(state="visible")
        self.assertEqual(chat.user_wraps.count(), 1)
        self.assertEqual(reloaded_card.get_by_test_id("msg-context-row").count(), 2)
        self.assertEqual(reloaded_card.get_by_test_id("message-body").inner_text().strip(), "OK")
        # Cleanup created knowledge items
        self.app.delete(f"/knowledge/{k1['id']}")
        self.app.delete(f"/knowledge/{k2['id']}")

    def test_instruction_picker_multi_select_order_limit_and_keyboard(self):
        name = self.workspace("echo-agent")
        tag = f"Ord{uuid.uuid4().hex[:6]}"
        self.app.post("/knowledge", {"type": "instruction", "title": f"{tag} Alpha", "content": "Alpha body"})
        self.app.post("/knowledge", {"type": "preset", "title": f"{tag} Beta", "content": "Beta body"})
        self.app.post("/knowledge", {"type": "instruction", "title": f"{tag} Gamma", "content": "Gamma body"})
        self.app.post("/knowledge", {"type": "preset", "title": f"{tag} Delta", "content": "Delta body"})

        page = self.open(f"#/w/{name}/chat")
        inst_bar = page.get_by_test_id("composer-instructions")
        # Clear the initial "Chat" preset instruction row so this test exercises picking from 0 / 3 up to 3 / 3.
        inst_bar.get_by_test_id("composer-instructions-row").nth(0).get_by_test_id("context-trigger").click()
        inst_bar.get_by_role("button", name="Remove Instruction").click()
        self.assertEqual(inst_bar.get_by_test_id("composer-instructions-row").count(), 0)
        add_btn = inst_bar.get_by_test_id("composer-add-context")

        def open_picker():
            add_btn.click()
            menu = page.get_by_role("menu")
            dlg = page.get_by_role("dialog", name="Select instructions")
            menu.or_(dlg).wait_for(state="visible")
            if menu.is_visible():
                menu.get_by_role("menuitem", name="Search instructions…").click()
                dlg.wait_for(state="visible")
            return dlg

        # 1. Select across type filters in custom order: Beta (Preset) first, then Alpha (Instruction)
        picker = open_picker()
        search = picker.get_by_label("Search title and content")
        search.fill(tag)
        search.press("Enter")
        options = picker.get_by_role("option")
        self.app.wait_until(lambda: options.count() == 4, "all four tagged items loaded")

        type_group = picker.get_by_role("group", name="Filter by type")
        type_group.get_by_text("Preset").click()
        self.app.wait_until(lambda: options.count() == 2, "preset items loaded")
        options.filter(has_text=f"{tag} Beta").click()
        self.assertEqual(picker.get_by_test_id("kpick-count").inner_text().strip(), "1 / 3")
        self.assertEqual(picker.get_by_test_id("kpick-add").inner_text().strip(), "Add")
        self.assertFalse(picker.get_by_test_id("kpick-add").is_disabled())

        # Switch filter from Preset to Instruction: selection persists and next pick gets badge "2"
        type_group.get_by_text("Preset").click()
        type_group.get_by_text("Instruction").click()
        self.app.wait_until(lambda: options.count() == 2, "instruction items loaded")
        alpha_opt = options.filter(has_text=f"{tag} Alpha")
        alpha_opt.click()
        self.assertEqual(alpha_opt.get_by_test_id("kpick-order").inner_text().strip(), "2")
        self.assertEqual(picker.get_by_test_id("kpick-count").inner_text().strip(), "2 / 3")
        self.assertEqual(picker.get_by_test_id("kpick-add").inner_text().strip(), "Add")

        picker.get_by_test_id("kpick-add").click()
        picker.wait_for(state="hidden")

        # Verify exact selection order preserved: Beta first, then Alpha
        titles = inst_bar.get_by_test_id("composer-instructions-title")
        self.assertEqual(titles.count(), 2)
        self.assertEqual(
            [titles.nth(i).inner_text().strip() for i in range(2)],
            [f"{tag} Beta", f"{tag} Alpha"],
        )

        # 2. Re-open: Beta & Alpha are marked Added and disabled; keyboard selects Gamma and Ctrl+Enter submits
        picker = open_picker()
        search = picker.get_by_label("Search title and content")
        search.fill(tag)
        search.press("Enter")
        options = picker.get_by_role("option")
        self.app.wait_until(lambda: options.count() == 4, "all four items shown")
        self.assertTrue(options.filter(has_text=f"{tag} Beta").is_disabled())
        self.assertEqual(options.filter(has_text=f"{tag} Beta").get_by_test_id("kpick-added").count(), 1)
        self.assertTrue(options.filter(has_text=f"{tag} Alpha").is_disabled())
        self.assertEqual(options.filter(has_text=f"{tag} Alpha").get_by_test_id("kpick-added").count(), 1)
        self.assertEqual(picker.get_by_test_id("kpick-count").inner_text().strip(), "2 / 3")

        # Selecting Gamma reaches 3 / 3 and disables Delta
        gamma_opt = options.filter(has_text=f"{tag} Gamma")
        delta_opt = options.filter(has_text=f"{tag} Delta")
        gamma_opt.click()
        self.assertEqual(picker.get_by_test_id("kpick-count").inner_text().strip(), "3 / 3")
        self.assertTrue(delta_opt.is_disabled())

        # Deselect Gamma -> Delta re-enables; use keyboard Enter + Ctrl+Enter to pick Delta
        gamma_opt.click()
        self.assertFalse(delta_opt.is_disabled())
        search.fill(f"{tag} Delta")
        search.press("Enter")
        self.app.wait_until(lambda: options.count() == 1, "filtered to Delta")
        search.press("Enter")  # toggles active first row (Delta)
        self.assertEqual(picker.get_by_test_id("kpick-add").inner_text().strip(), "Add")
        self.assertFalse(picker.get_by_test_id("kpick-add").is_disabled())
        search.press("Control+Enter")
        picker.wait_for(state="hidden")

        self.assertEqual(titles.count(), 3)
        self.assertEqual(
            [titles.nth(i).inner_text().strip() for i in range(3)],
            [f"{tag} Beta", f"{tag} Alpha", f"{tag} Delta"],
        )
