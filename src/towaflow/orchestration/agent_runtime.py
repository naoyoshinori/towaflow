"""Execute an approved v1 Agent command for a running Job."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
import secrets
from pathlib import Path
from threading import Event

from sqlalchemy import select

from ..infra.clock import now_utc
from ..services.agent_requests import AgentRequestService
from .agent_turns import AgentTurns
from .execution_target import ExecutionTargetError, directories_match, resolve_workspace_execution_target
from .turn_persistence import (
    append_turn_messages,
    format_turn_messages,
    keep_agent_session_id,
    log_turn_outcome,
)
from .turn_runner import execute_turn
from ..agents.contract import AdapterError, AgentAdapter, AgentSpec, ExecutionTarget, Prepared, Turn, TurnResult
from ..agents.factory import AgentAdapterFactory
from .agent_factory import default_factory
from ..services.instructions import compose
from ..database import Database
from ..services.jobs import JobConflict, JobService, end_job, transition_job
from ..database.tables import AgentPresetRow, AgentToolRow, JobRow, MessageRow, WorkspaceRow
from ..services.reference_errors import missing, unset
from ..infra.logs import event
from ..execution.compose_runtime import compose_requires_work_directory
from ..execution.process_runner import ProcessRunner
from ..services.job_directory import JobDirectoryError, current_directory_optional
from ..infra.job_artifacts import JobArtifactError, resolve_artifact_directory, write_summary
from ..infra.work_directory import WorkDirectoryError, check_work_directory
import contextlib


class AgentRuntimeError(RuntimeError):
    pass


@dataclass(frozen=True)
class _PreparedJobTurn:
    cwd: Path | None
    workspace_name: str
    job_number: int
    spec: AgentSpec
    adapter: AgentAdapter
    prepared: Prepared
    workspace_id: int
    job_id: int
    conversation_id: int
    task_text: str
    instruction_entries: tuple[str, ...]
    execution_target: ExecutionTarget | None = None


class AgentRuntime:
    def __init__(
        self,
        database: Database,
        *,
        runner: ProcessRunner | None = None,
        factory: AgentAdapterFactory | None = None,
        turns: AgentTurns | None = None,
        requests: AgentRequestService | None = None,
        towaflow_home: Path | None = None,
    ):
        self.database = database
        self.requests = requests or (turns.requests if turns else None) or AgentRequestService(database)
        self.turns = turns or AgentTurns(self.requests)
        self.jobs = JobService(database)
        self.factory = factory or default_factory(database, runner, credentials=self.turns.credentials)
        self.towaflow_home = towaflow_home or database.path.parent

    def execute(self, workspace_name: str, job_number: int, *, cancel: Event | None = None) -> TurnResult:
        with self.database.transaction() as session:
            workspace = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
            if workspace is None:
                raise AgentRuntimeError("workspace not found")
            job = session.scalar(select(JobRow).where(JobRow.workspace_id == workspace.id, JobRow.number == job_number))
            if job is None or job.state != "running":
                raise AgentRuntimeError("job must be running")
            if job.preset_id is None:
                raise AgentRuntimeError(unset("Agent Preset", workspace_name, "Job", job_number))
            preset = session.get(AgentPresetRow, job.preset_id)
            if preset is None:
                raise AgentRuntimeError(
                    missing("Agent Preset", workspace_name, "Job", job_number, job.preset_name_snapshot)
                )
            if preset.agent_tool_id is None:
                raise AgentRuntimeError(unset("Agent Tool", workspace_name, "Job", job_number))
            agent_tool = session.get(AgentToolRow, preset.agent_tool_id)
            if agent_tool is None:
                raise AgentRuntimeError(
                    missing("Agent Tool", workspace_name, "Job", job_number, preset.agent_tool_name_snapshot)
                )
            spec = AgentSpec.from_row(agent_tool)
            try:
                raw_directory = current_directory_optional(session, workspace, job)
            except JobDirectoryError as exc:
                raise AgentRuntimeError(str(exc)) from exc
            execution_target: ExecutionTarget | None = None
            if spec.type == "acp":
                use_ws_container = directories_match(workspace.work_directory, raw_directory)
                try:
                    execution_target = resolve_workspace_execution_target(
                        session,
                        workspace,
                        use_workspace_container=use_ws_container,
                    )
                except ExecutionTargetError as exc:
                    raise AgentRuntimeError(str(exc)) from exc
            if raw_directory:
                cwd: Path | None = Path(raw_directory)
            elif execution_target is not None and execution_target.is_docker:
                if compose_requires_work_directory(execution_target.compose_yaml or ""):
                    raise AgentRuntimeError(
                        "this Container Profile references ${TOWAFLOW_WORK_DIR} or ${TOWAFLOW_WORK_DIR_NAME}, "
                        "so the Workspace must configure a work_directory"
                    )
                cwd = None
            else:
                raise AgentRuntimeError("workspace work directory is not configured")
            task_text = self._prompt(job.task_title, job.task_content)
            instruction_entries: list[str] = []
            for link in preset.instructions:
                k_row = link.knowledge
                if k_row is None:
                    continue
                k_text = (k_row.content or "").strip()
                if not k_text:
                    continue
                instruction_entries.append(self._prompt((k_row.title or "").strip(), k_text))
            combined_instructions = "\n\n".join(instruction_entries)
            prompt = compose(combined_instructions, task_text) if combined_instructions else task_text
            try:
                adapter = self.factory.create(spec)
                prepared = adapter.prepare(
                    Turn(
                        spec,
                        prompt,
                        cwd,
                        job.agent_session_id,
                        own_text=task_text,
                        owner_key=("job", job.id),
                        workspace_name=workspace.name,
                        agent_config_name=preset.agent_config_name,
                        execution_target=execution_target,
                    )
                )
            except AdapterError as exc:
                raise AgentRuntimeError(str(exc)) from exc
            job_turn = _PreparedJobTurn(
                cwd=cwd,
                workspace_name=workspace.name,
                job_number=job.number,
                spec=spec,
                adapter=adapter,
                prepared=prepared,
                workspace_id=workspace.id,
                job_id=job.id,
                conversation_id=job.conversation_id,
                task_text=task_text,
                instruction_entries=tuple(instruction_entries),
                execution_target=execution_target,
            )

        session_id, shown = job_turn.prepared.session_id, job_turn.prepared.shown
        if job_turn.cwd is not None:
            try:
                check_work_directory(job_turn.cwd)
            except WorkDirectoryError as exc:
                raise AgentRuntimeError(str(exc)) from exc
        try:
            job_turn.adapter.ensure_runnable(job_turn.spec, execution_target=job_turn.execution_target)
        except AdapterError as exc:
            raise AgentRuntimeError(str(exc)) from exc
        # Everything that can refuse the run has passed: record the work directory and the user messages
        # (instruction template if configured, followed by the Task text). A Job that fails to prepare keeps no message.
        turn_id = secrets.token_hex(8)
        with self.database.transaction() as session:
            job = session.get(JobRow, job_turn.job_id)
            if job is None or job.state != "running":
                raise AgentRuntimeError("job must be running")
            job.work_directory = str(job_turn.cwd) if job_turn.cwd is not None else None
            ts = now_utc()
            for inst_text in job_turn.instruction_entries:
                session.add(
                    MessageRow(
                        conversation_id=job_turn.conversation_id,
                        turn_id=turn_id,
                        role="user",
                        kind="instruction",
                        content=inst_text,
                        payload=None,
                        created_at=ts,
                    )
                )
                session.flush()
            if job_turn.task_text:
                session.add(
                    MessageRow(
                        conversation_id=job_turn.conversation_id,
                        turn_id=turn_id,
                        role="user",
                        kind="text",
                        content=job_turn.task_text,
                        created_at=ts,
                    )
                )
        try:
            artifact_dir = resolve_artifact_directory(
                str(job_turn.cwd) if job_turn.cwd is not None else None,
                job_turn.workspace_name,
                job_turn.job_number,
                towaflow_home=self.towaflow_home,
                create=True,
            )
        except JobArtifactError as exc:
            raise AgentRuntimeError(str(exc)) from exc
        who: dict[str, Any] = {
            "workspace": job_turn.workspace_name,
            "job": job_turn.job_number,
            "agent": job_turn.spec.name,
            "session_id": session_id,
        }
        event("agent", "Agent command started", **who, command=shown)

        def record(result: TurnResult, persist_result: TurnResult) -> None:
            """The outcome is stored before the live stream ends: a client that reads the last event finds it."""
            nonlocal session_id
            session_id = result.session_id or session_id  # an Agent that issues its own session ID
            log_turn_outcome(who, result)
            standing = self._record(
                job_turn.workspace_name, job_turn.job_number, persist_result, session_id, turn_id=turn_id
            )
            if standing != "deleted":
                self._write_summary(
                    artifact_dir,
                    job_turn.workspace_name,
                    job_turn.job_number,
                    job_turn.spec.name,
                    session_id,
                    result,
                    standing,
                )

        return self._run_turn(
            job_turn.adapter,
            job_turn.prepared,
            cancel,
            job_turn.workspace_name,
            job_turn.job_number,
            job_turn.workspace_id,
            job_turn.job_id,
            job_turn.conversation_id,
            turn_id,
            job_turn.spec.name,
            record,
        )

    def _run_turn(
        self,
        adapter: AgentAdapter,
        prepared: Prepared,
        cancel: Event | None,
        name: str,
        number: int,
        workspace_id: int,
        job_id: int,
        conversation_id: int,
        turn_id: str,
        agent_name: str,
        record: Callable[[TurnResult, TurnResult], None] | None = None,
    ) -> TurnResult:
        """Run the Agent with live events and its requests recorded. While waiting for a person the Job is
        `user_input_required` and the Queue stays `running`; this worker carries on after the reply."""

        def waiting() -> None:
            self.jobs.await_user(name, number)

        def settled() -> None:
            self.jobs.user_answered(name, number)

        def after_requests_closed() -> None:
            # Put the Job back to `running` if it was waiting (its outcome is recorded next).
            with contextlib.suppress(JobConflict):
                self.jobs.user_answered(name, number)

        def persist(result: TurnResult | None, persist_result: TurnResult | None, _failure: str | None) -> None:
            if record is not None and result is not None and persist_result is not None:
                record(result, persist_result)  # saved first, before the last event

        result = execute_turn(
            database=self.database,
            turns=self.turns,
            requests=self.requests,
            owner="job",
            owner_id=job_id,
            workspace_id=workspace_id,
            workspace_name=name,
            number=number,
            conversation_id=conversation_id,
            turn_id=turn_id,
            cwd=prepared.cwd,
            agent_name=agent_name,
            adapter=adapter,
            prepared=prepared,
            cancel=cancel,
            on_decided=settled,
            on_session=keep_agent_session_id(self.database, "job", job_id),
            on_waiting=waiting,
            on_settled=settled,
            on_after_requests_closed=after_requests_closed,
            on_persist=persist,
        )
        if result is None:
            raise AgentRuntimeError("turn returned no result")
        return result

    def _record(
        self,
        workspace_name: str,
        job_number: int,
        result: TurnResult,
        session_id: str | None,
        *,
        turn_id: str | None = None,
    ) -> str | None:
        """Store the outcome. Returns None when it was stored, or the state the Job already has when it was not: a
        Job that left `running` meanwhile (the Queue was cancelled) keeps that outcome, and a late result never
        overwrites it."""
        with self.database.transaction() as session:
            workspace = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
            if workspace is None:
                return "deleted"
            job = session.scalar(select(JobRow).where(JobRow.workspace_id == workspace.id, JobRow.number == job_number))
            if job is None:
                return "deleted"
            if job.state != "running":
                return job.state  # the Queue was cancelled while the Agent ran: that outcome stands
            if result.status == "exited" and result.exit_code == 0 and job.agent_session_id is None:
                job.agent_session_id = session_id  # kept only after the first invocation succeeded
            if result.status == "exited" and result.exit_code == 0:
                if job.workflow_id is not None:
                    transition_job(session, job, expected=("running",), to="verifying", exec_result="ok")
                else:
                    end_job(session, job, expected=("running",), to="completed", exec_result="ok")
            else:
                exec_result = (
                    "timeout"
                    if result.status == "timeout"
                    else "cancelled"
                    if result.status == "cancelled"
                    else "error"
                )
                end_job(
                    session,
                    job,
                    expected=("running",),
                    to="cancelled" if result.status == "cancelled" else "failed",
                    exec_result=exec_result,
                )
            replies = format_turn_messages(
                result,
                keep_partial_on_failure=True,
                skip_redundant_reason=True,
                redact_failure=True,
            )
            append_turn_messages(session, job.conversation_id, replies, turn_id=turn_id)
            return None

    @staticmethod
    def _prompt(title: str | None, content: str | None) -> str:
        return "\n\n".join(part for part in (title or "", content or "") if part)

    @staticmethod
    def _write_summary(
        path: Path,
        workspace: str,
        number: int,
        agent: str,
        session_id: str | None,
        result: TurnResult,
        standing: str | None = None,
    ) -> None:
        payload = {
            "workspace_name": workspace,
            "job_number": number,
            "agent_tool_name": agent,
            "agent_session_id": session_id,
            "state": standing
            or (
                "completed"
                if result.status == "exited" and result.exit_code == 0
                else ("cancelled" if result.status == "cancelled" else "failed")
            ),
            "agent_result": ("passed" if result.status == "exited" and result.exit_code == 0 else result.status),
            "exec_result": "ok" if result.status == "exited" and result.exit_code == 0 else result.status,
            "agent_exit_code": result.exit_code,
            "reason": result.reason,
            "finished_at": now_utc(),
            "available_logs": [],
        }
        write_summary(path, payload)
