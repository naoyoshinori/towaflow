"""Retention cleanup for Task and Knowledge revision snapshots."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

from sqlalchemy import delete, func, select
from sqlalchemy.engine import CursorResult

from towaflow.database import Database
from towaflow.database.tables import KnowledgeRevisionRow, TaskRevisionRow
from towaflow.infra.clock import format_utc, utc_now

REVISION_KEEP_LATEST = 20
REVISION_RETENTION_DAYS = 30


def prune_revisions(
    database: Database,
    *,
    keep_latest: int = REVISION_KEEP_LATEST,
    keep_days: int = REVISION_RETENTION_DAYS,
) -> int:
    """Prune old Task and Knowledge revisions while preserving the newest ``keep_latest`` per item.

    A revision is deleted only when it is both outside the latest ``keep_latest`` revisions for its
    parent item (ordered by ``version DESC, id DESC``) and older than ``keep_days``.
    """
    keep = max(0, keep_latest)
    cutoff = format_utc(utc_now() - timedelta(days=max(0, keep_days)))
    deleted = 0
    with database.transaction() as session:
        for table, parent_col in (
            (TaskRevisionRow, TaskRevisionRow.task_id),
            (KnowledgeRevisionRow, KnowledgeRevisionRow.knowledge_id),
        ):
            ranked = select(
                table.id.label("id"),
                table.created_at.label("created_at"),
                func.row_number()
                .over(partition_by=parent_col, order_by=(table.version.desc(), table.id.desc()))
                .label("rn"),
            ).subquery()
            stale_ids = select(ranked.c.id).where(ranked.c.rn > keep, ranked.c.created_at < cutoff)
            result = session.execute(delete(table).where(table.id.in_(stale_ids)))
            deleted += int(cast(CursorResult[Any], result).rowcount or 0)
    return deleted
