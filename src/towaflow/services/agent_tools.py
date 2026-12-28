"""Global AgentTool definition service (Agent & Knowledge Catalog context)."""

from __future__ import annotations

import builtins
import json
import math
from dataclasses import asdict, dataclass
from typing import Any, Literal, Protocol, get_args

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from ..database import Database
from ..database.tables import AgentPresetRow, AgentToolRow
from ..infra.clock import now_utc
from ..infra.command_contract import CommandContractError, check_agent_options, split_options
from ..infra.identifiers import validate_identifier
from ..infra.paging import Page, choices
from ..infra.validation import FieldError, Validation, ValidationFailed
from ..infra.versioning import ExpectedVersion, check_expected_version
from .definition_common import (
    DefinitionError,
    DefinitionNotFound,
    audit_definition,
    check_choice,
    check_command,
    check_identifier,
    check_name,
    definition_page,
)


@dataclass(frozen=True)
class AgentTool:
    id: int
    name: str
    display_name: str
    type: str
    command: str
    options: str
    configs: list[dict[str, Any]]
    probe_result: dict[str, Any] | None
    version: int
    created_at: str
    updated_at: str
    disable_towaflow_mcp: bool = False

    def to_api_dict(self) -> dict[str, Any]:
        if self.type == "acp":
            config: dict[str, Any] = {
                "command": self.command,
                "options": self.options,
                "configs": [dict(item) for item in self.configs],
                "probe_result": self.probe_result,
                "disable_towaflow_mcp": self.disable_towaflow_mcp,
            }
        else:
            config = {
                "command": self.command,
                "options": self.options,
            }
        return {
            "name": self.name,
            "display_name": self.display_name,
            "type": self.type,
            "config": config,
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "type": self.type,
            "config_names": (
                [str(item["name"]) for item in self.configs if item.get("name")] if self.type == "acp" else []
            ),
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


AgentType = Literal["command", "acp"]
AGENT_TYPES: tuple[AgentType, ...] = get_args(AgentType)


def _agent_tool(row: AgentToolRow) -> AgentTool:
    return AgentTool(
        row.id,
        row.name,
        row.display_name,
        row.type,
        row.command,
        row.options,
        row.configs,
        row.probe_result,
        row.version,
        row.created_at,
        row.updated_at,
        row.disable_towaflow_mcp,
    )


def _check_settings(problems, settings, where: str) -> dict[str, Any] | None:
    """The settings of one config: keys are the setting names the ACP CLI reports and values are plain strings,
    booleans or numbers; the order is kept, since it is the order they are applied in."""
    if not isinstance(settings, dict):
        problems.add("configs", f"{where}: session_settings must be an object")
        return None
    for key, value in settings.items():
        if not isinstance(key, str) or not key.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in key):
            problems.add(
                "configs", f"{where}: session_settings names must be non-empty text without control characters"
            )
            return None
        if not isinstance(value, (str, bool, int, float)) or (isinstance(value, float) and not math.isfinite(value)):
            problems.add("configs", f"{where}: session_settings {key!r} must be a string, boolean or number")
            return None
    return dict(settings)


_DEFAULT_ACP_CONFIG = {"name": "Default", "session_settings": {}}


def _check_configs(problems, type, configs, *, forbid_empty: bool = False) -> list[dict[str, Any]] | None:
    """The configs of an acp Agent: a list of ``{"name", "session_settings"}``; names are non-empty and unique.
    ACP Agents always keep at least one config (auto-creating Default when omitted or empty on creation)."""
    if type == "command":
        if configs:
            problems.add("configs", "a command Agent has no configs")
            return None
        return []
    if type is None:
        return None  # the type is already a problem; what it would allow is not known
    if configs is None:
        return [dict(_DEFAULT_ACP_CONFIG, session_settings={})]
    if not isinstance(configs, list):
        problems.add("configs", "configs must be a list")
        return None
    if not configs:
        if forbid_empty:
            problems.add("configs", "an ACP Agent must have at least one config")
            return None
        return [dict(_DEFAULT_ACP_CONFIG, session_settings={})]
    checked: list[dict[str, Any]] = []
    seen: set[str] = set()
    failed = False
    for index, item in enumerate(configs, start=1):
        where = f"config {index}"
        if not isinstance(item, dict):
            problems.add("configs", f"{where} must be an object")
            failed = True
            continue
        name = item.get("name")
        if not isinstance(name, str) or not name.strip() or any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
            problems.add("configs", f"{where}: name must be non-empty text without control characters")
            failed = True
            continue
        name = name.strip()
        if name in seen:
            problems.add("configs", f"{where}: config name {name!r} is used twice")
            failed = True
            continue
        seen.add(name)
        settings = _check_settings(problems, item.get("session_settings") or {}, f"config {name!r}")
        if settings is None:
            failed = True
            continue
        checked.append({"name": name, "session_settings": settings})
    return None if failed else checked


def _check_probe_result(problems, type, probe_result) -> dict[str, Any] | None:
    """The last result of "Test connection", kept as the form sent it (JSON object); an acp Agent only."""
    if not probe_result:
        return None
    if type == "command":
        problems.add("probe_result", "a command Agent has no probe_result")
        return None
    if not isinstance(probe_result, dict):
        problems.add("probe_result", "probe_result must be an object")
        return None
    return dict(probe_result)


class AgentProbePort(Protocol):
    """Port for probing an external ACP agent tool (bound and injected from the composition root)."""

    def __call__(self, command: str, options: str = "") -> dict[str, Any]: ...


class AgentToolService:
    def __init__(self, database: Database, *, probe_port: AgentProbePort | None = None):
        self.database = database
        self._probe_port = probe_port

    def probe(self, command: str, options: str = "") -> dict[str, Any]:
        if self._probe_port is None:
            raise DefinitionError("ACP probe is not configured")
        return self._probe_port(command, options)

    def create(
        self,
        *,
        name: str,
        display_name: str,
        type: str,
        command: str,
        options: str,
        configs: list[dict[str, Any]] | None = None,
        probe_result: dict[str, Any] | None = None,
        disable_towaflow_mcp: bool = False,
        who: str = "local",
        client: str = "service",
    ) -> AgentTool:
        problems = Validation()
        check_identifier(problems, name, "agent name")
        values = self._check(
            problems,
            f"Agent {name!r}",
            display_name,
            type,
            command,
            options,
            configs,
            probe_result,
            disable_towaflow_mcp,
        )
        now = now_utc()
        try:
            with self.database.transaction() as session:
                # What is only read comes first; nothing is written while a problem is known.
                if not problems.failed("name") and session.scalar(
                    select(AgentToolRow.id).where(AgentToolRow.name == name)
                ):
                    problems.conflict("name", f"agent already exists: {name}")
                problems.raise_if_any()
                row = AgentToolRow(name=name, created_at=now, updated_at=now, **values)
                session.add(row)
                session.flush()
                view = _agent_tool(row)
                audit_definition(session, "agent.created", who, client, asdict(view))
                return view
        except IntegrityError as exc:
            # Two requests can both pass the read above; the unique name decides.
            raise ValidationFailed([FieldError("name", f"agent already exists: {name}")], conflict=True) from exc

    def get(self, name: str) -> AgentTool:
        validate_identifier(name, field="agent name")
        with self.database.read() as session:
            row = session.execute(select(AgentToolRow).where(AgentToolRow.name == name)).scalar_one_or_none()
            if row is None:
                raise DefinitionNotFound(f"agent not found: {name}")
            return _agent_tool(row)

    def list(self) -> list[AgentTool]:
        with self.database.read() as session:
            return [
                _agent_tool(row) for row in session.execute(select(AgentToolRow).order_by(AgentToolRow.name)).scalars()
            ]

    def page(
        self, *, type=None, q=None, search_command=False, sort="display_name", order=None, page=1, page_size=25
    ) -> Page:
        type = choices(type, AGENT_TYPES, "type", DefinitionError)
        with self.database.read() as session:
            return definition_page(
                session, AgentToolRow, _agent_tool, type=type, q=q, search_command=search_command,
                sort=sort, order=order, page=page, page_size=page_size,
            )  # fmt: skip

    def replace(
        self,
        name: str,
        *,
        display_name: str,
        type: str,
        command: str,
        options: str,
        configs: builtins.list[dict[str, Any]] | None = None,
        probe_result: dict[str, Any] | None = None,
        disable_towaflow_mcp: bool = False,
        expected_version: ExpectedVersion = None,
        who: str = "local",
        client: str = "service",
    ) -> AgentTool:
        with self.database.transaction() as session:
            row = session.execute(select(AgentToolRow).where(AgentToolRow.name == name)).scalar_one_or_none()
            if row is None:
                raise DefinitionNotFound(f"agent not found: {name}")
            check_expected_version(expected_version, row.version)
            problems = Validation()
            values = self._check(
                problems,
                f"Agent {name!r}",
                display_name,
                type,
                command,
                options,
                configs,
                probe_result,
                disable_towaflow_mcp,
                forbid_empty_configs=(row.type == "acp" and bool(row.configs)),
            )
            problems.raise_if_any()
            for key, value in values.items():
                setattr(row, key, value)
            row.version = (row.version or 1) + 1
            row.updated_at = now_utc()
            view = _agent_tool(row)
            audit_definition(session, "agent.updated", who, client, asdict(view))
            return view

    def delete(
        self, name: str, *, expected_version: ExpectedVersion = None, who: str = "local", client: str = "service"
    ) -> None:
        with self.database.transaction() as session:
            row = session.execute(select(AgentToolRow).where(AgentToolRow.name == name)).scalar_one_or_none()
            if row is None:
                raise DefinitionNotFound(f"agent not found: {name}")
            check_expected_version(expected_version, row.version)
            detail = {"name": row.name}
            session.execute(
                update(AgentPresetRow)
                .where(AgentPresetRow.agent_tool_id == row.id)
                .values(agent_tool_id=None, agent_tool_name_snapshot=None, agent_config_name=None)
            )
            session.delete(row)
            audit_definition(session, "agent.deleted", who, client, detail)

    @staticmethod
    def _check(
        problems,
        owner,
        display_name,
        type,
        command,
        options,
        configs,
        probe_result,
        disable_towaflow_mcp=False,
        *,
        forbid_empty_configs: bool = False,
    ):
        """Every independent problem of the fields, collected under their names; the values when all are valid. A check
        that depends on the type is skipped when the type is invalid."""
        display_name = check_name(problems, display_name)
        type = check_choice(problems, type, AGENT_TYPES)
        if type == "acp":
            cleaned_command = command.strip() if isinstance(command, str) else ""
            if not cleaned_command:
                problems.add("command", "command must not be empty")
                command = None
            elif "\x00" in cleaned_command:
                problems.add("command", "command must not contain NUL")
                command = None
            else:
                command = cleaned_command
        else:
            command = check_command(problems, "command", command, owner)
        if type == "acp":
            try:
                if "{{" in options:
                    raise DefinitionError("options of an acp Agent cannot use template variables")
                split_options(options)
                if "\x00" in options:
                    raise CommandContractError("command arguments must not contain NUL")
            except (ValueError, CommandContractError) as exc:
                problems.add("options", str(exc))
        elif type is not None:
            try:
                check_agent_options("options", options)
            except CommandContractError as exc:
                problems.add("options", str(exc))
        checked_configs = _check_configs(problems, type, configs, forbid_empty=forbid_empty_configs)
        checked_probe = _check_probe_result(problems, type, probe_result)
        if problems.has_errors():
            return None
        if type == "acp":
            config = {
                "command": command,
                "options": options,
                "configs": checked_configs,
                "probe_result": checked_probe,
                "disable_towaflow_mcp": bool(disable_towaflow_mcp),
            }
        else:
            config = {
                "command": command,
                "options": options,
            }
        return {
            "display_name": display_name,
            "type": type,
            "config": json.dumps(config, ensure_ascii=False),
        }
