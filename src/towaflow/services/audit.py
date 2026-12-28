"""Read-only audit query service for v1."""

from __future__ import annotations
import json
from dataclasses import dataclass
from sqlalchemy import func, select
from ..infra.clock import normalize_utc, now_utc
from ..database import Database
from ..database.tables import AuditRow
from ..infra.paging import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, Page
from .query_helpers import contains, ordering, paginate
from ..infra.errors import DomainError

AUDIT_SORTS = ("id", "created_at", "kind", "who", "client")


class AuditError(DomainError):
    pass


def record_audit(
    session,
    kind: str,
    who: str,
    client: str,
    detail: object,
    *,
    created_at: str | None = None,
) -> None:
    """Append one audit record to the active database session with consistent UTF-8 JSON encoding."""
    session.add(
        AuditRow(
            created_at=created_at if created_at is not None else now_utc(),
            kind=kind,
            who=who,
            client=client,
            detail=json.dumps(detail, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        )
    )


def _time(value: str | None, name: str) -> str | None:
    """A filter time as stored text, so it compares with `created_at`; text that is not such a time is refused."""
    if value is None:
        return None
    try:
        return normalize_utc(value)
    except ValueError as exc:
        raise AuditError(f"{name}: {exc}") from None


@dataclass(frozen=True)
class AuditEntry:
    id: int
    created_at: str
    kind: str
    who: str
    client: str
    detail: object


class AuditService:
    def __init__(self, database: Database):
        self.database = database

    def list(
        self,
        *,
        kind=None,
        who=None,
        client=None,
        since: str | None = None,
        until: str | None = None,
        q: str | None = None,
        sort: str = "id",
        order: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Page:
        """Records, newest (highest `id`) first by default; `id` follows the order the records were appended.

        `since` and `until` are ISO 8601 times with a time zone; only records made from `since` up to and including
        `until` are listed (whole seconds, as the records are stored)."""
        if page < 1:
            raise AuditError("page must be at least 1")
        if page_size < 1 or page_size > MAX_PAGE_SIZE:
            raise AuditError(f"page_size must be between 1 and {MAX_PAGE_SIZE}")
        if sort not in AUDIT_SORTS:
            raise AuditError(f"sort must be one of: {', '.join(AUDIT_SORTS)}")
        if order not in (None, "asc", "desc"):
            raise AuditError("order must be asc or desc")
        since, until = _time(since, "from"), _time(until, "to")
        spec = {
            "id": (AuditRow.id, AuditRow.id, "desc"),
            "created_at": (AuditRow.created_at, AuditRow.id, "desc"),
            "kind": (func.lower(AuditRow.kind), AuditRow.id, "asc"),
            "who": (func.lower(AuditRow.who), AuditRow.id, "asc"),
            "client": (func.lower(AuditRow.client), AuditRow.id, "asc"),
        }
        with self.database.read() as s:
            query = select(AuditRow)
            for column, value in ((AuditRow.kind, kind), (AuditRow.who, who), (AuditRow.client, client)):
                if value is not None:
                    query = query.where(column == value)
            if since is not None:
                query = query.where(AuditRow.created_at >= since)
            if until is not None:
                query = query.where(AuditRow.created_at <= until)
            search = contains(q, AuditRow.kind, AuditRow.who, AuditRow.client, AuditRow.detail)
            if search is not None:
                query = query.where(search)
            result = paginate(s, query.order_by(*ordering(sort, order, spec)), page, page_size)
            items = [
                AuditEntry(r.id, r.created_at, r.kind, r.who, r.client, self._detail(r.detail)) for r in result.items
            ]
            return Page(items, result.total)

    def get(self, entry_id: int) -> AuditEntry | None:
        with self.database.read() as s:
            row = s.get(AuditRow, entry_id)
            if row is None:
                return None
            return AuditEntry(row.id, row.created_at, row.kind, row.who, row.client, self._detail(row.detail))

    @staticmethod
    def _detail(value):
        try:
            return json.loads(value)
        except (TypeError, json.JSONDecodeError):
            return value
