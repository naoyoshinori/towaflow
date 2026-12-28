"""Saving and finding the permission rules of a Workspace (the rows; what a rule is: permission_policy.py)."""

from __future__ import annotations

from .audit import record_audit

from dataclasses import asdict, dataclass

from sqlalchemy import func, select

from ..infra.clock import now_utc
from ..infra.paging import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, Page
from .query_helpers import contains, ordering, paginate
from ..database.tables import WorkspacePermissionRuleRow, WorkspaceRow
from ..infra.permission_policy import (
    PermissionRuleSpec,
    default_permission_rules,
)
from .workspace_validation import PermissionRuleNotFound, WorkspaceError

PERMISSION_RULE_SORTS = ("kind", "label", "created_at", "created_by", "id")


@dataclass(frozen=True)
class PermissionRule:
    id: int
    kind: str
    tool_name: str
    match_target: str
    label: str
    created_by: str
    created_at: str


def rule_view(row: WorkspacePermissionRuleRow) -> PermissionRule:
    return PermissionRule(
        id=row.id,
        kind=row.kind,
        tool_name=row.tool_name,
        match_target=row.match_target,
        label=row.label,
        created_by=row.created_by,
        created_at=row.created_at,
    )


def seed_rules(now: str) -> list[WorkspacePermissionRuleRow]:
    """The rules a new Workspace starts with: TowaFlow's own tools need no asking (the Permissions list can remove
    any of them)."""
    return [
        WorkspacePermissionRuleRow(
            kind=rule.kind,
            tool_name=rule.tool_name,
            match_target=rule.match_target,
            label=rule.label,
            created_by="system",
            created_at=now,
        )
        for rule in default_permission_rules()
    ]


def list_rules(session, workspace_id: int) -> list[PermissionRule]:
    rules = session.execute(
        select(WorkspacePermissionRuleRow)
        .where(WorkspacePermissionRuleRow.workspace_id == workspace_id)
        .order_by(WorkspacePermissionRuleRow.id)
    ).scalars()
    return [rule_view(rule) for rule in rules]


def search_rules(
    session,
    workspace_id: int,
    *,
    q: str | None = None,
    sort: str = "id",
    order: str | None = None,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> Page:
    if sort not in PERMISSION_RULE_SORTS:
        raise WorkspaceError(f"sort must be one of: {', '.join(PERMISSION_RULE_SORTS)}")
    if order not in (None, "asc", "desc"):
        raise WorkspaceError("order must be asc or desc")
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise WorkspaceError("page must be at least 1")
    if isinstance(page_size, bool) or not isinstance(page_size, int) or page_size < 1 or page_size > MAX_PAGE_SIZE:
        raise WorkspaceError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
    spec = {
        "kind": (func.lower(WorkspacePermissionRuleRow.kind), WorkspacePermissionRuleRow.id, "asc"),
        "label": (func.lower(WorkspacePermissionRuleRow.label), WorkspacePermissionRuleRow.id, "asc"),
        "created_at": (WorkspacePermissionRuleRow.created_at, WorkspacePermissionRuleRow.id, "desc"),
        "created_by": (func.lower(WorkspacePermissionRuleRow.created_by), WorkspacePermissionRuleRow.id, "asc"),
        "id": (WorkspacePermissionRuleRow.id, WorkspacePermissionRuleRow.id, "asc"),
    }
    statement = (
        select(WorkspacePermissionRuleRow)
        .where(WorkspacePermissionRuleRow.workspace_id == workspace_id)
        .order_by(*ordering(sort, order, spec))
    )
    search = contains(
        q,
        WorkspacePermissionRuleRow.kind,
        WorkspacePermissionRuleRow.tool_name,
        WorkspacePermissionRuleRow.match_target,
        WorkspacePermissionRuleRow.label,
        WorkspacePermissionRuleRow.created_by,
    )
    if search is not None:
        statement = statement.where(search)
    result = paginate(session, statement, page, page_size)
    return Page([rule_view(rule) for rule in result.items], result.total)


def delete_rule(session, workspace: WorkspaceRow, rule_id: int, who: str, client: str) -> None:
    rule = session.get(WorkspacePermissionRuleRow, rule_id)
    if rule is None or rule.workspace_id != workspace.id:
        raise PermissionRuleNotFound(f"permission rule not found: {rule_id}")
    detail = {"workspace": workspace.name, **asdict(rule_view(rule))}
    session.delete(rule)
    _audit(session, "workspace_permission.deleted", who, client, detail)


def _audit(session, kind: str, who: str, client: str, detail: dict) -> None:
    record_audit(session, kind, who, client, detail)


def find_rule(session, workspace_id: int, spec: PermissionRuleSpec) -> WorkspacePermissionRuleRow | None:
    return session.execute(
        select(WorkspacePermissionRuleRow).where(
            WorkspacePermissionRuleRow.workspace_id == workspace_id,
            WorkspacePermissionRuleRow.kind == spec.kind,
            WorkspacePermissionRuleRow.tool_name == spec.tool_name,
            WorkspacePermissionRuleRow.match_target == spec.match_target,
        )
    ).scalar_one_or_none()


def save_rule(
    session, workspace_id: int, workspace_name: str, spec: PermissionRuleSpec, who: str, client: str
) -> WorkspacePermissionRuleRow:
    """Save a rule in the caller's transaction. One that is already saved is returned as it is."""
    existing = find_rule(session, workspace_id, spec)
    if existing is not None:
        return existing
    rule = WorkspacePermissionRuleRow(
        workspace_id=workspace_id,
        kind=spec.kind,
        tool_name=spec.tool_name,
        match_target=spec.match_target,
        label=spec.label,
        created_by=who,
        created_at=now_utc(),
    )
    session.add(rule)
    session.flush()
    detail = {
        "workspace": workspace_name,
        "id": rule.id,
        "kind": rule.kind,
        "tool_name": rule.tool_name,
        "match_target": rule.match_target,
        "label": rule.label,
        "created_by": rule.created_by,
        "created_at": rule.created_at,
    }
    _audit(session, "workspace_permission.created", who, client, detail)
    return rule
