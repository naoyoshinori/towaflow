"""Chat and chat-message domain services for the approved v1 model."""

from __future__ import annotations

from typing import TypedDict
import builtins
from .audit import record_audit
from .conversations import (
    MAX_MESSAGE_INSTRUCTIONS as MAX_MESSAGE_INSTRUCTIONS,
    MESSAGE_KINDS as MESSAGE_KINDS,
    ROLES as ROLES,
    ConversationError,
    ConversationService,
    parse_message_payload as _parse_payload,
    validate_message_input as _validate_conversation_message_input,
)
import re
from dataclasses import asdict, dataclass
from sqlalchemy import select
from ..infra.clock import now_utc
from ..database import Database
from ..database.numbers import allocate_workspace_number
from ..database.preload import preload
from .listing import arrange
from .query_helpers import contains
from ..database.tables import AgentToolRow, ChatRow, MessageRow, WorkspaceRow, new_conversation
from .system_settings import resolve_reference
from .tasks import Task, TaskService
from ..infra.validation import Validation
from ..infra.versioning import check_expected_version
from ..infra.errors import DomainError, NotFoundError

_UNSET = object()


def _chat_message(row: MessageRow, chat_number: int) -> ChatMessage:
    return ChatMessage(
        id=row.id,
        chat_number=chat_number,
        role=row.role,
        text=row.text,
        created_at=row.created_at,
        turn_id=row.turn_id,
        kind=row.kind,
        content=row.content,
        payload=_parse_payload(row.payload),
    )


class ChatError(DomainError):
    pass


class ChatNotFound(NotFoundError, ChatError):
    pass


class _CheckedChatFields(TypedDict, total=False):
    title: str
    agent_tool_id: int | None
    agent_tool_name_snapshot: str | None


@dataclass(frozen=True)
class Chat:
    id: int
    workspace_name: str
    number: int
    title: str
    agent_tool: dict | None
    agent_config_name: str | None
    agent_session_id: str | None
    archived: bool
    version: int
    created_at: str
    updated_at: str
    pinned_at: str | None


@dataclass(frozen=True)
class ChatMessage:
    id: int
    chat_number: int
    role: str
    text: str
    created_at: str
    turn_id: str | None = None
    kind: str = "text"
    content: str = ""
    payload: dict | None = None


def _title(text):
    line = next((x.strip() for x in text.splitlines() if x.strip()), "Task")
    line = re.sub(r"^(?:#{1,6}\s*|[-*+]\s+|\d+[.)]\s+)", "", line)
    line = re.sub(r"^[*_`]+|[*_`]+$", "", line).strip()
    return (line or "Task")[:80]


class ChatService:
    def __init__(self, database: Database, tasks: TaskService | None = None):
        self.database = database
        self.tasks = tasks or TaskService(database)

    def create(
        self,
        workspace_name: str,
        *,
        title: str | None = None,
        agent_tool_name: str | None | object = _UNSET,
        agent_config_name: str | None | object = _UNSET,
        who="local",
        client="service",
    ):
        with self.database.transaction() as s:
            workspace = self._workspace(s, workspace_name)
            problems = Validation()
            found = self._check(s, problems, title=_UNSET if title is None else title, agent_tool_name=agent_tool_name)
            aid = found.get("agent_tool_id")
            agent_snap = found.get("agent_tool_name_snapshot")
            if agent_config_name is _UNSET:
                config_name = None
            else:
                config_name = self._check_config_name(s, problems, aid, agent_config_name)
            problems.raise_if_any()  # nothing is numbered or written while a problem is known
            n = allocate_workspace_number(s, workspace.id, "chat")
            row = ChatRow(
                workspace_id=workspace.id,
                conversation_id=new_conversation(s, workspace.id, "chat"),
                number=n,
                title=found.get("title", f"CHAT#{n}"),
                agent_tool_id=aid,
                agent_tool_name_snapshot=agent_snap,
                agent_config_name=config_name,
                agent_session_id=None,
                archived=0,
                created_at=(now := now_utc()),
                updated_at=now,
            )
            s.add(row)
            s.flush()
            v = self._view(s, row, workspace.name)
            record_audit(s, "chat.created", who, client, asdict(v))
            return v

    def get(self, workspace_name, number):
        with self.database.read() as s:
            workspace = self._workspace(s, workspace_name)
            return self._view(s, self._chat(s, workspace.id, number), workspace.name)

    def list(
        self,
        workspace_name,
        *,
        archive="active",
        q=None,
        limit=50,
        pinned=None,
        before_updated_at=None,
        before_number=None,
        with_more: bool = False,
    ):
        if archive not in {"active", "archived", "all"}:
            raise ChatError("archive must be active, archived, or all")
        if limit < 1 or limit > 500:
            raise ChatError("limit must be between 1 and 500")
        with self.database.read() as s:
            workspace = self._workspace(s, workspace_name)
            query = select(ChatRow).where(ChatRow.workspace_id == workspace.id)
            if archive != "all":
                query = query.where(ChatRow.archived == (archive == "archived"))
            search = contains(q, ChatRow.title)
            if search is not None:
                query = query.where(search)
            query = arrange(
                query,
                ChatRow,
                pinned=pinned,
                before_updated_at=before_updated_at,
                before_number=before_number,
                error=ChatError,
            )
            fetch = limit + 1 if with_more else limit
            rows = list(s.scalars(query.limit(fetch)))
            has_more = with_more and len(rows) > limit
            shown = rows[:limit]
            preload(s, AgentToolRow, (r.agent_tool_id for r in shown))
            items = [self._view(s, r, workspace.name) for r in shown]
            return (items, has_more) if with_more else items

    def update(
        self,
        workspace_name,
        number,
        *,
        title=_UNSET,
        agent_tool_name=_UNSET,
        agent_config_name=_UNSET,
        archived=_UNSET,
        pinned=_UNSET,
        expected_version=None,
        who="local",
        client="service",
    ):
        with self.database.transaction() as s:
            workspace = self._workspace(s, workspace_name)
            r = self._chat(s, workspace.id, number)
            check_expected_version(expected_version, int(r.version or 1))
            problems = Validation()
            found = self._check(s, problems, title=title, agent_tool_name=agent_tool_name)
            target_agent_tool_id = found.get("agent_tool_id", r.agent_tool_id)
            checked_config = _UNSET
            if agent_config_name is not _UNSET:
                checked_config = self._check_config_name(s, problems, target_agent_tool_id, agent_config_name)
            if pinned is not _UNSET and not isinstance(pinned, bool):
                raise ChatError("pinned must be a boolean")
            if archived is not _UNSET and not isinstance(archived, bool):
                raise ChatError("archived must be a boolean")
            problems.raise_if_any()
            if "title" in found:
                r.title = found["title"]
                r.updated_at = now_utc()
            if "agent_tool_id" in found:
                if found["agent_tool_id"] != r.agent_tool_id:
                    r.agent_session_id = None
                    if checked_config is _UNSET:
                        r.agent_config_name = None
                r.agent_tool_id = found["agent_tool_id"]
                r.agent_tool_name_snapshot = found.get("agent_tool_name_snapshot")
                r.updated_at = now_utc()
            if checked_config is not _UNSET:
                r.agent_config_name = checked_config
                r.updated_at = now_utc()
            if pinned is not _UNSET:  # pinning and archiving do not count as activity
                if pinned and r.pinned_at is None:
                    r.pinned_at = now_utc()
                elif not pinned:
                    r.pinned_at = None
            if isinstance(archived, bool):
                r.archived = int(archived)
            r.version = int(r.version or 1) + 1
            v = self._view(s, r, workspace.name)
            record_audit(s, "chat.updated", who, client, asdict(v))
            return v

    def delete(self, workspace_name, number, *, expected_version=None, who="local", client="service"):
        with self.database.transaction() as s:
            workspace = self._workspace(s, workspace_name)
            r = self._chat(s, workspace.id, number)
            check_expected_version(expected_version, int(r.version or 1))
            detail = {"workspace_name": workspace.name, "number": r.number}
            s.delete(r)
            record_audit(s, "chat.deleted", who, client, detail)

    def validate_message_input(self, *, role, text, instructions=None) -> tuple[str, builtins.list[str]]:
        try:
            return _validate_conversation_message_input(role=role, text=text, instructions=instructions)
        except ConversationError as exc:
            raise ChatError(str(exc)) from exc

    def add_message(
        self,
        workspace_name,
        number,
        *,
        role,
        text,
        instructions=None,
        turn_id: str | None = None,
        who="local",
        client="service",
    ):
        self.validate_message_input(role=role, text=text, instructions=instructions)
        with self.database.transaction() as s:
            workspace = self._workspace(s, workspace_name)
            c = self._chat(s, workspace.id, number)
            was_archived = bool(c.archived)
            try:
                inst_rows, main_row = ConversationService.append_message(
                    s,
                    c.conversation_id,
                    role=role,
                    text=text,
                    instructions=instructions,
                    turn_id=turn_id,
                )
            except ConversationError as exc:
                raise ChatError(str(exc)) from exc
            if was_archived:
                c.archived = 0
                c.version = int(c.version or 1) + 1
            for ir in inst_rows:
                iv = _chat_message(ir, c.number)
                record_audit(s, "chat.message.created", who, client, asdict(iv))
            c.updated_at = main_row.created_at
            if was_archived:
                record_audit(s, "chat.updated", who, client, asdict(self._view(s, c, workspace.name)))
            v = _chat_message(main_row, c.number)
            record_audit(s, "chat.message.created", who, client, asdict(v))
            return v

    def messages(
        self,
        workspace_name,
        number,
        *,
        after_id=None,
        before_id=None,
        tail: bool = False,
        limit=200,
        role=None,
        kind=None,
        with_more: bool = False,
    ):
        with self.database.read() as s:
            workspace = self._workspace(s, workspace_name)
            c = self._chat(s, workspace.id, number)
            try:
                rows, has_more = ConversationService.list_rows(
                    s,
                    c.conversation_id,
                    after_id=after_id,
                    before_id=before_id,
                    tail=tail,
                    limit=limit,
                    role=role,
                    kind=kind,
                    with_more=with_more,
                )
            except ConversationError as exc:
                raise ChatError(str(exc)) from exc
            items = [_chat_message(r, c.number) for r in rows]
            return (items, has_more) if with_more else items

    def create_task(
        self,
        workspace_name,
        number,
        *,
        message_id=None,
        title=None,
        content=None,
        status="todo",
        who="local",
        client="service",
    ) -> Task:
        # one transaction: the Chat is not deleted between the checks and the Task's creation
        with self.database.transaction() as s:
            workspace = self._workspace(s, workspace_name)
            c = self._chat(s, workspace.id, number)
            source = None
            if message_id is not None:
                m = s.get(MessageRow, message_id)
                if m is None or m.conversation_id != c.conversation_id or m.role != "assistant":
                    raise ChatError("message_id must identify an assistant message in the same chat")
                source = m.text
            body = content if content is not None else source
            if body is None:
                raise ChatError("content or message_id is required")
            return self.tasks.create_in(
                s,
                workspace,
                title=title or _title(body),
                content=body,
                status=status,
                chat_number=number,
                who=who,
                client=client,
            )

    @staticmethod
    def _str(v, field):
        if not isinstance(v, str) or not v.strip():
            raise ChatError(f"{field} must not be empty")
        return v.strip()

    @staticmethod
    def _workspace(s, name):
        r = s.execute(select(WorkspaceRow).where(WorkspaceRow.name == name)).scalar_one_or_none()
        if r is None:
            raise ChatNotFound(f"workspace not found: {name}")
        return r

    @staticmethod
    def _chat(s, workspace_id, n):
        r = s.execute(
            select(ChatRow).where(ChatRow.workspace_id == workspace_id, ChatRow.number == n)
        ).scalar_one_or_none()
        if r is None:
            raise ChatNotFound(f"chat not found: {n}")
        return r

    @staticmethod
    def _check(s, problems, *, title: object = _UNSET, agent_tool_name: object = _UNSET) -> _CheckedChatFields:
        """Check each field that was given, collecting every problem; the values that passed come back by column."""
        found: _CheckedChatFields = {}
        if title is not _UNSET:
            if isinstance(title, str) and title.strip():
                found["title"] = title.strip()
            else:
                problems.add("title", "title must not be empty")
        if agent_tool_name is not _UNSET:
            found["agent_tool_id"] = None  # None: the Chat has no Agent of its own
            found["agent_tool_name_snapshot"] = None
            if agent_tool_name is not None:
                agent_tool = s.execute(
                    select(AgentToolRow).where(AgentToolRow.name == agent_tool_name)
                ).scalar_one_or_none()
                if agent_tool is None:
                    problems.add("agent_tool_name", f"agent not found: {agent_tool_name}")
                else:
                    found["agent_tool_id"] = agent_tool.id
                    found["agent_tool_name_snapshot"] = agent_tool.name
        return found

    @staticmethod
    def _check_config_name(s, problems, agent_tool_id: int | None, agent_config_name) -> str | None:
        if agent_config_name is None:
            return None
        if not isinstance(agent_config_name, str) or not agent_config_name.strip():
            problems.add("agent_config_name", "agent_config_name must not be empty")
            return None
        cleaned = agent_config_name.strip()
        if agent_tool_id is None:
            problems.add("agent_config_name", "agent_config_name requires an Agent")
            return None
        agent_tool = s.get(AgentToolRow, agent_tool_id)
        if agent_tool is None:
            return None
        if agent_tool.type != "acp":
            problems.add("agent_config_name", f"Agent '{agent_tool.name}' does not support configs")
            return None
        valid_names = {item.get("name") for item in agent_tool.configs}
        if cleaned not in valid_names:
            problems.add("agent_config_name", f"config '{cleaned}' not found on Agent '{agent_tool.name}'")
            return None
        return cleaned

    @staticmethod
    def _view(s, r, workspace_name):
        agent_tool = resolve_reference(s, AgentToolRow, r.agent_tool_id, r.agent_tool_name_snapshot)
        return Chat(
            r.id,
            workspace_name,
            r.number,
            r.title,
            agent_tool,
            r.agent_config_name,
            r.agent_session_id,
            bool(r.archived),
            int(r.version or 1),
            r.created_at,
            r.updated_at,
            r.pinned_at,
        )
