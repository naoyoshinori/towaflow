"""The Knowledge library: reusable knowledge kept system-wide, independent of Workspaces, Tasks and Jobs.

Each item has a type, a title and its whole Markdown body (`content`). Any item can be pinned and reordered within its
type tab.
"""

from __future__ import annotations

import builtins
from ..infra.text_limits import text_length_error
from .audit import record_audit

from dataclasses import asdict, dataclass

from sqlalchemy import and_, case, func, or_, select

from ..infra.clock import normalize_utc, now_utc
from ..database import Database
from ..database.tables import KnowledgeRevisionRow, KnowledgeRow
from ..infra.paging import choices
from ..infra.versioning import ExpectedVersion, check_expected_version
from ..infra.errors import DomainError, NotFoundError

_UNSET = object()
EXCERPT_CHARS = 300  # how much of the body a list shows
KNOWLEDGE_TYPES = ("task", "instruction", "preset", "note")


class KnowledgeError(DomainError):
    pass


class KnowledgeNotFound(NotFoundError, KnowledgeError):
    pass


@dataclass(frozen=True)
class KnowledgeSummary:
    """What a list shows: everything but the body, and the start of the body (`excerpt`)."""

    id: int
    type: str
    title: str
    excerpt: str
    pinned_at: str | None
    pin_order: int | None
    favorited_at: str | None
    archived: bool
    version: int
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class Knowledge:
    id: int
    type: str
    title: str
    content: str
    pinned_at: str | None
    pin_order: int | None
    favorited_at: str | None
    archived: bool
    version: int
    created_at: str
    updated_at: str


def _type(value) -> str:
    if value not in KNOWLEDGE_TYPES:
        raise KnowledgeError(f"type must be one of: {', '.join(KNOWLEDGE_TYPES)}")
    return value


def _title(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise KnowledgeError("title must not be empty")
    return value.strip()


def _content(value) -> str:
    if not isinstance(value, str):
        raise KnowledgeError("content must be text")
    length_error = text_length_error(value, "content")
    if length_error is not None:
        raise KnowledgeError(length_error)
    return value  # the whole Markdown body, kept as written


def _view(row: KnowledgeRow) -> Knowledge:
    return Knowledge(
        id=row.id,
        type=row.type,
        title=row.title,
        content=row.content,
        pinned_at=row.pinned_at,
        pin_order=row.pin_order,
        favorited_at=row.favorited_at,
        archived=bool(row.archived),
        version=row.version,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _summary(row) -> KnowledgeSummary:
    return KnowledgeSummary(
        id=row.id,
        type=row.type,
        title=row.title,
        excerpt=row.excerpt,
        pinned_at=row.pinned_at,
        pin_order=row.pin_order,
        favorited_at=row.favorited_at,
        archived=bool(row.archived),
        version=row.version,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _audit(session, kind: str, who: str, client: str, value: Knowledge) -> None:
    detail = asdict(value)
    detail.pop("content")  # the body can be long; the Database holds it
    record_audit(session, kind, who, client, detail)


def _next_pin_order(session, item_type: str) -> int:
    current_max = session.scalar(
        select(func.max(KnowledgeRow.pin_order)).where(
            KnowledgeRow.type == item_type, KnowledgeRow.pinned_at.is_not(None)
        )
    )
    return 0 if current_max is None else int(current_max) + 1


class KnowledgeService:
    def __init__(self, database: Database):
        self.database = database

    def create(
        self,
        *,
        type,
        title,
        content="",
        pinned: bool = False,
        favorite: bool = False,
        who="local",
        client="service",
    ) -> Knowledge:
        item_type = _type(type)
        if not isinstance(pinned, bool):
            raise KnowledgeError("pinned must be a boolean")
        if not isinstance(favorite, bool):
            raise KnowledgeError("favorite must be a boolean")
        with self.database.transaction() as session:
            now = now_utc()
            pin_order = _next_pin_order(session, item_type) if pinned else None
            row = KnowledgeRow(
                type=item_type,
                title=_title(title),
                content=_content(content),
                pinned_at=now if pinned else None,
                pin_order=pin_order,
                favorited_at=now if favorite else None,
                archived=0,
                version=1,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            value = _view(row)
            _audit(session, "knowledge.created", who, client, value)
            return value

    def get(self, knowledge_id: int) -> Knowledge:
        with self.database.read() as session:
            row = self._row(session, knowledge_id)
            return _view(row)

    def list(
        self,
        *,
        type=None,
        q=None,
        archive="active",
        pinned: bool | None = None,
        favorite: bool | None = None,
        limit=50,
        before_updated_at=None,
        before_id=None,
        before_pinned: bool | None = None,
        before_pin_order: int | None = None,
        before_pinned_at: str | None = None,
        with_more: bool = False,
    ):
        """Pinned items first (`pin_order ASC, pinned_at ASC, updated_at DESC, id DESC`), then unpinned most recently
        updated first."""
        if archive not in {"active", "archived", "all"}:
            raise KnowledgeError("archive must be active, archived or all")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 500:
            raise KnowledgeError("limit must be between 1 and 500")
        if (before_updated_at is None) != (before_id is None):
            raise KnowledgeError("before_updated_at and before_id must be passed together")
        if before_updated_at is not None:
            try:
                before_updated_at = normalize_utc(before_updated_at)
            except ValueError as exc:
                raise KnowledgeError(f"before_updated_at: {exc}") from None
        if before_pinned is True:
            if before_updated_at is None or before_id is None or before_pinned_at is None:
                raise KnowledgeError("pinned cursor requires before_pinned_at, before_updated_at and before_id")
            try:
                before_pinned_at = normalize_utc(before_pinned_at)
            except ValueError as exc:
                raise KnowledgeError(f"before_pinned_at: {exc}") from None
        query = select(
            KnowledgeRow.id,
            KnowledgeRow.type,
            KnowledgeRow.title,
            func.substr(KnowledgeRow.content, 1, EXCERPT_CHARS).label("excerpt"),
            KnowledgeRow.pinned_at,
            KnowledgeRow.pin_order,
            KnowledgeRow.favorited_at,
            KnowledgeRow.archived,
            KnowledgeRow.version,
            KnowledgeRow.created_at,
            KnowledgeRow.updated_at,
        )
        types = choices(type, KNOWLEDGE_TYPES, "type", KnowledgeError)
        if types is not None:
            query = query.where(KnowledgeRow.type.in_(types))
        if archive != "all":
            query = query.where(KnowledgeRow.archived == (1 if archive == "archived" else 0))
        if pinned is True:
            query = query.where(KnowledgeRow.pinned_at.is_not(None))
        elif pinned is False:
            query = query.where(KnowledgeRow.pinned_at.is_(None))
        if favorite is True:
            query = query.where(KnowledgeRow.favorited_at.is_not(None))
        elif favorite is False:
            query = query.where(KnowledgeRow.favorited_at.is_(None))
        if q:
            query = query.where(
                KnowledgeRow.title.contains(q, autoescape=True) | KnowledgeRow.content.contains(q, autoescape=True)
            )
        if before_pinned is True:
            if pinned is False:
                raise KnowledgeError("pinned cursor cannot be used with pinned=false")
            col_order = func.coalesce(KnowledgeRow.pin_order, 2147483647)
            cur_order = 2147483647 if before_pin_order is None else before_pin_order
            after_pinned = or_(
                col_order > cur_order,
                and_(col_order == cur_order, KnowledgeRow.pinned_at > before_pinned_at),
                and_(
                    col_order == cur_order,
                    KnowledgeRow.pinned_at == before_pinned_at,
                    KnowledgeRow.updated_at < before_updated_at,
                ),
                and_(
                    col_order == cur_order,
                    KnowledgeRow.pinned_at == before_pinned_at,
                    KnowledgeRow.updated_at == before_updated_at,
                    KnowledgeRow.id < before_id,
                ),
            )
            if pinned is True:
                query = query.where(after_pinned)
            else:
                query = query.where(
                    or_(
                        and_(KnowledgeRow.pinned_at.is_not(None), after_pinned),
                        KnowledgeRow.pinned_at.is_(None),
                    )
                )
        elif before_updated_at is not None and before_id is not None:
            if pinned is True:
                raise KnowledgeError("unpinned cursor cannot be used with pinned=true")
            # Cursor pagination advances through unpinned items ordered by (updated_at DESC, id DESC)
            query = query.where(KnowledgeRow.pinned_at.is_(None)).where(
                or_(
                    KnowledgeRow.updated_at < before_updated_at,
                    and_(KnowledgeRow.updated_at == before_updated_at, KnowledgeRow.id < before_id),
                )
            )
        query = query.order_by(
            case((KnowledgeRow.pinned_at.is_not(None), 0), else_=1).asc(),
            func.coalesce(KnowledgeRow.pin_order, 2147483647).asc(),
            KnowledgeRow.pinned_at.asc(),
            KnowledgeRow.updated_at.desc(),
            KnowledgeRow.id.desc(),
        )
        fetch = limit + 1 if with_more else limit
        with self.database.read() as session:
            rows = list(session.execute(query.limit(fetch)))
            has_more = with_more and len(rows) > limit
            shown = rows[:limit]
            items = [_summary(row) for row in shown]
            return (items, has_more) if with_more else items

    def update(
        self,
        knowledge_id: int,
        *,
        type=_UNSET,
        title=_UNSET,
        content=_UNSET,
        pinned=_UNSET,
        favorite=_UNSET,
        archived=_UNSET,
        expected_version: ExpectedVersion = None,
        who="local",
        client="service",
    ) -> Knowledge:
        with self.database.transaction() as session:
            row = self._row(session, knowledge_id)
            check_expected_version(expected_version, row.version)
            target_type = _type(type) if type is not _UNSET else row.type
            new_title = _title(title) if title is not _UNSET else row.title
            new_content = _content(content) if content is not _UNSET else row.content
            if archived is not _UNSET and not isinstance(archived, bool):
                raise KnowledgeError("archived must be a boolean")
            if pinned is not _UNSET and not isinstance(pinned, bool):
                raise KnowledgeError("pinned must be a boolean")
            if favorite is not _UNSET and not isinstance(favorite, bool):
                raise KnowledgeError("favorite must be a boolean")

            if target_type != row.type or new_title != row.title or new_content != row.content:
                session.add(
                    KnowledgeRevisionRow(
                        knowledge_id=row.id,
                        version=row.version or 1,
                        type=row.type,
                        title=row.title,
                        content=row.content,
                        created_at=now_utc(),
                        created_by=who,
                    )
                )

            if type is not _UNSET and target_type != row.type:
                row.type = target_type
                if row.pinned_at is not None:
                    row.pin_order = _next_pin_order(session, target_type)
            content_changed = False
            if title is not _UNSET:
                row.title = new_title
                content_changed = True
            if content is not _UNSET:
                row.content = new_content
                content_changed = True
            if archived is not _UNSET:
                row.archived = int(bool(archived))
                content_changed = True
            if pinned is not _UNSET:
                if pinned and row.pinned_at is None:
                    row.pinned_at = now_utc()
                    row.pin_order = _next_pin_order(session, row.type)
                elif not pinned:
                    row.pinned_at = None
                    row.pin_order = None
            if favorite is not _UNSET:
                if favorite and row.favorited_at is None:
                    row.favorited_at = now_utc()
                elif not favorite:
                    row.favorited_at = None
            if content_changed or type is not _UNSET:
                row.updated_at = now_utc()
            row.version = (row.version or 1) + 1
            value = _view(row)
            _audit(session, "knowledge.updated", who, client, value)
            return value

    def reorder_pinned(
        self,
        *,
        type: str,
        ids: builtins.list[int],
        who="local",
        client="service",
    ) -> builtins.list[KnowledgeSummary]:
        """Reorder pinned Knowledge items within a single type tab."""
        item_type = _type(type)
        with self.database.transaction() as session:
            pinned_rows = list(
                session.scalars(
                    select(KnowledgeRow)
                    .where(
                        KnowledgeRow.type == item_type,
                        KnowledgeRow.pinned_at.is_not(None),
                        KnowledgeRow.archived == 0,
                    )
                    .order_by(
                        func.coalesce(KnowledgeRow.pin_order, 2147483647).asc(),
                        KnowledgeRow.pinned_at.asc(),
                        KnowledgeRow.id.asc(),
                    )
                )
            )
            by_id = {row.id: row for row in pinned_rows}
            ordered: list[KnowledgeRow] = []
            seen: set[int] = set()
            for kid in ids:
                if kid in by_id and kid not in seen:
                    ordered.append(by_id[kid])
                    seen.add(kid)
            for row in pinned_rows:
                if row.id not in seen:
                    ordered.append(row)
            for idx, row in enumerate(ordered):
                row.pin_order = idx
            session.flush()
            record_audit(
                session, "knowledge.pin_order.updated", who, client, {"type": item_type, "ids": [r.id for r in ordered]}
            )
            return [
                KnowledgeSummary(
                    id=r.id,
                    type=r.type,
                    title=r.title,
                    excerpt=r.content[:EXCERPT_CHARS],
                    pinned_at=r.pinned_at,
                    pin_order=r.pin_order,
                    favorited_at=r.favorited_at,
                    archived=bool(r.archived),
                    version=r.version,
                    created_at=r.created_at,
                    updated_at=r.updated_at,
                )
                for r in ordered
            ]

    def duplicate(self, knowledge_id: int, *, who="local", client="service") -> Knowledge:
        """A copy to make a variant from: the same type and body under "<title> (copy)", unpinned."""
        with self.database.transaction() as session:
            source = self._row(session, knowledge_id)
            now = now_utc()
            row = KnowledgeRow(
                type=source.type,
                title=f"{source.title} (copy)",
                content=source.content,
                pinned_at=None,
                pin_order=None,
                favorited_at=None,
                archived=0,
                version=1,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            value = _view(row)
            _audit(session, "knowledge.created", who, client, value)
            return value

    def delete(
        self, knowledge_id: int, *, expected_version: ExpectedVersion = None, who="local", client="service"
    ) -> None:
        with self.database.transaction() as session:
            row = self._row(session, knowledge_id)
            check_expected_version(expected_version, row.version)
            _audit(session, "knowledge.deleted", who, client, _view(row))
            session.delete(row)

    @staticmethod
    def _row(session, knowledge_id: int) -> KnowledgeRow:
        row = session.get(KnowledgeRow, knowledge_id)
        if row is None:
            raise KnowledgeNotFound(f"knowledge not found: {knowledge_id}")
        return row
