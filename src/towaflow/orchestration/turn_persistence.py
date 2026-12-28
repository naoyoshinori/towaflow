"""Shared Chat and Job turn persistence, outcome formatting, and crash recovery."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Sequence
from typing import Literal

from sqlalchemy import select

from ..agents.contract import OUTPUT_TRUNCATED_NOTICE, TurnResult
from ..database import Database
from ..database.tables import ChatRow, JobRow, MessageRow, TurnRow
from ..infra.clock import now_utc
from ..infra.logs import duration_text, event as log_event
from ..infra.redaction import redact_text


def open_request_end_state(result: TurnResult | None) -> str:
    """State assigned to any still-open Agent request once a Chat or Job turn ends."""
    return "cancelled" if result is not None and result.status == "cancelled" else "interrupted"


def log_turn_outcome(who: dict, result: TurnResult) -> None:
    """Emit the standard ``agent`` finish/failure log event shared by Chat and Job turns."""
    log_event(
        "agent",
        "Agent command finished" if result.ok else "Agent command failed",
        level=logging.INFO if result.ok else logging.WARNING,
        **who,
        status=result.status,
        exit_code=result.exit_code,
        duration=duration_text(result.duration_sec),
        reason=result.reason,
    )


TurnReply = tuple[str, str] | tuple[str, str, dict | None]


def append_turn_messages(
    session,
    conversation_id: int,
    replies: Sequence[TurnReply],
    *,
    turn_id: str | None = None,
) -> None:
    """Persist turn replies into ``messages`` with standard ``system_notice`` / ``text`` kinds."""
    for reply in replies:
        role, text = reply[0], reply[1]
        payload = reply[2] if len(reply) > 2 else None
        payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":")) if payload is not None else None
        session.add(
            MessageRow(
                conversation_id=conversation_id,
                turn_id=turn_id,
                role=role,
                kind="system_notice" if role == "system" else "text",
                content=text,
                payload=payload_json,
                created_at=now_utc(),
            )
        )


def format_turn_messages(
    result: TurnResult,
    *,
    empty_ok_notice: str | None = None,
    cancelled_notice: str | None = None,
    keep_partial_on_failure: bool = False,
    skip_redundant_reason: bool = False,
    redact_failure: bool = False,
) -> list[TurnReply]:
    """Format the final ``(role, text[, payload])`` messages of a Chat or Job turn from its ``TurnResult``."""
    if result.status == "exited" and result.exit_code == 0:
        out = result.stdout.strip()
        if out:
            if result.stdout_truncated:
                out += OUTPUT_TRUNCATED_NOTICE
            return [("assistant", out)]
        if result.stdout_persisted:
            return []
        return [("system", empty_ok_notice)] if empty_ok_notice else []

    items: list[TurnReply] = []
    partial = result.stdout.strip()
    if partial and (result.status in ("cancelled", "timeout") or keep_partial_on_failure):
        text = redact_text(partial) + (OUTPUT_TRUNCATED_NOTICE if result.stdout_truncated else "")
        items.append(("assistant", text))

    if result.status == "cancelled":
        if cancelled_notice:
            items.append(("system", cancelled_notice, {"reason": "cancelled"}))
        return items

    detail = (result.reason or "").strip() or f"exit code {result.exit_code}"
    if skip_redundant_reason and detail in partial:
        return items
    tail = (result.stderr or "").strip()[-500:]
    notice = f"Agent failed ({result.status}): {detail}" + (f"\n{tail}" if tail else "")
    items.append(("system", redact_text(notice) if redact_failure else notice))
    return items


def record_turn_started(database: Database, conversation_id: int, turn_id: str) -> None:
    """Persist a ``turns`` row in ``running`` state at the start of a Chat or Job turn."""
    with database.transaction() as session:
        if session.get(TurnRow, turn_id) is None:
            session.add(
                TurnRow(
                    id=turn_id,
                    conversation_id=conversation_id,
                    state="running",
                    started_at=now_utc(),
                )
            )


def record_turn_finished(
    database: Database,
    turn_id: str | None,
    result: TurnResult | None = None,
    *,
    reason: str | None = None,
) -> None:
    """Mark a ``turns`` row finished with its terminal state and ``ended_at`` timestamp."""
    if not turn_id:
        return
    if result is not None and result.ok:
        state, stop_reason = "completed", None
    elif result is not None and result.status in ("cancelled", "timeout"):
        state = result.status
        stop_reason = reason or result.reason
    else:
        state = "failed"
        stop_reason = reason or (result.reason if result is not None else None)
    with database.transaction() as session:
        row = session.get(TurnRow, turn_id)
        if row is not None and row.state == "running":
            row.state = state
            row.stop_reason = stop_reason
            row.ended_at = now_utc()


def recover_interrupted_turns(database: Database) -> int:
    """Close any ``turns`` left ``running`` by a previous daemon crash/restart as ``interrupted``."""
    now = now_utc()
    with database.transaction() as session:
        running = list(session.scalars(select(TurnRow).where(TurnRow.state == "running")))
        if not running:
            return 0
        chat_convs = {
            cid
            for cid in session.scalars(
                select(ChatRow.conversation_id).where(
                    ChatRow.conversation_id.in_([row.conversation_id for row in running])
                )
            )
        }
        for row in running:
            row.state = "interrupted"
            row.stop_reason = "daemon_restarted"
            row.ended_at = now
            if row.conversation_id in chat_convs:
                session.add(
                    MessageRow(
                        conversation_id=row.conversation_id,
                        turn_id=row.id,
                        role="system",
                        kind="system_notice",
                        content="Turn interrupted: the daemon stopped before the Agent finished.",
                        created_at=now,
                    )
                )
        return len(running)


def keep_agent_session_id(
    database: Database,
    owner: Literal["chat", "job"],
    owner_id: int,
) -> Callable[[str], None]:
    """Return an ``on_session`` callback that stores an Agent-issued session ID once on the Chat or Job row."""

    def keep(session_id: str) -> None:
        with database.transaction() as session:
            row: ChatRow | JobRow | None = (
                session.get(ChatRow, owner_id) if owner == "chat" else session.get(JobRow, owner_id)
            )
            if row is not None and row.agent_session_id is None:
                row.agent_session_id = session_id

    return keep
