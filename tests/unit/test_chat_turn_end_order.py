"""The end of a conversation turn: open Agent requests are closed, the turn is finalized, and the conversation is freed
before the live stream says it is over, so a client that reads the last event finds no pending request and can send
again at once.

The window is a few microseconds wide and cannot be hit reliably through the API, so the observable state invariants
are verified inside TurnChannel.on_end against a real SQLite database and real ChatAgentRuntime.
"""

from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

from towaflow.agents.contract import TurnResult
from towaflow.database import Database
from towaflow.database.tables import TurnRow
from towaflow.orchestration.agent_turns import AgentTurns
from towaflow.orchestration.chat_runtime import ChatAgentRuntime
from towaflow.infra.concurrency import RunLimiter
from towaflow.orchestration.turn_persistence import record_turn_started
from towaflow.orchestration.turn_runner import finalize_turn
from towaflow.services.agent_requests import AgentRequest, AgentRequestService, RequestConflict
from towaflow.services.agent_tools import AgentToolService
from towaflow.services.chats import ChatService
from towaflow.services.database_hooks import install_database_hooks
from towaflow.services.jobs import JobService
from towaflow.services.presets import PresetService
from towaflow.services.queues import QueueService
from towaflow.services.tasks import TaskService
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_conversation


class TurnEndOrderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.database = Database.create(Path(self._tmp.name) / "towaflow.db")
        self.addCleanup(self.database.close)
        install_database_hooks(self.database)

        work_dir = Path(self._tmp.name) / "work"
        work_dir.mkdir()
        self.workspaces = WorkspaceService(self.database)
        self.agent_tools = AgentToolService(self.database)
        self.chats = ChatService(self.database)
        self.tasks = TaskService(self.database)
        self.queues = QueueService(self.database)
        self.presets = PresetService(self.database)
        self.jobs = JobService(self.database)
        self.requests = AgentRequestService(self.database)
        self.turns = AgentTurns(self.requests)
        self.limiter = RunLimiter()
        self.runtime = ChatAgentRuntime(self.database, turns=self.turns, limiter=self.limiter, max_active=1)

        self.ws = self.workspaces.create(name="ws", display_name="WS", work_directory=str(work_dir))
        self.tool = self.agent_tools.create(
            name="cmd-agent",
            display_name="Cmd Agent",
            type="command",
            command=sys.executable,
            options="-c 'print(1)'",
        )
        self.chat = self.chats.create("ws", title="Turn End", agent_tool_name=self.tool.name)

    def _prepare_active_chat_turn(self):
        plan = self.runtime.check("ws", self.chat.number, "hello")
        key = (plan["owner"], plan["workspace"], plan["number"])
        channel = self.turns.open(key, plan["adapter"], turn_id=plan["turn_id"])
        plan["channel"] = channel
        record_turn_started(self.database, plan["conversation_id"], plan["turn_id"])
        req_id = self.requests.record(
            "chat",
            self.ws.id,
            self.chat.id,
            AgentRequest("permission", "ext-1", "ses-1", {"permission": "bash", "patterns": ["id"]}),
            source="acp",
        )
        return plan, channel, req_id

    def _turn_state(self, turn_id: str) -> tuple[str, str | None]:
        with self.database.read() as session:
            row = session.get(TurnRow, turn_id)
            assert row is not None
            return row.state, row.ended_at

    def _finalize(self, plan, result, failure) -> None:
        finalize_turn(
            database=self.database,
            requests=self.requests,
            owner=plan["owner"],
            owner_id=plan["owner_id"],
            turn_id=plan.get("turn_id"),
            channel=plan.get("channel"),
            result=result,
            failure=failure,
            on_release=lambda: self.runtime.release(plan),
        )

    def test_requests_are_closed_and_the_chat_released_before_the_stream_finishes(self) -> None:
        plan, channel, req_id = self._prepare_active_chat_turn()
        observed: dict[str, object] = {}

        def on_stream_end() -> None:
            reqs = self.requests.list("chat", "ws", self.chat.number)
            observed["open_requests"] = [r for r in reqs if r.state == "open"]
            observed["request_state"] = next(r.state for r in reqs if r.id == req_id)
            turn_state, ended_at = self._turn_state(plan["turn_id"])
            observed["turn_state"] = turn_state
            observed["turn_ended"] = ended_at is not None
            # The conversation is already released on stream end, so a follow-up turn reserves immediately.
            follow_up = self.runtime.check("ws", self.chat.number, "next")
            self.runtime.release(follow_up)
            observed["reusable"] = True

        channel.on_end(on_stream_end)
        self._finalize(plan, None, "stopped")

        self.assertTrue(channel.finished)
        self.assertEqual(observed["open_requests"], [])
        self.assertEqual(observed["request_state"], "interrupted")
        self.assertEqual(observed["turn_state"], "failed")
        self.assertTrue(observed["turn_ended"])
        self.assertTrue(observed["reusable"])

    def test_the_chat_is_released_and_the_stream_finished_even_if_closing_the_requests_fails(self) -> None:
        plan, channel, _req_id = self._prepare_active_chat_turn()
        observed: dict[str, object] = {}

        def on_stream_end() -> None:
            turn_state, ended_at = self._turn_state(plan["turn_id"])
            observed["turn_state"] = turn_state
            observed["turn_ended"] = ended_at is not None
            follow_up = self.runtime.check("ws", self.chat.number, "next")
            self.runtime.release(follow_up)
            observed["reusable"] = True

        channel.on_end(on_stream_end)
        with (
            patch.object(self.requests, "close_open", side_effect=RuntimeError("database is locked")),
            self.assertLogs("towaflow.agent", "ERROR"),
        ):
            self._finalize(plan, None, None)

        self.assertTrue(channel.finished)
        self.assertEqual(observed["turn_state"], "failed")
        self.assertTrue(observed["turn_ended"])
        self.assertTrue(observed["reusable"])

    def test_job_turn_closes_job_requests_and_releases_before_the_stream_finishes(self) -> None:
        task = self.tasks.create("ws", title="Job Task", content="body")
        preset = self.presets.create(name="p1", agent_tool_name=self.tool.name)
        queue = self.queues.update("ws", self.queues.list("ws")[0].number, preset_id=preset.id)
        job = self.jobs.create("ws", task_number=task.number, queue_number=queue.number, preset_id=preset.id)
        # Move the job to a conversation-ready state so check(..., owner="job") can reserve it.
        self.queues.start("ws", queue.number)
        self.jobs.begin_next("ws", queue.number)
        self.jobs.finish("ws", job.number, state="completed", exec_result="ok")

        plan = self.runtime.check("ws", job.number, "follow up", owner="job")
        key = (plan["owner"], plan["workspace"], plan["number"])
        channel = self.turns.open(key, plan["adapter"], turn_id=plan["turn_id"])
        plan["channel"] = channel
        record_turn_started(self.database, plan["conversation_id"], plan["turn_id"])
        req_id = self.requests.record(
            "job",
            self.ws.id,
            job.id,
            AgentRequest("permission", "ext-job-1", "ses-job-1", {"permission": "bash", "patterns": ["id"]}),
            source="acp",
        )
        observed: dict[str, object] = {}

        def on_stream_end() -> None:
            reqs = self.requests.list("job", "ws", job.number)
            observed["open_requests"] = [r for r in reqs if r.state == "open"]
            observed["request_state"] = next(r.state for r in reqs if r.id == req_id)
            turn_state, ended_at = self._turn_state(plan["turn_id"])
            observed["turn_state"] = turn_state
            observed["turn_ended"] = ended_at is not None
            follow_up = self.runtime.check("ws", job.number, "again", owner="job")
            self.runtime.release(follow_up)
            observed["reusable"] = True

        channel.on_end(on_stream_end)
        self._finalize(plan, None, "stopped")

        self.assertTrue(channel.finished)
        self.assertEqual(observed["open_requests"], [])
        self.assertEqual(observed["request_state"], "interrupted")
        self.assertEqual(observed["turn_state"], "failed")
        self.assertTrue(observed["turn_ended"])
        self.assertTrue(observed["reusable"])

    def test_inflight_reply_resolves_before_turn_end_closes_open_requests(self) -> None:
        plan, channel, req_id = self._prepare_active_chat_turn()
        key = (plan["owner"], plan["workspace"], plan["number"])

        delivered = threading.Event()
        allow_complete = threading.Event()
        end_finished = threading.Event()
        reply_errors: list[BaseException] = []
        end_errors: list[BaseException] = []

        def slow_deliver(_kind: str, _external_id: str, _wire: object) -> None:
            delivered.set()
            assert allow_complete.wait(timeout=5.0)

        def run_reply() -> None:
            try:
                self.turns.reply(key, req_id, {"decision": "allow_once"})
            except BaseException as exc:  # pragma: no cover - asserted empty
                reply_errors.append(exc)

        def run_end() -> None:
            try:
                self._finalize(plan, TurnResult("exited", 0, "done", "", 0.1), None)
            except BaseException as exc:  # pragma: no cover - asserted empty
                end_errors.append(exc)
            finally:
                end_finished.set()

        with patch.object(plan["adapter"], "deliver", side_effect=slow_deliver):
            reply_thread = threading.Thread(target=run_reply)
            reply_thread.start()
            self.assertTrue(delivered.wait(timeout=5.0))

            end_thread = threading.Thread(target=run_end)
            end_thread.start()

            # Turn teardown must wait for the in-flight reply instead of closing the request as interrupted.
            self.assertFalse(end_finished.wait(timeout=0.05))
            allow_complete.set()

            reply_thread.join(timeout=5.0)
            end_thread.join(timeout=5.0)

        self.assertEqual(reply_errors, [])
        self.assertEqual(end_errors, [])
        self.assertTrue(channel.finished)
        reqs = self.requests.list("chat", "ws", self.chat.number)
        self.assertEqual(next(r.state for r in reqs if r.id == req_id), "resolved")

    def test_reply_after_turn_end_drain_is_rejected_and_interrupted(self) -> None:
        plan, channel, req_id = self._prepare_active_chat_turn()
        key = (plan["owner"], plan["workspace"], plan["number"])

        self.assertTrue(channel.drain_replies())
        with self.assertRaises(RequestConflict):
            self.turns.reply(key, req_id, {"decision": "allow_once"})

        reqs = self.requests.list("chat", "ws", self.chat.number)
        self.assertEqual(next(r.state for r in reqs if r.id == req_id), "interrupted")
        self._finalize(plan, None, "stopped")
