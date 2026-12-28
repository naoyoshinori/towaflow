"""A client that reconnects after events were dropped still sees the calls that run (the tool rows of a turn)."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import select

from towaflow.database import Database
from towaflow.database.tables import MessageRow
from towaflow.orchestration.tool_log import ToolLog
from towaflow.orchestration.turn_channel import BUFFER_EVENTS, TurnChannel, stream_events
from towaflow.services.chats import ChatService
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_conversation


class ToolLogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Database.create(Path(self.temporary.name) / "towaflow.db")
        self.addCleanup(self.database.close)
        WorkspaceService(self.database).create(name="demo", display_name="Demo")
        self.chat = ChatService(self.database).create("demo").number
        self.log = ToolLog(self.database, 1)  # the first conversation, that of the Chat

    def rows(self) -> list[str]:
        with self.database.read() as session:
            return [r.text for r in session.scalars(select(MessageRow).where(MessageRow.role == "tool"))]

    def test_a_call_is_written_when_it_finishes_and_a_running_one_is_not(self):
        self.log.record({"call_id": "a", "tool": "read", "status": "in_progress"})
        self.log.record({"call_id": "b", "tool": "run", "status": "in_progress"})
        self.log.record({"call_id": "a", "tool": "read", "status": "completed"})

        self.assertEqual(len(self.rows()), 1)
        self.assertEqual([c["call_id"] for c in self.log.open_calls()], ["b"])

    def test_the_calls_dropped_from_the_buffer_are_told_again_after_a_reset(self):
        channel = TurnChannel(("chat", "demo", self.chat), adapter=None)
        channel.tools = self.log
        self.log.record({"call_id": "b", "tool": "run", "title": "ls", "status": "in_progress", "input": "ls -la"})
        for _ in range(BUFFER_EVENTS + 5):
            channel.publish("agent.text.delta", {"text": "x"})

        async def read() -> list[str]:
            frames = []
            stream = stream_events(
                channel,
                None,
                is_disconnected=lambda: len(frames) > BUFFER_EVENTS + 1,
                still_valid=lambda: True,
                keep_alive=0.05,
            )
            async for frame in stream:
                frames.append(frame)
            return frames

        try:
            asyncio.get_running_loop()
        except RuntimeError:
            frames = asyncio.run(read())
        else:
            with ThreadPoolExecutor(max_workers=1) as pool:
                frames = pool.submit(asyncio.run, read()).result()

        self.assertTrue(frames[0].startswith("event: reset"))
        self.assertTrue(
            any(
                f.startswith("event: agent.tool.updated") and '"call_id": "b"' in f and '"input": "ls -la"' in f
                for f in frames
            )
        )


if __name__ == "__main__":
    unittest.main()


class ToolLogDetailTests(ToolLogTests):
    """What a saved call keeps of its request and result."""

    def saved(self) -> dict:
        import json

        return json.loads(self.rows()[0])

    def test_a_request_keeps_its_start_and_a_result_keeps_its_end(self):
        request = "\n".join(f"request {n}" for n in range(1, 41))
        result = "\n".join(f"result {n}" for n in range(1, 61))
        self.log.record({"call_id": "a", "tool": "run", "status": "in_progress", "input": request})
        self.log.record({"call_id": "a", "tool": "run", "status": "completed", "output": result})

        saved = self.saved()
        self.assertTrue(saved["input"].startswith("request 1\n"))
        self.assertTrue(saved["input"].endswith("request 20\n…"))
        self.assertTrue(saved["output"].startswith("…\nresult 31\n"))
        self.assertTrue(saved["output"].endswith("result 60"))

    def test_a_secret_in_a_request_or_a_result_is_masked_before_it_is_saved(self):
        self.log.record(
            {
                "call_id": "a",
                "tool": "run",
                "status": "in_progress",
                "input": "curl -H 'Authorization: Bearer abc123def456ghi789jkl'",
            }
        )
        self.log.record(
            {"call_id": "a", "tool": "run", "status": "completed", "output": "TOWAFLOW_TOKEN=supersecretvalue123456"}
        )

        self.assertNotIn("abc123def456", self.rows()[0])
        self.assertNotIn("supersecretvalue", self.rows()[0])

    def test_live_calls_carry_sanitized_input_without_output_and_plain_calls_save_as_before(self):
        long_request = "curl -H 'Authorization: Bearer abc123def456ghi789jkl'\n" + "\n".join(
            f"line {n}" for n in range(1, 30)
        )
        self.log.record(
            {
                "call_id": "a",
                "tool": "run",
                "status": "in_progress",
                "input": long_request,
                "output": "should not leak live",
            }
        )
        live_call = self.log.open_calls()[0]
        self.assertIn("input", live_call)
        self.assertNotIn("abc123def456", live_call["input"])
        self.assertTrue(live_call["input"].endswith("line 19\n…"))
        self.assertNotIn("output", live_call)

        self.log.record({"call_id": "b", "tool": "run", "status": "completed"})

        self.assertEqual(sorted(__import__("json").loads(self.rows()[0])), ["call_id", "status", "title", "tool"])

    def test_turn_recorder_publishes_sanitized_tool_input_and_omits_output(self):
        from types import SimpleNamespace

        from towaflow.agents.contract import AgentEvent
        from towaflow.orchestration.agent_turns import TurnRecorder
        from towaflow.services.agent_requests import AgentRequestService

        channel = TurnChannel(("chat", "demo", self.chat), adapter=SimpleNamespace(request_source="acp"))
        recorder = TurnRecorder(
            channel,
            AgentRequestService(self.database),
            workspace_id=1,
            owner_id=1,
            agent_name="demo",
        )
        recorder.event(
            AgentEvent(
                "agent.tool.started",
                {
                    "call_id": "t1",
                    "tool": "run",
                    "title": "curl",
                    "status": "in_progress",
                    "input": "Authorization: Bearer secret1234567890abcdef",
                    "output": "raw output",
                },
            )
        )
        events = list(channel._events)
        self.assertEqual(len(events), 1)
        published = events[0][1]["data"]
        self.assertIn("input", published)
        self.assertNotIn("secret1234567890abcdef", published["input"])
        self.assertNotIn("output", published)


class IdleToolUpsertTests(unittest.TestCase):
    def test_upsert_idle_tool_call_updates_existing_ended_row_and_inserts_new(self):
        import json
        import tempfile
        from pathlib import Path

        from sqlalchemy import select

        from towaflow.database import Database
        from towaflow.database.core import create_database
        from towaflow.database.tables import ConversationRow, MessageRow, WorkspaceRow
        from towaflow.infra.clock import now_utc
        from towaflow.orchestration.tool_log import ToolLog, upsert_idle_tool_call

        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "test.db"
            create_database(db)
            database = Database(db)
            try:
                with database.transaction() as s:
                    workspace = WorkspaceRow(name="w", display_name="W", created_at=now_utc())
                    s.add(workspace)
                    s.flush()
                    conv = ConversationRow(workspace_id=workspace.id, kind="chat")
                    s.add(conv)
                    s.flush()
                    conv_id = conv.id

                log = ToolLog(database, conv_id, turn_id="t1")
                log.record({"call_id": "bg1", "tool": "run_command", "title": "pytest", "status": "in_progress"})
                log.close("ended")

                updated = upsert_idle_tool_call(
                    database,
                    conv_id,
                    {
                        "call_id": "bg1",
                        "tool": "run_command",
                        "title": "pytest",
                        "status": "completed",
                        "output": "3 passed",
                    },
                )
                self.assertTrue(updated)

                inserted = upsert_idle_tool_call(
                    database,
                    conv_id,
                    {"call_id": "bg2", "tool": "run_command", "title": "lint", "status": "failed", "output": "err"},
                )
                self.assertTrue(inserted)

                with database.read() as s:
                    rows = s.scalars(
                        select(MessageRow).where(MessageRow.conversation_id == conv_id).order_by(MessageRow.id)
                    ).all()
                    payloads = [json.loads(row.payload) for row in rows]
                self.assertEqual(len(payloads), 2)
                p1, p2 = payloads
                self.assertEqual(p1["call_id"], "bg1")
                self.assertEqual(p1["status"], "completed")
                self.assertEqual(p1["output"], "3 passed")
                self.assertEqual(p2["call_id"], "bg2")
                self.assertEqual(p2["status"], "failed")
            finally:
                database.close()


class TurnLifecycleTests(unittest.TestCase):
    def test_recover_interrupted_turns_marks_running_chat_turns_and_adds_notice(self):
        from towaflow.database.core import create_database
        from towaflow.database.tables import ChatRow, TurnRow
        from towaflow.orchestration.turn_persistence import (
            record_turn_finished,
            record_turn_started,
            recover_interrupted_turns,
        )
        from towaflow.services.chats import ChatService
        from towaflow.services.workspaces import WorkspaceService

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "towaflow.db"
            create_database(db_path)
            database = Database(db_path)
            try:
                WorkspaceService(database).create(name="demo", display_name="Demo")
                chat = ChatService(database).create("demo", title="t")
                with database.read() as s:
                    conv_id = s.get(ChatRow, chat.id).conversation_id
                record_turn_started(database, conv_id, "turn-done")
                record_turn_finished(database, "turn-done", None, reason="boom")
                record_turn_started(database, conv_id, "turn-live")

                recovered = recover_interrupted_turns(database)
                self.assertEqual(recovered, 1)

                with database.read() as s:
                    done = s.get(TurnRow, "turn-done")
                    live = s.get(TurnRow, "turn-live")
                    notices = s.scalars(
                        select(MessageRow)
                        .where(MessageRow.conversation_id == conv_id, MessageRow.kind == "system_notice")
                        .order_by(MessageRow.id)
                    ).all()
                    self.assertEqual(done.state, "failed")
                    self.assertEqual(done.stop_reason, "boom")
                    self.assertEqual(live.state, "interrupted")
                    self.assertEqual(live.stop_reason, "daemon_restarted")
                    self.assertIsNotNone(live.ended_at)
                    self.assertEqual(len(notices), 1)
                    self.assertEqual(notices[0].turn_id, "turn-live")
                    self.assertIn("interrupted", notices[0].content.lower())
            finally:
                database.close()
