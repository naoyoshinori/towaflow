"""End-to-end v1 Job execution with durable preparation-failure artifacts."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from threading import Event

from sqlalchemy import select

from .agent_runtime import AgentRuntime, AgentRuntimeError
from ..infra.clock import now_utc
from ..infra.job_artifacts import (
    JobArtifactError,
    approved_path,
    preparation_failure,
    resolve_artifact_directory,
    write_summary,
)
from ..services.job_directory import JobDirectoryError, job_directory_optional
from ..services.jobs import end_job
from ..database import Database
from ..database.tables import JobRow, WorkspaceRow
from ..execution.process_runner import ProcessRunner
from .workflow_runtime import WorkflowRuntime, WorkflowRuntimeError


class JobExecutionRuntime:
    def __init__(
        self,
        database: Database,
        *,
        agent_runtime=None,
        workflow_runtime=None,
        runner: ProcessRunner | None = None,
        towaflow_home: Path | None = None,
    ):
        self.database = database
        self.towaflow_home = towaflow_home or database.path.parent
        self.agent_runtime = agent_runtime or AgentRuntime(database, runner=runner, towaflow_home=self.towaflow_home)
        self.workflow_runtime = workflow_runtime or WorkflowRuntime(
            database, runner=runner, towaflow_home=self.towaflow_home
        )

    def execute(self, workspace_name: str, job_number: int, *, cancel: Event | None = None):
        try:
            agent_result = self.agent_runtime.execute(workspace_name, job_number, cancel=cancel)
        except AgentRuntimeError as exc:
            self._record_preparation_failure(workspace_name, job_number, str(exc))
            raise
        if self._state(workspace_name, job_number) == "verifying":
            try:
                return agent_result, self.workflow_runtime.execute(workspace_name, job_number, cancel=cancel)
            except WorkflowRuntimeError as exc:
                self._record_workflow_failure(workspace_name, job_number, str(exc))
                raise
        return agent_result, None

    def _state(self, workspace_name, job_number) -> str | None:
        with self.database.read() as session:
            workspace = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
            if workspace is None:
                return None
            return session.scalar(
                select(JobRow.state).where(JobRow.workspace_id == workspace.id, JobRow.number == job_number)
            )

    def _record_preparation_failure(self, workspace_name, job_number, message):
        with self.database.transaction() as session:
            workspace = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
            if workspace is None:
                return
            job = session.scalar(select(JobRow).where(JobRow.workspace_id == workspace.id, JobRow.number == job_number))
            if job is None or job.state != "running":
                return
            try:
                work_directory = job_directory_optional(session, workspace, job)
            except JobDirectoryError:
                work_directory = None
            is_docker = workspace.execution_mode == "docker"
            end_job(session, job, expected=("running",), to="failed", exec_result="error")
            if not work_directory and not is_docker:
                return  # nowhere to write the summary; the Job and the Queue show the failure
        # If the folder cannot be written (it is gone, say), the Job and the Queue still show the failure.
        with contextlib.suppress(JobArtifactError):
            preparation_failure(
                work_directory,
                workspace_name,
                job_number,
                message,
                towaflow_home=self.towaflow_home if is_docker else None,
            )

    def _record_workflow_failure(self, workspace_name: str, job_number: int, message: str) -> None:
        with self.database.transaction() as session:
            workspace = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
            if workspace is None:
                return
            job = session.scalar(select(JobRow).where(JobRow.workspace_id == workspace.id, JobRow.number == job_number))
            if job is None or job.state != "verifying":
                return
            try:
                work_directory = job_directory_optional(session, workspace, job)
            except JobDirectoryError:
                work_directory = None
            is_docker = workspace.execution_mode == "docker"
            end_job(session, job, expected=("verifying",), to="failed", workflow_result="failed")
            if not work_directory and not is_docker:
                return
        try:
            artifact_dir = resolve_artifact_directory(
                work_directory,
                workspace_name,
                job_number,
                towaflow_home=self.towaflow_home if is_docker else None,
                create=True,
            )
            summary_path = approved_path(artifact_dir, "summary.json")
            payload: dict = {}
            if summary_path.is_file():
                try:
                    loaded = json.loads(summary_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        payload = loaded
                except (OSError, ValueError):
                    payload = {}
            payload.update(
                {
                    "state": "failed",
                    "workflow_result": "failed",
                    "finished_at": now_utc(),
                    "error": {"stage": "workflow_preparation", "message": message},
                }
            )
            write_summary(artifact_dir, payload)
        except (JobArtifactError, OSError):
            pass
