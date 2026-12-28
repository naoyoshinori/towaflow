"""Workspace-scoped Workflow definition service (Work & Execution context)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import Any, Literal, get_args

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..database import Database
from ..database.tables import QueueRow, WorkflowRow, WorkspaceRow
from ..infra.clock import now_utc
from ..infra.command_contract import CommandContractError, check_workflow_options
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
from .workspace_validation import WorkspaceNotFound


@dataclass(frozen=True)
class Workflow:
    id: int
    workspace_name: str
    name: str
    display_name: str
    type: str
    command: str
    options: str
    timeout_sec: int
    version: int
    created_at: str
    updated_at: str

    def to_api_dict(self) -> dict[str, Any]:
        return {
            "workspace_name": self.workspace_name,
            "name": self.name,
            "display_name": self.display_name,
            "type": self.type,
            "config": {
                "command": self.command,
                "options": self.options,
                "timeout_sec": self.timeout_sec,
            },
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "workspace_name": self.workspace_name,
            "name": self.name,
            "display_name": self.display_name,
            "type": self.type,
            "timeout_sec": self.timeout_sec,
            "version": self.version,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


WorkflowType = Literal["command"]
WORKFLOW_TYPES: tuple[WorkflowType, ...] = get_args(WorkflowType)
DEFAULT_WORKFLOW_TIMEOUT_SEC = 3600


def _workflow(row: WorkflowRow, workspace_name: str) -> Workflow:
    return Workflow(
        row.id,
        workspace_name,
        row.name,
        row.display_name,
        row.type,
        row.command,
        row.options,
        row.timeout_sec,
        row.version,
        row.created_at,
        row.updated_at,
    )


class WorkflowService:
    """Workflows of one Workspace each: every method takes the name of the Workspace they belong to."""

    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _workspace(session, workspace_name: str) -> WorkspaceRow:
        validate_identifier(workspace_name, field="workspace name")
        row = session.execute(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name)).scalar_one_or_none()
        if row is None:
            raise WorkspaceNotFound(f"workspace not found: {workspace_name}")
        return row

    @staticmethod
    def _row(session, workspace: WorkspaceRow, name: str) -> WorkflowRow:
        row = session.execute(
            select(WorkflowRow).where(WorkflowRow.workspace_id == workspace.id, WorkflowRow.name == name)
        ).scalar_one_or_none()
        if row is None:
            raise DefinitionNotFound(f"workflow not found: {name}")
        return row

    def create(
        self,
        workspace_name: str,
        *,
        name: str,
        display_name: str,
        type: str,
        command: str,
        options: str,
        timeout_sec: int = DEFAULT_WORKFLOW_TIMEOUT_SEC,
        who: str = "local",
        client: str = "service",
    ) -> Workflow:
        problems = Validation()
        check_identifier(problems, name, "workflow name")
        values = self._check(problems, f"Workflow {name!r}", display_name, type, command, options, timeout_sec)
        now = now_utc()
        try:
            with self.database.transaction() as session:
                workspace = self._workspace(session, workspace_name)
                # What is only read comes first; nothing is written while a problem is known.
                if not problems.failed("name") and session.scalar(
                    select(WorkflowRow.id).where(WorkflowRow.workspace_id == workspace.id, WorkflowRow.name == name)
                ):
                    problems.conflict("name", f"workflow already exists: {name}")
                problems.raise_if_any()
                row = WorkflowRow(workspace_id=workspace.id, name=name, created_at=now, updated_at=now, **values)
                session.add(row)
                session.flush()
                view = _workflow(row, workspace.name)
                audit_definition(session, "workflow.created", who, client, asdict(view))
                return view
        except IntegrityError as exc:
            # Two requests can both pass the read above; the unique name within the Workspace decides.
            raise ValidationFailed([FieldError("name", f"workflow already exists: {name}")], conflict=True) from exc

    def get(self, workspace_name: str, name: str) -> Workflow:
        validate_identifier(name, field="workflow name")
        with self.database.read() as session:
            workspace = self._workspace(session, workspace_name)
            return _workflow(self._row(session, workspace, name), workspace.name)

    def page(
        self,
        workspace_name: str,
        *,
        type=None,
        q=None,
        search_command=False,
        sort="display_name",
        order=None,
        page=1,
        page_size=25,
    ) -> Page:
        type = choices(type, WORKFLOW_TYPES, "type", DefinitionError)
        with self.database.read() as session:
            workspace = self._workspace(session, workspace_name)
            return definition_page(
                session, WorkflowRow, lambda row: _workflow(row, workspace.name), type=type, q=q,
                search_command=search_command, sort=sort, order=order, page=page, page_size=page_size,
                scope=(WorkflowRow.workspace_id == workspace.id,),
            )  # fmt: skip

    def list(self, workspace_name: str) -> list[Workflow]:
        with self.database.read() as session:
            workspace = self._workspace(session, workspace_name)
            rows = session.execute(
                select(WorkflowRow).where(WorkflowRow.workspace_id == workspace.id).order_by(WorkflowRow.name)
            ).scalars()
            return [_workflow(row, workspace.name) for row in rows]

    def replace(
        self,
        workspace_name: str,
        name: str,
        *,
        display_name: str,
        type: str,
        command: str,
        options: str,
        timeout_sec: int = DEFAULT_WORKFLOW_TIMEOUT_SEC,
        expected_version: ExpectedVersion = None,
        who: str = "local",
        client: str = "service",
    ) -> Workflow:
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._row(session, workspace, name)
            check_expected_version(expected_version, row.version)
            problems = Validation()
            values = self._check(problems, f"Workflow {name!r}", display_name, type, command, options, timeout_sec)
            problems.raise_if_any()
            for key, value in values.items():
                setattr(row, key, value)
            row.version = (row.version or 1) + 1
            row.updated_at = now_utc()
            view = _workflow(row, workspace.name)
            audit_definition(session, "workflow.updated", who, client, asdict(view))
            return view

    def delete(
        self,
        workspace_name: str,
        name: str,
        *,
        expected_version: ExpectedVersion = None,
        who: str = "local",
        client: str = "service",
    ) -> None:
        with self.database.transaction() as session:
            workspace = self._workspace(session, workspace_name)
            row = self._row(session, workspace, name)
            check_expected_version(expected_version, row.version)
            detail = {"workspace_name": workspace.name, "name": row.name}
            for queue in session.scalars(select(QueueRow).where(QueueRow.workflow_id == row.id)):
                queue.workflow_id = None
            session.delete(row)
            audit_definition(session, "workflow.deleted", who, client, detail)

    @staticmethod
    def _check(problems, owner, display_name, type, command, options, timeout_sec):
        """Every independent problem of the fields, collected under their names; the values when all are valid."""
        display_name = check_name(problems, display_name)
        type = check_choice(problems, type, WORKFLOW_TYPES)
        command = check_command(problems, "command", command, owner)
        try:
            check_workflow_options(options)
        except CommandContractError as exc:
            problems.add("options", str(exc))
        if not isinstance(timeout_sec, int) or isinstance(timeout_sec, bool) or timeout_sec <= 0:
            problems.add("timeout_sec", "timeout_sec must be a positive integer")
        if problems.has_errors():
            return None
        config = {"command": command, "options": options, "timeout_sec": timeout_sec}
        return {"display_name": display_name, "type": type, "config": json.dumps(config, ensure_ascii=False)}
