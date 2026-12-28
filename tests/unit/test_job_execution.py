"""Unit tests for JobExecutionRuntime preparation and workflow failure state transitions."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

import pytest
from sqlalchemy import update

from towaflow.agents.contract import TurnResult
from towaflow.database import Database
from towaflow.database.tables import JobRow, WorkspaceRow
from towaflow.infra.job_artifacts import approved_path, artifact_directory, fallback_artifact_directory
from towaflow.initialize import initialize_home
from towaflow.orchestration.agent_runtime import AgentRuntime, AgentRuntimeError
from towaflow.orchestration.job_execution import JobExecutionRuntime
from towaflow.orchestration.workflow_runtime import WorkflowRuntime, WorkflowRuntimeError
from towaflow.services.agent_tools import AgentToolService
from towaflow.services.job_logs import JobLogService
from towaflow.services.jobs import JobService
from towaflow.services.presets import PresetService
from towaflow.services.queues import QueueService
from towaflow.services.tasks import TaskService
from towaflow.services.workflows import WorkflowService
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_work


class _FailingAgentRuntime:
    def __init__(self, message: str) -> None:
        self.message = message

    def execute(self, workspace_name: str, job_number: int, *, cancel=None):
        raise AgentRuntimeError(self.message)


class _VerifyingAgentRuntime:
    def __init__(self, jobs: JobService) -> None:
        self.jobs = jobs

    def execute(self, workspace_name: str, job_number: int, *, cancel=None):
        self.jobs.begin_workflow(workspace_name, job_number)
        return "agent-ok"


class _FailingWorkflowRuntime:
    def __init__(self, message: str) -> None:
        self.message = message

    def execute(self, workspace_name: str, job_number: int, *, cancel=None):
        raise WorkflowRuntimeError(self.message)


class JobExecutionBranchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        initialize_home(self.root)
        self.db = Database(self.root / "towaflow.db")
        self.addCleanup(self.db.close)
        self.ws_dir = self.root / "ws"
        self.ws_dir.mkdir()

        self.workspaces = WorkspaceService(self.db)
        self.queues = QueueService(self.db)
        self.tasks = TaskService(self.db)
        self.jobs = JobService(self.db)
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
        self.preset = self.presets.create(name="p1", agent_tool_name=self.agent_tool.name)
        self.wf = self.workflows.create(
            workspace_name=self.ws.name,
            name="wf1",
            display_name="WF 1",
            type="command",
            command=sys.executable,
            options='-c "print(1)"',
        )
        self.queue = self.queues.update(
            self.ws.name, self.queues.list(self.ws.name)[0].number, preset_id=self.preset.id
        )

    def _start_job(self, *, workflow_name: str | None = None):
        task = self.tasks.create(self.ws.name, title="Task", content="Body")
        self.jobs.create(
            self.ws.name,
            task_number=task.number,
            queue_number=self.queue.number,
            preset_id=self.preset.id,
            workflow_name=workflow_name,
        )
        self.queues.start(self.ws.name, self.queue.number)
        started = self.jobs.begin_next(self.ws.name, self.queue.number)
        assert started is not None
        return started

    def test_missing_workspace_or_wrong_state_guards_are_noops(self) -> None:
        runtime = JobExecutionRuntime(
            self.db,
            agent_runtime=_FailingAgentRuntime("prep failed"),
            workflow_runtime=_FailingWorkflowRuntime("wf failed"),
        )
        # Missing workspace returns None from _state and does not raise in failure recorders.
        self.assertIsNone(runtime._state("no-such-ws", 1))
        runtime._record_preparation_failure("no-such-ws", 1, "boom")
        runtime._record_workflow_failure("no-such-ws", 1, "boom")

        # Queued (non-running, non-verifying) job is left unchanged by both recorders.
        task = self.tasks.create(self.ws.name, title="Queued", content="Body")
        queued = self.jobs.create(
            self.ws.name, task_number=task.number, queue_number=self.queue.number, preset_id=self.preset.id
        )
        runtime._record_preparation_failure(self.ws.name, queued.number, "boom")
        runtime._record_workflow_failure(self.ws.name, queued.number, "boom")
        self.assertEqual(self.jobs.get(self.ws.name, queued.number).state, "queued")

    def test_workflow_failure_writes_summary_when_missing_non_dict_or_corrupt(self) -> None:
        cases = (
            ("missing", None),
            ("non_dict_json", "[1, 2, 3]"),
            ("corrupt_json", "{not valid json"),
        )
        for label, initial_summary in cases:
            with self.subTest(case=label):
                job = self._start_job(workflow_name=self.wf.name)
                art_dir = artifact_directory(self.ws_dir, self.ws.name, job.number, create=True)
                summary_path = approved_path(art_dir, "summary.json")
                if initial_summary is not None:
                    summary_path.write_text(initial_summary, encoding="utf-8")

                runtime = JobExecutionRuntime(
                    self.db,
                    agent_runtime=_VerifyingAgentRuntime(self.jobs),
                    workflow_runtime=_FailingWorkflowRuntime(f"wf prep failed: {label}"),
                )
                with self.assertRaisesRegex(WorkflowRuntimeError, label):
                    runtime.execute(self.ws.name, job.number)

                failed = self.jobs.get(self.ws.name, job.number)
                self.assertEqual(failed.state, "failed")
                self.assertEqual(failed.workflow_result, "failed")

                payload = json.loads(summary_path.read_text(encoding="utf-8"))
                self.assertEqual(payload["state"], "failed")
                self.assertEqual(payload["workflow_result"], "failed")
                self.assertEqual(payload["error"]["stage"], "workflow_preparation")
                self.assertIn(label, payload["error"]["message"])

    def test_workflow_failure_still_marks_job_failed_when_work_dir_unconfigured_or_unwritable(self) -> None:
        # 1) Unconfigured work_directory triggers JobDirectoryError inside _record_workflow_failure.
        job1 = self._start_job(workflow_name=self.wf.name)
        with self.db.transaction() as session:
            session.execute(update(WorkspaceRow).where(WorkspaceRow.id == self.ws.id).values(work_directory=None))

        runtime = JobExecutionRuntime(
            self.db,
            agent_runtime=_VerifyingAgentRuntime(self.jobs),
            workflow_runtime=_FailingWorkflowRuntime("missing work dir"),
        )
        with self.assertRaises(WorkflowRuntimeError):
            runtime.execute(self.ws.name, job1.number)

        failed1 = self.jobs.get(self.ws.name, job1.number)
        self.assertEqual(failed1.state, "failed")
        self.assertEqual(failed1.workflow_result, "failed")

        # 2) Unwritable work_directory suppresses artifact OSError/JobArtifactError while still failing the Job.
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("permission checks are bypassed when running as root")

        ro_dir = self.root / "ro_ws"
        ro_dir.mkdir()
        with self.db.transaction() as session:
            session.execute(
                update(WorkspaceRow).where(WorkspaceRow.id == self.ws.id).values(work_directory=str(ro_dir))
            )
        job2 = self._start_job(workflow_name=self.wf.name)
        ro_dir.chmod(0o500)
        self.addCleanup(lambda: ro_dir.chmod(0o700))

        with self.assertRaises(WorkflowRuntimeError):
            runtime.execute(self.ws.name, job2.number)

        failed2 = self.jobs.get(self.ws.name, job2.number)
        self.assertEqual(failed2.state, "failed")
        self.assertEqual(failed2.workflow_result, "failed")

    def test_preparation_failure_marks_running_job_failed_and_writes_artifact(self) -> None:
        job = self._start_job()
        runtime = JobExecutionRuntime(
            self.db,
            agent_runtime=_FailingAgentRuntime("agent command missing"),
            workflow_runtime=_FailingWorkflowRuntime("unused"),
        )
        with self.assertRaisesRegex(AgentRuntimeError, "agent command missing"):
            runtime.execute(self.ws.name, job.number)

        failed = self.jobs.get(self.ws.name, job.number)
        self.assertEqual(failed.state, "failed")
        self.assertEqual(failed.exec_result, "error")
        summary_path = approved_path(
            artifact_directory(self.ws_dir, self.ws.name, job.number, create=False), "summary.json"
        )
        self.assertTrue(summary_path.is_file())

    def test_docker_workspace_without_work_directory_runs_job_and_workflow_with_towaflow_home_fallback_logs(
        self,
    ) -> None:
        # Seeded 'default' workspace is docker + towaflow-antigravity + work_directory=None.
        wf = self.workflows.create(
            workspace_name="default",
            name="wf-iso",
            display_name="WF Iso",
            type="command",
            command=sys.executable,
            options='-c "import os, sys; print(os.getcwd()); print(sys.argv[1])" {{ work_directory }}',
        )
        task = self.tasks.create("default", title="Iso Task", content="Run isolated")
        self.jobs.create("default", task_number=task.number, queue_number=1, workflow_name=wf.name)
        self.queues.start("default", 1)
        started = self.jobs.begin_next("default", 1)
        assert started is not None

        class _StubAdapter:
            issues_session_id = True
            request_source = "acp"

            def ensure_runnable(self, _spec, execution_target=None) -> None:
                assert execution_target is not None and execution_target.is_docker

            def prepare(self, turn):
                assert turn.cwd is None

                class _Prepared:
                    cwd = None
                    shown = "agy acp"
                    session_id = "iso-sess"
                    container_mode = True

                    def run(self, _observer, _cancel=None):
                        return TurnResult("exited", 0, "done", "", 0.01, None, "iso-sess")

                return _Prepared()

            def deliver(self, *_args):
                pass

            def is_pending(self, *_args):
                return False

        class _StubFactory:
            def create(self, _spec):
                return _StubAdapter()

        agent_rt = AgentRuntime(self.db, factory=_StubFactory(), towaflow_home=self.root)  # type: ignore[arg-type]
        wf_rt = WorkflowRuntime(self.db, towaflow_home=self.root)
        runtime = JobExecutionRuntime(self.db, agent_runtime=agent_rt, workflow_runtime=wf_rt, towaflow_home=self.root)

        runtime.execute("default", started.number)

        completed = self.jobs.get("default", started.number)
        self.assertEqual(completed.state, "completed")
        self.assertEqual(completed.exec_result, "ok")
        self.assertEqual(completed.workflow_result, "passed")
        # JobRow.work_directory stays None (never polluted with $TOWAFLOW_HOME path).
        with self.db.read() as session:
            row = session.get(JobRow, completed.id)
            assert row is not None
            self.assertIsNone(row.work_directory)

        # Logs and summary live under $TOWAFLOW_HOME/workspaces/default/logs/<job_number>/ and remain readable.
        expected_dir = fallback_artifact_directory(self.root, "default", started.number, create=False)
        self.assertTrue((expected_dir / "summary.json").is_file())
        self.assertTrue((expected_dir / "workflow.log").is_file())

        logs = JobLogService(self.workspaces, self.jobs, towaflow_home=self.root)
        summary_chunk = logs.read("default", started.number, source="summary")
        self.assertEqual(json.loads(summary_chunk.text)["state"], "completed")
        wf_chunk = logs.read("default", started.number, source="workflow")
        self.assertIn(str((self.root / "workspaces" / "default" / "work").resolve()), wf_chunk.text)

    def test_docker_workspace_without_work_directory_writes_preparation_failure_to_towaflow_home_fallback(self) -> None:
        task = self.tasks.create("default", title="Prep Fail Iso", content="Body")
        self.jobs.create("default", task_number=task.number, queue_number=1)
        self.queues.start("default", 1)
        started = self.jobs.begin_next("default", 1)
        assert started is not None

        runtime = JobExecutionRuntime(
            self.db,
            agent_runtime=_FailingAgentRuntime("docker prep failed"),
            workflow_runtime=_FailingWorkflowRuntime("unused"),
            towaflow_home=self.root,
        )
        with self.assertRaisesRegex(AgentRuntimeError, "docker prep failed"):
            runtime.execute("default", started.number)

        failed = self.jobs.get("default", started.number)
        self.assertEqual(failed.state, "failed")
        logs = JobLogService(self.workspaces, self.jobs, towaflow_home=self.root)
        summary = json.loads(logs.read("default", started.number, source="summary").text)
        self.assertEqual(summary["error"]["message"], "docker prep failed")


if __name__ == "__main__":
    unittest.main()
