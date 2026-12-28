"""Regression tests for Batch 9: DB/model cascade integrity, notifications, and null guards."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from towaflow.database import Database
from towaflow.database.core import create_database
from towaflow.database.tables import (
    AgentRequestRow,
    ChatRow,
    ConversationRow,
    JobRow,
    NotificationRow,
    WorkspaceRow,
)
from towaflow.infra.clock import format_utc, now_utc, override_clock
from towaflow.infra.validation import ValidationFailed
from towaflow.services.agent_requests import AgentRequestService, RequestNotFound
from towaflow.services.agent_tools import AgentToolService
from towaflow.services.chats import ChatService
from towaflow.services.jobs import JobService
from towaflow.services.notifications import (
    JOB_COMPLETED,
    active_rows,
    prune_dismissed,
)
from towaflow.services.presets import PresetService
from towaflow.services.queues import QueueService
from towaflow.services.tasks import TaskService
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_platform


class DbModelNotificationsNullGuardsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.ws_dir = self.root / "work"
        self.ws_dir.mkdir()
        db_path = self.root / "test.db"
        create_database(db_path)
        self.db = Database(db_path)
        self.workspaces = WorkspaceService(self.db)
        self.tasks = TaskService(self.db)
        self.chats = ChatService(self.db)
        self.queues = QueueService(self.db)
        self.jobs = JobService(self.db)
        self.requests = AgentRequestService(self.db)
        self.agent_tools = AgentToolService(self.db)
        self.presets = PresetService(self.db)
        self.ws = self.workspaces.create(name="ws1", display_name="WS 1", work_directory=str(self.ws_dir))
        self.queue = self.queues.list(self.ws.name)[0]
        self.agent_tool = self.agent_tools.create(
            name="echo-tool",
            display_name="Echo",
            type="command",
            command=sys.executable,
            options='-c "print(1)"',
        )
        self.preset = self.presets.create(name="default-preset", agent_tool_name=self.agent_tool.name)

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_task_check_rejects_none_title_and_content_without_attribute_error(self) -> None:
        with self.assertRaises(ValidationFailed) as ctx:
            self.tasks.create(self.ws.name, title=None, content=None)  # type: ignore[arg-type]
        fields = {e.name for e in ctx.exception.errors}
        self.assertIn("title", fields)
        self.assertIn("content", fields)

        task = self.tasks.create(self.ws.name, title="Valid", content="Body")
        with self.assertRaises(ValidationFailed) as ctx2:
            self.tasks.update(self.ws.name, task.number, title=None, content=None)
        fields2 = {e.name for e in ctx2.exception.errors}
        self.assertIn("title", fields2)
        self.assertIn("content", fields2)

    def test_agent_requests_guards_missing_owner_and_workspace(self) -> None:
        # Missing owner returns 0 for open_count / close_open and RequestNotFound for conversation_id
        self.assertEqual(self.requests.open_count("chat", 999999), 0)
        self.assertEqual(self.requests.close_open("job", 999999, "cancelled"), 0)
        with self.assertRaises(RequestNotFound):
            self.requests.conversation_id("chat", 999999)

        # _remember must not raise AttributeError if workspace is missing
        dummy_row = AgentRequestRow(
            id=1,
            workspace_id=999999,
            conversation_id=1,
            kind="permission",
            source="acp",
            session_id="s1",
            external_id="e1",
            payload=json.dumps(
                {
                    "remember_rule": {
                        "kind": "tool",
                        "tool_name": "bash",
                        "match_target": "ls",
                        "label": "Allow ls",
                    }
                }
            ),
            state="resolved",
            response=json.dumps({"decision": "allow_once", "remember": True}),
            created_at=now_utc(),
        )
        with self.db.transaction() as session:
            self.requests._remember(session, dummy_row)

    def test_jobs_begin_next_handles_deleted_task_without_attribute_error(self) -> None:
        task = self.tasks.create(self.ws.name, title="Temp Task", content="Do work")
        job = self.jobs.create(
            self.ws.name,
            task_number=task.number,
            queue_number=self.queue.number,
            preset_id=self.preset.id,
        )
        # Simulate task deletion (ON DELETE SET NULL sets job.task_id = NULL)
        with self.db.transaction() as session:
            job_row = session.get(JobRow, job.id)
            assert job_row is not None
            job_row.task_id = None
            job_row.task_title = "Snapshot Title"
            job_row.task_content = "Snapshot Content"

        self.queues.start(self.ws.name, self.queue.number)
        started = self.jobs.begin_next(self.ws.name, self.queue.number)
        self.assertIsNotNone(started)
        assert started is not None
        self.assertEqual(started.state, "running")
        self.assertEqual(started.task_title, "Snapshot Title")
        self.assertEqual(started.task_content, "Snapshot Content")

    def test_notifications_active_rows_limit_and_millisecond_prune_dismissed(self) -> None:
        base_time = datetime(2026, 12, 1, 12, 0, 0, 500_000, tzinfo=UTC)
        with self.db.transaction() as session:
            for i in range(5):
                session.add(
                    NotificationRow(
                        kind=JOB_COMPLETED,
                        severity="info",
                        workspace_id=self.ws.id,
                        source_type="job",
                        source_id=i + 1,
                        dedupe_key=f"job:{i + 1}:{JOB_COMPLETED}",
                        created_at=format_utc(base_time + timedelta(seconds=i)),
                    )
                )
            # Dismissed at exact millisecond 12:00:00.500Z
            session.add(
                NotificationRow(
                    kind=JOB_COMPLETED,
                    severity="info",
                    workspace_id=self.ws.id,
                    source_type="job",
                    source_id=100,
                    dedupe_key="job:100:dismissed",
                    created_at=format_utc(base_time),
                    dismissed_at="2026-11-01T12:00:00.500Z",
                )
            )
            # Dismissed 1ms after cutoff (must NOT be pruned)
            session.add(
                NotificationRow(
                    kind=JOB_COMPLETED,
                    severity="info",
                    workspace_id=self.ws.id,
                    source_type="job",
                    source_id=101,
                    dedupe_key="job:101:dismissed",
                    created_at=format_utc(base_time),
                    dismissed_at="2026-11-01T12:00:00.502Z",
                )
            )

        with self.db.read() as session:
            limited = active_rows(session, limit=3)
            self.assertEqual(len(limited), 3)
            all_rows = active_rows(session, limit=None)
            self.assertEqual(len(all_rows), 5)

        # Fake "now" = 2026-12-01T12:00:00.501999Z -> keep_days=30 -> cutoff = 2026-11-01T12:00:00.501Z
        fake_now = datetime(2026, 12, 1, 12, 0, 0, 501_999, tzinfo=UTC)
        with override_clock(lambda: fake_now):
            pruned = prune_dismissed(self.db, keep_days=30)
        self.assertEqual(pruned, 1)

        with self.db.read() as session:
            remaining = list(session.scalars(select(NotificationRow).where(NotificationRow.dismissed_at.is_not(None))))
            self.assertEqual([r.source_id for r in remaining], [101])

    def test_workspace_cascade_delete_with_chats_and_jobs_preserves_fk_integrity(self) -> None:
        chat = self.chats.create(self.ws.name, title="Chat 1")
        task = self.tasks.create(self.ws.name, title="Task 1", content="Body")
        job = self.jobs.create(
            self.ws.name,
            task_number=task.number,
            queue_number=self.queue.number,
            preset_id=self.preset.id,
        )
        self.assertIsNotNone(chat)
        self.assertIsNotNone(job)

        # Deleting WorkspaceRow via SQLite ON DELETE CASCADE must not raise IntegrityError
        with self.db.transaction() as session:
            session.execute(delete(WorkspaceRow).where(WorkspaceRow.id == self.ws.id))

        with self.db.read() as session:
            self.assertEqual(len(list(session.scalars(select(ChatRow)))), 0)
            self.assertEqual(len(list(session.scalars(select(JobRow)))), 0)
            self.assertEqual(len(list(session.scalars(select(ConversationRow)))), 0)


if __name__ == "__main__":
    unittest.main()
