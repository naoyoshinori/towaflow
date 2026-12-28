"""Shared Conversation message service for Chat and Job conversations."""

from __future__ import annotations

import builtins
from collections.abc import Sequence
import json
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database.tables import MessageRow
from ..infra.clock import now_utc
from ..infra.errors import DomainError
from ..infra.text_limits import text_length_error

ROLES = {"user", "assistant", "system", "tool"}
MESSAGE_KINDS = ("text", "tool_call", "request_event", "system_notice", "instruction", "auto_followup")
MAX_MESSAGE_INSTRUCTIONS = 3


class ConversationError(DomainError):
    pass


def parse_message_payload(raw: str | None) -> dict | None:
    if not raw:
        return None
    try:
        loaded = json.loads(raw)
        return loaded if isinstance(loaded, dict) else None
    except ValueError:
        return None


def _clean_text(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise ConversationError(f"{field} must be a string")
    cleaned = value.strip()
    if not cleaned:
        raise ConversationError(f"{field} cannot be empty")
    return cleaned


def validate_message_input(
    *, role: object, text: object, instructions: object = None
) -> tuple[str, builtins.list[str]]:
    if role not in ROLES:
        raise ConversationError("unsupported message role")
    cleaned_text = _clean_text(text, "text")
    if role == "user":
        length_error = text_length_error(cleaned_text, "content")
        if length_error is not None:
            raise ConversationError(length_error)
    inst_rows: list[str] = []
    if instructions is not None:
        if not isinstance(instructions, (list, tuple)):
            raise ConversationError("instructions must be a list")
        if len(instructions) > MAX_MESSAGE_INSTRUCTIONS:
            raise ConversationError(f"at most {MAX_MESSAGE_INSTRUCTIONS} instructions are allowed per message")
        for idx, item in enumerate(instructions):
            cleaned = _clean_text(item, f"instructions[{idx}]")
            if role == "user":
                inst_error = text_length_error(cleaned, f"instructions[{idx}]")
                if inst_error is not None:
                    raise ConversationError(inst_error)
            inst_rows.append(cleaned)
    return cleaned_text, inst_rows


def validate_list_filters(
    *, limit: int, role: str | Sequence[str] | None = None, kind: str | Sequence[str] | None = None
) -> tuple[list[str] | None, list[str] | None]:
    if limit < 1 or limit > 500:
        raise ConversationError("limit must be between 1 and 500")
    roles: list[str] | None = None
    if role is not None:
        roles = [role] if isinstance(role, str) else list(role)
        if any(item not in ROLES for item in roles):
            raise ConversationError("unsupported message role")
    kinds: list[str] | None = None
    if kind is not None:
        kinds = [kind] if isinstance(kind, str) else list(kind)
        if any(item not in MESSAGE_KINDS for item in kinds):
            raise ConversationError("unsupported message kind")
    return roles, kinds


@dataclass(frozen=True)
class ConversationMessage:
    id: int
    conversation_id: int
    role: str
    text: str
    created_at: str
    turn_id: str | None = None
    kind: str = "text"
    content: str = ""
    payload: dict | None = None


class ConversationService:
    """Stateless conversation message operations shared by ChatService and JobMessageService."""

    @staticmethod
    def list_rows(
        session: Session,
        conversation_id: int,
        *,
        after_id: int | None = None,
        before_id: int | None = None,
        tail: bool = False,
        limit: int = 200,
        role: str | Sequence[str] | None = None,
        kind: str | Sequence[str] | None = None,
        with_more: bool = False,
    ) -> tuple[builtins.list[MessageRow], bool]:
        roles, kinds = validate_list_filters(limit=limit, role=role, kind=kind)
        query = select(MessageRow).where(MessageRow.conversation_id == conversation_id)
        if after_id is not None:
            query = query.where(MessageRow.id > after_id)
        if before_id is not None:
            query = query.where(MessageRow.id < before_id)
        if roles:
            query = query.where(MessageRow.role.in_(roles))
        if kinds:
            query = query.where(MessageRow.kind.in_(kinds))
        fetch = limit + 1 if with_more else limit
        if tail or before_id is not None:
            rows = list(session.scalars(query.order_by(MessageRow.id.desc()).limit(fetch)))
            has_more = with_more and len(rows) > limit
            return list(reversed(rows[:limit])), has_more
        rows = list(session.scalars(query.order_by(MessageRow.id).limit(fetch)))
        has_more = with_more and len(rows) > limit
        return rows[:limit], has_more

    @staticmethod
    def append_message(
        session: Session,
        conversation_id: int,
        *,
        role: str,
        text: str,
        instructions: builtins.list[str] | None = None,
        turn_id: str | None = None,
        created_at: str | None = None,
    ) -> tuple[builtins.list[MessageRow], MessageRow]:
        cleaned_text, inst_rows = validate_message_input(role=role, text=text, instructions=instructions)
        ts = created_at or now_utc()
        created_instructions: list[MessageRow] = []
        for inst_text in inst_rows:
            ir = MessageRow(
                conversation_id=conversation_id,
                turn_id=turn_id,
                role=role,
                kind="instruction",
                content=inst_text,
                payload=None,
                created_at=ts,
            )
            session.add(ir)
            session.flush()
            created_instructions.append(ir)
        main_row = MessageRow(
            conversation_id=conversation_id,
            turn_id=turn_id,
            role=role,
            kind="system_notice" if role == "system" else "text",
            content=cleaned_text,
            created_at=ts,
        )
        session.add(main_row)
        session.flush()
        return created_instructions, main_row
