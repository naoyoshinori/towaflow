"""Unit tests for Batch 2 fixes: Chat session reset, Command template braces, ChatRuntime start cleanup,
AgentTurns reply recovery."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy import update

from towaflow.agents.command import CommandAdapter
from towaflow.agents.contract import AgentSpec, Turn
from towaflow.database import Database
from towaflow.database.tables import ChatRow
from towaflow.infra.command_contract import CommandContractError, render_options
from towaflow.infra.concurrency import RunLimiter
from towaflow.orchestration.agent_turns import AgentTurns
from towaflow.orchestration.chat_runtime import ChatAgentRuntime
from towaflow.services.agent_requests import AgentRequest, AgentRequestService
from towaflow.services.agent_tools import AgentToolService
from towaflow.services.chats import ChatService
from towaflow.services.database_hooks import install_database_hooks
from towaflow.services.workspaces import WorkspaceService

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_agent_acl]


class ChatSessionResetTests(unittest.TestCase):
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
        self.workspaces.create(name="ws", display_name="WS", work_directory=str(work_dir))
        self.agent_tools.create(
            name="agent-a",
            display_name="Agent A",
            type="command",
            command=sys.executable,
            options="-c 'print(1)'",
        )
        self.agent_tools.create(
            name="agent-b",
            display_name="Agent B",
            type="command",
            command=sys.executable,
            options="-c 'print(2)'",
        )

    def test_changing_agent_tool_clears_agent_session_id_while_same_tool_keeps_it(self) -> None:
        chat = self.chats.create("ws", title="Session Chat", agent_tool_name="agent-a")
        with self.database.transaction() as session:
            session.execute(update(ChatRow).where(ChatRow.id == chat.id).values(agent_session_id="sess-from-a"))

        same = self.chats.update("ws", chat.number, agent_tool_name="agent-a")
        self.assertEqual(same.agent_session_id, "sess-from-a")

        switched = self.chats.update("ws", chat.number, agent_tool_name="agent-b")
        self.assertIsNone(switched.agent_session_id)

        with self.database.transaction() as session:
            session.execute(update(ChatRow).where(ChatRow.id == chat.id).values(agent_session_id="sess-from-b"))
        cleared = self.chats.update("ws", chat.number, agent_tool_name=None)
        self.assertIsNone(cleared.agent_session_id)


class CommandTemplateBraceTests(unittest.TestCase):
    def test_render_options_allows_braces_in_variable_values(self) -> None:
        prompt = "Fix Jinja {{ user.name }} and GHA ${{ secrets.TOKEN }} and trailing }}"
        rendered = render_options(
            ["--prompt", "{{ prompt }}", "--cwd={{ work_directory }}"],
            {"prompt": prompt, "work_directory": "/tmp/{{dir}}"},
            allowed=frozenset({"prompt", "work_directory"}),
        )
        self.assertEqual(rendered, ("--prompt", prompt, "--cwd=/tmp/{{dir}}"))

    def test_render_options_still_rejects_malformed_option_templates(self) -> None:
        for bad in ("{{ prompt", "prompt }}", "{{{{ prompt }}}}", "{{ 123 }}"):
            with self.subTest(bad=bad), self.assertRaises(CommandContractError):
                render_options([bad], {"prompt": "ok"}, allowed=frozenset({"prompt"}))

        with self.assertRaises(CommandContractError):
            render_options(["{{ unknown }}"], {"prompt": "ok"}, allowed=frozenset({"prompt"}))

    def test_command_adapter_prepare_accepts_braces_in_prompt(self) -> None:
        adapter = CommandAdapter()
        spec = AgentSpec(name="cmd", type="command", command=sys.executable, options='-c "import sys" "{{ prompt }}"')
        prepared = adapter.prepare(Turn(spec, "Use {{ foo }} and ${{ bar }}", Path("."), None))
        self.assertIn("Use {{ foo }} and ${{ bar }}", prepared.argv)


class ChatRuntimeStartCleanupTests(unittest.TestCase):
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
        self.workspaces.create(name="ws", display_name="WS", work_directory=str(work_dir))
        self.agent_tools.create(
            name="cmd-agent",
            display_name="Cmd Agent",
            type="command",
            command=sys.executable,
            options="-c 'print(1)'",
        )
        self.chat = self.chats.create("ws", title="Start Cleanup", agent_tool_name="cmd-agent")

    def test_start_cleans_up_execution_limiter_and_channel_when_record_turn_started_fails(self) -> None:
        limiter = RunLimiter()
        turns = AgentTurns(AgentRequestService(self.database))
        runtime = ChatAgentRuntime(self.database, turns=turns, limiter=limiter, max_active=1)

        plan = runtime.check("ws", self.chat.number, "hello")
        self.assertFalse(limiter.check(("other", 0), limit=1))

        with (
            patch("towaflow.orchestration.chat_runtime.record_turn_started", side_effect=RuntimeError("db locked")),
            self.assertRaisesRegex(RuntimeError, "db locked"),
        ):
            runtime.start(plan)

        # Limiter, _executions, and TurnChannel must all be released/finished
        self.assertTrue(limiter.check(("other", 0), limit=1))
        self.assertNotIn(("ws", self.chat.number), runtime._executions)
        self.assertTrue(plan["channel"].finished)

        # Chat can immediately prepare a fresh turn without ChatBusy
        plan2 = runtime.check("ws", self.chat.number, "retry")
        runtime.release(plan2)

    def test_start_cleans_up_when_turns_open_fails_before_channel_exists(self) -> None:
        limiter = RunLimiter()
        turns = AgentTurns(AgentRequestService(self.database))
        runtime = ChatAgentRuntime(self.database, turns=turns, limiter=limiter, max_active=1)

        plan = runtime.check("ws", self.chat.number, "hello")
        with (
            patch.object(turns, "open", side_effect=RuntimeError("channel init boom")),
            self.assertRaisesRegex(RuntimeError, "channel init boom"),
        ):
            runtime.start(plan)

        self.assertTrue(limiter.check(("other", 0), limit=1))
        self.assertNotIn(("ws", self.chat.number), runtime._executions)


class AgentTurnsReplyRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.database = Database.create(Path(self._tmp.name) / "towaflow.db")
        self.addCleanup(self.database.close)
        install_database_hooks(self.database)

        work_dir = Path(self._tmp.name) / "work"
        work_dir.mkdir()
        self.workspaces = WorkspaceService(self.database)
        self.chats = ChatService(self.database)
        self.requests = AgentRequestService(self.database)
        self.turns = AgentTurns(self.requests)

        ws = self.workspaces.create(name="ws", display_name="WS", work_directory=str(work_dir))
        self.workspace_id = ws.id
        self.chat = self.chats.create("ws", title="Reply Recovery")

    def test_non_adapter_error_during_deliver_marks_request_delivery_failed(self) -> None:
        req_id = self.requests.record(
            "chat",
            self.workspace_id,
            self.chat.id,
            AgentRequest(kind="permission", external_id="ext-1", session_id="sess-1", payload={"summary": "Run tool"}),
            source="acp",
        )
        key = ("chat", "ws", self.chat.number)

        class _BrokenAdapter:
            def is_pending(self, kind: str, external_id: str) -> bool:
                return True

            def deliver(self, kind: str, external_id: str, reply) -> None:
                raise BrokenPipeError("stdin closed unexpectedly")

        self.turns.open(key, _BrokenAdapter())

        with self.assertRaises(BrokenPipeError):
            self.turns.reply(key, req_id, {"decision": "allow_once"})

        items = self.requests.list("chat", "ws", self.chat.number)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].state, "delivery_failed")

        # Because it moved to delivery_failed (not stuck in delivering), a retry can succeed
        delivered: list[tuple[str, str, object]] = []

        class _WorkingAdapter:
            def is_pending(self, kind: str, external_id: str) -> bool:
                return True

            def deliver(self, kind: str, external_id: str, reply) -> None:
                delivered.append((kind, external_id, reply))

        self.turns.open(key, _WorkingAdapter())
        self.turns.reply(key, req_id, {"decision": "allow_once"})
        self.assertEqual(len(delivered), 1)
        items_after = self.requests.list("chat", "ws", self.chat.number)
        self.assertEqual(items_after[0].state, "resolved")


if __name__ == "__main__":
    unittest.main()
