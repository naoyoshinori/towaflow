"""SQLAlchemy query-building and pagination helpers shared by domain services."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy import func, or_, select

from ..infra.paging import Page, clean_query


def contains(q: str | None, *columns):
    """A SQL condition: any of `columns` contains `q` (ASCII case-insensitive; %, _ and \\ are taken literally)."""
    q = clean_query(q)
    if q is None:
        return None
    return or_(*(column.contains(q, autoescape=True) for column in columns))


def ordering(sort: str, order: str | None, spec: dict[str, tuple[Any, Any, str]]) -> list:
    """The ORDER BY of `sort`: spec maps each name to (column, tie-break column, default direction).

    The tie-break column runs in the same direction, so the order never changes between pages."""
    column, tie, default = spec[sort]
    direction = order or default
    pick: Callable = (lambda c: c.desc()) if direction == "desc" else (lambda c: c.asc())
    return [pick(column), pick(tie)]


def paginate(session, query, page: int, page_size: int) -> Page:
    """The rows of `query` on `page` (1-based) and the total number of rows; a page past the end is empty."""
    count = select(func.count()).select_from(query.order_by(None).subquery())
    total = session.execute(count).scalar_one()
    rows = list(session.execute(query.offset((page - 1) * page_size).limit(page_size)).scalars())
    return Page(rows, total)
