"""Execute an approved v1 Workflow command for a verifying Job."""

from __future__ import annotations

from typing import Any
import json
import logging
from pathlib import Path
from threading import Event

from sqlalchemy import select

from ..infra.clock import now_utc
from ..execution.command_runner import CommandExecutionError, CommandExecutionSpec, CommandRunner, OutputPolicy
from ..services.workflows import DEFAULT_WORKFLOW_TIMEOUT_SEC
from ..infra.job_artifacts import (
    ConsoleLog,
    JobArtifactError,
    approved_path,
    fallback_workflow_directory,
    resolve_artifact_directory,
    write_summary,
)
from ..services.job_directory import JobDirectoryError, job_directory_optional
from ..services.jobs import end_job
from ..database import Database
from ..database.tables import JobRow, WorkflowRow, WorkspaceRow
from ..infra.logs import duration_text, event
from ..execution.process_registry import ProcessRegistry
from ..execution.process_runner import ProcessResult, ProcessRunner
from ..services.reference_errors import missing
from ..infra.work_directory import WorkDirectoryError, check_work_directory


class WorkflowRuntimeError(RuntimeError):
    pass


class WorkflowRuntime:
    def __init__(self, database: Database, *, runner: ProcessRunner | None = None, towaflow_home: Path | None = None):
        self.database = database
        self.runner = runner or ProcessRunner(registry=ProcessRegistry(database))
        self.command_runner = CommandRunner(self.runner)
        self.towaflow_home = towaflow_home or database.path.parent

    def execute(self, workspace_name: str, job_number: int, *, cancel: Event | None = None) -> ProcessResult | None:
        with self.database.transaction() as session:
            workspace = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
            if workspace is None:
                raise WorkflowRuntimeError("workspace not found")
            job = session.scalar(select(JobRow).where(JobRow.workspace_id == workspace.id, JobRow.number == job_number))
            if job is None or job.state != "verifying":
                raise WorkflowRuntimeError("job must be verifying")
            if job.workflow_id is None:  # no Workflow: there is nothing to run, so the Job is done
                end_job(session, job, expected=("verifying",), to="completed", workflow_result=None)
                return None
            workflow = session.get(WorkflowRow, job.workflow_id)
            if workflow is None:
                raise WorkflowRuntimeError(
                    missing("Workflow", workspace_name, "Job", job_number, job.workflow_name_snapshot)
                )
            try:
                raw_directory = job_directory_optional(session, workspace, job)
            except JobDirectoryError as exc:
                raise WorkflowRuntimeError(str(exc)) from exc
            artifact_work_dir: str | None = raw_directory
            if raw_directory:
                effective_cwd = Path(raw_directory)
            elif workspace.execution_mode == "docker":
                try:
                    effective_cwd = fallback_workflow_directory(self.towaflow_home, workspace.name, create=True)
                except JobArtifactError as exc:
                    raise WorkflowRuntimeError(str(exc)) from exc
            else:
                raise WorkflowRuntimeError("workspace work directory is not configured")
            spec = CommandExecutionSpec(
                owner=f"Workflow {workflow.name!r}",
                command=workflow.command,
                options=workflow.options,
                kind="workflow",
                variables={"work_directory": str(effective_cwd)},
                cwd=effective_cwd,
                timeout_sec=workflow.timeout_sec or DEFAULT_WORKFLOW_TIMEOUT_SEC,
                purpose="workflow",
            )
            try:
                prepared = self.command_runner.prepare(spec)
            except CommandExecutionError as exc:
                raise WorkflowRuntimeError(str(exc)) from exc
            details = effective_cwd, artifact_work_dir, workspace.name, job.number, workflow, prepared

        cwd, artifact_work_dir, name, number, workflow, prepared = details
        try:
            check_work_directory(cwd)
            artifact_dir = resolve_artifact_directory(
                artifact_work_dir, name, number, towaflow_home=self.towaflow_home, create=True
            )
        except (WorkDirectoryError, JobArtifactError) as exc:
            raise WorkflowRuntimeError(str(exc)) from exc
        try:
            self.command_runner.ensure_runnable(prepared.command, prepared.owner)
        except CommandExecutionError as exc:
            raise WorkflowRuntimeError(str(exc)) from exc
        who: dict[str, Any] = {"workspace": name, "job": number, "workflow": workflow.name}
        event("workflow", "Workflow started", **who, command=prepared.shown)
        console = ConsoleLog(artifact_dir)
        result = self.command_runner.execute(
            prepared,
            output=OutputPolicy(retain_bytes=0, log_file=console),
            cancel=cancel,
        )
        ok = result.status == "exited" and result.exit_code == 0
        event(
            "workflow",
            "Workflow finished" if ok else "Workflow failed",
            level=logging.INFO if ok else logging.WARNING,
            **who,
            status=result.status,
            exit_code=result.exit_code,
            duration=duration_text(result.duration_sec),
            reason=result.reason,
        )
        recorded = self._record(name, number, result)
        if recorded is not None:
            final_state, final_wf_result = recorded
            self._update_summary(
                artifact_dir,
                workflow.name,
                result,
                console.filenames,
                state=final_state,
                workflow_result=final_wf_result,
            )
        return result

    def _record(self, workspace_name: str, job_number: int, result: ProcessResult) -> tuple[str, str | None] | None:
        """Store the outcome and return the authoritative `(state, workflow_result)` (or None if deleted).
        When the Job is no longer `verifying` (e.g. cancelled meanwhile), its existing outcome stands and is
        returned so `summary.json` records the workflow log without contradicting the DB state."""
        with self.database.transaction() as session:
            workspace = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
            if workspace is None:
                return None
            job = session.scalar(select(JobRow).where(JobRow.workspace_id == workspace.id, JobRow.number == job_number))
            if job is None:
                return None
            if job.state != "verifying":
                return (job.state, job.workflow_result)
            if result.status == "exited" and result.exit_code == 0:
                end_job(session, job, expected=("verifying",), to="completed", workflow_result="passed")
            elif result.status == "cancelled":
                end_job(session, job, expected=("verifying",), to="cancelled", workflow_result="cancelled")
            else:
                end_job(session, job, expected=("verifying",), to="failed", workflow_result="failed")
            return (job.state, job.workflow_result)

    @staticmethod
    def _update_summary(
        path: Path,
        name: str,
        result: ProcessResult,
        log_files: list[str],
        *,
        state: str | None = None,
        workflow_result: str | None = None,
    ) -> None:
        summary_path = approved_path(path, "summary.json")
        payload: dict = {}
        if summary_path.is_file():
            try:
                loaded = json.loads(summary_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    payload = loaded
            except (OSError, ValueError):
                payload = {}
        ok = result.status == "exited" and result.exit_code == 0
        default_outcome = "passed" if ok else ("cancelled" if result.status == "cancelled" else "failed")
        default_state = "completed" if ok else ("cancelled" if result.status == "cancelled" else "failed")
        payload.update(
            {
                "workflow_name": name,
                "state": state if state is not None else default_state,
                "workflow_result": workflow_result if workflow_result is not None else default_outcome,
                "workflow_status": result.status,
                "workflow_exit_code": result.exit_code,
                "finished_at": now_utc(),
            }
        )
        logs = set(payload.get("available_logs", []))
        logs.update(log_files)
        payload["available_logs"] = sorted(logs)
        write_summary(path, payload)
