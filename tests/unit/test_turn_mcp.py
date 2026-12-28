"""Unit tests for TurnMcpDispatcher: all 8 Task and Knowledge routes, 409 snapshots, and SSE events."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

import pytest

from towaflow.database import Database
from towaflow.database.core import create_database
from towaflow.orchestration.turn_mcp import TurnMcpDispatcher
from towaflow.services.chats import ChatService
from towaflow.services.knowledge import KnowledgeService
from towaflow.services.tasks import TaskService
from towaflow.services.workspaces import WorkspaceService

pytestmark = [pytest.mark.domain_agent_acl, pytest.mark.quick]


class _FakeChannel:
    def __init__(self, key: tuple[Any, ...]) -> None:
        self.key = key
        self.events: list[tuple[str, dict[str, Any]]] = []

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        self.events.append((event_type, data))


class _FakeRecorder:
    def __init__(self, workspace_name: str, key: tuple[Any, ...]) -> None:
        self.workspace_name = workspace_name
        self.kind = key[0]
        self.agent_name = "test-agent"
        self.channel = _FakeChannel(key)


class TurnMcpDispatcherTests(unittest.TestCase):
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
        self.chats = ChatService(self.db)
        self.tasks = TaskService(self.db)
        self.knowledge = KnowledgeService(self.db)
        self.dispatcher = TurnMcpDispatcher(tasks=self.tasks, knowledge=self.knowledge)

    def _bound_grant(self, key: tuple[Any, ...] = ("job", "alpha", 1)) -> tuple[_FakeRecorder, _FakeRecorder]:
        recorder = _FakeRecorder("alpha", key)
        return recorder, recorder

    def test_task_crud_chat_only_filter_conflict_snapshot_and_events(self) -> None:
        chat = self.chats.create("alpha")
        self.tasks.create("alpha", title="Unrelated task", content="outside chat")

        grant, recorder = self._bound_grant(("chat", "alpha", chat.number))
        status, created = self.dispatcher.dispatch(
            grant, "POST", "/tasks", {"title": "Chat task", "content": "v1 body"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(created["version"], 1)
        self.assertEqual(created["chat_number"], chat.number)

        status, listed_all = self.dispatcher.dispatch(grant, "GET", "/tasks", None)
        self.assertEqual(status, 200)
        self.assertEqual(listed_all["total"], 2)

        status, listed_chat = self.dispatcher.dispatch(grant, "GET", "/tasks?chat_only=true", None)
        self.assertEqual(status, 200)
        self.assertEqual(listed_chat["total"], 1)
        self.assertEqual(listed_chat["items"][0]["number"], created["number"])

        status, fetched = self.dispatcher.dispatch(grant, "GET", f"/tasks/{created['number']}", None)
        self.assertEqual(status, 200)
        self.assertEqual(fetched["content"], "v1 body")
        self.assertEqual(fetched["version"], 1)

        status, updated = self.dispatcher.dispatch(
            grant,
            "PATCH",
            f"/tasks/{created['number']}",
            {"expected_version": 1, "status": "in_progress", "content": "v2 body"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["status"], "in_progress")
        self.assertEqual(updated["version"], 2)

        status, conflict = self.dispatcher.dispatch(
            grant,
            "PATCH",
            f"/tasks/{created['number']}",
            {"expected_version": 1, "status": "done"},
        )
        self.assertEqual(status, 409)
        current = conflict["error"]["details"]["current"]
        self.assertEqual(current["version"], 2)
        self.assertEqual(current["status"], "in_progress")
        self.assertEqual(current["content"], "v2 body")

        event_types = [ev[0] for ev in recorder.channel.events]
        self.assertEqual(event_types, ["agent.task.created", "agent.task.updated"])

    def test_knowledge_crud_conflict_snapshot_and_events(self) -> None:
        grant, recorder = self._bound_grant()
        status, created = self.dispatcher.dispatch(
            grant,
            "POST",
            "/knowledge",
            {"type": "note", "title": "Release checklist", "content": "Step 1"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(created["version"], 1)
        kid = created["id"]

        status, listed = self.dispatcher.dispatch(grant, "GET", "/knowledge?type=note&q=Release", None)
        self.assertEqual(status, 200)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], kid)

        status, fetched = self.dispatcher.dispatch(grant, "GET", f"/knowledge/{kid}", None)
        self.assertEqual(status, 200)
        self.assertEqual(fetched["content"], "Step 1")

        status, updated = self.dispatcher.dispatch(
            grant,
            "PATCH",
            f"/knowledge/{kid}",
            {"expected_version": 1, "content": "Step 1\nStep 2"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(updated["version"], 2)

        status, conflict = self.dispatcher.dispatch(
            grant,
            "PATCH",
            f"/knowledge/{kid}",
            {"expected_version": 1, "title": "Stale"},
        )
        self.assertEqual(status, 409)
        current = conflict["error"]["details"]["current"]
        self.assertEqual(current["version"], 2)
        self.assertEqual(current["content"], "Step 1\nStep 2")

        event_types = [ev[0] for ev in recorder.channel.events]
        self.assertEqual(event_types, ["agent.knowledge.created", "agent.knowledge.updated"])
