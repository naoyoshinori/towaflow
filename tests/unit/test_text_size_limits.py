"""Unit tests for Batch 0123: unified 16,000-char text limits and split ACP/Command prompt limits."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pytest

from towaflow.agents.contract import (
    MAX_ACP_PROMPT_BYTES,
    MAX_COMMAND_PROMPT_BYTES,
    MAX_COMMAND_PROMPT_CHARS,
    AdapterError,
    AgentSpec,
    Turn,
)
from towaflow.database import Database
from towaflow.infra.command_contract import MAX_ARGUMENT_BYTES, MAX_ARGUMENT_CHARS, CommandContractError, agent_argv
from towaflow.infra.text_limits import AGENTS_MD_MAX_BYTES, AGENTS_MD_MAX_CHARS, MAX_TEXT_CHARS
from towaflow.infra.validation import ValidationFailed
from towaflow.initialize import initialize_home
from towaflow.services.chats import ChatError, ChatService
from towaflow.services.knowledge import KnowledgeError, KnowledgeService
from towaflow.services.tasks import TaskService
from towaflow.services.workspaces import WorkspaceError, WorkspaceService

pytestmark = [pytest.mark.domain_platform, pytest.mark.domain_agent_acl]


class TextSizeLimitsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        initialize_home(self.root)
        self.db = Database(self.root / "towaflow.db")
        self.addCleanup(self.db.close)
        self.work_dir = self.root / "work"
        self.work_dir.mkdir()
        self.workspaces = WorkspaceService(self.db)
        self.workspaces.create(name="ws1", display_name="WS1", work_directory=str(self.work_dir))
        self.knowledge = KnowledgeService(self.db)
        self.tasks = TaskService(self.db)
        self.chats = ChatService(self.db)

    def test_constants_match_approved_specification(self) -> None:
        self.assertEqual(MAX_TEXT_CHARS, 16_000)
        self.assertEqual(AGENTS_MD_MAX_CHARS, 16_000)
        self.assertEqual(AGENTS_MD_MAX_BYTES, 64 * 1024)
        self.assertEqual(MAX_ACP_PROMPT_BYTES, 256 * 1024)
        self.assertEqual(MAX_COMMAND_PROMPT_BYTES, 64 * 1024)
        self.assertEqual(MAX_COMMAND_PROMPT_CHARS, 16_000)
        self.assertEqual(MAX_ARGUMENT_BYTES, 64 * 1024)
        self.assertEqual(MAX_ARGUMENT_CHARS, 16_000)

    def test_knowledge_content_enforces_16000_chars(self) -> None:
        item = self.knowledge.create(type="note", title="OK", content="あ" * MAX_TEXT_CHARS)
        self.assertEqual(len(item.content), MAX_TEXT_CHARS)

        with self.assertRaises(KnowledgeError) as caught:
            self.knowledge.create(type="note", title="Too big", content="あ" * (MAX_TEXT_CHARS + 1))
        self.assertIn("16000", str(caught.exception))

        with self.assertRaises(KnowledgeError):
            self.knowledge.update(item.id, content="x" * (MAX_TEXT_CHARS + 1))

    def test_task_content_enforces_16000_chars(self) -> None:
        task = self.tasks.create("ws1", title="OK", content="あ" * MAX_TEXT_CHARS)
        self.assertEqual(len(task.content), MAX_TEXT_CHARS)

        with self.assertRaises(ValidationFailed) as caught:
            self.tasks.create("ws1", title="Too big", content="x" * (MAX_TEXT_CHARS + 1))
        self.assertIn("16000", str(caught.exception))

        with self.assertRaises(ValidationFailed):
            self.tasks.update("ws1", task.number, content="x" * (MAX_TEXT_CHARS + 1))

    def test_chat_user_message_and_instructions_enforce_16000_chars_while_assistant_is_unbounded(self) -> None:
        chat = self.chats.create("ws1", title="Chat")

        # User content at exact boundary succeeds
        msg = self.chats.add_message(
            "ws1",
            chat.number,
            role="user",
            text="あ" * MAX_TEXT_CHARS,
            instructions=["い" * MAX_TEXT_CHARS],
        )
        self.assertEqual(len(msg.content), MAX_TEXT_CHARS)

        # User content over limit fails
        with self.assertRaises(ChatError) as caught:
            self.chats.add_message("ws1", chat.number, role="user", text="x" * (MAX_TEXT_CHARS + 1))
        self.assertIn("16000", str(caught.exception))

        # User instruction over limit fails
        with self.assertRaises(ChatError) as caught:
            self.chats.add_message(
                "ws1",
                chat.number,
                role="user",
                text="ok",
                instructions=["ok", "x" * (MAX_TEXT_CHARS + 1)],
            )
        self.assertIn("instructions[1]", str(caught.exception))

        # Assistant replies may exceed 16,000 characters
        reply = self.chats.add_message("ws1", chat.number, role="assistant", text="a" * (MAX_TEXT_CHARS + 5000))
        self.assertEqual(len(reply.content), MAX_TEXT_CHARS + 5000)

    def test_agents_md_enforces_16000_chars_and_64kib_on_read_and_write(self) -> None:
        # Exact 16,000 Japanese chars (~48 KiB) succeeds on write and read
        body = "あ" * AGENTS_MD_MAX_CHARS
        saved = self.workspaces.replace_agents_md("ws1", body)
        self.assertEqual(len(saved.content), AGENTS_MD_MAX_CHARS)
        loaded = self.workspaces.get_agents_md("ws1")
        self.assertEqual(loaded.content, body)

        # Over 16,000 chars rejected on write
        with self.assertRaises(WorkspaceError) as caught:
            self.workspaces.replace_agents_md("ws1", "x" * (AGENTS_MD_MAX_CHARS + 1), force=True)
        self.assertIn("external editor", str(caught.exception))

        # Over 16,000 chars on disk rejected on read
        (self.work_dir / "AGENTS.md").write_text("x" * (AGENTS_MD_MAX_CHARS + 1), encoding="utf-8")
        with self.assertRaises(WorkspaceError) as caught:
            self.workspaces.get_agents_md("ws1")
        self.assertIn("external editor", str(caught.exception))

        # Over 64 KiB on disk rejected on read
        (self.work_dir / "AGENTS.md").write_bytes(b"a" * (AGENTS_MD_MAX_BYTES + 1))
        with self.assertRaises(WorkspaceError) as caught:
            self.workspaces.get_agents_md("ws1")
        self.assertIn("64 KiB", str(caught.exception))

    def test_turn_splits_acp_256kib_and_command_64kib_16000_chars(self) -> None:
        acp_spec = AgentSpec(name="acp-a", type="acp", command="acp-bin", options="")
        cmd_spec = AgentSpec(name="cmd-a", type="command", command="cmd-bin", options="")

        # ACP accepts up to 256 KiB UTF-8 (e.g. 4 x 16,000 Japanese chars = ~192 KiB)
        Turn(acp_spec, "あ" * (MAX_TEXT_CHARS * 4), Path("."), None)
        Turn(acp_spec, "x" * MAX_ACP_PROMPT_BYTES, Path("."), None)
        with self.assertRaises(AdapterError) as caught:
            Turn(acp_spec, "x" * (MAX_ACP_PROMPT_BYTES + 1), Path("."), None)
        self.assertIn("256 KiB", str(caught.exception))

        # Command accepts 16,000 Japanese chars (~48 KiB) and 16,000 ASCII chars
        Turn(cmd_spec, "あ" * MAX_COMMAND_PROMPT_CHARS, Path("."), None)
        Turn(cmd_spec, "x" * MAX_COMMAND_PROMPT_CHARS, Path("."), None)

        # Command rejects > 16,000 chars even if < 64 KiB
        with self.assertRaises(AdapterError) as caught:
            Turn(cmd_spec, "x" * (MAX_COMMAND_PROMPT_CHARS + 1), Path("."), None)
        self.assertIn("16000 characters", str(caught.exception))
        self.assertIn("ACP Agents allow up to 256 KiB", str(caught.exception))

        # Command argv enforces 16,000 chars and 64 KiB
        with self.assertRaises(CommandContractError):
            agent_argv(
                "cmd", "{{ prompt }}", prompt="x" * (MAX_ARGUMENT_CHARS + 1), session_id="s", work_directory="/w"
            )


if __name__ == "__main__":
    unittest.main()
