"""Configuration issues as persistent notifications (docs/design/execution-model.md).

The Database is checked after every operation that could change the answer, and once when the Daemon starts. Each issue
that exists has exactly one active ``configuration_issue`` notification: it is created when the issue appears, set
dismissed when the issue is gone, and created again (a new row) if the issue comes back.
"""

from __future__ import annotations

import logging

from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from . import notifications
from ..execution.compose_runtime import compose_requires_work_directory
from ..infra.clock import now_utc
from ..database import Database
from ..database.tables import AgentPresetRow, AgentToolRow, ContainerProfileRow, NotificationRow, QueueRow, WorkspaceRow

log = logging.getLogger("towaflow.services.config_issues")

# Issues of a Workspace, a Queue, or the installation. Names are stable identifiers, not display text.
NO_QUEUE = "no_queue"
NO_WORK_DIRECTORY = "no_work_directory"
MISSING_CONTAINER_PROFILE = "missing_container_profile"
QUEUE_PRESET_NO_AGENT = "queue_preset_no_agent"
NO_ACTIVE_WORKSPACE = "no_active_workspace"
NO_AGENT_REGISTERED = "no_agent_registered"
WORKSPACE_ISSUES = (NO_QUEUE, NO_WORK_DIRECTORY, MISSING_CONTAINER_PROFILE)
QUEUE_ISSUES = (QUEUE_PRESET_NO_AGENT,)
SYSTEM_ISSUES = (NO_ACTIVE_WORKSPACE, NO_AGENT_REGISTERED)

_WATCHED_WORKSPACE_COLUMNS = {"work_directory", "archived", "execution_mode", "container_profile_id"}


def current(session: Session) -> list[dict]:
    """The sources of every configuration issue that exists now."""
    workspaces = list(session.scalars(select(WorkspaceRow).where(WorkspaceRow.archived == 0).order_by(WorkspaceRow.id)))
    if not workspaces:
        return [{"type": "system", "issue": NO_ACTIVE_WORKSPACE}]
    agent_tool_ids = set(session.scalars(select(AgentToolRow.id)))
    profiles_by_id = {profile.id: profile for profile in session.scalars(select(ContainerProfileRow))}
    presets_by_id = {preset.id: preset for preset in session.scalars(select(AgentPresetRow))}
    queues = list(session.scalars(select(QueueRow).order_by(QueueRow.workspace_id, QueueRow.number)))
    queues_by_ws: dict[int, list[QueueRow]] = {}
    for q in queues:
        queues_by_ws.setdefault(q.workspace_id, []).append(q)
    found: list[dict] = []
    if not agent_tool_ids:
        found.append(
            {"type": "system", "issue": NO_AGENT_REGISTERED}
        )  # nothing to choose: one issue, not one per queue
    for workspace in workspaces:
        ws_queues = queues_by_ws.get(workspace.id, [])
        issues = []
        if not ws_queues:
            issues.append(NO_QUEUE)
        profile = (
            profiles_by_id.get(workspace.container_profile_id)
            if workspace.execution_mode == "docker" and workspace.container_profile_id is not None
            else None
        )
        if workspace.execution_mode == "docker" and profile is None:
            issues.append(MISSING_CONTAINER_PROFILE)
        needs_work_dir = workspace.execution_mode != "docker" or (
            profile is not None and compose_requires_work_directory(profile.compose_yaml)
        )
        if needs_work_dir and not (workspace.work_directory or "").strip():
            issues.append(NO_WORK_DIRECTORY)
        found.extend({"type": "workspace", "id": workspace.id, "issue": issue} for issue in issues)
        if agent_tool_ids:
            for queue in ws_queues:
                if queue.preset_id is None:
                    continue
                preset = presets_by_id.get(queue.preset_id)
                if preset is not None and (preset.agent_tool_id is None or preset.agent_tool_id not in agent_tool_ids):
                    found.append({"type": "queue", "id": queue.id, "issue": QUEUE_PRESET_NO_AGENT})
    return found


def reconcile(session: Session) -> None:
    """Make the active configuration notifications match the issues that exist, in the caller's transaction."""
    sources = current(session)
    wanted = {notifications.dedupe_key_for(notifications.CONFIGURATION_ISSUE, source) for source in sources}
    active = list(
        session.scalars(
            select(NotificationRow).where(
                NotificationRow.kind == notifications.CONFIGURATION_ISSUE, NotificationRow.dismissed_at.is_(None)
            )
        )
    )
    present: set[str] = set()
    now = now_utc()
    for row in active:
        if row.dedupe_key in wanted and row.dedupe_key not in present:
            present.add(row.dedupe_key)
        else:  # resolved, malformed, or a second active row for the same issue
            row.dismissed_at = now
    for source in sources:  # in the order the issues were found
        key = notifications.dedupe_key_for(notifications.CONFIGURATION_ISSUE, source)
        if key not in present:
            notifications.add(session, notifications.CONFIGURATION_ISSUE, source)


def remember_change(session: Session) -> None:
    """Called from the Session's ``after_flush``: note that this operation touched something an issue depends on."""
    if session.info.get("configuration_changed"):
        return
    for row in session.new | session.deleted:
        if isinstance(row, (WorkspaceRow, QueueRow, AgentToolRow, AgentPresetRow, ContainerProfileRow)):
            session.info["configuration_changed"] = True
            return
    for row in session.dirty:
        if isinstance(row, (QueueRow, AgentToolRow, AgentPresetRow, ContainerProfileRow)) or (
            isinstance(row, WorkspaceRow)
            and any(inspect(row).attrs[name].history.has_changes() for name in _WATCHED_WORKSPACE_COLUMNS)
        ):
            session.info["configuration_changed"] = True
            return


def reconcile_after(session: Session) -> None:
    """Called by the Database just before it commits. A failure here must not fail the operation, and must not leave
    half of its writes behind, so it runs in a savepoint."""
    session.flush()
    try:
        if session.info.pop("configuration_changed", False):
            with session.begin_nested():
                reconcile(session)
    except Exception:
        log.exception("could not update the configuration notifications")


def reconcile_database(database: Database) -> None:
    """Check everything once (the Daemon does this when it starts)."""
    with database.transaction() as session:
        reconcile(session)
