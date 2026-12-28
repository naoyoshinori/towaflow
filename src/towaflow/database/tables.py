"""Approved TowaFlow v1 SQLAlchemy schema."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import ForeignKey, Index, Integer, Text, UniqueConstraint, delete, event, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, validates

from ..infra.clock import now_utc
from ..infra.redaction import redact_text, redact_value


class Base(DeclarativeBase):
    pass


_AUTOINCREMENT = {"sqlite_autoincrement": True}


class SystemSettingRow(Base):
    """Installation-wide runtime setting stored as a JSON value."""

    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False, default=now_utc)


class ClientPreferenceRow(Base):
    """Generic namespaced JSON preference store for any UI client."""

    __tablename__ = "client_preferences"

    namespace: Mapped[str] = mapped_column(Text, primary_key=True)
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False, default=now_utc)


class IdempotencyKeyRow(Base):
    """Idempotency-Key reservations and the stored HTTP responses for safe retry of non-idempotent POST operations."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (Index("idx_idempotency_expires", "expires_at"),)

    key_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    principal: Mapped[str] = mapped_column(Text, primary_key=True)
    method: Mapped[str] = mapped_column(Text, primary_key=True)
    path: Mapped[str] = mapped_column(Text, primary_key=True)
    request_hash: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)  # "in_progress" or "completed"
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)  # NULL while in progress
    response_body: Mapped[str | None] = mapped_column(Text, nullable=True)  # NULL while in progress
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[str] = mapped_column(Text, nullable=False)


class ContainerProfileRow(Base):
    """Global Docker Compose container profile used by docker-mode Workspaces to isolate ACP Agents."""

    __tablename__ = "container_profiles"
    __table_args__ = (_AUTOINCREMENT,)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    service: Mapped[str] = mapped_column(Text, nullable=False)
    compose_yaml: Mapped[str] = mapped_column(Text, nullable=False)
    probe_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"), default=1)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)

    def probe_result_dict(self) -> dict[str, Any] | None:
        if not self.probe_result:
            return None
        try:
            loaded = json.loads(self.probe_result)
        except ValueError:
            return None
        return loaded if isinstance(loaded, dict) else None


class WorkspaceRow(Base):
    __tablename__ = "workspaces"
    __table_args__ = (_AUTOINCREMENT,)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    next_chat_number: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    next_task_number: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    next_queue_number: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    next_job_number: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"))
    work_directory: Mapped[str | None] = mapped_column(Text)
    execution_mode: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'host'"), default="host")
    container_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("container_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )
    archived: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"), default=1)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False, default=now_utc)
    last_agent_tool_id: Mapped[int | None] = mapped_column(ForeignKey("agent_tools.id", ondelete="SET NULL"))
    last_agent_config_name: Mapped[str | None] = mapped_column(Text)
    permission_rules: Mapped[list[WorkspacePermissionRuleRow]] = relationship(
        cascade="all, delete-orphan", lazy="select"
    )


class WorkspacePermissionRuleRow(Base):
    """What a person allowed for good ("Allow always") in a Workspace, and TowaFlow's own tools a new Workspace starts
    with. A request is answered without asking when a row matches its kind, tool name and `match_target`. The target is
    '' (never NULL: a UNIQUE key treats NULLs as different) when the tool name says it all."""

    __tablename__ = "workspace_permission_rules"
    __table_args__ = (
        UniqueConstraint("workspace_id", "kind", "tool_name", "match_target"),
        Index("idx_workspace_permission_rules_workspace", "workspace_id", "id"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    match_target: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"), default="")
    label: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class AgentToolRow(Base):
    __tablename__ = "agent_tools"
    __table_args__ = (_AUTOINCREMENT,)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    config: Mapped[str] = mapped_column(Text, nullable=False)  # JSON discriminated by `type`
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"), default=1)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)

    def config_dict(self) -> dict[str, Any]:
        loaded = json.loads(self.config) if self.config else {}
        return loaded if isinstance(loaded, dict) else {}

    @property
    def command(self) -> str:
        return str(self.config_dict().get("command") or "")

    @property
    def options(self) -> str:
        return str(self.config_dict().get("options") or "")

    @property
    def configs(self) -> list[dict[str, Any]]:
        """The named session settings of an ACP Agent, in the order they were saved."""
        value = self.config_dict().get("configs")
        return [dict(item) for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    @property
    def probe_result(self) -> dict[str, Any] | None:
        value = self.config_dict().get("probe_result")
        return value if isinstance(value, dict) else None

    @property
    def disable_towaflow_mcp(self) -> bool:
        return bool(self.config_dict().get("disable_towaflow_mcp", False))

    def resolve_session_settings(self, config_name: str | None = None) -> dict[str, Any]:
        """Resolve session_settings for the named config, falling back to the first config."""
        configs = self.configs
        if not configs:
            return {}
        chosen = None
        if config_name:
            chosen = next((item for item in configs if item.get("name") == config_name), None)
        if chosen is None:
            chosen = configs[0]
        value = chosen.get("session_settings")
        return dict(value) if isinstance(value, dict) else {}

    @property
    def session_settings(self) -> dict[str, Any] | None:
        """What is applied at the start of every turn when no config name is specified: the first config."""
        value = self.resolve_session_settings(None)
        return value if value else None


class WorkflowRow(Base):
    """A Workflow belongs to one Workspace; its name is unique within that Workspace."""

    __tablename__ = "workflows"
    __table_args__ = (
        UniqueConstraint("workspace_id", "name"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    config: Mapped[str] = mapped_column(Text, nullable=False)  # JSON: {"command", "options", "timeout_sec"}
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"), default=1)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)

    def config_dict(self) -> dict[str, Any]:
        loaded = json.loads(self.config) if self.config else {}
        return loaded if isinstance(loaded, dict) else {}

    @property
    def command(self) -> str:
        return str(self.config_dict().get("command") or "")

    @property
    def options(self) -> str:
        return str(self.config_dict().get("options") or "")

    @property
    def timeout_sec(self) -> int:
        value = self.config_dict().get("timeout_sec")
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 3600


class TaskRow(Base):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number"),
        Index("idx_tasks_workspace_status", "workspace_id", "status", "created_at", "id"),
        Index("idx_tasks_list", "workspace_id", "archived", "pinned_at", "updated_at", "number"),
        Index("idx_tasks_chat_id", "chat_id"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    chat_id: Mapped[int | None] = mapped_column(ForeignKey("chats.id", ondelete="SET NULL"))
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    archived: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"), default=1)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)
    pinned_at: Mapped[str | None] = mapped_column(Text)  # null: not pinned; set when pinned, kept through Archive

    def set_status(self, status: str) -> None:
        """A change made by the system (a Job starting or finishing) counts as an update of the Task."""
        self.status = status
        self.updated_at = now_utc()
        self.version = (self.version or 1) + 1


class TaskRevisionRow(Base):
    """Pre-update snapshot of a Task's content fields (`title`, `content`, `status`)."""

    __tablename__ = "task_revisions"
    __table_args__ = (
        UniqueConstraint("task_id", "version"),
        Index("idx_task_revisions_task_version", "task_id", "version"),
        Index("idx_task_revisions_created_at", "created_at"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)


class ConversationRow(Base):
    """What a Chat or a Job says: the parent of its messages and Agent requests. It belongs to exactly one Chat or Job
    (`kind` says which) and is deleted with it (see `_delete_conversation`)."""

    __tablename__ = "conversations"
    __table_args__ = (Index("idx_conversations_workspace", "workspace_id"), _AUTOINCREMENT)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)  # chat | job


class ChatRow(Base):
    __tablename__ = "chats"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number"),
        Index("idx_chats_list", "workspace_id", "archived", "pinned_at", "updated_at", "number"),
        Index("idx_chats_agent_tool_id", "agent_tool_id"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    agent_tool_id: Mapped[int | None] = mapped_column(ForeignKey("agent_tools.id", ondelete="SET NULL"))
    agent_tool_name_snapshot: Mapped[str | None] = mapped_column(Text)
    agent_config_name: Mapped[str | None] = mapped_column(Text)
    agent_session_id: Mapped[str | None] = mapped_column(Text)
    archived: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"), default=1)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)  # last activity: a message, a new title or Agent
    pinned_at: Mapped[str | None] = mapped_column(Text)  # null: not pinned; set when pinned, kept through Archive


class TurnRow(Base):
    """One Agent execution turn inside a Chat or Job conversation.

    Records when a turn started, whether it is currently ``running`` or how it ended
    (``completed``, ``failed``, ``cancelled``, ``timeout``, ``interrupted``), and when it finished.
    Messages, tool calls, and agent requests belonging to the turn carry its ``id`` in ``turn_id``.
    """

    __tablename__ = "turns"
    __table_args__ = (Index("idx_turns_conversation_state", "conversation_id", "state", "started_at"),)

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'running'"), default="running")
    stop_reason: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[str] = mapped_column(Text, nullable=False)
    ended_at: Mapped[str | None] = mapped_column(Text)


class MessageRow(Base):
    """A structured timeline item of a Chat or a Job: text, tool_call, request_event, or system_notice."""

    __tablename__ = "messages"
    __table_args__ = (
        Index("idx_messages_conversation_id", "conversation_id", "id"),
        Index("idx_messages_order", "conversation_id", "created_at", "id"),
        Index("idx_messages_conversation_turn", "conversation_id", "turn_id"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False)
    turn_id: Mapped[str | None] = mapped_column(Text)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'text'"), default="text")
    content: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"), default="")
    payload: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)

    @property
    def text(self) -> str:
        """Legacy text view: returns payload JSON for tool calls and content otherwise."""
        if self.kind == "tool_call" and self.payload:
            return self.payload
        return self.content


class QueueRow(Base):
    __tablename__ = "queues"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number"),
        Index("idx_queues_workspace_order", "workspace_id", "sort_order", "number"),
        Index("idx_queues_preset_id", "preset_id"),
        Index("idx_queues_workflow_id", "workflow_id"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    state: Mapped[str] = mapped_column(Text, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"), default=1)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False, default=now_utc)
    work_directory: Mapped[str | None] = mapped_column(Text)
    preset_id: Mapped[int | None] = mapped_column(ForeignKey("agent_presets.id", ondelete="SET NULL"))
    workflow_id: Mapped[int | None] = mapped_column(ForeignKey("workflows.id", ondelete="SET NULL"))


class JobRow(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        UniqueConstraint("workspace_id", "number"),
        Index("idx_jobs_queue_order", "queue_id", "queue_position", "id"),
        Index("idx_jobs_workspace_state", "workspace_id", "state"),
        Index("idx_jobs_task_id", "task_id", "id"),
        Index("idx_jobs_preset_id", "preset_id"),
        Index("idx_jobs_workflow_id", "workflow_id"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL")
    )  # NULL: the Task was deleted
    task_title: Mapped[str | None] = mapped_column(Text)
    task_content: Mapped[str | None] = mapped_column(Text)
    queue_id: Mapped[int | None] = mapped_column(ForeignKey("queues.id", ondelete="SET NULL"))
    queue_position: Mapped[int | None] = mapped_column(Integer)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    preset_id: Mapped[int | None] = mapped_column(ForeignKey("agent_presets.id", ondelete="SET NULL"))
    preset_name_snapshot: Mapped[str | None] = mapped_column(Text)
    agent_session_id: Mapped[str | None] = mapped_column(Text)
    workflow_id: Mapped[int | None] = mapped_column(ForeignKey("workflows.id", ondelete="SET NULL"))
    workflow_name_snapshot: Mapped[str | None] = mapped_column(Text)
    exec_result: Mapped[str | None] = mapped_column(Text)
    workflow_result: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"), default=1)
    started_at: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False, default=now_utc)
    work_directory: Mapped[str | None] = mapped_column(Text)  # where the Job ran, recorded when its Agent starts


class AgentRequestRow(Base):
    """What an Agent asked a person for while it ran: a permission or a question (docs/design/agents.md).
    Owned by a conversation, so by one Chat or Job."""

    __tablename__ = "agent_requests"
    __table_args__ = (
        UniqueConstraint("session_id", "external_id"),
        Index("idx_agent_requests_conversation", "conversation_id", "id"),
        Index("idx_agent_requests_conv_state", "conversation_id", "state"),
        Index("idx_agent_requests_workspace_state", "workspace_id", "state"),
        Index("idx_agent_requests_turn_id", "turn_id"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[int] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False)
    turn_id: Mapped[str | None] = mapped_column(Text)  # identifies the Agent turn the request belongs to
    kind: Mapped[str] = mapped_column(Text, nullable=False)  # permission | question
    source: Mapped[str] = mapped_column(Text, nullable=False)  # acp
    session_id: Mapped[str] = mapped_column(Text, nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)  # JSON; only fields safe to show
    state: Mapped[str] = mapped_column(Text, nullable=False)
    response: Mapped[str | None] = mapped_column(Text)  # JSON: the person's decision or answers
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    resolved_at: Mapped[str | None] = mapped_column(Text)


class ApiTokenRow(Base):
    __tablename__ = "api_tokens"

    token_hash: Mapped[str] = mapped_column(Text, primary_key=True)
    name: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    role: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[str | None] = mapped_column(Text)
    last_used: Mapped[str | None] = mapped_column(Text)
    revoked_at: Mapped[str | None] = mapped_column(Text)

    workspace_rows: Mapped[list[ApiTokenWorkspaceRow]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="ApiTokenWorkspaceRow.id"
    )


class ApiTokenWorkspaceRow(Base):
    __tablename__ = "api_token_workspaces"
    __table_args__ = (
        UniqueConstraint("token_hash", "workspace_id"),
        Index("idx_token_wildcard", "token_hash", unique=True, sqlite_where=text("workspace_id IS NULL")),
        Index("idx_api_token_workspaces_workspace", "workspace_id"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    token_hash: Mapped[str] = mapped_column(ForeignKey("api_tokens.token_hash", ondelete="CASCADE"), nullable=False)
    workspace_id: Mapped[int | None] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))


class KnowledgeRow(Base):
    """A reusable piece of knowledge (system-wide, not owned by a Workspace); `content` is its whole Markdown body."""

    __tablename__ = "knowledge"
    __table_args__ = (
        Index("idx_knowledge_updated", "updated_at", "id"),
        Index("idx_knowledge_list", "type", "archived", "pinned_at", "pin_order", "updated_at", "id"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    pinned_at: Mapped[str | None] = mapped_column(Text)
    pin_order: Mapped[int | None] = mapped_column(Integer)
    favorited_at: Mapped[str | None] = mapped_column(Text)
    archived: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"), default=1)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)


class KnowledgeRevisionRow(Base):
    """Pre-update snapshot of a Knowledge item's content fields (`type`, `title`, `content`)."""

    __tablename__ = "knowledge_revisions"
    __table_args__ = (
        UniqueConstraint("knowledge_id", "version"),
        Index("idx_knowledge_revisions_item_version", "knowledge_id", "version"),
        Index("idx_knowledge_revisions_created_at", "created_at"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    knowledge_id: Mapped[int] = mapped_column(ForeignKey("knowledge.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)


class AgentPresetRow(Base):
    """A shortcut combining an Agent, an optional ACP Config name, and up to 3 Knowledge instructions."""

    __tablename__ = "agent_presets"
    __table_args__ = (
        Index("idx_agent_presets_order", "sort_order", "id"),
        Index("idx_agent_presets_agent_tool_id", "agent_tool_id"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(Text, nullable=False)
    agent_tool_id: Mapped[int | None] = mapped_column(ForeignKey("agent_tools.id", ondelete="SET NULL"))
    agent_tool_name_snapshot: Mapped[str | None] = mapped_column(Text)
    agent_config_name: Mapped[str | None] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("1"), default=1)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)

    instructions: Mapped[list[AgentPresetInstructionRow]] = relationship(
        "AgentPresetInstructionRow",
        order_by="AgentPresetInstructionRow.position",
        cascade="all, delete-orphan",
        lazy="selectin",
    )


class AgentPresetInstructionRow(Base):
    """Ordered Knowledge instruction attached to an Agent Preset (up to 3 per Preset)."""

    __tablename__ = "agent_preset_instructions"
    __table_args__ = (Index("idx_agent_preset_instructions_knowledge", "knowledge_id"),)

    preset_id: Mapped[int] = mapped_column(ForeignKey("agent_presets.id", ondelete="CASCADE"), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    knowledge_id: Mapped[int] = mapped_column(ForeignKey("knowledge.id", ondelete="CASCADE"), nullable=False)

    knowledge: Mapped[KnowledgeRow] = relationship("KnowledgeRow", lazy="joined")


class AuditRow(Base):
    __tablename__ = "audit"
    __table_args__ = (
        Index("idx_audit_created", "created_at", "id"),
        Index("idx_audit_kind_id", "kind", "id"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    who: Mapped[str] = mapped_column(Text, nullable=False)
    client: Mapped[str] = mapped_column(Text, nullable=False)
    detail: Mapped[str] = mapped_column(Text, nullable=False)

    @validates("detail")
    def _redact_detail(self, _key: str, value: str) -> str:
        """Every Audit entry passes here, whichever service wrote it: a secret never reaches the Database."""
        try:
            return json.dumps(
                redact_value(json.loads(value)), ensure_ascii=False, sort_keys=True, separators=(",", ":")
            )
        except (TypeError, ValueError):
            return redact_text(value) if isinstance(value, str) else value


class NotificationRow(Base):
    """An installation-wide notification with indexed workspace and source metadata."""

    __tablename__ = "notifications"
    __table_args__ = (
        Index("idx_notifications_active", "dismissed_at", "created_at", "id"),
        Index("idx_notifications_dedupe", "dedupe_key", "dismissed_at"),
        Index("idx_notifications_workspace", "workspace_id", "dismissed_at"),
        _AUTOINCREMENT,
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    workspace_id: Mapped[int | None] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    source_type: Mapped[str] = mapped_column(Text, nullable=False)  # job | queue | chat | workspace | system
    source_id: Mapped[int | None] = mapped_column(Integer)
    dedupe_key: Mapped[str] = mapped_column(Text, nullable=False)
    source_meta: Mapped[str | None] = mapped_column(Text)  # optional JSON: {"reason": ...} or {"issue": ...}
    dismissed_at: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class RunningProcessRow(Base):
    """A host process group or Docker Compose project the daemon started and has not yet seen end. It lets the next
    daemon end what a killed daemon left behind: `start_token` identifies a host process so a reused PID is never
    signalled, and `compose_project` identifies a Docker Compose project to tear down without removing volumes."""

    __tablename__ = "running_processes"
    __table_args__ = (_AUTOINCREMENT,)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pgid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    start_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    runtime_kind: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("'host'"), default="host")
    compose_project: Mapped[str | None] = mapped_column(Text, nullable=True)
    purpose: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


def new_conversation(session, workspace_id: int, kind: str) -> int:
    """Start the conversation of a Chat or a Job; the caller sets the ID on the row it creates."""
    row = ConversationRow(workspace_id=workspace_id, kind=kind)
    session.add(row)
    session.flush()
    return row.id


@event.listens_for(ChatRow, "after_delete")
@event.listens_for(JobRow, "after_delete")
def _delete_conversation(_mapper, connection, target) -> None:
    """A Chat or a Job takes its conversation with it (its messages and Agent requests go by CASCADE). The parent row
    is deleted after the child that points to it, as the foreign key needs."""
    if target.conversation_id is not None:
        connection.execute(delete(ConversationRow).where(ConversationRow.id == target.conversation_id))
