"""Unit tests for Batch 3 fixes: SSE/shutdown deadlock, QueueFull sentinel, reserved wait_idle, and
create_app DB leak."""

from __future__ import annotations

import asyncio
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from towaflow.app import create_app
from towaflow.database import Database
from towaflow.infra.auth import everything
from towaflow.infra.concurrency import RunLimiter
from towaflow.orchestration.agent_turns import AgentTurns
from towaflow.orchestration.chat_runtime import ChatAgentRuntime
from towaflow.orchestration.notifier import Change, ChangeNotifier
from towaflow.orchestration.notifier import stream as stream_changes
from towaflow.orchestration.turn_channel import stream_events
from towaflow.services.agent_requests import AgentRequestService
from towaflow.services.agent_tools import AgentToolService
from towaflow.services.chats import ChatService
from towaflow.services.database_hooks import install_database_hooks
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_platform


class NotifierAndTurnCloseOnFullQueueTests(unittest.TestCase):
    def test_notifier_close_all_terminates_stream_even_when_queue_is_full(self) -> None:
        async def run() -> list[str]:
            notifier = ChangeNotifier()
            principal = everything("admin")
            sub = notifier.subscribe(asyncio.get_running_loop())
            collected: list[str] = []

            async def consume():
                async for chunk in stream_changes(
                    sub,
                    principal,
                    revision=0,
                    is_disconnected=lambda: False,
                    still_valid=lambda: True,
                    keep_alive=10.0,
                    window=0.01,
                ):
                    collected.append(chunk)

            task = asyncio.create_task(consume())
            await asyncio.sleep(0.02)
            # Fill subscriber queue completely to maxsize
            for rev in range(1, sub.queue.maxsize + 5):
                sub._put(Change(rev, 1, "ws", frozenset({"tasks"})))
            self.assertTrue(sub.queue.full())
            self.assertTrue(sub.overflowed)

            notifier.close_all()
            await asyncio.wait_for(task, timeout=2.0)
            return collected

        chunks = asyncio.run(run())
        self.assertGreaterEqual(len(chunks), 1)  # at least the initial hello frame

    def test_agent_turns_close_all_terminates_open_sse_even_when_queue_is_full(self) -> None:
        async def run() -> None:
            turns = AgentTurns()
            channel = turns.open(("chat", "ws", 1), adapter=MagicMock())

            async def consume():
                async for _chunk in stream_events(
                    channel,
                    None,
                    is_disconnected=lambda: False,
                    still_valid=lambda: True,
                    keep_alive=10.0,
                ):
                    pass

            task = asyncio.create_task(consume())
            for _ in range(50):
                if channel._subscribers:
                    break
                await asyncio.sleep(0.01)
            self.assertEqual(len(channel._subscribers), 1)
            sub = channel._subscribers[0]
            # Fill subscriber queue completely
            for idx in range(sub.queue.maxsize + 5):
                sub._put((idx + 1, {"type": "agent.text.delta", "data": {"text": "x"}}))
            self.assertTrue(sub.queue.full())

            turns.close_all()
            await asyncio.wait_for(task, timeout=2.0)

        asyncio.run(run())


class ChatRuntimeWaitIdleReservedTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.database = Database.create(Path(self._tmp.name) / "towaflow.db")
        self.addCleanup(self.database.close)
        install_database_hooks(self.database)

        work_dir = Path(self._tmp.name) / "work"
        work_dir.mkdir()
        workspaces = WorkspaceService(self.database)
        agent_tools = AgentToolService(self.database)
        chats = ChatService(self.database)
        workspaces.create(name="ws", display_name="WS", work_directory=str(work_dir))
        agent_tools.create(
            name="cmd-agent",
            display_name="Cmd Agent",
            type="command",
            command=sys.executable,
            options="-c 'print(1)'",
        )
        self.chat = chats.create("ws", title="Reserved Wait", agent_tool_name="cmd-agent")

    def test_wait_idle_waits_for_reserved_execution_and_reports_if_stuck(self) -> None:
        runtime = ChatAgentRuntime(
            self.database,
            turns=AgentTurns(AgentRequestService(self.database)),
            limiter=RunLimiter(),
            max_active=1,
        )
        plan = runtime.check("ws", self.chat.number, "hello")
        self.assertIsNone(plan["execution"].thread)

        # If still reserved at deadline, wait_idle reports it instead of returning []
        stuck = runtime.wait_idle(timeout=0.05)
        self.assertEqual(stuck, [f"ws/CHAT#{self.chat.number}"])

        # Releasing from another thread lets wait_idle return [] cleanly
        def release_soon() -> None:
            time.sleep(0.05)
            runtime.release(plan)

        t = threading.Thread(target=release_soon, daemon=True)
        t.start()
        left = runtime.wait_idle(timeout=2.0)
        t.join(timeout=2.0)
        self.assertEqual(left, [])


class CreateAppStartupFailureCleanupTests(unittest.TestCase):
    def test_create_app_closes_database_on_startup_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            home.mkdir()
            Database.create(home / "towaflow.db").close()

            closed = []
            orig_close = Database.close

            def track_close(db_self):
                closed.append(True)
                return orig_close(db_self)

            with (
                patch.object(Database, "close", track_close),
                patch("towaflow.app.reconcile_database", side_effect=RuntimeError("boom during init")),
                self.assertRaisesRegex(RuntimeError, "boom during init"),
            ):
                create_app(home=home, environ={})

            self.assertEqual(len(closed), 1)


if __name__ == "__main__":
    unittest.main()
