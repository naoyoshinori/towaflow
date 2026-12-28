"""Shared errors, validation, paging, and audit helpers for definition services."""

from __future__ import annotations

from sqlalchemy import func, select

from ..infra import executables
from ..infra.errors import DomainError, NotFoundError
from ..infra.identifiers import InvalidIdentifier, validate_identifier
from ..infra.paging import MAX_PAGE_SIZE, Page
from ..infra.validation import Validation
from .audit import record_audit
from .query_helpers import contains, ordering, paginate


class DefinitionError(DomainError):
    pass


class DefinitionNotFound(NotFoundError, DefinitionError):
    pass


DEFINITION_SORTS = ("display_name", "name", "type", "updated_at", "created_at")


def check_identifier(problems: Validation, name: str, field: str) -> None:
    try:
        validate_identifier(name, field=field)
    except InvalidIdentifier as exc:
        problems.add("name", str(exc))


def check_command(problems: Validation, field: str, value, owner: str) -> str | None:
    """A command: not empty, and a program that can be found. Returns it trimmed, or None when it is not valid."""
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        problems.add(field, f"{field} must not be empty")
        return None
    try:
        executables.check(text, owner)
    except executables.ExecutableError as exc:
        problems.add(field, str(exc))
        return None
    return text


def check_name(problems: Validation, value) -> str | None:
    text = value.strip() if isinstance(value, str) else ""
    if not text:
        problems.add("display_name", "display name must not be empty")
        return None
    return text


def check_choice(problems: Validation, value, choices: tuple[str, ...]) -> str | None:
    if value not in choices:
        problems.add("type", f"type must be {' or '.join(choices)}")
        return None
    return value


def definition_page(
    session, row_type, convert, *, type, q, search_command, sort, order, page, page_size, scope=()
) -> Page:
    """One page of Agents or Workflows (`row_type` is the table, `convert` makes the value)."""
    if page < 1:
        raise DefinitionError("page must be at least 1")
    if page_size < 1 or page_size > MAX_PAGE_SIZE:
        raise DefinitionError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
    if sort not in DEFINITION_SORTS:
        raise DefinitionError(f"sort must be one of: {', '.join(DEFINITION_SORTS)}")
    if order not in (None, "asc", "desc"):
        raise DefinitionError("order must be asc or desc")
    spec = {
        "display_name": (func.lower(row_type.display_name), row_type.name, "asc"),
        "name": (func.lower(row_type.name), row_type.name, "asc"),
        "type": (row_type.type, row_type.name, "asc"),
        "updated_at": (row_type.updated_at, row_type.name, "desc"),
        "created_at": (row_type.created_at, row_type.name, "desc"),
    }
    query = select(row_type)
    for clause in scope:  # for Workflows: only those of one Workspace
        query = query.where(clause)
    if type is not None:
        query = query.where(row_type.type.in_(type))
    # the command is searched only for a caller that may read it
    cmd_col = func.coalesce(func.json_extract(row_type.config, "$.command"), "")
    columns = (row_type.display_name, row_type.name, *((cmd_col,) if search_command else ()))
    search = contains(q, *columns)
    if search is not None:
        query = query.where(search)
    result = paginate(session, query.order_by(*ordering(sort, order, spec)), page, page_size)
    return Page([convert(row) for row in result.items], result.total)


def audit_definition(session, kind: str, who: str, client: str, detail: dict) -> None:
    record_audit(session, kind, who, client, detail)
