"""Durable requests of Agents that ask a person for something while they work (docs/design/agents.md).

A request is a permission (`kind = permission`) or a question (`kind = question`). It is created `pending` when the
Agent asks and is never answered automatically. A reply claims it atomically (`delivering`) before it is forwarded to
the Agent, so two clients cannot answer it twice; it becomes `resolved` once the Agent accepted the reply, or
`delivery_failed` when it did not.
"""

from __future__ import annotations

import builtins
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypedDict, cast

from sqlalchemy.engine import CursorResult

from sqlalchemy import func, select, update
from sqlalchemy.orm.attributes import flag_modified

from ..infra.clock import now_utc
from .notifications import sync_chat_waiting
from ..infra.permission_policy import PermissionRuleSpec
from .permission_rules import save_rule
from ..infra.redaction import redact_value
from ..database import Database
from ..database.tables import AgentRequestRow, ChatRow, JobRow, MessageRow, WorkspaceRow
from ..infra.errors import ConflictError, DomainError, NotFoundError

KINDS = ("permission", "question")
OPEN_STATES = ("pending", "delivering", "delivery_failed")
CLOSED_STATES = ("resolved", "cancelled", "interrupted")
CLAIMABLE_STATES = ("pending", "delivery_failed")
# The decision a person makes on a permission, and what the Agent is told (`reply`) and whether it is remembered.
# "Allow always" is kept by TowaFlow as a rule of the Workspace: the Agent is told "allow once", never its own "always".
PermissionWire = Literal["once", "reject"]
WireReply = PermissionWire | list[list[str]]
DECISIONS: dict[str, tuple[PermissionWire, bool]] = {
    "allow_once": ("once", False),
    "allow_always": ("once", True),
    "deny": ("reject", False),
}
REPLY_DECISIONS = {"once": "allow_once", "always": "allow_always", "reject": "deny"}
# Limits of a question and of its answers.
MAX_QUESTIONS = 10
MAX_CHOICES = 50
MAX_ANSWERS = 50
MAX_QUESTION_CHARS = 4000
MAX_CHOICE_CHARS = 500
MAX_ANSWER_CHARS = 8000


class RequestServiceError(RuntimeError):
    """Base of the request service's errors."""


class RequestNotFound(NotFoundError, RequestServiceError):
    pass


class RequestConflict(ConflictError, RequestServiceError):
    pass


class RequestInvalid(DomainError, RequestServiceError):
    pass


class DeliveryFailed(RequestServiceError):
    """The Agent did not accept the reply; the request stays visible as `delivery_failed`."""


class PermissionResponse(TypedDict):
    decision: str
    remember: bool


class QuestionResponse(TypedDict):
    answers: list[list[str]]


RequestResponse = PermissionResponse | QuestionResponse


def _load_json_dict(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        loaded = json.loads(raw)
    except ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _load_optional_json_dict(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    try:
        loaded = json.loads(raw)
    except ValueError:
        return None
    return loaded if isinstance(loaded, dict) else None


@dataclass(frozen=True)
class AgentRequest:
    """Domain model for a permission or question raised within a Conversation."""

    kind: str  # "permission" | "question"
    external_id: str
    session_id: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class RequestView:
    id: int
    kind: str
    source: str
    state: str
    payload: dict[str, Any]
    response: dict[str, Any] | None
    created_at: str
    resolved_at: str | None


@dataclass(frozen=True)
class Claim:
    id: int
    kind: str
    source: str
    external_id: str
    session_id: str
    wire: WireReply  # what the Agent is told: `once` | `reject` for a permission, the answers for a question
    response: RequestResponse
    retry: bool  # an earlier delivery failed: check that the Agent still waits before forwarding again
    settled: bool = False  # the same reply was already delivered: nothing is forwarded again
    remember_rule: dict[str, Any] | None = None  # "Allow always": the rule to save once the Agent accepted the reply


def _request_summary(row: AgentRequestRow) -> str:
    """Short redacted human-readable summary of a request for its timeline event."""
    payload = _load_json_dict(row.payload)
    if row.kind == "permission":
        for key in ("title", "description", "tool", "action", "kind"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()[:200]
        return "Permission request"
    questions = payload.get("questions") if isinstance(payload, dict) else None
    if isinstance(questions, list) and questions:
        first = questions[0]
        if isinstance(first, dict):
            text = first.get("header") or first.get("question")
            if isinstance(text, str) and text.strip():
                return text.strip()[:200]
    return "Question request"


def _append_request_event(session, row: AgentRequestRow, timestamp: str) -> None:
    """Append a structured ``request_event`` message when a request settles, making the timeline self-contained."""
    response = _load_optional_json_dict(row.response)
    event_payload = redact_value(
        {
            "request_id": row.id,
            "request_kind": row.kind,
            "state": row.state,
            "summary": _request_summary(row),
            **({"response": response} if response is not None else {}),
        }
    )
    session.add(
        MessageRow(
            conversation_id=row.conversation_id,
            turn_id=row.turn_id,
            role="system",
            kind="request_event",
            content="",
            payload=json.dumps(event_payload, ensure_ascii=False, sort_keys=True),
            created_at=timestamp,
        )
    )


def view(row: AgentRequestRow) -> RequestView:
    return RequestView(
        id=row.id,
        kind=row.kind,
        source=row.source,
        state=row.state,
        payload=_load_json_dict(row.payload),
        response=_load_optional_json_dict(row.response),
        created_at=row.created_at,
        resolved_at=row.resolved_at,
    )


def check_question_payload(payload: Mapping[str, Any]) -> None:
    """The shape of a question as stored: `questions`, each with `question`, optional `header`, `choices` (a list of
    `{label, description}`), `multiple` and `custom` (free text allowed besides the choices)."""
    questions = payload.get("questions")
    if not isinstance(questions, list) or not 1 <= len(questions) <= MAX_QUESTIONS:
        raise RequestInvalid(f"a request holds between 1 and {MAX_QUESTIONS} questions")
    for item in questions:
        if not isinstance(item, dict) or not isinstance(item.get("question"), str) or not item["question"].strip():
            raise RequestInvalid("a question needs text")
        if len(item["question"]) > MAX_QUESTION_CHARS:
            raise RequestInvalid(f"a question is at most {MAX_QUESTION_CHARS} characters")
        choices = item.get("choices") or []
        if not isinstance(choices, list) or len(choices) > MAX_CHOICES:
            raise RequestInvalid(f"a question has at most {MAX_CHOICES} choices")
        for choice in choices:
            label = choice.get("label") if isinstance(choice, dict) else None
            if not isinstance(label, str) or not label.strip() or len(label) > MAX_CHOICE_CHARS:
                raise RequestInvalid(f"a choice needs a label of at most {MAX_CHOICE_CHARS} characters")


def check_answers(payload: Mapping[str, Any], answers: object) -> list[list[str]]:
    """The answers a person gave against the questions asked: one list of strings per question."""
    questions = payload["questions"]
    if not isinstance(answers, list) or len(answers) != len(questions):
        raise RequestInvalid(f"give one answer list for each of the {len(questions)} questions")
    checked: list[list[str]] = []
    for item, given in zip(questions, answers, strict=True):
        if not isinstance(given, list) or not all(isinstance(a, str) for a in given):
            raise RequestInvalid("an answer is a list of text values")
        values = [a.strip() for a in given]
        if not values or any(not v for v in values) or len(values) > MAX_ANSWERS:
            raise RequestInvalid("every question needs an answer")
        if any(len(v) > MAX_ANSWER_CHARS for v in values):
            raise RequestInvalid(f"an answer is at most {MAX_ANSWER_CHARS} characters")
        if not item.get("multiple") and len(values) != 1:
            raise RequestInvalid("this question takes one answer")
        labels = {c["label"] for c in item.get("choices") or []}
        if labels and not item.get("custom") and values != ["Skipped"] and any(v not in labels for v in values):
            raise RequestInvalid("the answer must be one of the choices")
        checked.append(values)
    return checked


class AgentRequestService:
    def __init__(self, database: Database):
        self.database = database
        self._claimed_by: dict[int, tuple[str, str]] = {}  # request ID -> who answered "Allow always"

    # --- recording (called by the running turn) ---------------------------------------------------------

    def record(
        self,
        owner: str,
        workspace_id: int,
        owner_id: int,
        request: AgentRequest,
        *,
        source: str,
        turn_id: str | None = None,
    ) -> int:
        """Store a request the Agent asked for; the same request again changes nothing. Returns its ID."""
        if request.kind not in KINDS:
            raise RequestInvalid(f"unknown request kind: {request.kind}")
        if request.kind == "question":
            check_question_payload(request.payload)
        with self.database.transaction() as session:
            row = session.scalar(
                select(AgentRequestRow).where(
                    AgentRequestRow.session_id == request.session_id,
                    AgentRequestRow.external_id == request.external_id,
                )
            )
            if row is not None:
                return row.id
            row = AgentRequestRow(
                workspace_id=workspace_id,
                conversation_id=self._conversation_id(session, owner, owner_id),
                turn_id=turn_id,
                kind=request.kind,
                source=source,
                session_id=request.session_id,
                external_id=request.external_id,
                payload=json.dumps(request.payload, ensure_ascii=False, sort_keys=True),
                state="pending",
                created_at=now_utc(),
            )
            session.add(row)
            session.flush()
            sync_chat_waiting(session, row.conversation_id)
            return row.id

    def resolved_by_agent(self, session_id: str, external_id: str, reply: object) -> None:
        """The Agent reports the request answered (our reply arrived, or it was answered elsewhere). For a permission
        `reply` is `once`, `always` or `reject`; for a question it is the answers, or None when it was dismissed."""
        with self.database.transaction() as session:
            row = session.scalar(
                select(AgentRequestRow).where(
                    AgentRequestRow.session_id == session_id, AgentRequestRow.external_id == external_id
                )
            )
            if row is None or row.state in CLOSED_STATES:
                if row is not None:
                    self._claimed_by.pop(row.id, None)
                return
            now = now_utc()
            row.state = "resolved"
            row.resolved_at = row.resolved_at or now
            self._remember(session, row)  # the Agent took the reply before our own delivery noted it
            if row.response is None:
                if row.kind == "permission" and reply in REPLY_DECISIONS:
                    row.response = json.dumps({"decision": REPLY_DECISIONS[reply], "remember": False})
                elif row.kind == "question" and isinstance(reply, list):
                    row.response = json.dumps({"answers": reply}, ensure_ascii=False)
            _append_request_event(session, row, now)
            sync_chat_waiting(session, row.conversation_id)

    def conversation_id(self, owner: str, owner_id: int) -> int:
        """The conversation of a Chat or a Job, by its internal ID."""
        with self.database.read() as session:
            return self._conversation_id(session, owner, owner_id)

    def open_counts(self, owner: str, owner_ids: Sequence[int]) -> dict[int, int]:
        """Count open requests per Chat or Job in a single GROUP BY query."""
        if owner == "chat":
            model: Any = ChatRow
        elif owner == "job":
            model = JobRow
        else:
            raise RequestInvalid(f"unknown owner: {owner}")
        unique_ids = list(dict.fromkeys(owner_ids))
        if not unique_ids:
            return {}
        with self.database.read() as session:
            rows = session.execute(
                select(model.id, func.count(AgentRequestRow.id))
                .join(AgentRequestRow, AgentRequestRow.conversation_id == model.conversation_id)
                .where(model.id.in_(unique_ids), AgentRequestRow.state.in_(OPEN_STATES))
                .group_by(model.id)
            ).all()
        found = {int(owner_id): int(count) for owner_id, count in rows}
        return {owner_id: found.get(owner_id, 0) for owner_id in unique_ids}

    def open_count(self, owner: str, owner_id: int) -> int:
        return self.open_counts(owner, [owner_id]).get(owner_id, 0)

    def close_open(self, owner: str, owner_id: int, state: str) -> int:
        """Leave no request open: `cancelled` (the work was cancelled) or `interrupted` (the turn ended)."""
        with self.database.transaction() as session:
            rows = self._open(session, owner, owner_id)
            now = now_utc()
            for row in rows:
                self._claimed_by.pop(row.id, None)
                row.state = state
                row.resolved_at = now
                _append_request_event(session, row, now)
            if rows:
                sync_chat_waiting(session, rows[0].conversation_id)
            return len(rows)

    @staticmethod
    def cancel_open_in(session, conversation_id: int) -> None:
        """Within the caller's transaction: close every open request of a conversation as `cancelled`, so a reply that
        arrives after the work was cancelled finds nothing to answer."""
        now = now_utc()
        for row in session.scalars(
            select(AgentRequestRow).where(
                AgentRequestRow.conversation_id == conversation_id, AgentRequestRow.state.in_(OPEN_STATES)
            )
        ):
            row.state = "cancelled"
            row.resolved_at = now
            _append_request_event(session, row, now)
        sync_chat_waiting(session, conversation_id)

    def interrupt_all(self) -> None:
        """Startup: no turn survives a restart, so every open request is interrupted. A Chat that was waiting shows
        a system message telling the person to send again."""
        with self.database.transaction() as session:
            rows = list(session.scalars(select(AgentRequestRow).where(AgentRequestRow.state.in_(OPEN_STATES))))
            conversations = set()
            now = now_utc()
            self._claimed_by.clear()
            for row in rows:
                row.state = "interrupted"
                row.resolved_at = now
                _append_request_event(session, row, now)
                conversations.add(row.conversation_id)
            for conversation_id in sorted(conversations):
                sync_chat_waiting(session, conversation_id)
                chat = session.scalar(select(ChatRow).where(ChatRow.conversation_id == conversation_id))
                if chat is not None:  # only a Chat is told; a Job's conversation is not
                    chat.updated_at = now_utc()
                    session.add(
                        MessageRow(
                            conversation_id=conversation_id,
                            role="system",
                            kind="system_notice",
                            content="The daemon restarted while the Agent was waiting for you. "
                            "The request was not answered; send the message again.",
                            created_at=now_utc(),
                        )
                    )

    # --- the API ----------------------------------------------------------------------------------------

    def list(self, owner: str, workspace_name: str, number: int) -> list[RequestView]:
        with self.database.read() as session:
            _, row = self._owner(session, owner, workspace_name, number)
            rows = session.scalars(
                select(AgentRequestRow)
                .where(AgentRequestRow.conversation_id == row.conversation_id)
                .order_by(AgentRequestRow.id)
            )
            return [view(r) for r in rows]

    def claim(
        self,
        owner: str,
        workspace_name: str,
        number: int,
        request_id: int,
        reply: dict,
        *,
        who: str = "local",
        client: str = "web-api",
    ) -> Claim:
        """Take a request for forwarding. Only one caller can: a second one finds it `delivering` or `resolved`.

        Sending the reply that already resolved the request again is not an error (the answer may have been lost on
        its way back): the claim is `settled` and nothing is forwarded. A different reply, or a request that is being
        delivered, is a conflict."""
        with self.database.transaction() as session:
            _, parent = self._owner(session, owner, workspace_name, number)
            row = session.get(AgentRequestRow, request_id)
            if row is None or row.conversation_id != parent.conversation_id:
                raise RequestNotFound(f"request not found: {request_id}")
            payload = _load_json_dict(row.payload)
            response, wire = self._check_reply(row.kind, payload, reply)
            if row.state == "resolved" and _load_optional_json_dict(row.response) == response:
                return Claim(row.id, row.kind, row.source, row.external_id, row.session_id, wire, response, False, True)
            if row.state not in CLAIMABLE_STATES:
                raise RequestConflict(f"the request is {row.state}")
            retry = row.state == "delivery_failed"
            claimed = cast(
                CursorResult[Any],
                session.execute(
                    update(AgentRequestRow)
                    .where(AgentRequestRow.id == request_id, AgentRequestRow.state.in_(CLAIMABLE_STATES))
                    .values(state="delivering", response=json.dumps(response, ensure_ascii=False))
                ),
            ).rowcount
            if claimed != 1:
                raise RequestConflict("the request is being answered already")
            session.refresh(row)
            flag_modified(row, "state")  # a bulk UPDATE is invisible to change notifications
            rule = payload.get("remember_rule") if response.get("remember") else None
            if rule is not None:
                self._claimed_by[request_id] = (who, client)  # whoever it is, the rule is saved in their name
            return Claim(
                row.id, row.kind, row.source, row.external_id, row.session_id, wire, response, retry, remember_rule=rule
            )

    @staticmethod
    def _check_reply(
        kind: str, payload: Mapping[str, Any], reply: Mapping[str, Any]
    ) -> tuple[RequestResponse, WireReply]:
        """(what is stored, what the Agent is told) for a reply, or RequestInvalid."""
        if kind == "permission":
            decision = reply.get("decision")
            if set(reply) != {"decision"} or decision not in DECISIONS:
                raise RequestInvalid("a permission is answered with decision: allow_once, allow_always or deny")
            wire, remember = DECISIONS[decision]
            if remember and not (payload.get("supports_remember") and isinstance(payload.get("remember_rule"), dict)):
                raise RequestInvalid("this request cannot be remembered; allow it once or deny it")
            return {"decision": decision, "remember": remember}, wire
        if set(reply) != {"answers"}:
            raise RequestInvalid("a question is answered with answers")
        answers = check_answers(payload, reply["answers"])
        return {"answers": answers}, answers

    def complete(self, request_id: int) -> None:
        """The Agent accepted the reply. "Allow always" saves its rule in the same step, so a reply the Agent did not
        accept leaves no rule behind."""
        self._finish(request_id, "resolved")

    def fail(self, request_id: int) -> None:
        self._finish(request_id, "delivery_failed")

    def interrupt(self, request_id: int) -> None:
        self._finish(request_id, "interrupted")

    def _finish(self, request_id: int, state: str) -> None:
        with self.database.transaction() as session:
            row = session.get(AgentRequestRow, request_id)
            if row is None or row.state in CLOSED_STATES:
                self._claimed_by.pop(request_id, None)
                return  # an end stays an end: a late delivery failure must not reopen a cancelled request
            row.state = state
            if state == "resolved":
                self._remember(session, row)
            if state != "delivery_failed":
                self._claimed_by.pop(request_id, None)
                now = now_utc()
                row.resolved_at = row.resolved_at or now
                _append_request_event(session, row, now)
                sync_chat_waiting(session, row.conversation_id)

    def _remember(self, session, row: AgentRequestRow) -> None:
        who, client = self._claimed_by.pop(row.id, ("local", "web-api"))
        response = _load_json_dict(row.response)
        rule = _load_json_dict(row.payload).get("remember_rule") if row.kind == "permission" else None
        if not response.get("remember") or not isinstance(rule, dict):
            return
        try:
            spec = PermissionRuleSpec(rule["kind"], rule["tool_name"], rule["match_target"], rule["label"])
        except KeyError:
            return
        workspace = session.get(WorkspaceRow, row.workspace_id)
        if workspace is None:
            return
        save_rule(session, workspace.id, workspace.name, spec, who, client)

    # --- helpers ----------------------------------------------------------------------------------------

    @staticmethod
    def _open(session, owner: str, owner_id: int) -> builtins.list[AgentRequestRow]:
        conv_id = AgentRequestService._find_conversation_id(session, owner, owner_id)
        if conv_id is None:
            return []
        return list(
            session.scalars(
                select(AgentRequestRow).where(
                    AgentRequestRow.conversation_id == conv_id,
                    AgentRequestRow.state.in_(OPEN_STATES),
                )
            )
        )

    @staticmethod
    def _find_conversation_id(session, owner: str, owner_id: int) -> int | None:
        parent = session.get(ChatRow if owner == "chat" else JobRow, owner_id)
        return None if parent is None else parent.conversation_id

    @staticmethod
    def _conversation_id(session, owner: str, owner_id: int) -> int:
        conv_id = AgentRequestService._find_conversation_id(session, owner, owner_id)
        if conv_id is None:
            raise RequestNotFound(f"{owner} not found: {owner_id}")
        return conv_id

    @staticmethod
    def _owner(session, owner: str, workspace_name: str, number: int):
        workspace = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
        if workspace is None:
            raise RequestNotFound(f"workspace not found: {workspace_name}")
        model = ChatRow if owner == "chat" else JobRow
        parent = session.scalar(select(model).where(model.workspace_id == workspace.id, model.number == number))
        if parent is None:
            raise RequestNotFound(f"{owner} not found: {number}")
        return workspace, parent
