"""A Chat and a Job each own one conversation: its messages and Agent requests exist exactly as long as they do."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pytest
from sqlalchemy import func, select

from towaflow.database import Database
from towaflow.database.tables import ChatRow, ConversationRow, JobRow, MessageRow
from towaflow.services.chats import ChatService
from towaflow.services.jobs import JobService
from towaflow.services.queues import QueueService
from towaflow.services.tasks import TaskService
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_conversation


class ConversationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.database = Database.create(Path(self.temporary.name) / "towaflow.db")
        self.addCleanup(self.database.close)
        WorkspaceService(self.database).create(name="demo", display_name="Demo")
        self.chats, self.jobs = ChatService(self.database), JobService(self.database)
        self.tasks, self.queues = TaskService(self.database), QueueService(self.database)

    def counts(self) -> tuple[int, int]:
        """(conversations, messages), and the conversations nobody owns."""
        with self.database.read() as session:
            conversations = session.scalar(select(func.count(ConversationRow.id)))
            messages = session.scalar(select(func.count(MessageRow.id)))
            owned = {r.conversation_id for r in session.scalars(select(JobRow))}
            owned |= {r.conversation_id for r in session.scalars(select(ChatRow))}
            orphans = [c for c in session.scalars(select(ConversationRow.id)) if c not in owned]
            self.assertEqual(orphans, [])  # no conversation without its Chat or Job
            return conversations, messages

    def add_job(self):
        task = self.tasks.create("demo", title="T", content="c")
        queue = self.queues.create("demo", name="Q")
        return task, self.jobs.create("demo", task_number=task.number, queue_number=queue.number)

    def test_a_chat_takes_its_conversation_and_messages_with_it(self):
        chat = self.chats.create("demo")
        self.chats.add_message("demo", chat.number, role="user", text="hello")
        self.assertEqual(self.counts(), (1, 1))

        self.chats.delete("demo", chat.number)

        self.assertEqual(self.counts(), (0, 0))

    def test_a_job_takes_its_conversation_and_messages_with_it(self):
        _, job = self.add_job()
        with self.database.transaction() as session:
            row = session.scalar(select(JobRow).where(JobRow.number == job.number))
            session.add(
                MessageRow(conversation_id=row.conversation_id, role="user", kind="text", content="x", created_at="t")
            )
        self.assertEqual(self.counts(), (1, 1))

        self.jobs.delete("demo", job.number)

        self.assertEqual(self.counts(), (0, 0))

    def test_deleting_a_task_removes_the_conversation_of_a_job_that_never_started_only(self):
        task, job = self.add_job()
        self.tasks.delete("demo", task.number)  # a queued Job goes with its Task
        self.assertEqual(self.counts(), (0, 0))
        self.assertEqual(job.number, 1)

    def test_every_chat_and_job_has_a_conversation_of_its_own(self):
        a, b = self.chats.create("demo"), self.chats.create("demo")
        _, job = self.add_job()
        self.assertEqual(self.counts()[0], 3)
        with self.database.read() as session:
            kinds = sorted(session.scalars(select(ConversationRow.kind)))
        self.assertEqual(kinds, ["chat", "chat", "job"])
        self.assertNotEqual(a.number, b.number)
        self.assertEqual(job.number, 1)

    def test_chat_and_job_messages_tail_and_before_id_pagination(self):
        from towaflow.services.job_messages import JobMessageService

        chat = self.chats.create("demo")
        created = [self.chats.add_message("demo", chat.number, role="user", text=f"m{i}") for i in range(5)]

        latest, has_more = self.chats.messages("demo", chat.number, limit=2, tail=True, with_more=True)
        self.assertTrue(has_more)
        self.assertEqual([m.id for m in latest], [created[3].id, created[4].id])

        earlier, has_more = self.chats.messages("demo", chat.number, limit=2, before_id=latest[0].id, with_more=True)
        self.assertTrue(has_more)
        self.assertEqual([m.id for m in earlier], [created[1].id, created[2].id])

        oldest, has_more = self.chats.messages("demo", chat.number, limit=2, before_id=earlier[0].id, with_more=True)
        self.assertFalse(has_more)
        self.assertEqual([m.id for m in oldest], [created[0].id])

        _, job = self.add_job()
        job_msgs = JobMessageService(self.database)
        with self.database.transaction() as session:
            row = session.scalar(select(JobRow).where(JobRow.number == job.number))
            for i in range(4):
                session.add(
                    MessageRow(
                        conversation_id=row.conversation_id,
                        role="user",
                        kind="text",
                        content=f"j{i}",
                        created_at=f"2026-01-01T00:00:0{i}Z",
                    )
                )
        j_latest, j_more = job_msgs.list("demo", job.number, limit=2, tail=True, with_more=True)
        self.assertTrue(j_more)
        self.assertEqual([m.content for m in j_latest], ["j2", "j3"])
        j_prev, j_more = job_msgs.list("demo", job.number, limit=2, before_id=j_latest[0].id, with_more=True)
        self.assertFalse(j_more)
        self.assertEqual([m.content for m in j_prev], ["j0", "j1"])


if __name__ == "__main__":
    unittest.main()
