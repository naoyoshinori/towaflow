"""ACP Chat lifecycle scenarios: titles, session reuse/load, background followups, tools, and MCP."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.e2e.harness import alive
from tests.scenarios.backend._acp_helpers import AcpChatCase, read_calls, temporary_file, tool_of
from tests.support.agents import add_acp_agent

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_agent_acl]


class AcpChatLifecycleTests(AcpChatCase):
    def test_the_title_the_agent_gives_the_session_names_a_chat_still_called_by_its_number(self):
        workspace, chat = self.titled_chat(
            {"steps": [{"title": "  Email reminders for the habit tracker \n second line"}, {"text": "ok"}]}
        )

        self.app.wait_until(lambda: self.title_of(workspace, chat) != f"CHAT#{chat['number']}", "the title")
        self.assertEqual(self.title_of(workspace, chat), "Email reminders for the habit tracker")
        self.assertReply(self.say(workspace, chat["number"], "again"), 202)  # nothing is left to wait for

    def test_a_title_the_person_gave_or_changed_is_kept(self):
        workspace, given = self.titled_chat({"steps": [{"title": "From the Agent"}, {"text": "ok"}]}, title="Mine")
        agent = add_acp_agent(
            self.app,
            self.unique("acp-title"),
            {"session_id": "acp_ses_title2", "steps": [{"sleep": 1}, {"title": "X"}]},
        )
        self.assertEqual(self.title_of(workspace, given), "Mine")
        renamed = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})
        self.app.patch(f"/workspaces/{workspace}/chats/{renamed['number']}", {"title": "Renamed"})
        self.say(workspace, renamed["number"], "hello")
        self.wait_messages(workspace, renamed["number"], 2)

        self.assertEqual(self.title_of(workspace, renamed), "Renamed")

    def test_a_blank_null_or_odd_title_is_ignored_or_cleaned_and_a_secret_is_masked(self):
        for sent in (None, "", "   \n  ", 42):
            with self.subTest(sent=sent):
                workspace, chat = self.titled_chat({"steps": [{"title": sent}, {"text": "ok"}]})
                self.assertEqual(self.title_of(workspace, chat), f"CHAT#{chat['number']}")
        workspace, chat = self.titled_chat(
            {"steps": [{"title": "\x07Fix\tBearer abcdef1234567890 login"}, {"text": "ok"}]}
        )
        self.app.wait_until(lambda: self.title_of(workspace, chat) != f"CHAT#{chat['number']}", "the title")
        title = self.title_of(workspace, chat)
        self.assertNotIn("abcdef1234567890", title)
        self.assertNotIn("\x07", title)
        self.assertTrue(title.startswith("Fix"))

    def test_a_long_title_is_cut_to_200_characters(self):
        workspace, chat = self.titled_chat({"steps": [{"title": "T" * 500}, {"text": "ok"}]})

        self.app.wait_until(lambda: self.title_of(workspace, chat) != f"CHAT#{chat['number']}", "the title")
        self.assertEqual(self.title_of(workspace, chat), "T" * 200)

    def test_a_chat_makes_a_session_and_resumes_it_on_the_next_turn(self):
        calls, record = temporary_file(self, "acp-resume"), temporary_file(self, "acp-record")
        agent = add_acp_agent(
            self.app,
            self.unique("acp-resume"),
            {
                "session_id": "acp_ses_chat_1",
                "turn_steps": [
                    [{"thought": "hidden"}, {"text": "first: {{user}}"}],
                    [{"text": "warm: {{user}}"}],
                ],
                "resume_steps": [{"text": "resumed: {{user}}"}],
            },
            calls_file=calls,
            record_file=record,
        )
        workspace, folder = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.say(workspace, chat, "one")
        first = self.wait_messages(workspace, chat, 2)
        self.assertEqual(first[1]["content"], "first: one")  # the thought is not part of the answer
        stored = self.app.get(f"/workspaces/{workspace}/chats/{chat}")
        self.assertEqual(stored["agent_session_id"], "acp_ses_chat_1")
        info = json.loads(record.read_text(encoding="utf-8"))
        self.assertFalse(info["has_launch_token"])  # the Agent never receives the Daemon's start-up token
        self.assertEqual(Path(info["cwd"]).resolve(), folder.resolve())

        # Second turn reuses the resident ACP process directly (no second initialize / session/resume).
        self.say(workspace, chat, "two")
        second = self.wait_messages(workspace, chat, 4)
        self.assertEqual(second[3]["content"], "warm: two")
        self.assertEqual(
            read_calls(calls),
            ["initialize", "session/new", "session/prompt", "session/prompt"],
        )

        # After cancelling/stopping the resident session, the next turn starts a fresh process via session/resume.
        self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/chats/{chat}/cancel"), 202)
        self.say(workspace, chat, "three")
        third = self.wait_messages(workspace, chat, 6)
        self.assertEqual(third[5]["content"], "resumed: three")
        self.assertEqual(
            read_calls(calls),
            [
                "initialize",
                "session/new",
                "session/prompt",
                "session/prompt",
                "initialize",
                "session/resume",
                "session/prompt",
            ],
        )

    def test_a_chat_loads_the_session_when_resume_is_not_offered_and_hides_the_replayed_history(self):
        calls = temporary_file(self, "acp-load")
        agent = add_acp_agent(
            self.app,
            self.unique("acp-load"),
            {
                "session_id": "acp_ses_load_1",
                "capabilities": {"loadSession": True},
                "replay_assistant_texts": ["historical 1", "historical 2"],
                "steps": [{"text": "turn1: {{user}}"}],
                "resume_steps": [{"text": "turn2: {{user}}"}],
            },
            calls_file=calls,
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]
        self.say(workspace, chat, "hello")
        self.wait_messages(workspace, chat, 2)

        # Force session eviction so the next turn exercises the session/load fallback path.
        self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/chats/{chat}/cancel"), 202)
        self.say(workspace, chat, "again")
        messages = self.wait_messages(workspace, chat, 4)

        self.assertEqual(messages[3]["content"], "turn2: again")  # the replayed history is not in the answer
        self.assertEqual(
            read_calls(calls),
            ["initialize", "session/new", "session/prompt", "initialize", "session/load", "session/prompt"],
        )

    def test_a_chat_says_so_when_the_agent_cannot_resume_a_session(self):
        agent = add_acp_agent(
            self.app,
            self.unique("acp-no-resume"),
            {"session_id": "acp_ses_only_1", "capabilities": {"loadSession": False}, "steps": [{"text": "first"}]},
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]
        self.say(workspace, chat, "one")
        self.wait_messages(workspace, chat, 2)

        # Once the resident session is stopped, continuing fails cleanly when neither resume nor load is supported.
        self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/chats/{chat}/cancel"), 202)
        self.say(workspace, chat, "two")
        messages = self.wait_messages(workspace, chat, 4)

        self.assertEqual(messages[3]["role"], "system")
        self.assertIn("does not support resuming", messages[3]["content"])
        self.assertNotIn("signed in", messages[3]["content"])  # the sign-in hint is for sign-in failures only

    def test_background_process_survives_end_turn_and_is_stopped_by_chat_cancel(self):
        agent = add_acp_agent(
            self.app,
            self.unique("acp-bg"),
            {
                "session_id": "acp_ses_bg_1",
                "turn_steps": [
                    [{"spawn_bg": {"seconds": 60, "detached": True}}, {"text": "started bg"}],
                ],
            },
        )
        workspace, folder = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.say(workspace, chat, "start tests")
        self.app.wait_until(
            lambda: (
                (folder / "bg_pid.json").exists()
                and self.app.get(f"/workspaces/{workspace}/chats/{chat}")["runtime"]["phase"] == "waiting_background"
            ),
            "chat to enter waiting_background with detached child running",
        )
        pids = json.loads((folder / "bg_pid.json").read_text(encoding="utf-8"))
        self.assertTrue(alive(pids["agent_pid"]))
        self.assertTrue(alive(pids["bg_pid"]))
        chat_state = self.app.get(f"/workspaces/{workspace}/chats/{chat}")
        self.assertEqual(chat_state["runtime"]["state"], "running")
        self.assertEqual(chat_state["runtime"]["phase"], "waiting_background")
        self.assertTrue(chat_state["runtime"]["has_background_activity"])
        # The interim assistant reply is already persisted before the background process finishes.
        waiting_msgs = self.app.get(f"/workspaces/{workspace}/chats/{chat}/messages")["items"]
        self.assertEqual(
            [(m["role"], m["kind"], m["content"]) for m in waiting_msgs],
            [("user", "text", "start tests"), ("assistant", "text", "started bg")],
        )

        # Explicit cancel stops the waiting turn, the resident session, and the detached background child.
        self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/chats/{chat}/cancel"), 202)
        self.app.wait_until(
            lambda: not alive(pids["agent_pid"]) and not alive(pids["bg_pid"]),
            "the resident ACP process and background child to stop",
        )
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{workspace}/chats/{chat}")["runtime"]["state"] == "idle",
            "chat to return to idle after cancel",
        )
        idle_state = self.app.get(f"/workspaces/{workspace}/chats/{chat}")["runtime"]
        self.assertEqual(idle_state["state"], "idle")
        self.assertIsNone(idle_state["phase"])
        self.assertFalse(idle_state["has_background_activity"])
        # Cancelling must not duplicate the already-persisted interim assistant reply.
        after_cancel = self.app.get(f"/workspaces/{workspace}/chats/{chat}/messages")["items"]
        self.assertEqual([m["content"] for m in after_cancel if m["role"] == "assistant"], ["started bg"])

    def test_disable_towaflow_mcp_and_unmodified_prompt(self):
        calls = temporary_file(self, "acp-thin-calls")
        agent = add_acp_agent(
            self.app,
            self.unique("acp-thin"),
            {"session_id": "acp_ses_thin", "steps": [{"text": "raw ack"}]},
            calls_file=calls,
        )
        created = self.app.get(f"/agent-tools/{agent}")
        updated = self.app.patch(
            f"/agent-tools/{agent}",
            {
                "display_name": created["display_name"],
                "type": "acp",
                "config": {
                    **created["config"],
                    "disable_towaflow_mcp": True,
                },
            },
        )
        self.assertTrue(updated["config"]["disable_towaflow_mcp"])

        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]
        self.say(workspace, chat, "hello raw")
        messages = self.wait_messages(workspace, chat, 2)
        self.assertEqual(messages[1]["content"], "raw ack")

        sent = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines() if line.strip()]
        session_new = next(call for call in sent if call["method"] == "session/new")
        self.assertEqual(session_new["params"].get("mcpServers"), [])
        prompt = next(call for call in sent if call["method"] == "session/prompt")["params"]["prompt"]
        self.assertEqual("".join(block.get("text", "") for block in prompt), "hello raw")

    def test_chat_waits_for_background_and_sends_transparent_auto_followup(self):
        calls = temporary_file(self, "acp-chat-auto-followup")
        agent = add_acp_agent(
            self.app,
            self.unique("acp-chat-auto"),
            {
                "session_id": "acp_ses_chat_auto",
                "turn_steps": [
                    [{"spawn_bg": {"seconds": 0.8}}, {"text": "running fast tests"}],
                    [{"text": "all tests passed"}],
                    [{"text": "human follow-up reply"}],
                ],
            },
            calls_file=calls,
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        # 1. Background command finishes; TowaFlow persists a transparent auto_followup message and sends follow-up.
        self.say(workspace, chat, "run fast")
        m1 = self.wait_messages(workspace, chat, 4)
        self.assertEqual(
            [(m["role"], m["kind"], m["content"]) for m in m1],
            [
                ("user", "text", "run fast"),
                ("assistant", "text", "running fast tests"),
                ("user", "auto_followup", "Background process finished. Check the output/results and continue."),
                ("assistant", "text", "all tests passed"),
            ],
        )
        self.assertEqual(
            m1[2]["payload"],
            {"reason": "background_finished", "attempt": 1, "max_attempts": 5},
        )
        self.assertEqual(read_calls(calls), ["initialize", "session/new", "session/prompt", "session/prompt"])

        # 2. A subsequent human message continues on the same resident session.
        self.say(workspace, chat, "check result")
        m2 = self.wait_messages(workspace, chat, 6)
        self.assertEqual(m2[5]["content"], "human follow-up reply")
        self.assertEqual(
            read_calls(calls),
            ["initialize", "session/new", "session/prompt", "session/prompt", "session/prompt"],
        )

    def test_fast_exiting_child_settles_without_spurious_followup(self):
        calls = temporary_file(self, "acp-chat-fast-settle")
        agent = add_acp_agent(
            self.app,
            self.unique("acp-chat-settle"),
            {
                "session_id": "acp_ses_chat_settle",
                "turn_steps": [
                    [{"spawn_bg": {"seconds": 0.1}}, {"text": "finished inline"}],
                    [{"text": "should not be reached"}],
                ],
            },
            calls_file=calls,
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.say(workspace, chat, "quick command")
        messages = self.wait_messages(workspace, chat, 2)
        self.app.wait_until(
            lambda: self.app.get(f"/workspaces/{workspace}/chats/{chat}")["runtime"]["state"] == "idle",
            "chat to become idle without follow-up",
        )
        self.assertEqual(
            [(m["role"], m["kind"], m["content"]) for m in messages],
            [
                ("user", "text", "quick command"),
                ("assistant", "text", "finished inline"),
            ],
        )
        self.assertEqual(read_calls(calls), ["initialize", "session/new", "session/prompt"])

    def test_tools_interleaved_between_assistant_messages_stay_in_chronological_order(self):
        agent = add_acp_agent(
            self.app,
            self.unique("acp-interleaved"),
            {
                "session_id": "acp_ses_interleaved",
                "steps": [
                    {"tool": {"id": "t1", "name": "write_file", "title": "hello.py", "status": "completed"}},
                    {"text": "Created hello.py, waiting for completion."},
                    {"tool": {"id": "t2", "name": "run_command", "title": "python3 hello.py", "status": "completed"}},
                    {"text": "Script execution finished."},
                ],
            },
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.say(workspace, chat, "create and run")
        self.wait_messages(workspace, chat, 3)
        messages = self.app.get(f"/workspaces/{workspace}/chats/{chat}/messages")["items"]
        self.assertEqual(
            [(m["role"], m["kind"]) for m in messages],
            [
                ("user", "text"),
                ("tool", "tool_call"),
                ("assistant", "text"),
                ("tool", "tool_call"),
                ("assistant", "text"),
            ],
        )
        self.assertEqual(messages[2]["content"], "Created hello.py, waiting for completion.")
        self.assertEqual(messages[4]["content"], "Script execution finished.")
        self.assertGreater(messages[3]["created_at"], messages[2]["created_at"])
        turn_ids = {m["turn_id"] for m in messages}
        self.assertEqual(len(turn_ids), 1)
        self.assertIsNotNone(next(iter(turn_ids)))

    def test_tool_completing_after_interim_text_sorts_by_completion_time(self):
        agent = add_acp_agent(
            self.app,
            self.unique("acp-tool-complete-order"),
            {
                "session_id": "acp_ses_tool_complete_order",
                "steps": [
                    {"tool": {"id": "t1", "name": "write_file", "title": "hello.py", "status": "completed"}},
                    {"tool": {"id": "t2", "name": "run_command", "title": "python3 hello.py", "status": "in_progress"}},
                    {"text": "Started hello.py, waiting for sleep to finish."},
                    {"tool": {"id": "t2", "name": "run_command", "title": "python3 hello.py", "status": "completed"}},
                    {"text": "Script execution finished."},
                ],
            },
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.say(workspace, chat, "run background script")
        self.wait_messages(workspace, chat, 3)
        messages = self.app.get(f"/workspaces/{workspace}/chats/{chat}/messages")["items"]
        self.assertEqual(
            [(m["role"], m["kind"]) for m in messages],
            [
                ("user", "text"),
                ("tool", "tool_call"),
                ("assistant", "text"),
                ("tool", "tool_call"),
                ("assistant", "text"),
            ],
        )
        self.assertEqual(messages[2]["content"], "Started hello.py, waiting for sleep to finish.")
        self.assertEqual(messages[4]["content"], "Script execution finished.")
        self.assertGreater(messages[3]["created_at"], messages[2]["created_at"])

    def test_session_mcp_credential_works_across_turns_and_refuses_idle_calls(self):
        calls = temporary_file(self, "acp-mcp-multi")
        agent = add_acp_agent(
            self.app,
            self.unique("acp-mcp-multi"),
            {
                "session_id": "acp_ses_mcp_multi",
                "turn_steps": [
                    [{"call_mcp_tasks": True}],
                    [{"call_mcp_tasks": True}],
                ],
            },
            calls_file=calls,
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.say(workspace, chat, "turn 1")
        m1 = self.wait_messages(workspace, chat, 2)
        self.assertEqual(m1[1]["content"], "[mcp_tasks:200]")

        # Extract the session-scoped MCP credential from session/new and verify idle calls are rejected with 401.
        created = next(
            json.loads(line)["params"]
            for line in calls.read_text(encoding="utf-8").splitlines()
            if json.loads(line)["method"] == "session/new"
        )
        env = {item["name"]: item["value"] for item in created["mcpServers"][0]["env"]}
        idle_reply = self.app.call("GET", "/agent-turn/tasks", token=env["TOWAFLOW_TURN_TOKEN"])
        self.assertEqual(idle_reply.status, 401)

        # Second turn on the same resident session rebinds the same credential so MCP calls succeed again.
        self.say(workspace, chat, "turn 2")
        m2 = self.wait_messages(workspace, chat, 4)
        self.assertEqual(m2[3]["content"], "[mcp_tasks:200]")
        self.assertEqual(read_calls(calls), ["initialize", "session/new", "session/prompt", "session/prompt"])

    def test_cancelling_a_running_chat_turn_keeps_partial_output_and_closes_requests(self):
        agent = add_acp_agent(
            self.app,
            self.unique("acp-chat-cancel"),
            {
                "session_id": "acp_ses_cancel_1",
                "steps": [{"text": "partial reply"}, {"permission": {"id": "1"}}, {"text": "never"}],
                "resume_steps": [{"text": "recovered"}],
            },
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.say(workspace, chat, "do work")
        self.open_request(workspace, chat)

        self.assertReply(self.app.call("POST", f"/workspaces/{workspace}/chats/{chat}/cancel"), 202)
        messages = self.wait_messages(workspace, chat, 3)

        self.assertEqual([m["role"] for m in messages], ["user", "assistant", "system"])
        self.assertEqual(messages[1]["content"], "partial reply")
        self.assertEqual(messages[2]["content"], "Agent stopped.")
        self.assertEqual(messages[2]["payload"], {"reason": "cancelled"})
        requests = self.app.get(f"/workspaces/{workspace}/chats/{chat}/requests")["items"]
        self.assertEqual([r["state"] for r in requests], ["cancelled"])

        # Follow-up message resumes seamlessly via session/resume.
        self.assertReply(self.say(workspace, chat, "continue"), 202)
        after = self.wait_messages(workspace, chat, 5)
        self.assertEqual(after[-1]["content"], "recovered")

    def test_archiving_or_deleting_a_chat_stops_its_resident_session_and_background_process(self):
        agent = add_acp_agent(
            self.app,
            self.unique("acp-cleanup"),
            {"session_id": "acp_ses_clean", "steps": [{"spawn_bg": {"seconds": 60}}, {"text": "running"}]},
        )
        workspace, folder = self.bare_workspace(agent)

        chat1 = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]
        self.say(workspace, chat1, "go")
        self.app.wait_until(lambda: (folder / "bg_pid.json").exists(), "chat1 bg process to start")
        pids1 = json.loads((folder / "bg_pid.json").read_text(encoding="utf-8"))
        self.assertTrue(alive(pids1["bg_pid"]))

        self.app.patch(f"/workspaces/{workspace}/chats/{chat1}", {"archived": True})
        self.app.wait_until(
            lambda: not alive(pids1["agent_pid"]) and not alive(pids1["bg_pid"]),
            "archiving chat to stop resident session",
        )

        (folder / "bg_pid.json").unlink(missing_ok=True)
        chat2 = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]
        self.say(workspace, chat2, "go")
        self.app.wait_until(lambda: (folder / "bg_pid.json").exists(), "chat2 bg process to start")
        pids2 = json.loads((folder / "bg_pid.json").read_text(encoding="utf-8"))
        self.assertTrue(alive(pids2["bg_pid"]))

        self.app.call("DELETE", f"/workspaces/{workspace}/chats/{chat2}")
        self.app.wait_until(
            lambda: not alive(pids2["agent_pid"]) and not alive(pids2["bg_pid"]),
            "deleting chat to stop resident session",
        )

    def test_a_chat_tells_how_to_sign_in_when_the_agent_says_it_is_not_signed_in(self):
        agent = add_acp_agent(
            self.app,
            self.unique("acp-auth"),
            {
                "auth_error": True,
                "authMethods": [{"id": "oauth", "name": "Log in with Google"}, {"id": "key", "name": "API key"}],
            },
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.say(workspace, chat, "hello")
        messages = self.wait_messages(workspace, chat, 2)

        self.assertEqual(messages[1]["role"], "system")
        self.assertIn("authentication required", messages[1]["content"])  # what the Agent said stays
        self.assertIn("not signed in", messages[1]["content"])
        self.assertIn("Log in with Google; API key", messages[1]["content"])

    def test_the_tool_calls_of_a_turn_are_kept_with_their_final_status(self):
        agent = add_acp_agent(
            self.app,
            self.unique("acp-activity"),
            {
                "session_id": "acp_activity_1",
                "steps": [
                    {"tool": {"id": "c1", "name": "read_file", "title": "a.txt", "status": "in_progress"}},
                    {
                        "tool": {
                            "id": "c1",
                            "update": "tool_call_update",
                            "name": "read_file",
                            "title": "a.txt",
                            "status": "completed",
                        }
                    },
                    {"tool": {"id": "c2", "name": "run_command", "title": "ls", "status": "in_progress"}},
                    {"text": "done"},
                ],
            },
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.say(workspace, chat, "hi")
        self.wait_messages(workspace, chat, 2)

        found = self.app.get(f"/workspaces/{workspace}/chats/{chat}/messages")["items"]
        calls = [m for m in found if m["kind"] == "tool_call"]
        self.assertTrue(all(c["content"] == "" for c in calls))
        self.assertEqual(
            [(c["tool"], c["title"], c["status"]) for c in map(tool_of, calls)],
            [
                ("read_file", "a.txt", "completed"),
                ("run_command", "ls", "ended"),  # a call the Agent never finished ends with the turn
            ],
        )
        self.assertEqual([m["role"] for m in found], ["user", "tool", "tool", "assistant"])  # calls before the answer
        # saved before the answer, so that a call that started in the same second as the answer still reads first
        self.assertLess(max(c["id"] for c in calls), found[-1]["id"])
        self.assertEqual(self.app.get(f"/workspaces/{workspace}/chats/{chat}/messages?role=tool")["items"], calls)
        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/chats/{chat}/messages?role=bogus"), 400)
        self.assertReply(self.app.call("GET", f"/workspaces/{workspace}/chats/{chat}/activity"), 404)

    def test_the_agent_is_given_the_towaflow_mcp_server(self):
        calls = temporary_file(self, "acp-mcp")
        agent = add_acp_agent(
            self.app,
            self.unique("acp-mcp"),
            {"session_id": "acp_ses_mcp_1", "steps": [{"text": "ok"}]},
            calls_file=calls,
        )
        workspace, _ = self.bare_workspace(agent)
        chat = self.app.post(f"/workspaces/{workspace}/chats", {"agent_tool_name": agent})["number"]

        self.say(workspace, chat, "go")
        self.wait_messages(workspace, chat, 2)

        created = next(
            json.loads(line)["params"]
            for line in calls.read_text(encoding="utf-8").splitlines()
            if json.loads(line)["method"] == "session/new"
        )
        (server,) = created["mcpServers"]
        self.assertEqual(server["name"], "towaflow")
        self.assertEqual(server["args"], ["-m", "towaflow", "mcp"])
        env = {item["name"]: item["value"] for item in server["env"]}
        self.assertTrue(env["TOWAFLOW_TURN_TOKEN"])  # the credential travels in the entry, for this turn only
        self.assertTrue(env["TOWAFLOW_TURN_URL"].startswith("http"))
