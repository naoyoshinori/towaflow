"""The running Agent turns of Chats and Jobs: active turn registry, reply flow, and TurnRecorder.

Live event buffering and SSE streaming live in `turn_channel.py`; turn row persistence and outcome formatting live in
`turn_persistence.py`.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import replace
from pathlib import PurePath
from typing import Any, Protocol

from ..agents.contract import (
    AdapterError,
    AgentAdapter,
    AgentEvent,
    AgentProtocolRequest,
    TurnObserver,
    TurnResult,
)
from ..database.tables import MessageRow
from ..execution.turn_credentials import TurnCredentials
from ..infra.clock import now_utc
from ..infra.logs import event as log_event
from ..services.agent_requests import (
    AgentRequest,
    AgentRequestService,
    DeliveryFailed,
    RequestConflict,
    RequestNotFound,
)
from ..services.auto_approval import AutoApprover, MatchedRule
from .tool_log import ToolLog, sanitize_tool_input
from .turn_channel import TERMINAL, Key, TurnChannel

KEEP_FINISHED = 64


class RequestApprover(Protocol):
    def __call__(self, request: AgentRequest, *, tool_call: dict[str, Any] | None = None) -> str | None: ...


def _to_domain_request(request: AgentProtocolRequest) -> AgentRequest:
    """Translate an adapter Protocol DTO into the Conversation domain model."""
    return AgentRequest(
        kind=request.kind,
        external_id=request.external_id,
        session_id=request.session_id,
        payload=request.payload,
    )


class AgentTurns:
    """The channels of the turns that run (or ran last) in this daemon, and the request reply flow."""

    def __init__(self, requests: AgentRequestService | None = None) -> None:
        self.requests = requests
        self.credentials = TurnCredentials()
        self._lock = threading.Lock()
        self._channels: dict[Key, TurnChannel] = {}
        self._recorders: dict[Key, TurnRecorder] = {}
        self._on_decided: dict[Key, Callable[[], None]] = {}
        self._closed = False

    def open(
        self,
        key: Key,
        adapter: AgentAdapter,
        on_decided: Callable[[], None] | None = None,
        *,
        turn_id: str | None = None,
    ) -> TurnChannel:
        channel = TurnChannel(key, adapter, turn_id=turn_id)
        with self._lock:
            if self._closed:
                channel._closing = True
            self._channels[key] = channel
            self._recorders.pop(key, None)
            if on_decided is not None:
                self._on_decided[key] = on_decided
            else:
                self._on_decided.pop(key, None)
            finished = [k for k, c in self._channels.items() if c.finished]
            for old in finished[: max(0, len(finished) - KEEP_FINISHED)]:
                del self._channels[old]
                self._recorders.pop(old, None)
                self._on_decided.pop(old, None)
        return channel

    def attach_recorder(self, key: Key, recorder: TurnRecorder) -> None:
        """Bind the active turn's ``TurnRecorder`` so replies can serialize and cascade auto-approvals."""
        with self._lock:
            self._recorders[key] = recorder

    def has_active_work_for_workspace(self, workspace_name: str) -> bool:
        """Return True when any open (non-finished) turn channel belongs to ``workspace_name``."""
        with self._lock:
            return any(key[1] == workspace_name and not ch.finished for key, ch in self._channels.items())

    def active_workspace_names(self) -> set[str]:
        """Return Workspace names that currently have at least one open (non-finished) turn channel."""
        with self._lock:
            return {key[1] for key, ch in self._channels.items() if not ch.finished}

    def close_all(self) -> None:
        """End every open /agent-events SSE stream so graceful shutdown never deadlocks waiting on live turns."""
        with self._lock:
            self._closed = True
            channels = list(self._channels.values())
        for channel in channels:
            channel.close_subscribers()

    def get(self, key: Key) -> TurnChannel | None:
        with self._lock:
            return self._channels.get(key)

    def phase_of(self, key: Key) -> str | None:
        channel = self.get(key)
        if channel is None:
            return None
        with channel._lock:
            return None if channel.finished else channel.phase

    def reply(self, key: Key, request_id: int, reply: dict, *, who: str = "local", client: str = "web-api") -> None:
        """Forward a reply to the turn that asked. Raises the request service's errors; `DeliveryFailed` when the
        Agent did not accept it (the request stays visible and can be answered again)."""
        if self.requests is None:
            raise RequestConflict("agent request service is not configured")
        owner, workspace, number = key
        claim = self.requests.claim(owner, workspace, number, request_id, reply, who=who, client=client)
        if claim.settled:  # the same reply already went through: answer with the current state, forward nothing
            return
        channel = self.get(key)
        adapter = None if channel is None else channel.begin_reply()
        if channel is None or adapter is None:  # nobody is waiting for the answer any more
            self.requests.interrupt(claim.id)
            raise RequestConflict("the Agent is no longer waiting for this request")
        with self._lock:
            recorder = self._recorders.get(key)
        if recorder is not None and recorder.channel is not channel:
            recorder = None
        approval_guard = (
            recorder.hold_approval() if (recorder is not None and claim.remember_rule is not None) else nullcontext()
        )
        try:
            with approval_guard:
                try:
                    if claim.retry and not adapter.is_pending(claim.kind, claim.external_id):
                        self.requests.fail(claim.id)
                        raise RequestConflict("the Agent no longer reports this request as waiting")
                    adapter.deliver(claim.kind, claim.external_id, claim.wire)
                except RequestConflict:
                    raise
                except AdapterError as exc:
                    self.requests.fail(claim.id)
                    raise DeliveryFailed(str(exc)) from exc
                except BaseException:
                    self.requests.fail(claim.id)
                    raise
                self.requests.complete(claim.id)
            if recorder is not None and claim.remember_rule is not None:
                self._auto_approve_pending(key, adapter, recorder, exclude_request_id=claim.id)
        finally:
            channel.end_reply()
        with self._lock:
            callback = self._on_decided.get(key)
        if callback is not None:
            callback()

    def _auto_approve_pending(
        self,
        key: Key,
        adapter: AgentAdapter,
        recorder: TurnRecorder,
        *,
        exclude_request_id: int,
    ) -> None:
        """Re-evaluate already-pending permission requests in the same turn after a new "Allow always" rule is saved."""
        if self.requests is None or recorder.is_cancelled():
            return
        owner, workspace, number = key
        for pending_id, pending_req, tool_call in recorder.pending_permissions():
            if pending_id == exclude_request_id:
                continue
            if recorder.is_cancelled():
                return
            try:
                matched = recorder.match_auto_approve(pending_req, tool_call)
            except Exception:
                logging.getLogger("towaflow.agent").exception("re-evaluating a pending ACP request failed")
                continue
            if matched is None:
                continue
            try:
                sub_claim = self.requests.claim(
                    owner,
                    workspace,
                    number,
                    pending_id,
                    {"decision": "allow_once"},
                    who="agent",
                    client="runtime",
                )
            except (RequestConflict, RequestNotFound):
                continue
            if sub_claim.settled:
                continue
            try:
                if not adapter.is_pending(sub_claim.kind, sub_claim.external_id):
                    self.requests.fail(sub_claim.id)
                    continue
                adapter.deliver(sub_claim.kind, sub_claim.external_id, sub_claim.wire)
            except AdapterError:
                self.requests.fail(sub_claim.id)
                continue
            except Exception:
                self.requests.fail(sub_claim.id)
                logging.getLogger("towaflow.agent").exception("auto-approving a pending ACP request failed")
                continue
            self.requests.complete(sub_claim.id)
            try:
                recorder.record_auto_approval(matched, tool_call)
            except Exception:
                logging.getLogger("towaflow.agent").exception("recording audit for a pending ACP auto-approval failed")


class TurnRecorder(TurnObserver):
    """The observer of one Chat or Job turn: live events out, Agent requests into the Database."""

    def __init__(
        self,
        channel: TurnChannel,
        requests: AgentRequestService,
        *,
        workspace_id: int,
        owner_id: int,
        on_session: Callable[[str], None] | None = None,
        on_title: Callable[[str], None] | None = None,
        on_idle_tool_update: Callable[[dict], None] | None = None,
        on_waiting: Callable[[], None] | None = None,
        on_settled: Callable[[], None] | None = None,
        credentials: TurnCredentials | None = None,
        agent_name: str = "",
        keep_tools: bool = True,
        approver: RequestApprover | None = None,
        cancel: threading.Event | None = None,
    ) -> None:
        self.channel, self.requests = channel, requests
        self._approver = approver
        self._cancel = cancel
        self.agent_name = agent_name
        self._source = channel.adapter.request_source
        self.workspace_id, self.owner_id = workspace_id, owner_id
        self.kind = channel.key[0]
        self.on_session, self.on_waiting, self.on_settled = on_session, on_waiting, on_settled
        self.on_title = on_title
        self.on_idle_tool_update = on_idle_tool_update
        self._known: dict[str, tuple[int, str]] = {}  # the Agent's request ID -> (our ID, session)
        self._pending_tool_calls: dict[int, tuple[AgentRequest, dict[str, Any]]] = {}
        self._request_lock = threading.Lock()
        self._approval_lock = threading.Lock()
        self._text_lock = threading.Lock()
        self._segment_parts: list[str] = []
        self._flushed_any = False
        self._last_flushed_at: str | None = None
        self._env: dict[str, str] = {}
        self._credentials = credentials
        if (
            credentials is not None
            and credentials.endpoint is not None
            and not getattr(channel.adapter, "uses_session_credentials", False)
        ):
            secret = credentials.issue(self)
            self._env = credentials.environment(secret)
            channel.on_end(lambda: credentials.revoke(secret))
        self.tools = (
            ToolLog(requests.database, requests.conversation_id(self.kind, owner_id), turn_id=channel.turn)
            if keep_tools
            else None
        )
        channel.tools = self.tools
        channel.on_end(self._clear_pending_tool_calls)
        if self.tools is not None:  # a safety net: the runtime closes the calls before it saves the answer
            channel.on_end(self.tools.close)

    def _clear_pending_tool_calls(self) -> None:
        with self._request_lock:
            self._pending_tool_calls.clear()

    def is_cancelled(self) -> bool:
        return self._cancel is not None and self._cancel.is_set()

    @contextmanager
    def hold_approval(self) -> Iterator[None]:
        """Serialize "Allow always" delivery and rule persistence against subsequent auto-approval checks."""
        with self._approval_lock:
            yield

    def pending_permissions(self) -> list[tuple[int, AgentRequest, dict[str, Any]]]:
        """Snapshot of currently pending rememberable permission requests (request_id, domain request, raw toolCall)."""
        with self._request_lock:
            items = sorted(self._pending_tool_calls.items(), key=lambda pair: pair[0])
            return [(request_id, req, tool_call) for request_id, (req, tool_call) in items]

    def match_auto_approve(self, request: AgentRequest, tool_call: dict[str, Any]) -> MatchedRule | None:
        with self._approval_lock:
            if not isinstance(self._approver, AutoApprover):
                return None
            return self._approver.match(request, tool_call=tool_call)

    def record_auto_approval(self, matched: MatchedRule, tool_call: dict[str, Any]) -> str | None:
        if not isinstance(self._approver, AutoApprover):
            return None
        return self._approver.record_approval(matched, tool_call=tool_call)

    def auto_approve(self, request: AgentProtocolRequest) -> str | None:
        with self._approval_lock:
            if self._approver is None:
                return None
            return self._approver(_to_domain_request(request), tool_call=request.tool_call)

    def close_tools(self) -> None:
        """No tool call is left running once the Agent has stopped: write what is open as `ended`. The runtime calls
        this before it saves the answer, so the calls come before it in the thread."""
        if self.tools is not None:
            self.tools.close()

    def _flush_text_segment(self) -> bool:
        """Persist accumulated assistant text before a new tool call starts so tools appear between messages."""
        with self._text_lock:
            raw = "".join(self._segment_parts)
            self._segment_parts.clear()
        text = raw.strip()
        if not text:
            return False
        conversation_id = self.requests.conversation_id(self.kind, self.owner_id)
        if conversation_id is None:
            return False
        ts = now_utc()
        with self.requests.database.transaction() as session:
            session.add(
                MessageRow(
                    conversation_id=conversation_id,
                    turn_id=self.channel.turn,
                    role="assistant",
                    kind="text",
                    content=text,
                    created_at=ts,
                )
            )
        with self._text_lock:
            self._flushed_any = True
            self._last_flushed_at = ts
        self.channel.publish("reset", {})
        return True

    def remaining_result(self, result: TurnResult) -> TurnResult:
        """Return ``result`` adjusted to only the unpersisted tail text when earlier segments were flushed."""
        with self._text_lock:
            flushed = self._flushed_any
            tail = "".join(self._segment_parts)
            self._segment_parts.clear()
            self._flushed_any = False
        if not flushed or result.stdout_persisted:
            return result
        return replace(result, stdout=tail, stdout_persisted=True)

    def on_background_wait(self, *, stdout: str, truncated: bool) -> None:
        """Persist the Agent's interim reply as soon as background monitoring begins so reload/cancel never loses it."""
        self.close_tools()
        with self._text_lock:
            flushed = self._flushed_any
            tail = "".join(self._segment_parts)
            self._segment_parts.clear()
            self._flushed_any = False
        answer = (tail if flushed else stdout).strip()
        if answer:
            conversation_id = self.requests.conversation_id(self.kind, self.owner_id)
            if conversation_id is not None:
                if truncated:
                    answer += "\n\n[Output truncated at 5 MiB.]"
                ts = now_utc()
                with self.requests.database.transaction() as session:
                    session.add(
                        MessageRow(
                            conversation_id=conversation_id,
                            turn_id=self.channel.turn,
                            role="assistant",
                            kind="text",
                            content=answer,
                            created_at=ts,
                        )
                    )
                with self._text_lock:
                    self._last_flushed_at = ts
        self.channel.publish("reset", {})

    def on_followup(
        self,
        *,
        previous_stdout: str,
        previous_truncated: bool,
        prompt: str,
        attempt: int,
        max_attempts: int,
    ) -> None:
        """Persist any unpersisted preceding reply and the automatic follow-up prompt in chronological order."""
        self.close_tools()
        with self._text_lock:
            self._segment_parts.clear()
            self._flushed_any = False
        conversation_id = self.requests.conversation_id(self.kind, self.owner_id)
        if conversation_id is not None:
            now = now_utc()
            with self.requests.database.transaction() as session:
                if previous_stdout.strip():
                    answer = previous_stdout.strip()
                    if previous_truncated:
                        answer += "\n\n[Output truncated at 5 MiB.]"
                    session.add(
                        MessageRow(
                            conversation_id=conversation_id,
                            turn_id=self.channel.turn,
                            role="assistant",
                            kind="text",
                            content=answer,
                            created_at=now,
                        )
                    )
                payload = json.dumps(
                    {"reason": "background_finished", "attempt": attempt, "max_attempts": max_attempts},
                    sort_keys=True,
                    separators=(",", ":"),
                )
                session.add(
                    MessageRow(
                        conversation_id=conversation_id,
                        turn_id=self.channel.turn,
                        role="user",
                        kind="auto_followup",
                        content=prompt,
                        payload=payload,
                        created_at=now_utc(),
                    )
                )
        log_event(
            "agent",
            "ACP background follow-up sent",
            owner=self.kind,
            workspace=self.workspace_name,
            number=self.channel.key[2],
            agent=self.agent_name,
            attempt=attempt,
            max_attempts=max_attempts,
        )
        self.channel.publish("reset", {})

    def environment(self) -> dict[str, str]:
        return dict(self._env)

    @property
    def workspace_name(self) -> str:
        return self.channel.key[1]

    def author(self) -> dict:
        """Who a change made in this turn is recorded as."""
        return {
            "type": "agent",
            "agent_name": self.agent_name,
            "owner": self.kind,
            "number": self.channel.key[2],
        }

    def session(self, session_id: str) -> None:
        if self.on_session is not None:
            self.on_session(session_id)

    def runtime_context(self, cwd: PurePath | str, *, container_mode: bool = False) -> None:
        if isinstance(self._approver, AutoApprover):
            self._approver.set_runtime_context(cwd=cwd, container_mode=container_mode)

    def title(self, title: str) -> None:
        if self.on_title is not None:
            self.on_title(title)

    def event(self, event: AgentEvent) -> None:
        if event.type.startswith("agent.request."):
            return  # published with our own request ID by request_asked / request_resolved
        data = event.data
        if event.type in TERMINAL:
            self.channel.hold_end(event.type, data)  # published by `finish`, after the runtime has saved the outcome
            return
        if event.type == "agent.text.delta":
            chunk = data.get("text")
            if isinstance(chunk, str) and chunk:
                with self._text_lock:
                    self._segment_parts.append(chunk)
        elif event.type.startswith("agent.tool."):
            if event.type in ("agent.tool.started", "agent.tool.completed"):
                self._flush_text_segment()
            if self.tools is not None:
                with self._text_lock:
                    min_created_at = self._last_flushed_at
                self.tools.record(data, min_created_at=min_created_at)  # saved before its event is published
            published = {key: value for key, value in data.items() if key not in ("input", "output")}
            if isinstance(data.get("input"), str) and data["input"]:
                published["input"] = sanitize_tool_input(data["input"])
            data = published  # live events carry sanitized request input; output is read from the saved message
        self.channel.publish(event.type, data)

    def request_asked(self, request: AgentProtocolRequest) -> None:
        domain_request = _to_domain_request(request)
        with self._request_lock:
            request_id = self.requests.record(
                self.kind,
                self.workspace_id,
                self.owner_id,
                domain_request,
                source=self._source,
                turn_id=self.channel.turn,
            )
            self._known[request.external_id] = (request_id, request.session_id)
            if (
                request.kind == "permission"
                and request.tool_call is not None
                and request.payload.get("supports_remember")
            ):
                self._pending_tool_calls[request_id] = (domain_request, request.tool_call)
            self.channel.publish(
                "agent.request.asked",
                {"request_id": request_id, "kind": request.kind, "source": self._source, **request.payload},
            )
        if self.on_waiting is not None:
            self.on_waiting()

    def request_resolved(self, kind: str, external_id: str, reply) -> None:
        with self._request_lock:
            known = self._known.get(external_id)
            if known is None:
                return
            request_id, session_id = known
            self._pending_tool_calls.pop(request_id, None)
            self.requests.resolved_by_agent(session_id, external_id, reply)
            self.channel.publish("agent.request.settled", {"request_id": request_id, "kind": kind})
        if self.on_settled is not None:
            self.on_settled()


def build_turn_recorder(
    channel: TurnChannel,
    requests: AgentRequestService,
    *,
    workspace_id: int,
    workspace_name: str,
    owner: str,
    owner_id: int,
    number: int,
    cwd: PurePath | str | None,
    container_mode: bool = False,
    agent_name: str,
    credentials: TurnCredentials | None = None,
    cancel: threading.Event | None = None,
    on_session: Callable[[str], None] | None = None,
    on_title: Callable[[str], None] | None = None,
    on_idle_tool_update: Callable[[dict], None] | None = None,
    on_waiting: Callable[[], None] | None = None,
    on_settled: Callable[[], None] | None = None,
) -> TurnRecorder:
    """Create a ``TurnRecorder`` with workspace ``AutoApprover`` wired consistently for Chat and Job turns."""
    return TurnRecorder(
        channel,
        requests,
        workspace_id=workspace_id,
        owner_id=owner_id,
        on_session=on_session,
        on_title=on_title,
        on_idle_tool_update=on_idle_tool_update,
        on_waiting=on_waiting,
        on_settled=on_settled,
        credentials=credentials,
        agent_name=agent_name,
        cancel=cancel,
        approver=AutoApprover(
            requests.database,
            workspace_id,
            workspace_name,
            owner=owner,
            number=number,
            cwd=cwd,
            container_mode=container_mode,
            agent=agent_name,
        ),
    )
