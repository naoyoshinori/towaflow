"""Domain-level Database transaction hooks (notifications, config issues, change events).

Installed from the composition root so ``towaflow.database`` stays free of upward domain imports.
"""

from __future__ import annotations

import logging

from sqlalchemy import inspect

from . import config_issues, notifications
from ..database import Database
from ..database.tables import JobRow

logger = logging.getLogger("towaflow.database")


def _notify_job_changes(session, _flush_context, _instances) -> None:
    """A Job that changes state gets its notifications in the same transaction, whichever code changed it
    (docs/design/database.md). A row that is saved again without a state change does not."""
    for row in list(session.dirty):
        if isinstance(row, JobRow):
            history = inspect(row).attrs.state.history
            if history.has_changes():
                notifications.sync_job(session, row, set(history.added))
    born = [row for row in session.new if isinstance(row, JobRow) and row.state in notifications.JOB_EVENTS]
    if born:  # a new Job has no id yet: its notification is made once the flush has given it one
        session.info.setdefault("born_jobs", []).extend(born)


def _notify_new_jobs(session, _flush_context) -> None:
    for row in session.info.pop("born_jobs", []):
        notifications.sync_job(session, row, {row.state})


def _remember_configuration_changes(session, _context) -> None:
    config_issues.remember_change(session)


def _before_commit_reconcile(session) -> None:
    config_issues.reconcile_after(session)


def install_database_hooks(database: Database, *, notifier=None) -> None:
    """Attach domain notification, configuration-issue, and change-event hooks to ``database``."""
    if getattr(database, "_domain_hooks_installed", False):
        if notifier is not None:
            database.notifier = notifier
        return
    database._domain_hooks_installed = True
    if notifier is not None:
        database.notifier = notifier

    def _remember_changes(session, _context) -> None:
        if database.notifier is not None:
            database.notifier.touched(session)

    def _collect_changes(session) -> None:
        if database.notifier is None:
            return
        try:
            session.flush()  # rows that were only added are not flushed yet, so nothing would be remembered
            session.info["pending_changes"] = database.notifier.collect(session)
        except Exception:  # a notification must never fail the operation
            logger.warning("failed to collect change notifications", exc_info=True)
            session.info["pending_changes"] = []

    def _publish_changes(session_info: dict) -> None:
        if database.notifier is None:
            return
        for workspace_id, workspace, areas, requirements, targets in session_info.pop("pending_changes", []):
            database.notifier.publish(workspace_id, workspace, areas, requirements, targets)

    database.on_before_flush(_notify_job_changes)
    database.on_after_flush(_remember_changes)
    database.on_after_flush(_remember_configuration_changes)
    database.on_after_flush_postexec(_notify_new_jobs)
    database.on_before_commit(_before_commit_reconcile)
    database.on_before_commit(_collect_changes)
    database.on_after_commit(_publish_changes)
