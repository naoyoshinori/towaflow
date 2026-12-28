"""Shared single-turn execution and finalization pipeline for Chat and Job turns.

Both interactive conversations (`ChatAgentRuntime`) and Queue-driven Job runs (`AgentRuntime`) execute
turns on the same conversation model. Centralizing the turn lifecycle here enforces one invariant
ordering across both runtimes:

    close_tools -> drain_replies -> close_open -> persist -> record_turn_finished -> release -> finish
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from threading import Event
from typing import Any, Literal
import logging

from ..agents.contract import AgentAdapter, Prepared, TurnResult
from ..database import Database
from ..services.agent_requests import AgentRequestService
from .agent_turns import AgentTurns, build_turn_recorder
from .turn_channel import TurnChannel
from .turn_persistence import open_request_end_state, record_turn_finished, record_turn_started

ConversationOwner = Literal["chat", "job"]

_LOG = logging.getLogger("towaflow.agent")


def finalize_turn(
    *,
    database: Database,
    requests: AgentRequestService,
    owner: ConversationOwner,
    owner_id: int,
    turn_id: str | None,
    channel: TurnChannel | None,
    result: TurnResult | None,
    failure: str | None = None,
    requests_closed: bool = False,
    on_release: Callable[[], None] | None = None,
) -> None:
    """Finalize a turn that ended or failed before entering ``execute_turn``."""
    try:
        if not requests_closed:
            if channel is not None:
                channel.drain_replies()
            try:
                requests.close_open(owner, owner_id, open_request_end_state(result))
            except Exception:
                _LOG.exception("could not close the Agent requests of the turn")
    finally:
        try:
            record_turn_finished(database, turn_id, result, reason=failure or None)
        except Exception:
            _LOG.exception("could not finalize the turn record")
        if on_release is not None:
            on_release()
    if channel is not None:
        try:
            channel.finish(result, reason=failure or None)
        except Exception:
            _LOG.exception("could not close the turn channel")


def execute_turn(
    *,
    database: Database,
    turns: AgentTurns,
    requests: AgentRequestService,
    owner: ConversationOwner,
    owner_id: int,
    workspace_id: int,
    workspace_name: str,
    number: int,
    conversation_id: int,
    turn_id: str,
    cwd: Path | None,
    agent_name: str,
    adapter: AgentAdapter,
    prepared: Prepared,
    cancel: Event | None,
    channel: TurnChannel | None = None,
    on_decided: Callable[[], None] | None = None,
    on_session: Callable[[str], None] | None = None,
    on_title: Callable[[str], None] | None = None,
    on_idle_tool_update: Callable[[dict[str, Any]], None] | None = None,
    on_waiting: Callable[[], None] | None = None,
    on_settled: Callable[[], None] | None = None,
    before_run: Callable[[], None] | None = None,
    on_error: Callable[[Exception], str] | None = None,
    on_after_requests_closed: Callable[[], None] | None = None,
    on_persist: Callable[[TurnResult | None, TurnResult | None, str | None], None] | None = None,
    on_release: Callable[[], None] | None = None,
) -> TurnResult | None:
    """Execute one Agent turn with unified streaming, request cleanup, and finalization ordering."""
    if channel is None:
        record_turn_started(database, conversation_id, turn_id)
        channel = turns.open((owner, workspace_name, number), adapter, on_decided=on_decided, turn_id=turn_id)

    result: TurnResult | None = None
    failure: str | None = None
    recorder = None
    try:
        if before_run is not None:
            before_run()
        recorder = build_turn_recorder(
            channel,
            requests,
            workspace_id=workspace_id,
            workspace_name=workspace_name,
            owner=owner,
            owner_id=owner_id,
            number=number,
            cwd=cwd,
            container_mode=bool(getattr(prepared, "container_mode", False)),
            agent_name=agent_name,
            credentials=turns.credentials,
            cancel=cancel,
            on_session=on_session,
            on_title=on_title,
            on_idle_tool_update=on_idle_tool_update,
            on_waiting=on_waiting,
            on_settled=on_settled,
        )
        turns.attach_recorder((owner, workspace_name, number), recorder)
        result = prepared.run(recorder, cancel)
        return result
    except Exception as exc:
        if on_error is None:
            raise
        failure = on_error(exc)
        result = None
        return None
    finally:
        if recorder is not None:
            recorder.close_tools()  # before the outcome is saved, so tool calls precede the final message
        requests_closed = False
        try:
            channel.drain_replies()
            try:
                requests.close_open(owner, owner_id, open_request_end_state(result))
                requests_closed = True
            except Exception:
                _LOG.exception("could not close the Agent requests of the turn")
            if on_after_requests_closed is not None:
                on_after_requests_closed()
            if on_persist is not None:
                persist_result = (
                    recorder.remaining_result(result) if (recorder is not None and result is not None) else result
                )
                on_persist(result, persist_result, failure)
        finally:
            finalize_turn(
                database=database,
                requests=requests,
                owner=owner,
                owner_id=owner_id,
                turn_id=turn_id,
                channel=channel,
                result=result,
                failure=failure,
                requests_closed=requests_closed,
                on_release=on_release,
            )
