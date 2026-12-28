"""Agent Presets: user-defined shortcuts combining an Agent, an optional ACP Config, and a Knowledge instruction."""

from __future__ import annotations

import builtins
from .audit import record_audit

from dataclasses import asdict, dataclass

from sqlalchemy import func, select

from ..infra.clock import now_utc
from ..database import Database
from ..database.preload import preload
from ..database.tables import AgentPresetInstructionRow, AgentPresetRow, AgentToolRow, KnowledgeRow
from .system_settings import resolve_reference
from ..infra.versioning import check_expected_version
from ..infra.errors import DomainError, NotFoundError

_UNSET = object()
MAX_PRESET_INSTRUCTIONS = 3


class PresetError(DomainError):
    pass


class PresetNotFound(NotFoundError, PresetError):
    pass


@dataclass(frozen=True)
class AgentPreset:
    id: int
    name: str
    agent_tool: dict | None
    agent_config_name: str | None
    prompt_knowledges: list[dict]
    sort_order: int
    version: int
    created_at: str
    updated_at: str


def _validate_name(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PresetError("name must not be empty")
    return value.strip()[:120]


def _prompt_link(k: KnowledgeRow | None) -> dict | None:
    if k is None:
        return None
    return {
        "id": k.id,
        "title": k.title,
        "content": k.content,
        "archived": bool(k.archived),
    }


def _view(session, row: AgentPresetRow) -> AgentPreset:
    return AgentPreset(
        id=row.id,
        name=row.name,
        agent_tool=resolve_reference(session, AgentToolRow, row.agent_tool_id, row.agent_tool_name_snapshot),
        agent_config_name=row.agent_config_name,
        prompt_knowledges=[item for link in row.instructions if (item := _prompt_link(link.knowledge)) is not None],
        sort_order=int(row.sort_order or 0),
        version=int(row.version or 1),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _audit(session, kind: str, who: str, client: str, detail: dict) -> None:
    record_audit(session, kind, who, client, detail)


class PresetService:
    def __init__(self, database: Database):
        self.database = database

    def list(self) -> list[AgentPreset]:
        with self.database.read() as session:
            rows = list(
                session.scalars(
                    select(AgentPresetRow).order_by(AgentPresetRow.sort_order.asc(), AgentPresetRow.id.asc())
                )
            )
            preload(session, AgentToolRow, (row.agent_tool_id for row in rows))
            return [_view(session, row) for row in rows]

    def get(self, preset_id: int) -> AgentPreset:
        with self.database.read() as session:
            return _view(session, self._row(session, preset_id))

    def create(
        self,
        *,
        name: str,
        agent_tool_name: str | None = None,
        agent_config_name: str | None = None,
        prompt_knowledge_ids: builtins.list[int] | None = None,
        who: str = "local",
        client: str = "service",
    ) -> AgentPreset:
        clean_name = _validate_name(name)
        with self.database.transaction() as session:
            agent_tool_row = self._resolve_agent_tool(session, agent_tool_name)
            config_name = self._validate_config_name(agent_tool_row, agent_config_name)
            kids = self._resolve_knowledges(session, prompt_knowledge_ids or [])
            max_order = session.scalar(select(func.max(AgentPresetRow.sort_order)))
            next_order = 0 if max_order is None else int(max_order) + 1
            now = now_utc()
            row = AgentPresetRow(
                name=clean_name,
                agent_tool_id=agent_tool_row.id if agent_tool_row is not None else None,
                agent_tool_name_snapshot=agent_tool_row.name if agent_tool_row is not None else None,
                agent_config_name=config_name,
                sort_order=next_order,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            for pos, kid in enumerate(kids):
                session.add(AgentPresetInstructionRow(preset_id=row.id, position=pos, knowledge_id=kid))
            session.flush()
            session.expire(row, ["instructions"])
            value = _view(session, row)
            _audit(session, "preset.created", who, client, asdict(value))
            return value

    def update(
        self,
        preset_id: int,
        *,
        name=_UNSET,
        agent_tool_name=_UNSET,
        agent_config_name=_UNSET,
        prompt_knowledge_ids=_UNSET,
        expected_version=None,
        who: str = "local",
        client: str = "service",
    ) -> AgentPreset:
        with self.database.transaction() as session:
            row = self._row(session, preset_id)
            check_expected_version(expected_version, int(row.version or 1))
            if name is not _UNSET:
                row.name = _validate_name(name)
            target_agent_tool: AgentToolRow | None = (
                session.get(AgentToolRow, row.agent_tool_id) if row.agent_tool_id is not None else None
            )
            if agent_tool_name is not _UNSET:
                target_agent_tool = self._resolve_agent_tool(session, agent_tool_name)
                new_agent_tool_id = target_agent_tool.id if target_agent_tool is not None else None
                if new_agent_tool_id != row.agent_tool_id and agent_config_name is _UNSET:
                    row.agent_config_name = None
                row.agent_tool_id = new_agent_tool_id
                row.agent_tool_name_snapshot = target_agent_tool.name if target_agent_tool is not None else None
            if agent_config_name is not _UNSET:
                row.agent_config_name = self._validate_config_name(target_agent_tool, agent_config_name)
            if prompt_knowledge_ids is not _UNSET:
                kids = self._resolve_knowledges(session, prompt_knowledge_ids or [])
                row.instructions.clear()
                session.flush()
                for pos, kid in enumerate(kids):
                    row.instructions.append(AgentPresetInstructionRow(preset_id=row.id, position=pos, knowledge_id=kid))
            row.version = int(row.version or 1) + 1
            row.updated_at = now_utc()
            session.flush()
            session.expire(row, ["instructions"])
            value = _view(session, row)
            _audit(session, "preset.updated", who, client, asdict(value))
            return value

    def reorder(
        self, ids: builtins.list[int], *, who: str = "local", client: str = "service"
    ) -> builtins.list[AgentPreset]:
        with self.database.transaction() as session:
            rows = list(
                session.scalars(
                    select(AgentPresetRow).order_by(AgentPresetRow.sort_order.asc(), AgentPresetRow.id.asc())
                )
            )
            by_id = {row.id: row for row in rows}
            ordered: list[AgentPresetRow] = []
            seen: set[int] = set()
            for pid in ids:
                if pid in by_id and pid not in seen:
                    ordered.append(by_id[pid])
                    seen.add(pid)
            for row in rows:
                if row.id not in seen:
                    ordered.append(row)
            for idx, row in enumerate(ordered):
                row.sort_order = idx
            session.flush()
            _audit(session, "preset.order.updated", who, client, {"ids": [r.id for r in ordered]})
            preload(session, AgentToolRow, (row.agent_tool_id for row in ordered))
            return [_view(session, row) for row in ordered]

    def delete(self, preset_id: int, *, expected_version=None, who: str = "local", client: str = "service") -> None:
        with self.database.transaction() as session:
            row = self._row(session, preset_id)
            check_expected_version(expected_version, int(row.version or 1))
            _audit(session, "preset.deleted", who, client, asdict(_view(session, row)))
            session.delete(row)

    @staticmethod
    def _row(session, preset_id: int) -> AgentPresetRow:
        row = session.get(AgentPresetRow, preset_id)
        if row is None:
            raise PresetNotFound(f"preset not found: {preset_id}")
        return row

    @staticmethod
    def _resolve_agent_tool(session, agent_tool_name: str | None) -> AgentToolRow | None:
        if agent_tool_name is None or (isinstance(agent_tool_name, str) and not agent_tool_name.strip()):
            return None
        row = session.scalar(select(AgentToolRow).where(AgentToolRow.name == agent_tool_name.strip()))
        if row is None:
            raise PresetError(f"agent not found: {agent_tool_name}")
        return row

    @staticmethod
    def _validate_config_name(agent_tool_row: AgentToolRow | None, agent_config_name: str | None) -> str | None:
        if agent_config_name is None:
            return None
        if not isinstance(agent_config_name, str) or not agent_config_name.strip():
            raise PresetError("agent_config_name must not be empty")
        cleaned = agent_config_name.strip()
        if agent_tool_row is None:
            raise PresetError("agent_config_name requires an Agent")
        if agent_tool_row.type != "acp":
            raise PresetError(f"Agent '{agent_tool_row.name}' does not support configs")
        valid_names = {item.get("name") for item in agent_tool_row.configs}
        if cleaned not in valid_names:
            raise PresetError(f"config '{cleaned}' not found on Agent '{agent_tool_row.name}'")
        return cleaned

    @staticmethod
    def _resolve_knowledges(session, knowledge_ids: builtins.list[int]) -> builtins.list[int]:
        if not isinstance(knowledge_ids, list):
            raise PresetError("prompt_knowledge_ids must be a list of positive integers")
        if len(knowledge_ids) > MAX_PRESET_INSTRUCTIONS:
            raise PresetError(f"at most {MAX_PRESET_INSTRUCTIONS} instructions can be attached to a Preset")
        resolved: list[int] = []
        seen: set[int] = set()
        for knowledge_id in knowledge_ids:
            if isinstance(knowledge_id, bool) or not isinstance(knowledge_id, int) or knowledge_id < 1:
                raise PresetError("prompt_knowledge_ids must contain positive integers")
            if knowledge_id in seen:
                raise PresetError("prompt_knowledge_ids must not contain duplicates")
            row = session.get(KnowledgeRow, knowledge_id)
            if row is None:
                raise PresetError(f"knowledge not found: {knowledge_id}")
            seen.add(knowledge_id)
            resolved.append(row.id)
        return resolved
