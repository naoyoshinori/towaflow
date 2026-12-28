"""Workspace application service for the approved v1 Database."""

from __future__ import annotations

import builtins
from .audit import record_audit

import hashlib
import os
import tempfile
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, UTC
from pathlib import Path
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..infra.clock import now_utc
from ..infra.identifiers import InvalidIdentifier, validate_identifier
from ..database import Database
from ..database.numbers import allocate_workspace_number
from ..database.preload import preload
from ..infra.paging import DEFAULT_PAGE_SIZE, Page
from .query_helpers import contains, ordering
from ..infra.text_limits import AGENTS_MD_MAX_BYTES, AGENTS_MD_MAX_CHARS
from .permission_rules import (
    PermissionRule,
    delete_rule,
    list_rules,
    search_rules,
    rule_view,
    save_rule,
    seed_rules,
)
from ..infra.permission_policy import PermissionRuleSpec
from ..database.tables import (
    AgentToolRow,
    ContainerProfileRow,
    QueueRow,
    WorkspaceRow,
)
from .system_settings import resolve_reference
from ..infra.validation import FieldError, Validation, ValidationFailed
from ..infra.versioning import ExpectedVersion, check_expected_version
from ..infra.work_directory import WorkDirectoryError, require_work_directory
from .workspace_validation import (
    UNSET,
    PermissionRuleNotFound,
    WorkspaceConflict,
    WorkspaceError,
    WorkspaceNotFound,
    normalize_work_directory,
)
import contextlib

# The errors are defined in workspace_validation.py and the rule views in permission_rules.py; the names other modules
# import from here stay available.
AGENTS_MD_FILENAME = "AGENTS.md"


@dataclass(frozen=True)
class AgentsMdFile:
    exists: bool
    path: str
    content: str
    sha256: str | None
    updated_at: str | None
    size_bytes: int


class AgentsMdConflict(WorkspaceConflict):
    def __init__(self, message: str, *, current: AgentsMdFile):
        super().__init__(message)
        self.current = current


__all__ = [
    "AgentsMdConflict",
    "AgentsMdFile",
    "PermissionRule",
    "PermissionRuleNotFound",
    "Workspace",
    "WorkspaceConflict",
    "WorkspaceError",
    "WorkspaceNotFound",
    "WorkspaceService",
]

_UNSET = UNSET


WORKSPACE_SORTS = ("name", "display_name", "work_directory", "archived", "created_at")
EXECUTION_MODES = ("host", "docker")


@dataclass(frozen=True)
class Workspace:
    id: int
    name: str
    display_name: str
    work_directory: str | None
    archived: bool
    version: int
    created_at: str
    updated_at: str
    execution_mode: str = "host"
    container_profile_name: str | None = None
    last_agent_tool: dict | None = None
    last_agent_config_name: str | None = None


def _view(
    row: WorkspaceRow,
    last_agent_tool: dict | None = None,
    container_profile_name: str | None = None,
) -> Workspace:
    return Workspace(
        id=row.id,
        name=row.name,
        display_name=row.display_name,
        work_directory=row.work_directory,
        archived=bool(row.archived),
        version=row.version,
        created_at=row.created_at,
        updated_at=row.updated_at,
        execution_mode=row.execution_mode or "host",
        container_profile_name=container_profile_name,
        last_agent_tool=last_agent_tool,
        last_agent_config_name=row.last_agent_config_name,
    )


class WorkspaceService:
    def __init__(self, database: Database):
        self.database = database
        self._id_cache_lock = threading.Lock()
        self._id_cache: dict[str, int] = {}

    def resolve_id(self, name: str) -> int | None:
        """Return the internal id of a Workspace by name, or None if invalid or missing (cached)."""
        try:
            validate_identifier(name, field="workspace name")
        except InvalidIdentifier:
            return None
        with self._id_cache_lock:
            cached = self._id_cache.get(name)
        if cached is not None:
            return cached
        with self.database.read() as session:
            found = session.execute(select(WorkspaceRow.id).where(WorkspaceRow.name == name)).scalar_one_or_none()
        if found is not None:
            with self._id_cache_lock:
                self._id_cache[name] = found
        return found

    def create(
        self,
        *,
        name: str,
        display_name: str,
        work_directory: str | None = None,
        execution_mode: str = "host",
        container_profile_name: str | None = None,
        who: str = "local",
        client: str = "service",
    ) -> Workspace:
        problems = Validation()
        try:
            validate_identifier(name, field="workspace name")
        except InvalidIdentifier as exc:
            problems.add("name", str(exc))
        display_name = display_name.strip()
        if not display_name:
            problems.add("display_name", "workspace display name must not be empty")
        try:
            work_directory = normalize_work_directory(work_directory)
        except WorkspaceError as exc:
            problems.add("work_directory", str(exc))
        if execution_mode not in EXECUTION_MODES:
            problems.add("execution_mode", f"execution_mode must be one of: {', '.join(EXECUTION_MODES)}")
        try:
            with self.database.transaction() as session:
                # Everything that is only read comes first; nothing is written while a problem is known.
                if not problems.failed("name") and self._taken(session, name):
                    problems.conflict("name", f"workspace already exists: {name}")
                profile_id = self._resolve_container_profile(
                    session, problems, execution_mode=execution_mode, profile_name=container_profile_name
                )
                problems.raise_if_any()
                now = now_utc()
                row = self._new_row(
                    name,
                    display_name,
                    work_directory,
                    now,
                    execution_mode=execution_mode,
                    container_profile_id=profile_id,
                )
                session.add(row)
                session.flush()
                self._add_first_queue(session, row, now, who, client)
                session.flush()
                created = self._view(session, row)
            with self._id_cache_lock:
                self._id_cache[created.name] = created.id
            return created
        except IntegrityError as exc:
            # Two requests can both pass the read above; the unique name column decides.
            raise ValidationFailed([FieldError("name", f"workspace already exists: {name}")], conflict=True) from exc

    @staticmethod
    def _new_row(
        name: str,
        display_name: str,
        work_directory: str | None,
        now: str,
        *,
        execution_mode: str = "host",
        container_profile_id: int | None = None,
    ) -> WorkspaceRow:
        return WorkspaceRow(
            name=name,
            display_name=display_name,
            work_directory=work_directory,
            execution_mode=execution_mode,
            container_profile_id=container_profile_id,
            archived=0,
            version=1,
            created_at=now,
            updated_at=now,
            permission_rules=seed_rules(now),
        )

    @staticmethod
    def _resolve_container_profile(
        session,
        problems: Validation,
        *,
        execution_mode: str,
        profile_name: str | None,
        current_profile_id: int | None = None,
        profile_specified: bool = True,
    ) -> int | None:
        if profile_specified:
            if profile_name is None or not str(profile_name).strip():
                resolved_id = None
            else:
                cleaned = str(profile_name).strip()
                row = session.scalar(select(ContainerProfileRow).where(ContainerProfileRow.name == cleaned))
                if row is None:
                    problems.add("container_profile_name", f"container profile not found: {cleaned}")
                    return None
                resolved_id = row.id
        else:
            resolved_id = current_profile_id
        if execution_mode == "docker" and resolved_id is None and not problems.failed("container_profile_name"):
            problems.add("container_profile_name", "container_profile_name is required when execution_mode is 'docker'")
        return resolved_id

    def _add_first_queue(self, session, row: WorkspaceRow, now: str, who: str, client: str) -> None:
        """A new Workspace has one Queue, and its creation is audited together with the Workspace's."""
        queue = QueueRow(
            workspace_id=row.id,
            number=allocate_workspace_number(session, row.id, "queue"),
            name="Queue",
            state="stopped",
            version=1,
            created_at=now,
            updated_at=now,
        )
        session.add(queue)
        session.flush()
        self._audit(session, "workspace.created", who, client, asdict(_view(row)))
        self._audit(
            session,
            "queue.created",
            who,
            client,
            {
                "id": queue.id,
                "workspace_name": row.name,
                "number": queue.number,
                "name": queue.name,
                "state": queue.state,
                "created_at": queue.created_at,
            },
        )

    def get(self, name: str) -> Workspace:
        validate_identifier(name, field="workspace name")
        with self.database.read() as session:
            row = session.execute(select(WorkspaceRow).where(WorkspaceRow.name == name)).scalar_one_or_none()
            if row is None:
                raise WorkspaceNotFound(f"workspace not found: {name}")
            return self._view(session, row)

    def list(self, archive: Literal["active", "archived", "all"] = "active") -> list[Workspace]:
        if archive not in {"active", "archived", "all"}:
            raise WorkspaceError(f"invalid archive filter: {archive}")
        statement = select(WorkspaceRow).order_by(WorkspaceRow.name)
        if archive != "all":
            statement = statement.where(WorkspaceRow.archived == (archive == "archived"))
        with self.database.read() as session:
            return self._views(session, list(session.execute(statement).scalars()))

    def search(
        self,
        archive: Literal["active", "archived", "all"] = "active",
        *,
        q: str | None = None,
        sort: str = "name",
        order: str | None = None,
    ) -> builtins.list[Workspace]:
        """Every Workspace of the archive filter that matches `q`, in the order of `sort`. The caller keeps the ones
        it may see and cuts the page (the total counts only those)."""
        if archive not in {"active", "archived", "all"}:
            raise WorkspaceError(f"invalid archive filter: {archive}")
        if sort not in WORKSPACE_SORTS:
            raise WorkspaceError(f"sort must be one of: {', '.join(WORKSPACE_SORTS)}")
        if order not in (None, "asc", "desc"):
            raise WorkspaceError("order must be asc or desc")
        spec = {
            "name": (func.lower(WorkspaceRow.name), WorkspaceRow.name, "asc"),
            "display_name": (func.lower(WorkspaceRow.display_name), WorkspaceRow.name, "asc"),
            "work_directory": (func.coalesce(func.lower(WorkspaceRow.work_directory), ""), WorkspaceRow.name, "asc"),
            "archived": (WorkspaceRow.archived, WorkspaceRow.name, "asc"),
            "created_at": (WorkspaceRow.created_at, WorkspaceRow.name, "desc"),
        }
        statement = select(WorkspaceRow).order_by(*ordering(sort, order, spec))
        if archive != "all":
            statement = statement.where(WorkspaceRow.archived == (archive == "archived"))
        search = contains(q, WorkspaceRow.name, WorkspaceRow.display_name, WorkspaceRow.work_directory)
        if search is not None:
            statement = statement.where(search)
        with self.database.read() as session:
            return self._views(session, list(session.execute(statement).scalars()))

    def update(
        self,
        name: str,
        *,
        display_name: str | None = None,
        work_directory: str | None | object = _UNSET,
        execution_mode: str | None = None,
        container_profile_name: str | None | object = _UNSET,
        archived: bool | None = None,
        expected_version: ExpectedVersion = None,
        who: str = "local",
        client: str = "service",
    ) -> Workspace:
        with self.database.transaction() as session:
            row = session.execute(select(WorkspaceRow).where(WorkspaceRow.name == name)).scalar_one_or_none()
            if row is None:
                raise WorkspaceNotFound(f"workspace not found: {name}")
            check_expected_version(expected_version, row.version)
            problems = Validation()
            new_title, new_folder = self._check_changes(row, problems, display_name, work_directory)
            next_mode = row.execution_mode if execution_mode is None else execution_mode
            if next_mode not in EXECUTION_MODES:
                problems.add("execution_mode", f"execution_mode must be one of: {', '.join(EXECUTION_MODES)}")
            profile_specified = container_profile_name is not _UNSET
            next_profile_id = self._resolve_container_profile(
                session,
                problems,
                execution_mode=next_mode,
                profile_name=(
                    container_profile_name
                    if (
                        profile_specified
                        and (isinstance(container_profile_name, str) or container_profile_name is None)
                    )
                    else None
                ),
                current_profile_id=row.container_profile_id,
                profile_specified=profile_specified,
            )
            problems.raise_if_any()
            if new_title is not None:
                row.display_name = new_title
            row.work_directory = new_folder
            row.execution_mode = next_mode
            row.container_profile_id = next_profile_id
            changes_settings = (
                archived is None
                or work_directory is not _UNSET
                or display_name is not None
                or execution_mode is not None
                or container_profile_name is not _UNSET
            )
            if archived is not None:
                row.archived = int(archived)  # before the audit entries, so "updated" shows the state it leaves
            row.updated_at = now_utc()
            row.version = (row.version or 1) + 1
            session.flush()
            self._audit_update(session, row, changes_settings, archived, who, client)
            return self._view(session, row)

    @staticmethod
    def _check_changes(row: WorkspaceRow, problems: Validation, display_name, work_directory):
        """What an update sets for the title and the work directory: ``(title, folder)``,
        with every problem collected in ``problems``."""
        new_title = None
        if display_name is not None:
            new_title = display_name.strip()
            if not new_title:
                problems.add("display_name", "workspace display name must not be empty")
        new_folder = row.work_directory
        if work_directory is not _UNSET:
            try:
                new_folder = normalize_work_directory(work_directory)
            except WorkspaceError as exc:
                problems.add("work_directory", str(exc))
        return new_title, new_folder

    def _audit_update(
        self, session, row: WorkspaceRow, changes_settings: bool, archived: bool | None, who: str, client: str
    ) -> None:
        if changes_settings:
            self._audit(session, "workspace.updated", who, client, asdict(_view(row)))
        if archived is not None:
            # Archiving and restoring are recorded as their own events, also when sent with other changes.
            kind = "workspace.archived" if archived else "workspace.unarchived"
            self._audit(session, kind, who, client, {"id": row.id, "name": row.name})

    def list_permission_rules(self, name: str) -> builtins.list[PermissionRule]:
        validate_identifier(name, field="workspace name")
        with self.database.read() as session:
            return list_rules(session, self._by_name(session, name).id)

    def search_permission_rules(
        self,
        name: str,
        *,
        q: str | None = None,
        sort: str = "id",
        order: str | None = None,
        page: int = 1,
        page_size: int = DEFAULT_PAGE_SIZE,
    ) -> Page:
        validate_identifier(name, field="workspace name")
        with self.database.read() as session:
            return search_rules(
                session,
                self._by_name(session, name).id,
                q=q,
                sort=sort,
                order=order,
                page=page,
                page_size=page_size,
            )

    def add_permission_rule(
        self, name: str, spec: PermissionRuleSpec, *, who: str = "local", client: str = "service"
    ) -> PermissionRule:
        """Save a rule ("Allow always"). A rule that is already saved is returned as it is."""
        validate_identifier(name, field="workspace name")
        with self.database.transaction() as session:
            row = self._by_name(session, name)
            return rule_view(save_rule(session, row.id, row.name, spec, who, client))

    def delete_permission_rule(self, name: str, rule_id: int, *, who: str = "local", client: str = "service") -> None:
        validate_identifier(name, field="workspace name")
        with self.database.transaction() as session:
            delete_rule(session, self._by_name(session, name), rule_id, who, client)

    @staticmethod
    def _by_name(session, name: str) -> WorkspaceRow:
        row = session.execute(select(WorkspaceRow).where(WorkspaceRow.name == name)).scalar_one_or_none()
        if row is None:
            raise WorkspaceNotFound(f"workspace not found: {name}")
        return row

    def set_archived(self, name: str, archived: bool, *, who: str = "local", client: str = "service") -> Workspace:
        """Archive or unarchive a Workspace: an update that carries only the flag."""
        return self.update(name, archived=archived, who=who, client=client)

    @staticmethod
    def _taken(session, name: str) -> bool:
        return session.scalar(select(WorkspaceRow.id).where(WorkspaceRow.name == name)) is not None

    @staticmethod
    def _views(session, rows: builtins.list[WorkspaceRow]) -> builtins.list[Workspace]:
        """The views of many Workspaces: their last-used Agent Tools and Container Profiles are loaded in O(1)."""
        preload(session, AgentToolRow, (r.last_agent_tool_id for r in rows))
        preload(session, ContainerProfileRow, (r.container_profile_id for r in rows))
        return [WorkspaceService._view(session, row) for row in rows]

    @staticmethod
    def _view(session, row: WorkspaceRow) -> Workspace:
        last_agent_tool = resolve_reference(session, AgentToolRow, row.last_agent_tool_id, None)
        profile = (
            session.get(ContainerProfileRow, row.container_profile_id) if row.container_profile_id is not None else None
        )
        return _view(row, last_agent_tool, profile.name if profile is not None else None)

    @staticmethod
    def _read_agents_md_file(folder: Path) -> AgentsMdFile:
        try:
            require_work_directory(folder)
        except WorkDirectoryError as exc:
            raise WorkspaceError(str(exc)) from exc
        target = folder / AGENTS_MD_FILENAME
        if target.is_symlink():
            raise WorkspaceError(f"{AGENTS_MD_FILENAME} cannot be a symbolic link")
        if not target.exists():
            return AgentsMdFile(
                exists=False,
                path=str(target),
                content="",
                sha256=None,
                updated_at=None,
                size_bytes=0,
            )
        if not target.is_file():
            raise WorkspaceError(f"{AGENTS_MD_FILENAME} is not a regular file")
        st = target.stat()
        if st.st_size > AGENTS_MD_MAX_BYTES:
            raise WorkspaceError(
                f"{AGENTS_MD_FILENAME} exceeds the {AGENTS_MD_MAX_BYTES} byte (64 KiB) / "
                f"{AGENTS_MD_MAX_CHARS} character limit; edit it with an external editor"
            )
        raw = target.read_bytes()
        try:
            content = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise WorkspaceError(f"{AGENTS_MD_FILENAME} is not valid UTF-8") from exc
        if len(content) > AGENTS_MD_MAX_CHARS:
            raise WorkspaceError(
                f"{AGENTS_MD_FILENAME} has {len(content)} characters; the limit is {AGENTS_MD_MAX_CHARS} "
                f"characters (64 KiB); edit it with an external editor"
            )
        updated_at = (
            datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        )
        return AgentsMdFile(
            exists=True,
            path=str(target),
            content=content,
            sha256=hashlib.sha256(raw).hexdigest(),
            updated_at=updated_at,
            size_bytes=len(raw),
        )

    def get_agents_md(self, workspace_name: str) -> AgentsMdFile:
        ws = self.get(workspace_name)
        if not ws.work_directory:
            raise WorkspaceError("workspace work directory is not configured")
        return self._read_agents_md_file(Path(ws.work_directory))

    def replace_agents_md(
        self,
        workspace_name: str,
        content: str,
        *,
        expected_sha256: str | None = None,
        force: bool = False,
        who: str = "local",
        client: str = "service",
    ) -> AgentsMdFile:
        if not isinstance(content, str):
            raise WorkspaceError("content must be a string")
        if len(content) > AGENTS_MD_MAX_CHARS:
            raise WorkspaceError(
                f"{AGENTS_MD_FILENAME} has {len(content)} characters; the limit is {AGENTS_MD_MAX_CHARS} "
                f"characters (64 KiB); edit it with an external editor"
            )
        encoded = content.encode("utf-8")
        if len(encoded) > AGENTS_MD_MAX_BYTES:
            raise WorkspaceError(
                f"{AGENTS_MD_FILENAME} exceeds the {AGENTS_MD_MAX_BYTES} byte (64 KiB) / "
                f"{AGENTS_MD_MAX_CHARS} character limit; edit it with an external editor"
            )
        ws = self.get(workspace_name)
        if not ws.work_directory:
            raise WorkspaceError("workspace work directory is not configured")
        folder = Path(ws.work_directory)
        current = self._read_agents_md_file(folder)
        if not force:
            if expected_sha256 is None:
                if current.exists:
                    raise AgentsMdConflict(
                        "AGENTS.md already exists on disk; reload or force overwrite",
                        current=current,
                    )
            elif expected_sha256 != current.sha256:
                raise AgentsMdConflict(
                    "AGENTS.md changed on disk since it was loaded; reload or force overwrite",
                    current=current,
                )
        target = folder / AGENTS_MD_FILENAME
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".AGENTS.md.", suffix=".tmp", delete=False) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(encoded)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None:
                with contextlib.suppress(OSError):
                    tmp_path.unlink()
        updated = self._read_agents_md_file(folder)
        with self.database.transaction() as session:
            self._audit(
                session,
                "workspace.agents_md.updated",
                who,
                client,
                {
                    "workspace_name": ws.name,
                    "path": updated.path,
                    "existed": current.exists,
                    "size_bytes": updated.size_bytes,
                    "sha256": updated.sha256,
                    "forced": force,
                },
            )
        return updated

    def delete_agents_md(
        self,
        workspace_name: str,
        *,
        expected_sha256: str | None = None,
        force: bool = False,
        who: str = "local",
        client: str = "service",
    ) -> AgentsMdFile:
        ws = self.get(workspace_name)
        if not ws.work_directory:
            raise WorkspaceError("workspace work directory is not configured")
        folder = Path(ws.work_directory)
        current = self._read_agents_md_file(folder)
        if not current.exists:
            return current
        if not force and (expected_sha256 is None or expected_sha256 != current.sha256):
            raise AgentsMdConflict(
                "AGENTS.md changed on disk since it was loaded; reload or force delete",
                current=current,
            )
        target = folder / AGENTS_MD_FILENAME
        target.unlink()
        updated = self._read_agents_md_file(folder)
        with self.database.transaction() as session:
            self._audit(
                session,
                "workspace.agents_md.deleted",
                who,
                client,
                {
                    "workspace_name": ws.name,
                    "path": updated.path,
                    "existed": True,
                    "sha256": current.sha256,
                    "forced": force,
                },
            )
        return updated

    @staticmethod
    def _audit(session, kind: str, who: str, client: str, detail: dict) -> None:
        record_audit(session, kind, who, client, detail)
