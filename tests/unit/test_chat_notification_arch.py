"""Unit tests for chat/notification SSE targeting, TurnChannel snapshot replay, and dismissed notification pruning."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path

import pytest
from sqlalchemy import select

from towaflow.database import Database
from towaflow.database.tables import NotificationRow
from towaflow.orchestration.notifier import ChangeNotifier
from towaflow.orchestration.turn_channel import BUFFER_EVENTS, TurnChannel, stream_events
from towaflow.services.chats import ChatService
from towaflow.services.notifications import JOB_COMPLETED, prune_dismissed
from towaflow.services.notifications import add as add_notification
from towaflow.services.workspaces import WorkspaceService

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_platform]


class ChatNotificationArchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = Database.create(Path(self.tmp.name) / "towaflow.db")
        self.addCleanup(self.database.close)
        from towaflow.services.database_hooks import install_database_hooks

        self.notifier = ChangeNotifier()
        install_database_hooks(self.database, notifier=self.notifier)
        WorkspaceService(self.database).create(name="demo", display_name="Demo")

    def test_message_commit_emits_chat_target_number(self):
        chats = ChatService(self.database)
        chat = chats.create("demo")

        async def _capture():
            loop = asyncio.get_running_loop()
            sub = self.notifier.subscribe(loop)
            try:
                chats.add_message("demo", chat.number, role="user", text="hello")
                return await asyncio.wait_for(sub.queue.get(), timeout=2.0)
            finally:
                sub.close()

        change = asyncio.run(_capture())
        self.assertIsNotNone(change)
        self.assertIn("chats", change.areas)
        self.assertEqual(dict(change.targets), {"chats": (chat.number,)})

    def test_turn_channel_snapshot_restores_full_text_after_buffer_overflow(self):
        channel = TurnChannel(("chat", "demo", 1), adapter=None)
        total = BUFFER_EVENTS + 25
        for i in range(total):
            channel.publish("agent.text.delta", {"part_id": "p1", "text": f"[{i}]"})
        channel.publish("agent.completed")

        async def _collect_frames():
            frames = []
            async for chunk in stream_events(
                channel,
                last_id=None,
                is_disconnected=lambda: False,
                still_valid=lambda: True,
            ):
                frames.append(chunk)
            return frames

        frames = asyncio.run(_collect_frames())
        self.assertTrue(any(f.startswith("event: reset\n") for f in frames))
        snaps = [f for f in frames if f.startswith("event: agent.text.snapshot\n")]
        self.assertEqual(len(snaps), 1)
        deltas = [f for f in frames if f.startswith("event: agent.text.delta\n")]
        self.assertEqual(deltas, [])
        data_line = next(line for line in snaps[0].splitlines() if line.startswith("data: "))
        payload = json.loads(data_line[len("data: ") :])
        self.assertEqual(payload["part_id"], "p1")
        self.assertEqual(payload["text"], "".join(f"[{i}]" for i in range(total)))
        self.assertTrue(any(f.startswith("event: agent.completed\n") for f in frames))

    def test_prune_dismissed_removes_only_old_dismissed_rows(self):
        with self.database.transaction() as session:
            active = add_notification(session, JOB_COMPLETED, {"type": "job", "id": 1})
            recent = add_notification(session, JOB_COMPLETED, {"type": "job", "id": 2})
            recent.dismissed_at = "2099-01-01T00:00:00.000000Z"
            old = add_notification(session, JOB_COMPLETED, {"type": "job", "id": 3})
            old.dismissed_at = "2000-01-01T00:00:00.000000Z"
            session.flush()
            active_id, recent_id, old_id = active.id, recent.id, old.id

        removed = prune_dismissed(self.database, keep_days=30)
        self.assertEqual(removed, 1)
        with self.database.read() as session:
            remaining_ids = set(session.scalars(select(NotificationRow.id)).all())
        self.assertIn(active_id, remaining_ids)
        self.assertIn(recent_id, remaining_ids)
        self.assertNotIn(old_id, remaining_ids)

    def test_chat_user_input_required_notification_syncs_with_open_requests(self):
        from towaflow.database.tables import WorkspaceRow
        from towaflow.infra.auth import everything
        from towaflow.services.agent_requests import AgentRequest, AgentRequestService
        from towaflow.services.notifications import CHAT_USER_INPUT_REQUIRED, NotificationService

        admin = everything("admin")
        chats = ChatService(self.database)
        chat = chats.create("demo")
        requests = AgentRequestService(self.database)
        notifs = NotificationService(self.database)
        with self.database.read() as session:
            ws = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == "demo"))
            ws_id = ws.id

        req_id = requests.record(
            "chat",
            ws_id,
            chat.id,
            AgentRequest("permission", "ext-1", "sess-1", {"permission": "bash", "patterns": []}),
            source="acp",
        )
        items, _ = notifs.list(admin)
        chat_items = [i for i in items if i["kind"] == CHAT_USER_INPUT_REQUIRED]
        self.assertEqual(len(chat_items), 1)
        self.assertEqual(
            chat_items[0]["source"],
            {"type": "chat", "workspace_name": "demo", "chat_number": chat.number},
        )
        self.assertEqual(chat_items[0]["dismiss_policy"], "system")

        # Answering / completing the request automatically dismisses the notification.
        requests.complete(req_id)
        items, _ = notifs.list(admin)
        self.assertEqual([i for i in items if i["kind"] == CHAT_USER_INPUT_REQUIRED], [])


if __name__ == "__main__":
    unittest.main()
