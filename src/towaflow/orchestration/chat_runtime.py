"""Run an interactive Agent turn for a Chat or finished Job conversation and store its reply."""

from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any, Literal, NotRequired, TypedDict

from sqlalchemy import select

from ..agents.contract import AdapterError, AgentAdapter, AgentSpec, Prepared, Turn, TurnResult
from ..agents.factory import AgentAdapterFactory
from ..database import Database
from ..database.tables import AgentPresetRow, AgentToolRow, ChatRow, JobRow, MessageRow, QueueRow, WorkspaceRow
from ..execution.compose_runtime import compose_requires_work_directory
from ..execution.process_runner import ProcessRunner
from ..infra.clock import now_utc
from ..infra.concurrency import KeyedLock, RunLimiter
from ..infra.logs import event
from ..infra.redaction import redact_text
from ..infra.work_directory import WorkDirectoryError, check_work_directory
from ..services.agent_requests import AgentRequestService
from ..services.instructions import compose
from ..services.job_directory import JobDirectoryError, job_directory_optional
from ..services.reference_errors import missing, unset
from ..services.system_settings import DEFAULT_MAX_CONCURRENT_RUNS, read_system_runtime
from .agent_factory import default_factory
from .agent_turns import AgentTurns
from .execution_target import ExecutionTargetError, directories_match, resolve_workspace_execution_target
from .tool_log import upsert_idle_tool_call
from .turn_channel import TurnChannel
from .turn_persistence import (
    append_turn_messages,
    format_turn_messages,
    keep_agent_session_id,
    log_turn_outcome,
    record_turn_started,
)
from .turn_runner import execute_turn, finalize_turn

ConversationOwner = Literal["chat", "job"]
_JOB_PRE_RUN_STATES = frozenset({"queued", "on_hold"})
_JOB_ACTIVE_STATES = frozenset({"running", "verifying", "user_input_required"})


class ChatAgentUnavailable(RuntimeError):
    """The conversation has no usable Agent (not configured, missing definition, no work directory, bad command)."""


class ChatBusy(RuntimeError):
    """The conversation cannot accept a new message right now (previous turn or Job is still active)."""


ConversationAgentUnavailable = ChatAgentUnavailable
ConversationBusy = ChatBusy

#: Default concurrent executions when no override is configured.
MAX_ACTIVE_CHATS = DEFAULT_MAX_CONCURRENT_RUNS


@dataclass
class ChatExecution:
    """One interactive conversation turn running in this process. Live only: nothing here is stored in the Database."""

    workspace: str
    number: int
    owner: ConversationOwner = "chat"
    thread: Thread | None = None
    cancel: Event = field(default_factory=Event)
    started: float = field(default_factory=time.monotonic)
    state: str = "reserved"  # reserved -> running; the entry is removed when the turn is over
    turn_id: str | None = None


class ChatTurnShown(TypedDict):
    agent: str
    session_id: str | None
    command: str


class ChatTurnPlan(TypedDict):
    execution: ChatExecution
    owner: ConversationOwner
    owner_id: int
    chat_id: int
    conversation_id: int
    turn_id: str
    workspace_id: int
    cwd: Path | None
    adapter: AgentAdapter
    prepared: Prepared
    spec: AgentSpec
    workspace: str
    number: int
    shown: ChatTurnShown
    new_session: bool
    instruction_count: int
    instruction_chars: int
    user_message_chars: int
    channel: NotRequired[TurnChannel]


class ChatAgentRuntime:
    def __init__(
        self,
        database: Database,
        *,
        runner: ProcessRunner | None = None,
        factory: AgentAdapterFactory | None = None,
        turns: AgentTurns | None = None,
        requests: AgentRequestService | None = None,
        max_active: int | None = None,
        limiter: RunLimiter | None = None,
    ):
        self.database = database
        self.requests = requests or (turns.requests if turns else None) or AgentRequestService(database)
        self.turns = turns or AgentTurns(self.requests)
        self.factory = factory or default_factory(database, runner, credentials=self.turns.credentials)
        self._guard = Lock()
        self._chat_locks = KeyedLock()
        self._limiter = limiter if limiter is not None else RunLimiter()
        self.max_active = max_active
        self._closed = False  # set by request_shutdown(): no new turn is accepted
        # Conversations whose last message has no reply yet: reserved when the message is accepted, removed when its
        # reply is stored (or the message is refused). Shared concurrency slots are tracked in `self._limiter`.
        self._executions: dict[tuple[ConversationOwner, str, int], ChatExecution] = {}

    def check(
        self,
        workspace_name: str,
        number: int,
        text: str,
        *,
        instructions: list[str] | None = None,
        owner: ConversationOwner = "chat",
    ) -> ChatTurnPlan:
        """Resolve the Agent and build the command for a Chat or finished Job."""
        with self.database.read() as session:
            workspace = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
            if workspace is None:
                raise ChatAgentUnavailable(f"workspace not found: {workspace_name}")
            limit = (
                self.max_active if self.max_active is not None else read_system_runtime(session)["max_concurrent_runs"]
            )
            workspace_id = workspace.id

            if owner == "chat":
                chat = session.scalar(
                    select(ChatRow).where(ChatRow.workspace_id == workspace.id, ChatRow.number == number)
                )
                if chat is None:
                    raise ChatAgentUnavailable(f"chat not found: {workspace_name}#{number}")
                agent_tool_id = chat.agent_tool_id
                if agent_tool_id is None:
                    raise ChatAgentUnavailable(unset("Agent Tool", workspace_name, "Chat", number))
                agent_tool = session.get(AgentToolRow, agent_tool_id)
                if agent_tool is None:
                    raise ChatAgentUnavailable(
                        missing("Agent Tool", workspace_name, "Chat", number, chat.agent_tool_name_snapshot)
                    )
                owner_id = chat.id
                conversation_id = chat.conversation_id
                agent_session_id = chat.agent_session_id
                agent_config_name = chat.agent_config_name
                raw_workspace_dir: str | None = workspace.work_directory or None
            else:
                job = session.scalar(select(JobRow).where(JobRow.workspace_id == workspace.id, JobRow.number == number))
                if job is None:
                    raise ChatAgentUnavailable(f"job not found: {workspace_name}#{number}")
                if job.state in _JOB_PRE_RUN_STATES:
                    raise ChatBusy("cannot send messages to a Job before it has run")
                if job.state in _JOB_ACTIVE_STATES:
                    raise ChatBusy("cannot send messages while the Job is running")
                preset_id = job.preset_id
                if preset_id is None and job.queue_id is not None:
                    queue = session.get(QueueRow, job.queue_id)
                    preset_id = queue.preset_id if queue is not None else None
                if preset_id is None:
                    raise ChatAgentUnavailable(unset("Agent Preset", workspace_name, "Job", number))
                preset = session.get(AgentPresetRow, preset_id)
                if preset is None:
                    raise ChatAgentUnavailable(
                        missing("Agent Preset", workspace_name, "Job", number, job.preset_name_snapshot)
                    )
                agent_tool_id = preset.agent_tool_id
                if agent_tool_id is None:
                    raise ChatAgentUnavailable(unset("Agent Tool", workspace_name, "Job", number))
                agent_tool = session.get(AgentToolRow, agent_tool_id)
                if agent_tool is None:
                    raise ChatAgentUnavailable(
                        missing("Agent Tool", workspace_name, "Job", number, preset.agent_tool_name_snapshot)
                    )
                try:
                    raw_workspace_dir = job_directory_optional(session, workspace, job)
                except JobDirectoryError as exc:
                    raise ChatAgentUnavailable(str(exc)) from exc
                owner_id = job.id
                conversation_id = job.conversation_id
                agent_session_id = job.agent_session_id
                agent_config_name = preset.agent_config_name

            spec = AgentSpec.from_row(agent_tool)
            execution_target = None
            if spec.type == "acp":
                use_ws_container = owner == "chat" or directories_match(workspace.work_directory, raw_workspace_dir)
                try:
                    execution_target = resolve_workspace_execution_target(
                        session,
                        workspace,
                        use_workspace_container=use_ws_container,
                    )
                except ExecutionTargetError as exc:
                    raise ChatAgentUnavailable(str(exc)) from exc
            if raw_workspace_dir:
                workspace_dir: Path | None = Path(raw_workspace_dir)
            elif execution_target is not None and execution_target.is_docker:
                if compose_requires_work_directory(execution_target.compose_yaml or ""):
                    raise ChatAgentUnavailable(
                        "this Container Profile references ${TOWAFLOW_WORK_DIR} or ${TOWAFLOW_WORK_DIR_NAME}, "
                        "so the Workspace must configure a work_directory"
                    )
                workspace_dir = None
            else:
                raise ChatAgentUnavailable("workspace work directory is not configured")
            has_session = agent_session_id is not None
            has_assistant_reply = (
                session.scalar(
                    select(MessageRow.id)
                    .where(MessageRow.conversation_id == conversation_id, MessageRow.role == "assistant")
                    .limit(1)
                )
                is not None
            )
            agent_name = agent_tool.name

        # Validate directory, admission, and adapter outside any SQLite write lock.
        if workspace_dir is not None:
            try:
                check_work_directory(workspace_dir)
            except WorkDirectoryError as exc:
                raise ChatAgentUnavailable(str(exc)) from exc
        key: tuple[ConversationOwner, str, int] = (owner, workspace_name, number)
        with self._guard:
            self._admit(key, limit=limit)  # an early answer, before the command is built
        try:
            adapter = self.factory.create(spec)
            first = not has_session or (adapter.issues_session_id and not has_assistant_reply)
            adapter.ensure_runnable(spec, execution_target=execution_target)
            own_text = text  # what the person sent
            inst_texts: list[str] = []
            for item in instructions or []:
                if not isinstance(item, str):
                    continue
                cleaned = item.strip()
                if not cleaned:
                    continue
                inst_texts.append(cleaned)
            if inst_texts:
                text = compose("\n\n".join(inst_texts), text)
            prepared = adapter.prepare(
                Turn(
                    spec,
                    text,
                    workspace_dir,
                    agent_session_id,
                    own_text=own_text,
                    owner_key=(owner, owner_id),
                    workspace_name=workspace_name,
                    agent_config_name=agent_config_name,
                    execution_target=execution_target,
                )
            )
        except AdapterError as exc:
            raise ChatAgentUnavailable(str(exc)) from exc

        with self._guard:
            self._admit(key, limit=limit, acquire=True)
            # until the reply is stored (or release() when the message is refused)
            execution = self._executions[key] = ChatExecution(workspace_name, number, owner=owner)

        if owner == "chat" and first:
            try:
                with self.database.transaction() as session:
                    ws = session.get(WorkspaceRow, workspace_id)
                    if ws is not None:
                        ws.last_agent_tool_id = agent_tool_id
                        ws.last_agent_config_name = agent_config_name
            except BaseException:
                with self._guard:
                    self._executions.pop(key, None)
                    self._limiter.release(key)
                raise

        return {
            "execution": execution,
            "owner": owner,
            "owner_id": owner_id,
            "chat_id": owner_id,
            "conversation_id": conversation_id,
            "turn_id": secrets.token_hex(8),
            "workspace_id": workspace_id,
            "cwd": workspace_dir,
            "adapter": adapter,
            "prepared": prepared,
            "spec": spec,
            "workspace": workspace_name,
            "number": number,
            "shown": {
                "agent": agent_name,
                "session_id": prepared.session_id,
                "command": prepared.shown,
            },
            "new_session": first,
            "instruction_count": len(inst_texts),
            "instruction_chars": sum(len(t) for t in inst_texts),
            "user_message_chars": len(own_text),
        }

    def _admit(self, key: tuple[ConversationOwner, str, int], *, limit: int, acquire: bool = False) -> None:
        """Raise unless this conversation may take a turn now. Called with the guard held. A turn that is refused
        leaves no trace: the caller has not stored the person's message yet."""
        if self._closed:
            raise ChatAgentUnavailable("the daemon is shutting down")
        active_channel = self.turns.get(key)
        if key in self._executions or (active_channel is not None and not active_channel.finished):
            raise ChatBusy("the Agent has not answered the previous message yet")
        ok = self._limiter.try_acquire(key, limit=limit) if acquire else self._limiter.check(key, limit=limit)
        if not ok:
            raise ChatBusy(f"{limit} runs are already active; wait for one to finish before sending another message")

    def release(self, plan: ChatTurnPlan) -> None:
        """The conversation may be sent to again: its reply is stored, or the message was not accepted."""
        key = (plan["owner"], plan["workspace"], plan["number"])
        with self._guard:
            self._executions.pop(key, None)
            self._limiter.release(key)

    def start(self, plan: ChatTurnPlan) -> Thread:
        execution = plan["execution"]
        key = (plan["owner"], plan["workspace"], plan["number"])
        try:
            channel = self.turns.open(key, plan["adapter"], turn_id=plan["turn_id"])
            plan["channel"] = channel
            plan["turn_id"] = channel.turn
            record_turn_started(self.database, plan["conversation_id"], plan["turn_id"])
            thread = Thread(target=self._run, args=(plan, channel), daemon=True)
            with self._guard:
                execution.thread, execution.state, execution.turn_id = thread, "running", channel.turn
                if self._closed:
                    execution.cancel.set()  # accepted just before shutdown: the turn ends at once, with a visible reply
            thread.start()
        except BaseException:
            finalize_turn(
                database=self.database,
                requests=self.requests,
                owner=plan["owner"],
                owner_id=plan["owner_id"],
                turn_id=plan.get("turn_id"),
                channel=plan.get("channel"),
                result=None,
                failure="the Agent could not be started",
                on_release=lambda: self.release(plan),
            )
            raise
        return thread

    def has_active_work_for_workspace(self, workspace_name: str) -> bool:
        """Return True when any Chat or Job continuation turn in ``workspace_name`` is reserved or running."""
        with self._guard:
            if any(ws == workspace_name for (_owner, ws, _num) in self._executions):
                return True
        return self.turns.has_active_work_for_workspace(workspace_name)

    def active_workspace_names(self) -> set[str]:
        """Return Workspace names that currently have at least one reserved or running interactive turn."""
        with self._guard:
            active = {ws for (_owner, ws, _num) in self._executions}
        return active | self.turns.active_workspace_names()

    def cancel(
        self,
        workspace_name: str,
        number: int,
        *,
        chat_id: int | None = None,
        owner: ConversationOwner = "chat",
        owner_id: int | None = None,
    ) -> bool:
        """Cancel a running interactive turn for this Chat/Job and/or stop its resident ACP session.

        Returns True when a running turn or resident session was stopped, False when nothing was running."""
        key: tuple[ConversationOwner, str, int] = (owner, workspace_name, number)
        with self._guard:
            execution = self._executions.get(key)
            if execution is not None:
                execution.cancel.set()
                return True
        resolved_owner_id = owner_id if owner_id is not None else chat_id
        if resolved_owner_id is None:
            resolved_owner_id = self._owner_id_of(owner, workspace_name, number)
        if resolved_owner_id is None:
            return False
        stopped = self.factory.acp_pool.release_and_stop((owner, resolved_owner_id), close_session=False)
        if stopped:
            self._publish_owner_change(owner, workspace_name, owner_id=resolved_owner_id)
        return stopped

    def close_session(
        self,
        chat_id: int,
        workspace_name: str | None = None,
        number: int | None = None,
        *,
        owner: ConversationOwner = "chat",
    ) -> None:
        """Cancel any active interactive turn and stop any resident ACP session for this Chat/Job (used on delete,
        archive, or Agent reassignment)."""
        if workspace_name is not None and number is not None:
            with self._guard:
                execution = self._executions.get((owner, workspace_name, number))
                if execution is not None:
                    execution.cancel.set()
        self.factory.acp_pool.release_and_stop((owner, chat_id), close_session=True)

    def runtime_state(
        self,
        workspace_name: str,
        number: int,
        *,
        chat_id: int | None = None,
        owner: ConversationOwner = "chat",
        owner_id: int | None = None,
    ) -> dict:
        """Explicit runtime state for a Chat or Job conversation: idle | running | waiting_input."""
        resolved_owner_id = owner_id if owner_id is not None else chat_id
        if resolved_owner_id is None:
            resolved_owner_id = self._owner_id_of(owner, workspace_name, number)
        key: tuple[ConversationOwner, str, int] = (owner, workspace_name, number)
        with self._guard:
            execution = self._executions.get(key)
            active_turn_id = execution.turn_id if execution is not None else None
            is_running = execution is not None
        if not is_running and owner == "job":
            active_channel = self.turns.get(key)
            if active_channel is not None and not active_channel.finished:
                is_running = True
                active_turn_id = active_channel.turn
        open_count = self.requests.open_count(owner, resolved_owner_id) if resolved_owner_id is not None else 0
        if open_count > 0:
            state = "waiting_input"
            phase = None
        elif is_running:
            state = "running"
            phase = self.turns.phase_of(key) or "working"
        else:
            state = "idle"
            phase = None
        bg_session = self.factory.acp_pool.get((owner, resolved_owner_id)) if resolved_owner_id is not None else None
        has_bg = bool(bg_session is not None and bg_session.has_background_activity())
        return {
            "state": state,
            "phase": phase,
            "active_turn_id": active_turn_id,
            "open_request_count": open_count,
            "has_background_activity": has_bg,
        }

    def runtime_states(self, workspace_name: str, items: list, *, owner: ConversationOwner = "chat") -> dict[int, dict]:
        """Batch runtime state lookup for a list of Chats or Jobs in O(1) SQL queries."""
        if not items:
            return {}
        owner_ids = [item.id for item in items]
        counts = self.requests.open_counts(owner, owner_ids)
        with self._guard:
            running_map = {
                num: exe.turn_id
                for (exe_owner, ws, num), exe in self._executions.items()
                if exe_owner == owner and ws == workspace_name
            }
        result: dict[int, dict] = {}
        for item in items:
            key: tuple[ConversationOwner, str, int] = (owner, workspace_name, item.number)
            open_count = int(counts.get(item.id, 0))
            is_running = item.number in running_map
            active_turn_id = running_map.get(item.number)
            if not is_running and owner == "job":
                active_channel = self.turns.get(key)
                if active_channel is not None and not active_channel.finished:
                    is_running = True
                    active_turn_id = active_channel.turn
            if open_count > 0:
                state = "waiting_input"
                phase = None
            elif is_running:
                state = "running"
                phase = self.turns.phase_of(key) or "working"
            else:
                state = "idle"
                phase = None
            bg_session = self.factory.acp_pool.get((owner, item.id))
            has_bg = bool(bg_session is not None and bg_session.has_background_activity())
            result[item.id] = {
                "state": state,
                "phase": phase,
                "active_turn_id": active_turn_id,
                "open_request_count": open_count,
                "has_background_activity": has_bg,
            }
        return result

    def _owner_id_of(self, owner: ConversationOwner, workspace_name: str, number: int) -> int | None:
        with self.database.read() as session:
            workspace = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
            if workspace is None:
                return None
            if owner == "chat":
                return session.scalar(
                    select(ChatRow.id).where(ChatRow.workspace_id == workspace.id, ChatRow.number == number)
                )
            return session.scalar(select(JobRow.id).where(JobRow.workspace_id == workspace.id, JobRow.number == number))

    def _publish_owner_change(
        self,
        owner: ConversationOwner,
        workspace_name: str,
        *,
        workspace_id: int | None = None,
        owner_id: int | None = None,
    ) -> None:
        notifier = getattr(self.database, "notifier", None)
        if notifier is None:
            return
        if workspace_id is None:
            with self.database.read() as session:
                if owner_id is not None:
                    row: ChatRow | JobRow | None = (
                        session.get(ChatRow, owner_id) if owner == "chat" else session.get(JobRow, owner_id)
                    )
                    workspace_id = row.workspace_id if row is not None else None
                if workspace_id is None:
                    ws = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
                    workspace_id = ws.id if ws is not None else None
        if workspace_id is not None:
            area = "chats" if owner == "chat" else "jobs"
            notifier.publish(workspace_id, workspace_name, (area,))

    # --- lifecycle --------------------------------------------------------------------------------------

    def request_shutdown(self) -> None:
        """Refuse new turns and tell every running one to stop. Idempotent; does not wait."""
        with self._guard:
            self._closed = True
            for execution in self._executions.values():
                execution.cancel.set()

    def wait_for_shutdown(self, deadline: float) -> list[str]:
        """Wait for the running turns until `deadline` (a time.monotonic() value), not a timeout per turn. Returns the
        turns that are still running, as `workspace/CHAT#n` or `workspace/JOB#n`."""
        return self.wait_idle(max(0.0, deadline - time.monotonic()))

    def wait_idle(self, timeout: float | None = None) -> list[str]:
        """Wait until no turn is reserved or running, for at most `timeout` seconds in all. Returns those remaining."""
        end = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._guard:
                executions = list(self._executions.values())
            if not executions:
                return []
            alive_threads = [e.thread for e in executions if e.thread is not None and e.thread.is_alive()]
            if alive_threads:
                for thread in alive_threads:
                    remaining = None if end is None else max(0.0, end - time.monotonic())
                    thread.join(remaining)
                    if end is not None and time.monotonic() >= end:
                        break
            else:
                if end is not None and time.monotonic() >= end:
                    break
                delay = 0.01 if end is None else min(0.01, max(0.0, end - time.monotonic()))
                time.sleep(delay)
            if end is not None and time.monotonic() >= end:
                break
        with self._guard:
            return [
                f"{e.workspace}/{'CHAT' if e.owner == 'chat' else 'JOB'}#{e.number}" for e in self._executions.values()
            ]

    def _run(self, plan: ChatTurnPlan, channel: TurnChannel) -> None:
        owner, owner_id, cwd, prepared = plan["owner"], plan["owner_id"], plan["cwd"], plan["prepared"]
        workspace_name, number, shown = plan["workspace"], plan["number"], plan["shown"]
        turn_id = channel.turn
        who: dict[str, Any] = {
            "workspace": workspace_name,
            owner: number,
            "agent": shown["agent"],
            "session_id": shown["session_id"],
            "turn_id": turn_id,
        }
        key = (owner, workspace_name, number)
        with self._chat_locks.acquire(key):  # replies of one conversation keep the order of its messages

            def before_run() -> None:
                if cwd is not None:
                    check_work_directory(cwd)
                log_extra: dict[str, Any] = {"user_message_chars": plan["user_message_chars"]}
                if plan["instruction_count"]:
                    log_extra["instruction_count"] = plan["instruction_count"]
                    log_extra["instruction_chars"] = plan["instruction_chars"]
                event("agent", "Agent command started", **who, command=shown["command"], **log_extra)

            def notify_owner() -> None:
                self._publish_owner_change(owner, workspace_name, workspace_id=plan["workspace_id"])

            def on_error(exc: Exception) -> str:
                event("agent", "Agent command failed", level=logging.WARNING, **who, reason=str(exc))
                return redact_text(f"Agent failed: {exc}")

            def persist(result: TurnResult | None, persist_result: TurnResult | None, failure: str | None) -> None:
                ok = False
                session_id = shown["session_id"]
                if result is not None and persist_result is not None:
                    ok = result.ok
                    session_id = result.session_id or session_id
                    log_turn_outcome(who, result)
                    replies = self._messages(persist_result)
                else:
                    replies = [("system", failure or "Agent failed")]
                try:
                    with self.database.transaction() as session:
                        if owner == "chat":
                            chat = session.get(ChatRow, owner_id)
                            if chat is not None:
                                append_turn_messages(session, chat.conversation_id, replies, turn_id=turn_id)
                                chat.updated_at = now_utc()
                            if ok and chat is not None and chat.agent_session_id is None:
                                chat.agent_session_id = session_id  # kept only after the first invocation succeeded
                        else:
                            # Continuation turn on a finished Job conversation: append messages and keep session only;
                            # never mutate Job state, exec_result, workflow_result, Queue, or Workflow.
                            job = session.get(JobRow, owner_id)
                            if job is not None:
                                append_turn_messages(session, job.conversation_id, replies, turn_id=turn_id)
                                job.updated_at = now_utc()
                            if ok and job is not None and job.agent_session_id is None:
                                job.agent_session_id = session_id
                except Exception as exc:  # the Chat or Job may have been deleted meanwhile
                    event(
                        "agent",
                        "Conversation reply could not be saved",
                        level=logging.WARNING,
                        **who,
                        reason=str(exc),
                    )

            execute_turn(
                database=self.database,
                turns=self.turns,
                requests=self.requests,
                owner=owner,
                owner_id=owner_id,
                workspace_id=plan["workspace_id"],
                workspace_name=workspace_name,
                number=number,
                conversation_id=plan["conversation_id"],
                turn_id=turn_id,
                cwd=cwd,
                agent_name=shown["agent"],
                adapter=plan["adapter"],
                prepared=prepared,
                cancel=plan["execution"].cancel,
                channel=channel,
                on_session=keep_agent_session_id(self.database, owner, owner_id),
                on_title=self._keep_title(plan, who) if owner == "chat" else None,
                on_idle_tool_update=self._keep_idle_tool(plan),
                on_waiting=notify_owner,
                on_settled=notify_owner,
                before_run=before_run,
                on_error=on_error,
                on_persist=persist,
                on_release=lambda: self.release(plan),
            )

    def _keep_idle_tool(self, plan: ChatTurnPlan) -> Callable[[dict], None]:
        owner = plan["owner"]
        owner_id = plan["owner_id"]
        workspace_name = plan["workspace"]
        workspace_id = plan["workspace_id"]

        def keep(data: dict) -> None:
            with self.database.read() as session:
                row: ChatRow | JobRow | None = (
                    session.get(ChatRow, owner_id) if owner == "chat" else session.get(JobRow, owner_id)
                )
                conversation_id = row.conversation_id if row is not None else None
            if conversation_id is None:
                return
            if upsert_idle_tool_call(self.database, conversation_id, data):
                self._publish_owner_change(owner, workspace_name, workspace_id=workspace_id)

        return keep

    def _keep_title(self, plan: ChatTurnPlan, who: dict[str, Any]) -> Callable[[str], None]:
        def keep(title: str) -> None:
            """The Agent's title for the Chat (ACP): masked, cut to 200 characters, and set only while the title is
            still the provisional one, so a title the person gave or edited stays. A failure is only logged."""
            title = redact_text(title)[:200].strip()
            if not title:
                return
            try:
                with self.database.transaction() as session:
                    chat = session.get(ChatRow, plan["owner_id"])
                    if chat is None or chat.title != f"CHAT#{plan['number']}":
                        return
                    chat.title = title
                event("agent", "Chat title set", **who, title=title)
            except Exception as exc:
                event("agent", "Chat title could not be set", level=logging.WARNING, **who, reason=str(exc))

        return keep

    @staticmethod
    def _messages(result: TurnResult):
        """Messages stored at the end of an interactive turn. A cancelled or timed-out turn keeps any partial assistant
        output before noting why it stopped."""
        return format_turn_messages(
            result,
            empty_ok_notice="Agent returned no output",
            cancelled_notice="Agent stopped.",
            redact_failure=True,
        )


ConversationRuntime = ChatAgentRuntime
