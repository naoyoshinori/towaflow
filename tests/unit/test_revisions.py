"""Unit tests for Task and Knowledge revision snapshots, cascade deletion, and startup pruning."""

from __future__ import annotations

import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, update

from towaflow.database import Database
from towaflow.database.core import create_database
from towaflow.database.tables import KnowledgeRevisionRow, TaskRevisionRow
from towaflow.infra.clock import format_utc, utc_now
from towaflow.services.knowledge import KnowledgeService
from towaflow.services.revisions import REVISION_KEEP_LATEST, REVISION_RETENTION_DAYS, prune_revisions
from towaflow.services.tasks import TaskService
from towaflow.services.workspaces import WorkspaceService

pytestmark = [pytest.mark.domain_work, pytest.mark.quick]


class RevisionHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        db_path = root / "towaflow.db"
        create_database(db_path)
        self.db = Database(db_path)
        self.addCleanup(self.db.close)

        work = root / "work"
        work.mkdir()
        WorkspaceService(self.db).create(name="alpha", display_name="Alpha", work_directory=str(work))
        self.tasks = TaskService(self.db)
        self.knowledge = KnowledgeService(self.db)

    def _task_revisions(self) -> list[tuple[int, str, str, str, str]]:
        with self.db.read() as session:
            rows = session.scalars(select(TaskRevisionRow).order_by(TaskRevisionRow.version.asc()))
            return [(r.version, r.title, r.content, r.status, r.created_by) for r in rows]

    def _knowledge_revisions(self) -> list[tuple[int, str, str, str, str]]:
        with self.db.read() as session:
            rows = session.scalars(select(KnowledgeRevisionRow).order_by(KnowledgeRevisionRow.version.asc()))
            return [(r.version, r.type, r.title, r.content, r.created_by) for r in rows]

    def test_task_update_snapshots_pre_update_state_only_on_content_changes(self) -> None:
        task = self.tasks.create("alpha", title="Initial", content="Body v1")
        self.assertEqual(self._task_revisions(), [])

        # Pin-only, archive-only, and identical-value updates must not record a revision.
        self.tasks.update("alpha", task.number, pinned=True)
        self.tasks.update("alpha", task.number, archived=True)
        self.tasks.update("alpha", task.number, archived=False)
        self.tasks.update("alpha", task.number, title="Initial", content="Body v1", status="todo")
        self.assertEqual(self._task_revisions(), [])

        # Content change records pre-update state with the version prior to the update.
        updated1 = self.tasks.update("alpha", task.number, title="Revised", content="Body v2", who="agent")
        updated2 = self.tasks.update("alpha", task.number, status="in_progress", who="alice")
        self.assertGreater(updated2.version, updated1.version)

        revs = self._task_revisions()
        self.assertEqual(
            revs,
            [
                (updated1.version - 1, "Initial", "Body v1", "todo", "agent"),
                (updated1.version, "Revised", "Body v2", "todo", "alice"),
            ],
        )

        # Deleting the Task cascades and removes its revisions.
        self.tasks.delete("alpha", task.number)
        self.assertEqual(self._task_revisions(), [])

    def test_knowledge_update_snapshots_pre_update_state_only_on_content_changes(self) -> None:
        item = self.knowledge.create(type="note", title="Guide", content="Draft 1")
        self.assertEqual(self._knowledge_revisions(), [])

        # Pin, favorite, archive, and identical-value updates must not record a revision.
        self.knowledge.update(item.id, pinned=True)
        self.knowledge.update(item.id, favorite=True)
        self.knowledge.update(item.id, archived=True)
        self.knowledge.update(item.id, archived=False)
        self.knowledge.update(item.id, type="note", title="Guide", content="Draft 1")
        self.assertEqual(self._knowledge_revisions(), [])

        updated1 = self.knowledge.update(item.id, type="instruction", content="Draft 2", who="agent")
        self.knowledge.update(item.id, title="Final Guide", who="bob")

        revs = self._knowledge_revisions()
        self.assertEqual(
            revs,
            [
                (updated1.version - 1, "note", "Guide", "Draft 1", "agent"),
                (updated1.version, "instruction", "Guide", "Draft 2", "bob"),
            ],
        )

        # Deleting the Knowledge item cascades and removes its revisions.
        self.knowledge.delete(item.id)
        self.assertEqual(self._knowledge_revisions(), [])

    def test_prune_revisions_preserves_latest_20_regardless_of_age_and_prunes_older_excess(self) -> None:
        task_a = self.tasks.create("alpha", title="Task A", content="v0")
        task_b = self.tasks.create("alpha", title="Task B", content="v0")
        know = self.knowledge.create(type="note", title="K1", content="v0")

        # Create 25 revisions for Task A, 5 revisions for Task B, and 23 revisions for Knowledge.
        for i in range(1, 26):
            self.tasks.update("alpha", task_a.number, content=f"a-{i}")
        for i in range(1, 6):
            self.tasks.update("alpha", task_b.number, content=f"b-{i}")
        for i in range(1, 24):
            self.knowledge.update(know.id, content=f"k-{i}")

        old_ts = format_utc(utc_now() - timedelta(days=REVISION_RETENTION_DAYS + 5))
        recent_ts = format_utc(utc_now() - timedelta(days=5))

        # Age all revisions (except version 4 of Task A, which is recent and outside the top 20).
        with self.db.transaction() as session:
            session.execute(update(TaskRevisionRow).values(created_at=old_ts))
            session.execute(update(TaskRevisionRow).where(TaskRevisionRow.version == 4).values(created_at=recent_ts))
            session.execute(update(KnowledgeRevisionRow).values(created_at=old_ts))

        removed = prune_revisions(self.db, keep_latest=REVISION_KEEP_LATEST, keep_days=REVISION_RETENTION_DAYS)
        # Task A: latest 20 (v6..v25) protected + v4 is recent -> v1, v2, v3, v5 deleted (4 rows)
        # Task B: 5 revisions -> all 5 within latest 20 -> 0 deleted
        # Knowledge: 23 revisions -> latest 20 (versions 4..23) protected -> versions 1, 2, 3 deleted (3 rows)
        self.assertEqual(removed, 7)

        with self.db.read() as session:
            revs_a = list(
                session.scalars(
                    select(TaskRevisionRow.version)
                    .where(TaskRevisionRow.task_id == 1)
                    .order_by(TaskRevisionRow.version.asc())
                )
            )
            revs_b = list(
                session.scalars(
                    select(TaskRevisionRow.version)
                    .where(TaskRevisionRow.task_id == 2)
                    .order_by(TaskRevisionRow.version.asc())
                )
            )
            revs_k = list(
                session.scalars(
                    select(KnowledgeRevisionRow.version)
                    .where(KnowledgeRevisionRow.knowledge_id == know.id)
                    .order_by(KnowledgeRevisionRow.version.asc())
                )
            )

        self.assertEqual(revs_a, [4, *range(6, 26)])
        self.assertEqual(revs_b, list(range(1, 6)))
        self.assertEqual(revs_k, list(range(4, 24)))
