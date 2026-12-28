"""Unit and fake-process tests for ACP client framing and event/request mapping (Phase 1)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import pytest

from towaflow.agents.acp.client import AcpClient, AcpProtocolError, AcpStartError
from towaflow.agents.acp.mapper import AcpTurnState, permission_payload
from towaflow.execution.process_runner import EnvPolicy

pytestmark = pytest.mark.domain_agent_acl

FAKE_ACP = Path(__file__).resolve().parents[1] / "support" / "fake_acp.py"


class MapperTests(unittest.TestCase):
    def test_text_chunks_accumulate_and_user_or_thought_chunks_are_ignored(self):
        state = AcpTurnState("ses_1")
        events = []
        for update in (
            {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "echoed prompt"}},
            {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "internal thought"}},
            {"sessionUpdate": "available_commands_update", "availableCommands": []},
            {"sessionUpdate": "session_info_update", "title": "Title"},
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "Hello "}},
            {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "world"}},
        ):
            events.extend(
                state.feed_notification(
                    {"method": "session/update", "params": {"sessionId": "ses_1", "update": update}}
                )
            )

        self.assertEqual(state.text, "Hello world")
        self.assertEqual(
            [(e.type, e.data["text"]) for e in events], [("agent.text.delta", "Hello "), ("agent.text.delta", "world")]
        )

    def feed(self, state, *updates):
        for update in updates:
            state.feed_notification({"method": "session/update", "params": {"sessionId": "ses_1", "update": update}})

    @staticmethod
    def text(chunk):
        return {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": chunk}}

    def test_a_notice_is_the_trailing_one_only_while_nothing_came_after_it(self):
        state = AcpTurnState("ses_1")
        self.feed(state, self.text("Working."), self.text("\u26a0 Individual quota reached. Upgrade."))
        self.assertEqual(state.trailing_notice(), "\u26a0 Individual quota reached. Upgrade.")

        self.feed(state, self.text("Back again."))  # text after it: the Agent went on
        self.assertIsNone(state.trailing_notice())

        self.feed(
            state,
            self.text("\u26a0 API error"),
            {"sessionUpdate": "tool_call", "toolCallId": "c1", "status": "pending"},
        )
        self.assertIsNone(state.trailing_notice())  # a tool call after it

    def test_the_words_of_a_notice_inside_an_answer_are_not_a_trailing_notice(self):
        state = AcpTurnState("ses_1")
        self.feed(state, self.text("The log says Individual quota reached.\n\nThat is why."), self.text("  \n"))
        self.assertIsNone(state.trailing_notice())

    def test_a_long_notice_is_cut_for_a_reason(self):
        state = AcpTurnState("ses_1")
        self.feed(state, self.text("\u26a0 " + "x" * 2000))
        self.assertEqual(len(state.trailing_notice()), 500)

    def test_replay_mode_ignores_historical_updates(self):
        state = AcpTurnState("ses_1")
        state.replay_mode = True
        events = state.feed_notification(
            {
                "method": "session/update",
                "params": {
                    "sessionId": "ses_1",
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "old"}},
                },
            }
        )
        self.assertEqual(events, [])
        self.assertEqual(state.text, "")

        state.replay_mode = False
        events = state.feed_notification(
            {
                "method": "session/update",
                "params": {
                    "sessionId": "ses_1",
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "new"}},
                },
            }
        )
        self.assertEqual([e.data["text"] for e in events], ["new"])

    def test_retention_limit_truncates_safely_at_utf8_boundary(self):
        state = AcpTurnState("ses_1", max_retained_bytes=7)
        events = state.feed_notification(
            {
                "method": "session/update",
                "params": {
                    "sessionId": "ses_1",
                    "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "あいう"}},
                },
            }
        )
        self.assertTrue(state.truncated)
        self.assertEqual(state.text, "あい")  # 6 bytes retained cleanly; 3rd char doesn't fit
        self.assertEqual(events[0].data["text"], "あいう")  # live stream still receives whole text

    def test_tool_calls_normalize_and_deduplicate_by_status(self):
        state = AcpTurnState("ses_1")
        updates = [
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "c1",
                "name": "read_file",
                "status": "in_progress",
                "title": "f",
            },
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "name": "read_file",
                "status": "in_progress",
                "title": "f",
            },
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "name": "read_file",
                "status": "completed",
                "title": "f",
            },
        ]
        emitted = [
            e
            for u in updates
            for e in state.feed_notification(
                {"method": "session/update", "params": {"sessionId": "ses_1", "update": u}}
            )
        ]
        self.assertEqual(
            [(e.type, e.data["tool"], e.data["status"]) for e in emitted],
            [("agent.tool.started", "read_file", "in_progress"), ("agent.tool.completed", "read_file", "completed")],
        )

    def test_a_call_keeps_the_request_and_the_result_it_was_given_across_its_updates(self):
        state = AcpTurnState("ses_1")
        updates = [
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "c1",
                "kind": "execute",
                "status": "pending",
                "title": "npm test",
            },
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "in_progress",
                "rawInput": {"command": "npm test"},
            },
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "in_progress",
                "content": [{"type": "content", "content": {"type": "text", "text": "12 passed"}}],
            },
            {"sessionUpdate": "tool_call_update", "toolCallId": "c1", "status": "completed"},
        ]
        emitted = [
            e
            for u in updates
            for e in state.feed_notification(
                {"method": "session/update", "params": {"sessionId": "ses_1", "update": u}}
            )
        ]
        self.assertEqual(emitted[-1].type, "agent.tool.completed")
        self.assertEqual(emitted[-1].data["input"], '{\n  "command": "npm test"\n}')
        self.assertEqual(emitted[-1].data["output"], "12 passed")

    def test_late_raw_input_with_same_status_emits_updated_and_preserves_tool_metadata(self):
        state = AcpTurnState("ses_1")
        updates = [
            {
                "sessionUpdate": "tool_call",
                "toolCallId": "c1",
                "name": "run_command",
                "status": "in_progress",
                "title": "pytest",
            },
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "in_progress",
                "rawInput": {"command": "pytest -q"},
            },
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "in_progress",
                "rawInput": {"command": "pytest -q"},
            },
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
            },
            {
                "sessionUpdate": "tool_call_update",
                "toolCallId": "c1",
                "status": "completed",
                "rawInput": {"command": "pytest -q --late"},
            },
        ]
        emitted = [
            e
            for u in updates
            for e in state.feed_notification(
                {"method": "session/update", "params": {"sessionId": "ses_1", "update": u}}
            )
        ]
        self.assertEqual(
            [(e.type, e.data["tool"], e.data.get("title"), e.data["status"]) for e in emitted],
            [
                ("agent.tool.started", "run_command", "pytest", "in_progress"),
                ("agent.tool.updated", "run_command", "pytest", "in_progress"),
                ("agent.tool.completed", "run_command", "pytest", "completed"),
            ],
        )
        self.assertNotIn("input", emitted[0].data)
        self.assertEqual(emitted[1].data["input"], '{\n  "command": "pytest -q"\n}')

    def test_permission_payload_maps_options_and_names_the_rule_to_remember(self):
        run = {
            "toolCallId": "c1",
            "name": "run_command",
            "kind": "execute",
            "title": "ls -la",
            "rawInput": {"CommandLine": "ls -la"},
        }
        once = {"optionId": "allow", "name": "Allow", "kind": "allow_once"}
        deny = {"optionId": "deny", "name": "Deny", "kind": "reject_once"}
        payload, wire = permission_payload({"toolCall": run, "options": [once, deny]})
        self.assertTrue(payload["supports_remember"])  # the Agent offers no "always": TowaFlow keeps the rule
        self.assertEqual(
            payload["remember_rule"],
            {"kind": "execute", "tool_name": "run_command", "match_target": "ls -la", "label": "Run command: ls -la"},
        )
        self.assertEqual(wire, {"once": "allow", "reject": "deny"})
        self.assertEqual(payload["permission"], "run_command")
        self.assertEqual(payload["call_id"], "c1")
        self.assertNotIn("tool", payload)
        self.assertNotIn("child_session", payload)
        self.assertNotIn("always", payload)

        # without "allow once" the Agent could not be told yes: nothing to remember
        without_once, _ = permission_payload({"toolCall": run, "options": [deny]})
        self.assertFalse(without_once["supports_remember"])
        self.assertIsNone(without_once["remember_rule"])

        # the Agent's own "always" option is never used
        edit = {"toolCallId": "c2", "kind": "edit", "locations": [{"path": "a.py"}]}
        always = {"optionId": "always_id", "name": "Always", "kind": "allow_always"}
        with tempfile.TemporaryDirectory() as folder:
            inside, wire = permission_payload({"toolCall": edit, "options": [once, always, deny]}, cwd=folder)
            self.assertNotIn("always", wire)
            self.assertTrue(inside["supports_remember"])
            self.assertEqual(inside["patterns"], ["a.py"])
            self.assertEqual(inside["remember_rule"]["match_target"], '["a.py"]')
            git = {"toolCallId": "c3", "kind": "edit", "locations": [{"path": ".git/config"}]}
            protected, _ = permission_payload({"toolCall": git, "options": [once, deny]}, cwd=folder)
            self.assertFalse(protected["supports_remember"])
        no_directory, _ = permission_payload({"toolCall": edit, "options": [once, deny]})
        self.assertFalse(no_directory["supports_remember"])

    def test_external_ids_differ_across_turns_of_same_session(self):
        raw = {
            "id": "1",
            "method": "session/request_permission",
            "params": {"sessionId": "ses_1", "toolCall": {}, "options": []},
        }
        req1 = AcpTurnState("ses_1").feed_request(raw)
        req2 = AcpTurnState("ses_1").feed_request(raw)
        assert req1 and req2
        self.assertNotEqual(req1.external_id, req2.external_id)

    def test_part_id_can_be_isolated_per_subturn(self):
        state = AcpTurnState("ses_1", part_id="acp_text:2")
        events = state.feed_notification(
            {
                "method": "session/update",
                "params": {"sessionId": "ses_1", "update": self.text("final report")},
            }
        )
        self.assertEqual(events[0].data["part_id"], "acp_text:2")

    def test_has_external_children_falls_back_to_ps_on_non_linux_posix(self):
        client = AcpClient([sys.executable], Path("."))
        mcp_proc = mock.Mock(stdout="/usr/bin/python3 -m towaflow mcp\n")
        with (
            mock.patch.object(client, "descendant_pids", return_value={4242}),
            mock.patch("towaflow_runtime.process.sys.platform", "darwin"),
            mock.patch("towaflow_runtime.process.IS_WINDOWS", False),
            mock.patch("towaflow_runtime.process.subprocess.run", return_value=mcp_proc) as run_mock,
        ):
            self.assertFalse(client.has_external_children())
            run_mock.assert_called_once()

        other_proc = mock.Mock(stdout="/bin/sleep 60\n")
        with (
            mock.patch.object(client, "descendant_pids", return_value={4242}),
            mock.patch("towaflow_runtime.process.sys.platform", "darwin"),
            mock.patch("towaflow_runtime.process.IS_WINDOWS", False),
            mock.patch("towaflow_runtime.process.subprocess.run", return_value=other_proc),
        ):
            self.assertTrue(client.has_external_children())


class ClientProcessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cwd = Path(self.tmp.name)

    def start_fake(self, scenario: dict, *, record: Path | None = None) -> AcpClient:
        path = self.cwd / "scenario.json"
        path.write_text(json.dumps(scenario), encoding="utf-8")
        env = {"FAKE_ACP_SCENARIO": str(path)}
        if record is not None:
            env["FAKE_ACP_RECORD"] = str(record)
        client = AcpClient(
            [sys.executable, str(FAKE_ACP)],
            self.cwd,
            env_policy=EnvPolicy(pass_env=("FAKE_ACP_SCENARIO", "FAKE_ACP_RECORD")),
        )
        with mock.patch.dict(os.environ, env):
            client.start()
        self.addCleanup(client.stop)
        return client

    def test_withholds_launch_token_and_runs_in_cwd(self):
        record = self.cwd / "launch.json"
        with mock.patch.dict(os.environ, {"TOWAFLOW_LAUNCH_TOKEN": "secret-token"}):
            client = self.start_fake({}, record=record)
            client.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        info = json.loads(record.read_text(encoding="utf-8"))
        self.assertFalse(info["has_launch_token"])
        self.assertEqual(info["cwd"], str(self.cwd.resolve()))

    def test_unadvertised_request_gets_method_not_found_and_permission_round_trips(self):
        client = self.start_fake(
            {
                "steps": [
                    {"client_request": {"method": "fs/read_text_file", "params": {"path": "x"}}},
                    {"permission": {"id": "p1"}},
                    {"text": "done"},
                ]
            }
        )
        client.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        sid = client.call("session/new", {"cwd": str(self.cwd), "mcpServers": []})["sessionId"]
        state = AcpTurnState(sid)
        req_id = client.send_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "go"}]})
        while True:
            item = client.poll_message(2.0)
            self.assertIsNotNone(item)
            kind, msg = item
            if kind == "eof":
                self.fail("unexpected EOF")
            if "id" in msg and "method" not in msg and msg["id"] == req_id:
                self.assertEqual(msg["result"]["stopReason"], "end_turn")
                break
            if "method" in msg and "id" not in msg:
                state.feed_notification(msg)
            elif "method" in msg and "id" in msg:
                req = state.feed_request(msg)
                if req is None:
                    client.send_error(msg["id"], -32601, "unsupported")
                else:
                    rpc_id, _kind, wire_map = state.pending[req.external_id]
                    client.send_result(rpc_id, {"outcome": {"outcome": "selected", "optionId": wire_map["once"]}})
        self.assertEqual(state.text, "[client_err:-32601][perm:allow]done")

    def test_session_load_replay_is_ignored_and_unknown_resume_fails(self):
        client = self.start_fake({"replay_assistant_texts": ["old reply"], "steps": [{"text": "new reply"}]})
        client.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        state = AcpTurnState("acp_ses_0001")
        state.replay_mode = True
        client.call(
            "session/load",
            {"sessionId": "acp_ses_0001", "cwd": str(self.cwd), "mcpServers": []},
            on_update=state.feed_notification,
        )
        state.replay_mode = False
        self.assertEqual(state.text, "")
        with self.assertRaisesRegex(AcpProtocolError, "unknown session"):
            client.call("session/resume", {"sessionId": "missing", "cwd": str(self.cwd), "mcpServers": []})

    def test_cancel_returns_cancelled_promptly(self):
        client = self.start_fake({"steps": [{"sleep": 30}]})
        client.call("initialize", {"protocolVersion": 1, "clientCapabilities": {}})
        sid = client.call("session/new", {"cwd": str(self.cwd), "mcpServers": []})["sessionId"]
        req_id = client.send_request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "wait"}]})
        threading.Timer(0.2, lambda: client.send_notification("session/cancel", {"sessionId": sid})).start()
        started = time.monotonic()
        while True:
            item = client.poll_message(5.0)
            self.assertIsNotNone(item)
            _, msg = item
            if "id" in msg and "method" not in msg and msg["id"] == req_id:
                self.assertEqual(msg["result"]["stopReason"], "cancelled")
                break
        self.assertLess(time.monotonic() - started, 3.0)

    def test_missing_executable_raises_start_error(self):
        client = AcpClient(["/no/such/acp-binary"], self.cwd)
        with self.assertRaises(AcpStartError):
            client.start()


if __name__ == "__main__":
    unittest.main()


class UnrecordableRequestTests(unittest.TestCase):
    """A request the Daemon cannot record must be ended at once: the Agent waits for an answer only a person gives."""

    def test_an_elicitation_and_a_permission_that_cannot_be_recorded_are_answered_by_the_adapter(self):
        from towaflow.agents.acp.adapter import AcpAdapter
        from towaflow.agents.contract import TurnObserver

        class Refusing(TurnObserver):
            def request_asked(self, request):
                raise RuntimeError("the database is unavailable")

        sent: list[tuple] = []
        client = mock.Mock()
        client.send_result.side_effect = lambda rpc_id, result: sent.append((rpc_id, result))
        state = AcpTurnState("s1")
        adapter = AcpAdapter()
        form = {
            "id": "e1",
            "method": "elicitation/create",
            "params": {"mode": "form", "requestedSchema": {"properties": {"q": {"type": "string"}}}},
        }
        permission = {
            "id": "p1",
            "method": "session/request_permission",
            "params": {"toolCall": {"toolCallId": "c"}, "options": [{"optionId": "o", "kind": "allow_once"}]},
        }

        adapter._handle_agent_request(client, state, form, Refusing())
        adapter._handle_agent_request(client, state, permission, Refusing())

        self.assertEqual(sent, [("e1", {"action": "decline"}), ("p1", {"outcome": {"outcome": "cancelled"}})])
        self.assertEqual(state.pending, {})
