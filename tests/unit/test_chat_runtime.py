"""Unit tests for ChatAgentRuntime validation, shutdown, cancellation, and error recovery."""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import pytest
from sqlalchemy import delete, update

from towaflow.database import Database
from towaflow.database.tables import AgentPresetRow, ChatRow, JobRow, QueueRow, WorkspaceRow
from towaflow.initialize import initialize_home
from towaflow.orchestration.chat_runtime import ChatAgentRuntime, ChatAgentUnavailable, ChatExecution
from towaflow.orchestration.turn_runner import finalize_turn
from towaflow.services.agent_tools import AgentToolService
from towaflow.services.chats import ChatService
from towaflow.services.database_hooks import install_database_hooks
from towaflow.services.jobs import JobService
from towaflow.services.presets import PresetService
from towaflow.services.queues import QueueService
from towaflow.services.tasks import TaskService
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_conversation


class ChatRuntimeBranchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        initialize_home(self.root)
        self.db = Database(self.root / "towaflow.db")
        self.addCleanup(self.db.close)
        install_database_hooks(self.db)

        self.work_dir = self.root / "work"
        self.work_dir.mkdir()

        self.workspaces = WorkspaceService(self.db)
        self.agent_tools = AgentToolService(self.db)
        self.presets = PresetService(self.db)
        self.queues = QueueService(self.db)
        self.tasks = TaskService(self.db)
        self.jobs = JobService(self.db)
        self.chats = ChatService(self.db)

        self.ws = self.workspaces.create(name="ws1", display_name="WS1", work_directory=str(self.work_dir))
        self.tool = self.agent_tools.create(
            name="echo-agent",
            display_name="Echo",
            type="command",
            command=sys.executable,
            options='-c "print(1)"',
        )
        self.preset = self.presets.create(name="p1", agent_tool_name=self.tool.name)
        self.queue = self.queues.update(
            self.ws.name, self.queues.list(self.ws.name)[0].number, preset_id=self.preset.id
        )
        self.runtime = ChatAgentRuntime(self.db)

    def _make_completed_job(self):
        task = self.tasks.create(self.ws.name, title="T1", content="Body")
        self.jobs.create(
            self.ws.name,
            task_number=task.number,
            queue_number=self.queue.number,
            preset_id=self.preset.id,
        )
        self.queues.start(self.ws.name, self.queue.number)
        started = self.jobs.begin_next(self.ws.name, self.queue.number)
        assert started is not None
        self.jobs.finish(self.ws.name, started.number, state="completed", exec_result="ok")
        return self.jobs.get(self.ws.name, started.number)

    def test_check_rejects_missing_workspace_chat_job_tool_preset_and_work_directory(self) -> None:
        # Missing workspace and missing chat/job.
        with self.assertRaisesRegex(ChatAgentUnavailable, "workspace not found"):
            self.runtime.check("no-such-ws", 1, "hi")
        with self.assertRaisesRegex(ChatAgentUnavailable, "chat not found"):
            self.runtime.check("ws1", 999, "hi")
        with self.assertRaisesRegex(ChatAgentUnavailable, "job not found"):
            self.runtime.check("ws1", 999, "hi", owner="job")

        # Chat in workspace without work_directory.
        self.workspaces.create(name="ws-nodir", display_name="NoDir", work_directory=None)
        chat_nodir = self.chats.create("ws-nodir", title="NoDir", agent_tool_name=self.tool.name)
        with self.assertRaisesRegex(ChatAgentUnavailable, "work directory is not configured"):
            self.runtime.check("ws-nodir", chat_nodir.number, "hi")

        # Chat whose work_directory was deleted from disk.
        gone_dir = self.root / "gone"
        gone_dir.mkdir()
        self.workspaces.create(name="ws-gone", display_name="Gone", work_directory=str(gone_dir))
        chat_gone = self.chats.create("ws-gone", title="Gone", agent_tool_name=self.tool.name)
        shutil.rmtree(gone_dir)
        with self.assertRaises(ChatAgentUnavailable):
            self.runtime.check("ws-gone", chat_gone.number, "hi")

        # Instructions filtering ignores non-string and blank entries.
        chat_ok = self.chats.create("ws1", title="Inst", agent_tool_name=self.tool.name)
        plan = self.runtime.check(
            "ws1",
            chat_ok.number,
            "hello",
            instructions=["   ", 123, "Be concise"],  # type: ignore[list-item]
        )
        self.assertEqual(plan["instruction_count"], 1)
        self.runtime.release(plan)

    def test_job_followup_check_inherits_queue_preset_and_handles_missing_preset_tool_and_dir(self) -> None:
        job = self._make_completed_job()

        # Clearing job.preset_id falls back to queue.preset_id.
        with self.db.transaction() as session:
            session.execute(update(JobRow).where(JobRow.id == job.id).values(preset_id=None))
        plan = self.runtime.check("ws1", job.number, "follow up", owner="job")
        self.runtime.release(plan)

        # Clearing both job.preset_id and queue.preset_id raises ChatAgentUnavailable.
        with self.db.transaction() as session:
            session.execute(update(QueueRow).where(QueueRow.id == self.queue.id).values(preset_id=None))
        with self.assertRaises(ChatAgentUnavailable):
            self.runtime.check("ws1", job.number, "follow up", owner="job")

        # Preset with unset agent_tool_id, then missing work_directory.
        with self.db.transaction() as session:
            session.execute(update(JobRow).where(JobRow.id == job.id).values(preset_id=self.preset.id))
            session.execute(
                update(AgentPresetRow).where(AgentPresetRow.id == self.preset.id).values(agent_tool_id=None)
            )
        with self.assertRaises(ChatAgentUnavailable):
            self.runtime.check("ws1", job.number, "follow up", owner="job")

        with self.db.transaction() as session:
            session.execute(
                update(AgentPresetRow).where(AgentPresetRow.id == self.preset.id).values(agent_tool_id=self.tool.id)
            )
            session.execute(update(WorkspaceRow).where(WorkspaceRow.id == self.ws.id).values(work_directory=None))
        with self.assertRaises(ChatAgentUnavailable):
            self.runtime.check("ws1", job.number, "follow up", owner="job")

    def test_shutdown_cancel_close_session_runtime_state_and_wait_idle(self) -> None:
        chat = self.chats.create("ws1", title="State", agent_tool_name=self.tool.name)
        job = self._make_completed_job()

        # runtime_state and cancel without owner_id resolve via _owner_id_of (chat, job, missing).
        self.assertEqual(self.runtime.runtime_state("ws1", chat.number)["state"], "idle")
        self.assertEqual(self.runtime.runtime_state("ws1", job.number, owner="job")["state"], "idle")
        self.assertFalse(self.runtime.cancel("ws1", chat.number))
        self.assertFalse(self.runtime.cancel("ws1", job.number, owner="job"))
        self.assertFalse(self.runtime.cancel("no-such-ws", 1))
        self.runtime.close_session(chat.id)

        # _publish_owner_change handles missing notifier and fallback workspace lookup.
        self.runtime._publish_owner_change("chat", "ws1", owner_id=999999)
        self.runtime._publish_owner_change("chat", "no-such-ws", owner_id=999999)
        orig_notifier = getattr(self.db, "notifier", None)
        self.db.notifier = None
        self.addCleanup(lambda: setattr(self.db, "notifier", orig_notifier))
        self.runtime._publish_owner_change("chat", "ws1")

        # Reserved execution without a thread times out wait_idle(0.0) cleanly, and request_shutdown sets cancel.
        plan = self.runtime.check("ws1", chat.number, "hi")
        remaining = self.runtime.wait_idle(timeout=0.0)
        self.assertEqual(remaining, [f"ws1/CHAT#{chat.number}"])

        self.runtime.request_shutdown()
        self.assertTrue(plan["execution"].cancel.is_set())
        self.runtime.release(plan)

        # New check() after shutdown raises ChatAgentUnavailable.
        with self.assertRaisesRegex(ChatAgentUnavailable, "shutting down"):
            self.runtime.check("ws1", chat.number, "after shutdown")

    def test_run_records_system_failure_when_work_dir_disappears_and_callbacks_are_safe(self) -> None:
        ephemeral_dir = self.root / "ephemeral"
        ephemeral_dir.mkdir()
        self.workspaces.create(name="ws-eph", display_name="Eph", work_directory=str(ephemeral_dir))
        chat = self.chats.create("ws-eph", title="CHAT#1", agent_tool_name=self.tool.name)

        plan = self.runtime.check("ws-eph", chat.number, "hello")
        # Remove work_directory after check() so _run() fails inside check_work_directory().
        shutil.rmtree(ephemeral_dir)
        thread = self.runtime.start(plan)
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.runtime.runtime_state("ws-eph", chat.number)["state"], "idle")

        # A visible system error message is stored in the conversation.
        messages = self.chats.messages("ws-eph", chat.number)
        self.assertTrue(any(m.role == "system" and "Agent failed:" in m.content for m in messages))

        # _keep_title ignores whitespace-only title and swallows DB errors.
        keep_title = self.runtime._keep_title(plan, {"workspace": "ws-eph", "chat": chat.number})
        keep_title("   ")
        self.assertEqual(self.chats.get("ws-eph", chat.number).title, "CHAT#1")
        with mock.patch.object(self.db, "transaction", side_effect=RuntimeError("db busy")):
            keep_title("New Title")

        # _keep_idle_tool persists tool call for existing chat and no-ops after deletion.
        keep_idle_tool = self.runtime._keep_idle_tool(plan)
        keep_idle_tool({"call_id": "c1", "tool": "bash", "status": "completed", "title": "echo ok"})
        with self.db.transaction() as session:
            session.execute(delete(ChatRow).where(ChatRow.id == chat.id))
        keep_idle_tool({"call_id": "c2", "tool": "bash", "status": "completed", "title": "ignored"})

        # finalize_turn still releases execution even when record_turn_finished or channel.finish raises.
        chat2 = self.chats.create("ws1", title="EndTurn", agent_tool_name=self.tool.name)
        plan2 = self.runtime.check("ws1", chat2.number, "hi")
        bad_channel = mock.MagicMock()
        bad_channel.finish.side_effect = RuntimeError("channel finish boom")
        plan2["channel"] = bad_channel
        with mock.patch("towaflow.orchestration.turn_runner.record_turn_finished", side_effect=RuntimeError("db boom")):
            finalize_turn(
                database=self.db,
                requests=self.runtime.requests,
                owner=plan2["owner"],
                owner_id=plan2["owner_id"],
                turn_id=plan2.get("turn_id"),
                channel=plan2.get("channel"),
                result=None,
                failure="failed",
                on_release=lambda: self.runtime.release(plan2),
            )
        self.assertNotIn(("chat", "ws1", chat2.number), self.runtime._executions)

        # Dummy ChatExecution check: start() sets cancel immediately if already closed.
        closed_rt = ChatAgentRuntime(self.db)
        plan3 = closed_rt.check("ws1", chat2.number, "hi")
        closed_rt._closed = True
        t3 = closed_rt.start(plan3)
        t3.join(timeout=5)
        self.assertIsInstance(plan3["execution"], ChatExecution)
        self.assertTrue(plan3["execution"].cancel.is_set())

    def test_docker_mode_check_allows_none_work_directory_only_when_profile_does_not_reference_it(self) -> None:
        # Seeded default workspace uses docker + towaflow-antigravity with work_directory=None (mount skipped).
        chat_iso = self.chats.create("default", title="Default", agent_tool_name="antigravity-cli")
        plan = self.runtime.check("default", chat_iso.number, "hello")
        try:
            self.assertIsNone(plan["cwd"])
        finally:
            self.runtime.release(plan)

        # A profile referencing TOWAFLOW_WORK_DIR_NAME outside volumes without work_directory is refused cleanly.
        from towaflow.services.container_profiles import ContainerProfileService

        ContainerProfileService(self.db).create(
            name="requires-workdir",
            display_name="Requires Workdir",
            service="agent",
            compose_yaml=(
                "services:\n  agent:\n    image: alpine\n    working_dir: /workspace/${TOWAFLOW_WORK_DIR_NAME}\n"
            ),
        )
        self.workspaces.create(
            name="ws-docker-req",
            display_name="Docker Req",
            work_directory=None,
            execution_mode="docker",
            container_profile_name="requires-workdir",
        )
        chat_req = self.chats.create("ws-docker-req", title="Requires", agent_tool_name="antigravity-cli")
        with self.assertRaisesRegex(ChatAgentUnavailable, "TOWAFLOW_WORK_DIR"):
            self.runtime.check("ws-docker-req", chat_req.number, "hello")


if __name__ == "__main__":
    unittest.main()
