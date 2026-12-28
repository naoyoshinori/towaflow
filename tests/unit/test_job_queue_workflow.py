"""Regression tests for Batch 7 (0118): Job / Queue / Workflow / AgentRequest transitions & cleanup."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import pytest

from towaflow.agents.command import CommandAdapter
from towaflow.agents.contract import TurnResult
from towaflow.database import Database
from towaflow.execution.process_runner import ProcessResult, ProcessRunner
from towaflow.initialize import initialize_home
from towaflow.orchestration.agent_runtime import AgentRuntime
from towaflow.orchestration.agent_turns import AgentTurns
from towaflow.orchestration.queue_worker import QueueWorker
from towaflow.orchestration.turn_channel import TurnChannel
from towaflow.orchestration.workflow_runtime import WorkflowRuntime
from towaflow.services.agent_requests import AgentRequest, AgentRequestService
from towaflow.services.agent_tools import AgentToolService
from towaflow.services.jobs import JobService
from towaflow.services.presets import PresetService
from towaflow.services.queues import QueueService
from towaflow.services.tasks import TaskService
from towaflow.services.workflows import WorkflowService
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_work


class JobQueueWorkflowFixesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        initialize_home(self.root)
        self.db = Database(self.root / "towaflow.db")
        self.ws_dir = self.root / "ws"
        self.ws_dir.mkdir()

        self.workspaces = WorkspaceService(self.db)
        self.queues = QueueService(self.db)
        self.tasks = TaskService(self.db)
        self.jobs = JobService(self.db)
        self.requests = AgentRequestService(self.db)
        self.agent_tools = AgentToolService(self.db)
        self.workflows = WorkflowService(self.db)
        self.presets = PresetService(self.db)

        self.ws = self.workspaces.create(name="ws1", display_name="WS 1", work_directory=str(self.ws_dir))
        self.agent_tool = self.agent_tools.create(
            name="echo-agent",
            display_name="Echo",
            type="command",
            command=sys.executable,
            options='-c "print(1)"',
        )
        self.preset = self.presets.create(
            name="p1",
            agent_tool_name=self.agent_tool.name,
        )
        self.queue = self.queues.update(
            self.ws.name, self.queues.list(self.ws.name)[0].number, preset_id=self.preset.id
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _create_running_job(self, *, workflow_name: str | None = None):
        task = self.tasks.create(self.ws.name, title="Task 1", content="Do work")
        self.jobs.create(
            self.ws.name,
            task_number=task.number,
            queue_number=self.queue.number,
            preset_id=self.preset.id,
            workflow_name=workflow_name,
        )
        self.queues.start(self.ws.name, self.queue.number)
        started = self.jobs.begin_next(self.ws.name, self.queue.number)
        self.assertIsNotNone(started)
        return started

    def test_finish_user_input_required_job_stops_queue_requeues_and_cancels_open_requests(self):
        job = self._create_running_job()
        self.assertTrue(self.jobs.await_user(self.ws.name, job.number))
        req_id = self.requests.record(
            "job",
            self.ws.id,
            job.id,
            AgentRequest("permission", "ext-1", "ses-1", {"permission": "bash", "patterns": ["ls"]}),
            source="acp",
        )
        q_waiting = self.queues.get(self.ws.name, self.queue.number)
        self.assertEqual(q_waiting.state, "running")

        ended = self.jobs.finish(self.ws.name, job.number, state="failed", exec_result="error")
        self.assertEqual(ended.state, "failed")

        # 1) Queue transitioned from running -> stopped (with version bump)
        q_after = self.queues.get(self.ws.name, self.queue.number)
        self.assertEqual(q_after.state, "stopped")
        self.assertGreater(q_after.version, q_waiting.version)

        # 2) Open request closed as cancelled
        reqs = self.requests.list("job", self.ws.name, job.number)
        self.assertEqual(len(reqs), 1)
        self.assertEqual(reqs[0].id, req_id)
        self.assertEqual(reqs[0].state, "cancelled")

        # 3) A requeued copy was created at queue_position 0
        all_jobs = self.jobs.list(self.ws.name, queue_number=self.queue.number)
        queued_copies = [j for j in all_jobs.items if j.state == "queued"]
        self.assertEqual(len(queued_copies), 1)
        self.assertEqual(queued_copies[0].queue_position, 0)

    def test_job_and_queue_transitions_bump_version_and_updated_at(self):
        task = self.tasks.create(self.ws.name, title="Version Task", content="Check versions")
        job0 = self.jobs.create(
            self.ws.name, task_number=task.number, queue_number=self.queue.number, preset_id=self.preset.id
        )
        q0 = self.queues.get(self.ws.name, self.queue.number)

        q1 = self.queues.start(self.ws.name, self.queue.number)
        self.assertGreater(q1.version, q0.version)

        job1 = self.jobs.begin_next(self.ws.name, self.queue.number)
        self.assertIsNotNone(job1)
        assert job1 is not None
        self.assertGreater(job1.version, job0.version)

        self.assertTrue(self.jobs.await_user(self.ws.name, job1.number))
        q2 = self.queues.get(self.ws.name, self.queue.number)
        job2 = self.jobs.get(self.ws.name, job1.number)
        self.assertEqual(q2.state, "running")
        self.assertGreater(job2.version, job1.version)

        self.assertTrue(self.jobs.user_answered(self.ws.name, job1.number))
        q3 = self.queues.get(self.ws.name, self.queue.number)
        job3 = self.jobs.get(self.ws.name, job1.number)
        self.assertEqual(q3.state, "running")
        self.assertGreater(job3.version, job2.version)

        q4 = self.queues.stop(self.ws.name, self.queue.number)
        self.assertEqual(q4.state, "stopped")
        self.assertGreater(q4.version, q3.version)

    def test_agent_requests_supports_always_reply_and_cleans_claimed_by(self):
        job = self._create_running_job()
        req1 = self.requests.record(
            "job",
            self.ws.id,
            job.id,
            AgentRequest("permission", "ext-a", "ses-a", {"permission": "bash", "patterns": ["ls"]}),
            source="acp",
        )
        self.requests.resolved_by_agent("ses-a", "ext-a", "always")
        views = {r.id: r for r in self.requests.list("job", self.ws.name, job.number)}
        self.assertEqual(views[req1].state, "resolved")
        self.assertEqual(views[req1].response, {"decision": "allow_always", "remember": False})

        # Verify _claimed_by entries are removed on interrupt() and close_open()
        req2 = self.requests.record(
            "job",
            self.ws.id,
            job.id,
            AgentRequest("permission", "ext-b", "ses-a", {"permission": "bash", "patterns": ["pwd"]}),
            source="acp",
        )
        self.requests._claimed_by[req2] = ("admin", "web-api")
        self.requests.interrupt(req2)
        self.assertNotIn(req2, self.requests._claimed_by)

        req3 = self.requests.record(
            "job",
            self.ws.id,
            job.id,
            AgentRequest("permission", "ext-c", "ses-a", {"permission": "bash", "patterns": ["id"]}),
            source="acp",
        )
        self.requests._claimed_by[req3] = ("admin", "web-api")
        self.requests.close_open("job", job.id, "cancelled")
        self.assertNotIn(req3, self.requests._claimed_by)

    def test_turn_channel_on_end_isolates_callback_exceptions(self):
        channel = TurnChannel(("job", "ws1", 1), CommandAdapter())
        called = []

        def bad_cb():
            called.append("bad")
            raise RuntimeError("boom")

        def good_cb():
            called.append("good")

        channel.on_end(bad_cb)
        channel.on_end(good_cb)
        channel.publish("agent.completed", {})
        self.assertEqual(called, ["bad", "good"])

        # Calling on_end after finished must also not propagate callback errors
        channel.on_end(bad_cb)
        self.assertEqual(called, ["bad", "good", "bad"])

    def test_verifying_recovery_and_worker_safety_net_preserve_exec_result(self):
        wf = self.workflows.create(
            workspace_name=self.ws.name,
            name="wf1",
            display_name="WF 1",
            type="command",
            command=sys.executable,
            options='-c "print(1)"',
        )
        job = self._create_running_job(workflow_name=wf.name)
        self.jobs.begin_workflow(self.ws.name, job.number)
        verifying = self.jobs.get(self.ws.name, job.number)
        self.assertEqual(verifying.state, "verifying")
        self.assertEqual(verifying.exec_result, "ok")

        turns = AgentTurns(self.requests)
        worker = QueueWorker(self.db, turns=turns, jobs=self.jobs, queues=self.queues)
        worker.recover()

        recovered = self.jobs.get(self.ws.name, job.number)
        self.assertEqual(recovered.state, "cancelled")
        self.assertEqual(recovered.exec_result, "ok")
        self.assertEqual(recovered.workflow_result, "cancelled")

        # Now test _execute() safety net when an unexpected exception occurs during verifying
        job2 = self._create_running_job(workflow_name=wf.name)
        self.jobs.begin_workflow(self.ws.name, job2.number)
        with mock.patch.object(worker.execution, "execute", side_effect=RuntimeError("unexpected boom")):
            worker._execute(self.ws.name, job2.number, threading.Event())

        failed = self.jobs.get(self.ws.name, job2.number)
        self.assertEqual(failed.state, "failed")
        self.assertEqual(failed.exec_result, "ok")
        self.assertEqual(failed.workflow_result, "failed")

    def test_workflow_runtime_skips_late_summary_handles_corrupt_json_and_none_guards(self):
        wf_rt = WorkflowRuntime(self.db, runner=ProcessRunner())
        ag_rt = AgentRuntime(self.db, turns=AgentTurns(self.requests))

        # Missing workspace/job must not raise AttributeError
        res_proc = ProcessResult("exited", 0, "", "", 0.1, None)
        self.assertIsNone(wf_rt._record("no-such-ws", 999, res_proc))
        res_turn = TurnResult("exited", 0, "ok", "", 0.1, None, "ses-1")
        self.assertEqual(ag_rt._record("no-such-ws", 999, res_turn, "ses-1"), "deleted")

        # Corrupted summary.json must be safely recovered when updating summary
        art_dir = self.root / "art"
        art_dir.mkdir()
        (art_dir / "summary.json").write_text("{corrupt json", encoding="utf-8")
        wf_rt._update_summary(art_dir, "wf1", res_proc, ["stdout.log"])
        data = json.loads((art_dir / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(data["workflow_result"], "passed")
        self.assertEqual(data["state"], "completed")

        # Late workflow result on an already-cancelled job must NOT overwrite summary.json
        wf = self.workflows.create(
            workspace_name=self.ws.name,
            name="wf2",
            display_name="WF 2",
            type="command",
            command=sys.executable,
            options='-c "print(1)"',
        )
        job = self._create_running_job(workflow_name=wf.name)
        self.jobs.begin_workflow(self.ws.name, job.number)
        # Cancel job before workflow finishes: _record preserves DB cancelled state
        # so summary.json records the log without contradicting DB state.
        self.queues.cancel(self.ws.name, self.queue.number)
        recorded = wf_rt._record(self.ws.name, job.number, res_proc)
        self.assertEqual(recorded, ("cancelled", "cancelled"))
        wf_rt._update_summary(
            art_dir,
            wf.name,
            res_proc,
            ["workflow.log"],
            state=recorded[0],
            workflow_result=recorded[1],
        )
        data2 = json.loads((art_dir / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(data2["state"], "cancelled")
        self.assertEqual(data2["workflow_result"], "cancelled")

    def test_process_runner_cleans_up_child_when_register_raises_after_popen(self):
        spawned_pids: list[int] = []

        class _FailingRegistry:
            def register(self, pid: int, purpose: str):
                spawned_pids.append(pid)
                raise RuntimeError("db locked during register")

            def release(self, record):
                pass

        runner = ProcessRunner(registry=_FailingRegistry())  # type: ignore[arg-type]
        with self.assertRaises(RuntimeError):
            runner.run(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                cwd=self.ws_dir,
            )

        self.assertEqual(len(spawned_pids), 1)
        pid = spawned_pids[0]
        # Verify the spawned child process is no longer alive (killed by finally cleanup).
        try:
            os.kill(pid, 0)
            still_alive = True
        except OSError:
            still_alive = False
        self.assertFalse(still_alive, f"child process {pid} leaked after setup failure")

    def test_read_system_retry_defaults_and_ignores_non_boolean_stored_values(self):
        from towaflow.database.tables import SystemSettingRow
        from towaflow.services.system_settings import SystemSettingsService, read_system_retry

        # Empty table -> both default to True
        with self.db.read() as session:
            self.assertEqual(
                read_system_retry(session),
                {"clear_agent_on_retry": True, "clear_workflow_on_retry": True},
            )

        # Store invalid non-boolean values (int 0/1, string "false", broken JSON)
        with self.db.transaction() as session:
            session.add(SystemSettingRow(key="clear_agent_on_retry", value="0", updated_at="2026-01-01T00:00:00Z"))
            session.add(
                SystemSettingRow(key="clear_workflow_on_retry", value='"false"', updated_at="2026-01-01T00:00:00Z")
            )

        with self.db.read() as session:
            self.assertEqual(
                read_system_retry(session),
                {"clear_agent_on_retry": True, "clear_workflow_on_retry": True},
            )

        # Overwrite with broken JSON and integer 1
        with self.db.transaction() as session:
            session.get(SystemSettingRow, "clear_agent_on_retry").value = "not-json"
            session.get(SystemSettingRow, "clear_workflow_on_retry").value = "1"

        with self.db.read() as session:
            self.assertEqual(
                read_system_retry(session),
                {"clear_agent_on_retry": True, "clear_workflow_on_retry": True},
            )

        # Valid service updates work and reject integers/strings
        svc = SystemSettingsService(self.db)
        self.assertEqual(
            svc.set_retry({"clear_agent_on_retry": False}),
            {"clear_agent_on_retry": False, "clear_workflow_on_retry": True},
        )
        with self.db.read() as session:
            self.assertEqual(
                read_system_retry(session),
                {"clear_agent_on_retry": False, "clear_workflow_on_retry": True},
            )


if __name__ == "__main__":
    unittest.main()
