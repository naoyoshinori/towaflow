"""The order and paging shared by the Chat and Task lists: pinned items first, then the most recently updated."""

from __future__ import annotations
from sqlalchemy import and_, or_

from ..infra.clock import normalize_utc


def _cursor_time(value, error):
    """The cursor time as stored text, so it compares with updated_at; text that is not a time is refused."""
    if value is None:
        return None
    try:
        return normalize_utc(value)
    except ValueError as exc:
        raise error(f"before_updated_at: {exc}") from None


def arrange(query, row, *, pinned, before_updated_at, before_number, error):
    """Filters and orders `query` over `row` (a model with pinned_at, updated_at and number).

    `pinned` True lists only the pinned items (newest pin first); False lists the others, newest update first, and
    may be paged with the cursor (before_updated_at, before_number), the last item of the previous page; None lists
    the pinned items and then the others, and cannot be paged.
    """
    before_updated_at = _cursor_time(before_updated_at, error)
    cursor = before_updated_at is not None or before_number is not None
    if cursor and (before_updated_at is None or before_number is None):
        raise error("before_updated_at and before_number go together")
    if cursor and pinned is not False:
        raise error("a list is paged only with pinned=false")
    if pinned is True:
        return query.where(row.pinned_at.is_not(None)).order_by(row.pinned_at.desc(), row.number.desc())
    if pinned is False:
        query = query.where(row.pinned_at.is_(None))
        if cursor:
            query = query.where(
                or_(
                    row.updated_at < before_updated_at,
                    and_(row.updated_at == before_updated_at, row.number < before_number),
                )
            )
        return query.order_by(row.updated_at.desc(), row.number.desc())
    return query.order_by(row.pinned_at.is_(None), row.pinned_at.desc(), row.updated_at.desc(), row.number.desc())
