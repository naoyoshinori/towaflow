"""Unit tests for Batch 1 queue/job execution guards and QueueWorker reservation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pytest
from sqlalchemy import update

from towaflow.database import Database
from towaflow.database.tables import JobRow, QueueRow
from towaflow.infra.concurrency import RunLimiter
from towaflow.orchestration.queue_worker import QueueWorker
from towaflow.services.database_hooks import install_database_hooks
from towaflow.services.job_transitions import JobConflict
from towaflow.services.jobs import JobService
from towaflow.services.queues import QueueConflict, QueueService
from towaflow.services.tasks import TaskService
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_work


class QueueExecutionGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.database = Database.create(Path(self._tmp.name) / "towaflow.db")
        self.addCleanup(self.database.close)
        install_database_hooks(self.database)

        work_dir = Path(self._tmp.name) / "work"
        work_dir.mkdir()
        self.workspaces = WorkspaceService(self.database)
        self.queues = QueueService(self.database)
        self.tasks = TaskService(self.database)
        self.jobs = JobService(self.database)
        self.workspaces.create(name="ws", display_name="WS", work_directory=str(work_dir))

    def _create_two_jobs(self) -> tuple[int, int]:
        t1 = self.tasks.create("ws", title="first")
        t2 = self.tasks.create("ws", title="second")
        j1 = self.jobs.create("ws", task_number=t1.number, queue_number=1)
        j2 = self.jobs.create("ws", task_number=t2.number, queue_number=1)
        return j1.number, j2.number

    def test_queues_start_and_begin_next_reject_when_queue_has_active_job(self) -> None:
        for active_state in ("running", "verifying"):
            with self.subTest(active_state=active_state):
                j1_num, _j2_num = self._create_two_jobs()
                with self.database.transaction() as session:
                    session.execute(
                        update(JobRow).where(JobRow.number == j1_num).values(state=active_state, queue_position=None)
                    )
                    session.execute(update(QueueRow).where(QueueRow.number == 1).values(state="stopped"))

                with self.assertRaises(QueueConflict):
                    self.queues.start("ws", 1)

                with self.database.transaction() as session:
                    session.execute(update(QueueRow).where(QueueRow.number == 1).values(state="running"))

                with self.assertRaises(JobConflict):
                    self.jobs.begin_next("ws", 1)

                with self.database.transaction() as session:
                    session.execute(update(JobRow).values(state="completed", queue_position=None))
                    session.execute(update(QueueRow).where(QueueRow.number == 1).values(state="stopped"))


class QueueWorkerReserveTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.database = Database.create(Path(self._tmp.name) / "towaflow.db")
        self.addCleanup(self.database.close)

    def _make_worker(self, limit: int) -> tuple[QueueWorker, RunLimiter]:
        limiter = RunLimiter()
        worker = QueueWorker(self.database, max_concurrent=limit, limiter=limiter)
        return worker, limiter

    def test_reserve_blocks_second_queue_at_limit_and_releases_on_error(self) -> None:
        worker, limiter = self._make_worker(limit=1)

        with self.assertRaises(RuntimeError), worker.reserve("ws", 1):
            self.assertFalse(limiter.check(("other", 0), limit=1))
            with self.assertRaises(QueueConflict), worker.reserve("ws", 2):
                pass
            raise RuntimeError("queues.start failed")

        # Reservation and limiter slot must be fully released on error
        self.assertTrue(limiter.check(("other", 0), limit=1))
        with worker.reserve("ws", 2):
            self.assertFalse(limiter.check(("other", 0), limit=1))
        self.assertTrue(limiter.check(("other", 0), limit=1))

    def test_reserve_is_idempotent_for_same_queue_while_reserved(self) -> None:
        worker, limiter = self._make_worker(limit=1)
        with worker.reserve("ws", 1):
            self.assertFalse(limiter.check(("other", 0), limit=1))
            with worker.reserve("ws", 1):
                self.assertFalse(limiter.check(("other", 0), limit=1))
        self.assertTrue(limiter.check(("other", 0), limit=1))


if __name__ == "__main__":
    unittest.main()
