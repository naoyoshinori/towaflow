"""An Agent request that has ended stays ended: a delivery failure or an interruption that arrives after the
request was cancelled, answered or interrupted must not reopen it, or it could be answered again."""

import tempfile
import unittest
from pathlib import Path

import pytest
from sqlalchemy import select

from towaflow.database import Database
from towaflow.database.tables import AgentRequestRow, ConversationRow, WorkspaceRow
from towaflow.infra.clock import now_utc
from towaflow.initialize import initialize_home
from towaflow.services.agent_requests import AgentRequestService

pytestmark = pytest.mark.domain_conversation


class EndStateTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        home = Path(directory.name)
        initialize_home(home)
        self.database = Database(home / "towaflow.db")
        self.addCleanup(self.database.close)
        with self.database.transaction() as session:
            workspace = WorkspaceRow(name="w", display_name="W", created_at=now_utc())
            session.add(workspace)
            session.flush()
            conversation = ConversationRow(workspace_id=workspace.id, kind="job")
            session.add(conversation)
            session.flush()
            self.workspace_id, self.conversation_id = workspace.id, conversation.id
        self.service = AgentRequestService(self.database)

    def open_request(self, name: str, state: str = "delivering") -> int:
        with self.database.transaction() as session:
            row = AgentRequestRow(
                workspace_id=self.workspace_id,
                conversation_id=self.conversation_id,
                kind="permission",
                source="acp",
                session_id="s",
                external_id=name,
                payload="{}",
                state=state,
                created_at=now_utc(),
            )
            session.add(row)
            session.flush()
            return row.id

    def state(self, request_id: int) -> str:
        with self.database.read() as session:
            return session.scalar(select(AgentRequestRow.state).where(AgentRequestRow.id == request_id))

    def test_a_late_delivery_failure_does_not_reopen_a_cancelled_request(self):
        request_id = self.open_request("a")
        with self.database.transaction() as session:
            AgentRequestService.cancel_open_in(session, self.conversation_id)

        self.service.fail(request_id)  # the worker's delivery failed after the cancel

        self.assertEqual(self.state(request_id), "cancelled")

    def test_an_interruption_does_not_change_a_request_that_has_ended(self):
        for ended in ("resolved", "cancelled", "interrupted"):
            with self.subTest(ended=ended):
                request_id = self.open_request(f"b-{ended}", state=ended)
                self.service.interrupt(request_id)
                self.service.fail(request_id)
                self.assertEqual(self.state(request_id), ended)

    def test_a_delivery_failure_still_leaves_an_open_request_open_for_a_retry(self):
        request_id = self.open_request("c")

        self.service.fail(request_id)

        self.assertEqual(self.state(request_id), "delivery_failed")
