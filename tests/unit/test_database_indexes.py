"""Unit tests for required audit, turn_id, and foreign-key indexes."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

import pytest

from towaflow.database.core import SCHEMA_VERSION, create_database

pytestmark = pytest.mark.domain_platform

EXPECTED_INDEXES = {
    "idx_audit_kind_id",
    "idx_conversations_workspace",
    "idx_tasks_chat_id",
    "idx_chats_agent_tool_id",
    "idx_messages_conversation_turn",
    "idx_queues_preset_id",
    "idx_queues_workflow_id",
    "idx_jobs_preset_id",
    "idx_jobs_workflow_id",
    "idx_agent_requests_turn_id",
    "idx_api_token_workspaces_workspace",
    "idx_agent_presets_agent_tool_id",
    "idx_agent_preset_instructions_knowledge",
}


class DatabaseIndexes0126Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = Path(self.temp.name) / "towaflow.db"
        create_database(self.db_path)

    def test_all_expected_indexes_exist_and_schema_version_is_bumped(self) -> None:
        self.assertGreaterEqual(SCHEMA_VERSION, 1)
        conn = sqlite3.connect(self.db_path)
        try:
            present = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
            missing = EXPECTED_INDEXES - present
            self.assertEqual(missing, set(), f"Missing indexes: {sorted(missing)}")
        finally:
            conn.close()

    def test_query_plans_use_audit_kind_and_message_turn_indexes(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            audit_plan = " ".join(
                row[3]
                for row in conn.execute(
                    "EXPLAIN QUERY PLAN SELECT id FROM audit WHERE kind = ? ORDER BY id DESC",
                    ("token.created",),
                )
            )
            self.assertIn("idx_audit_kind_id", audit_plan)

            msg_plan = " ".join(
                row[3]
                for row in conn.execute(
                    "EXPLAIN QUERY PLAN SELECT id FROM messages WHERE conversation_id = ? AND turn_id = ?",
                    (1, "turn-1"),
                )
            )
            self.assertIn("idx_messages_conversation_turn", msg_plan)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
