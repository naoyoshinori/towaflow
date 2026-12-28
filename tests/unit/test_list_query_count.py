"""A list costs the same number of queries for 5 rows as for 50 (no N+1): the views of a page look up their Chats,
Agents, Workflows, Tasks, Queues and Workspaces with one query per table. Queries are counted on the SQLite
connection, whatever code issues them."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import pytest
from sqlalchemy import event, select

from towaflow.database import Database
from towaflow.database.tables import AgentToolRow, JobRow, KnowledgeRow, WorkflowRow, WorkspaceRow
from towaflow.infra.clock import now_utc
from towaflow.services import notifications
from towaflow.services.agent_requests import AgentRequestService
from towaflow.services.chats import ChatService
from towaflow.services.jobs import JobService
from towaflow.services.notifications import NotificationService
from towaflow.services.presets import PresetService
from towaflow.services.queues import QueueService
from towaflow.services.tasks import TaskService
from towaflow.services.tokens import TokenService
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_platform

SMALL, LARGE = 5, 50


class QueryCountTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Database.create(Path(self.temporary.name) / "towaflow.db")
        self.addCleanup(self.database.close)
        self.queries = 0

        def count(*_args) -> None:
            self.queries += 1

        event.listen(self.database._engine, "before_cursor_execute", count)
        self.workspaces = WorkspaceService(self.database)
        self.tasks, self.jobs = TaskService(self.database), JobService(self.database)
        self.queue_service, self.chats = QueueService(self.database), ChatService(self.database)
        self.tokens, self.notices = TokenService(self.database), NotificationService(self.database)
        self.presets = PresetService(self.database)
        self.requests = AgentRequestService(self.database)
        self.initial_presets = len(self.presets.list())
        secret = self.tokens.create(name="everything", role="admin", workspaces=["*"]).secret
        self.principal = self.tokens.authenticate_principal(secret)
        self.made = 0
        self.referred = 0
        self.queue = None

    def make_definitions(self, number: int) -> None:
        """An Agent, a Workflow and a Preset of their own: a list that looks each one up pays for every row."""
        now = now_utc()
        with self.database.transaction() as session:
            session.add(
                AgentToolRow(
                    name=f"agent-{number}",
                    display_name=f"Agent {number}",
                    type="command",
                    config=json.dumps({"command": "x", "options": ""}),
                    created_at=now,
                    updated_at=now,
                )
            )
            workspace_id = session.scalar(select(WorkspaceRow.id).where(WorkspaceRow.name == "w1"))
            session.add(
                WorkflowRow(
                    workspace_id=workspace_id,
                    name=f"flow-{number}",
                    display_name=f"Flow {number}",
                    type="command",
                    config=json.dumps({"command": "x", "options": "", "timeout_sec": 3600}),
                    created_at=now,
                    updated_at=now,
                )
            )
            if number % 2:
                session.add(
                    KnowledgeRow(type="instruction", title=f"I{number}", content="c", created_at=now, updated_at=now)
                )
        knowledge = None
        if number % 2:
            with self.database.read() as session:
                knowledge = session.scalars(select(KnowledgeRow.id).where(KnowledgeRow.title == f"I{number}")).one()
        self.presets.create(
            name=f"Preset {number}",
            agent_tool_name=f"agent-{number}",
            prompt_knowledge_ids=[knowledge] if knowledge is not None else [],
        )

    def grow(self, count: int) -> None:
        """Add `count` Workspaces, Tasks (with a Chat), Jobs, notifications, tokens, Queues and Presets, each Chat,
        Queue and Preset with an Agent, Workflow or Preset of its own."""
        for _ in range(count):
            self.made += 1
            number = self.made
            self.workspaces.create(
                name=f"w{number}",
                display_name=f"W{number}",
            )
            self.tokens.create(name=f"token{number}", role="viewer", workspaces=[f"w{number}"])
        for _ in range(count):
            self.referred += 1
            number = self.referred
            self.make_definitions(number)
            preset = self.presets.list()[-1]
            chat = self.chats.create("w1", agent_tool_name=f"agent-{number}")
            self.tasks.create("w1", title=f"T{number}", content="c", chat_number=chat.number)
            self.queue_service.create("w1", name=f"Q{number}", preset_id=preset.id, workflow_name=f"flow-{number}")
        queue = self.queue or self.queue_service.create("w1", name="Q")
        self.queue = queue
        for _ in range(count):
            task = self.tasks.create("w1", title="J", content="c")
            job = self.jobs.create("w1", task_number=task.number, queue_number=queue.number)
            with self.database.transaction() as session:
                row = session.get(JobRow, job.id)
                notifications.add(session, notifications.JOB_FAILED, {"type": "job", "id": row.id})

    def measure(self, call) -> int:
        self.queries = 0
        call()
        return self.queries

    def lists(self) -> dict:
        return {
            "tasks": lambda: self.tasks.list("w1", page_size=500),
            "jobs": lambda: self.jobs.list("w1", page_size=500),
            "queue jobs": lambda: self.jobs.queue_jobs("w1", self.queue.number),
            "workspaces": lambda: self.workspaces.search("all"),
            "tokens": lambda: self.tokens.search(self.principal),
            "notifications": lambda: self.notices.list(self.principal),
            "chats": lambda: self.chats.list("w1", limit=500),
            "queues": lambda: self.queue_service.list("w1"),
            "presets": lambda: self.presets.list(),
        }

    def test_the_number_of_queries_does_not_grow_with_the_rows(self):
        self.grow(SMALL)
        small = {name: self.measure(call) for name, call in self.lists().items()}
        self.grow(LARGE - SMALL)
        large = {name: self.measure(call) for name, call in self.lists().items()}

        for name in small:
            with self.subTest(list=name):
                self.assertEqual(large[name], small[name], f"{name}: {small[name]} queries for {SMALL} rows")
                self.assertLessEqual(large[name], 12)

    def test_the_lists_still_hold_every_row(self):
        self.grow(SMALL)

        self.assertGreaterEqual(self.tasks.list("w1", page_size=500).total, 2 * SMALL)
        self.assertEqual(self.jobs.list("w1", page_size=500).total, SMALL)
        self.assertEqual(len(self.workspaces.search("all")), SMALL)
        self.assertEqual(len(self.tokens.search(self.principal)), SMALL + 1)
        self.assertGreaterEqual(self.notices.list(self.principal)[1], SMALL)  # the Jobs' own notifications come too
        self.assertGreaterEqual(len(self.chats.list("w1", limit=500)), SMALL)
        self.assertGreaterEqual(len(self.queue_service.list("w1")), SMALL + 1)  # and the default and the Jobs' Queue
        self.assertEqual(len(self.presets.list()), self.initial_presets + SMALL)

    def selects_of(self, call) -> int:
        """The SELECT statements `call` issues (an update issues one UPDATE per row, which is not a lookup)."""
        selects = 0

        def count(_connection, _cursor, statement, *_rest) -> None:
            nonlocal selects
            selects += statement.lstrip().upper().startswith("SELECT")

        event.listen(self.database._engine, "before_cursor_execute", count)
        try:
            call()
        finally:
            event.remove(self.database._engine, "before_cursor_execute", count)
        return selects

    def test_reordering_the_jobs_of_a_queue_reads_the_same_number_of_rows_for_5_and_50_jobs(self):
        def reverse_jobs() -> None:
            numbers = [job.number for job in self.jobs.queue_jobs("w1", self.queue.number) if job.state == "queued"]
            self.jobs.reorder("w1", self.queue.number, list(reversed(numbers)))

        self.grow(SMALL)
        small = self.selects_of(reverse_jobs)
        self.grow(LARGE - SMALL)
        large = self.selects_of(reverse_jobs)

        self.assertEqual(large, small, f"{small} SELECTs for {SMALL} Jobs")
        self.assertLessEqual(large, 12)

    def test_reordering_the_presets_reads_the_same_number_of_rows_for_5_and_50_presets(self):
        def reverse_presets() -> None:
            self.presets.reorder([preset.id for preset in reversed(self.presets.list())])

        self.grow(SMALL)
        small = self.selects_of(reverse_presets)
        self.grow(LARGE - SMALL)
        large = self.selects_of(reverse_presets)

        self.assertEqual(large, small, f"{small} SELECTs for {SMALL} Presets")
        self.assertLessEqual(large, 12)

    def test_open_counts_uses_single_query_for_5_and_50_chats(self):
        self.grow(SMALL)
        small_ids = [chat.id for chat in self.chats.list("w1", limit=500)]
        small_total = self.measure(lambda: self.requests.open_counts("chat", small_ids))
        small_selects = self.selects_of(lambda: self.requests.open_counts("chat", small_ids))
        self.grow(LARGE - SMALL)
        large_ids = [chat.id for chat in self.chats.list("w1", limit=500)]
        large_total = self.measure(lambda: self.requests.open_counts("chat", large_ids))
        large_selects = self.selects_of(lambda: self.requests.open_counts("chat", large_ids))

        self.assertEqual(large_total, small_total)
        self.assertEqual(small_selects, 1)
        self.assertEqual(large_selects, 1)
