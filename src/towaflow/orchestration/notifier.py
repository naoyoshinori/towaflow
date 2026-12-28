"""Change notifications (docs/design/web-api.md): what changed, published after a commit."""

from __future__ import annotations

from typing import Any
import asyncio
import json
import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from sqlalchemy import inspect, select

from ..database.tables import (
    AgentRequestRow,
    AgentPresetRow,
    AgentToolRow,
    ApiTokenRow,
    ApiTokenWorkspaceRow,
    AuditRow,
    ChatRow,
    ClientPreferenceRow,
    ContainerProfileRow,
    ConversationRow,
    JobRow,
    KnowledgeRow,
    MessageRow,
    NotificationRow,
    QueueRow,
    TaskRow,
    WorkflowRow,
    WorkspacePermissionRuleRow,
    WorkspaceRow,
)
from ..services import notifications

log = logging.getLogger("towaflow.orchestration.notifier")

AREAS = (
    "tasks",
    "chats",
    "queues",
    "workflows",
    "jobs",
    "workspaces",
    "definitions",
    "client_preferences",
    "tokens",
    "audit",
    "knowledge",
    "notifications",
)
MAX_STREAMS = 32
MAX_TARGETS_PER_AREA = 20
COALESCE_SECONDS = 0.1
KEEP_ALIVE_SECONDS = 20.0

# Every area of a Workspace is visible to any credential with access to that Workspace (``viewer`` is enough).
# Outside Workspaces, ``tokens`` and ``audit`` are ``admin``-only; ``definitions``, ``knowledge`` and
# ``client_preferences`` are visible to all authenticated callers.
SYSTEM_AREAS = ("definitions", "tokens", "audit", "knowledge", "client_preferences")
_SYSTEM_ROWS = {
    AgentPresetRow: "definitions",
    AgentToolRow: "definitions",
    ContainerProfileRow: "definitions",
    ApiTokenRow: "tokens",
    ApiTokenWorkspaceRow: "tokens",
    AuditRow: "audit",
    KnowledgeRow: "knowledge",
    ClientPreferenceRow: "client_preferences",
}

_WORKSPACE_ROWS = {
    WorkspacePermissionRuleRow: ("workspaces",),
    TaskRow: ("tasks",),
    ChatRow: ("chats",),
    QueueRow: ("queues",),
    WorkflowRow: ("workflows",),
    JobRow: ("jobs", "tasks"),
}
_MESSAGE_AREAS = {"chat": ("chats",), "job": ("jobs", "tasks")}  # what a conversation's messages and requests change
_MESSAGE_ROWS = (MessageRow, AgentRequestRow)


@dataclass(frozen=True)
class Change:
    revision: int
    workspace_id: int | None  # None: System-wide data
    workspace: str | None
    areas: frozenset[str]
    requirements: frozenset = frozenset()  # only for "notifications": what reading each changed source needs
    # Optional public target identifiers per area (None value means the area overflowed MAX_TARGETS_PER_AREA).
    targets: tuple[tuple[str, tuple[str | int, ...] | None], ...] = ()


class TooManyStreams(Exception):
    pass


class Subscription:
    """One connected client's queue; filled from any thread, read on its event loop."""

    def __init__(self, notifier: ChangeNotifier, loop: asyncio.AbstractEventLoop) -> None:
        self.notifier, self.loop = notifier, loop
        self.queue: asyncio.Queue[Change | None] = asyncio.Queue(maxsize=1000)  # None: the Daemon is shutting down
        self.overflowed = False
        self.closed = False

    def _put(self, change: Change | None) -> None:  # runs on the subscriber's loop
        if change is None:
            self.closed = True
            while True:
                try:
                    self.queue.put_nowait(None)
                    return
                except asyncio.QueueFull:
                    try:
                        self.queue.get_nowait()
                    except asyncio.QueueEmpty:
                        return
        if self.closed:
            return
        try:
            self.queue.put_nowait(change)
        except asyncio.QueueFull:
            self.overflowed = True

    def close(self) -> None:
        self.notifier._remove(self)


class ChangeNotifier:
    def touched(self, session) -> None:
        touched(session)

    def collect(self, session) -> list[tuple[int | None, str | None, frozenset[str], frozenset, tuple]]:
        return collect(session)

    """Publishes from any thread, never blocks and never raises into the caller."""

    def __init__(self, max_streams: int = MAX_STREAMS) -> None:
        self.max_streams = max_streams
        self._lock = threading.Lock()
        self._revision = 0
        self._subscribers: list[Subscription] = []
        self._closed = False

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def __len__(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> Subscription:
        with self._lock:
            if len(self._subscribers) >= self.max_streams:
                raise TooManyStreams(f"at most {self.max_streams} event streams are open")
            subscription = Subscription(self, loop)
            self._subscribers.append(subscription)
        if self._closed:
            self._end(subscription)
        return subscription

    def _end(self, subscription: Subscription) -> None:
        try:
            subscription.loop.call_soon_threadsafe(subscription._put, None)
        except RuntimeError:  # the subscriber's loop has already closed
            self._remove(subscription)

    def close_all(self) -> None:
        """End every open stream. The Daemon calls this when it starts to shut down: a server that waits for its
        connections to close would otherwise wait for the browsers' event streams, which never end on their own."""
        with self._lock:
            self._closed = True
            subscribers = list(self._subscribers)
        for subscription in subscribers:
            self._end(subscription)

    def _remove(self, subscription: Subscription) -> None:
        with self._lock:
            if subscription in self._subscribers:
                self._subscribers.remove(subscription)

    def publish(
        self,
        workspace_id: int | None,
        workspace: str | None,
        areas: Iterable[str],
        requirements: Iterable = (),
        targets: dict[str, list[str | int] | None] | tuple = (),
    ) -> None:
        try:
            frozen_targets: tuple[tuple[str, tuple[str | int, ...] | None], ...]
            if isinstance(targets, dict):
                frozen_targets = tuple(
                    (area, None if ids is None else tuple(ids)) for area, ids in sorted(targets.items())
                )
            else:
                frozen_targets = tuple(targets)
            with self._lock:
                self._revision += 1
                change = Change(
                    self._revision,
                    workspace_id,
                    workspace,
                    frozenset(areas),
                    frozenset(requirements),
                    frozen_targets,
                )
                subscribers = list(self._subscribers)
            for subscription in subscribers:
                try:
                    subscription.loop.call_soon_threadsafe(subscription._put, change)
                except RuntimeError:  # the subscriber's loop has already closed
                    self._remove(subscription)
        except Exception:  # a notification must never fail the commit that caused it
            log.exception("could not publish a change notification")


def touched(session) -> None:
    """Remember what one flush changed (called from the Session's ``after_flush``)."""
    seen = session.info.setdefault("touched", [])
    for obj in (*session.new, *session.dirty, *session.deleted):
        if isinstance(obj, ApiTokenRow) and obj in session.dirty and _only_last_used(obj):
            continue  # every authenticated request stamps last_used; that is not a change anyone watches
        seen.append(obj)


def _only_last_used(row) -> bool:
    changed = {attr.key for attr in inspect(row).attrs if attr.history.has_changes()}
    return changed <= {"last_used"}


def _record_target(bucket: dict[str, set[str | int] | None], area: str, value: str | int | None) -> None:
    if value is None:
        return
    current = bucket.get(area)
    if area in bucket and current is None:
        return  # already overflowed
    if current is None:
        current = set()
        bucket[area] = current
    current.add(value)
    if len(current) > MAX_TARGETS_PER_AREA:
        bucket[area] = None


def _sort_targets(values: Iterable[str | int]) -> list[str | int]:
    return sorted(values, key=lambda item: (isinstance(item, str), item))


def collect(session) -> list[tuple[int | None, str | None, frozenset[str], frozenset, tuple]]:
    """Group the remembered rows by Workspace as ``(workspace_id, workspace_name, areas, requirements, targets)``; None
    is System-wide. Notification rows make one extra System-wide entry in the ``notifications`` area, whose requirements
    say what a credential needs to read the sources that changed."""
    groups: dict[int | None, set[str]] = {}
    target_groups: dict[int | None, dict[str, set[str | int] | None]] = {}
    requirements: set = set()

    def workspace_of(workspace_id: int | None):
        return None if workspace_id is None else session.get(WorkspaceRow, workspace_id)

    def add_target(ws_id: int | None, area: str, value: str | int | None) -> None:
        _record_target(target_groups.setdefault(ws_id, {}), area, value)

    conv_targets: dict[int, tuple[str, int | None, int | None]] = {}

    def target_of_conversation(conversation: ConversationRow) -> tuple[str, int | None, int | None]:
        cached = conv_targets.get(conversation.id)
        if cached is not None:
            return cached
        if conversation.kind == "chat":
            number = session.scalar(select(ChatRow.number).where(ChatRow.conversation_id == conversation.id))
            resolved = ("chats", number, None)
        else:
            row = session.execute(
                select(JobRow.number, JobRow.task_id).where(JobRow.conversation_id == conversation.id)
            ).first()
            if row is None:
                resolved = ("jobs", None, None)
            else:
                task_num = None
                if row.task_id is not None:
                    task = session.get(TaskRow, row.task_id)
                    if task is not None:
                        task_num = task.number
                resolved = ("jobs", row.number, task_num)
        conv_targets[conversation.id] = resolved
        return resolved

    for obj in session.info.pop("touched", []):
        kind = type(obj)
        if kind is NotificationRow:
            found = notifications.resolve(session, obj)
            if found is not None:
                requirements.add(found[1])
            continue
        if kind is WorkspaceRow:
            groups.setdefault(obj.id, set()).add("workspaces")
            add_target(obj.id, "workspaces", obj.name)
        elif kind in _WORKSPACE_ROWS:
            groups.setdefault(obj.workspace_id, set()).update(_WORKSPACE_ROWS[kind])
            if kind is TaskRow:
                add_target(obj.workspace_id, "tasks", obj.number)
            elif kind is ChatRow:
                add_target(obj.workspace_id, "chats", obj.number)
            elif kind is QueueRow:
                add_target(obj.workspace_id, "queues", obj.number)
            elif kind is WorkflowRow:
                add_target(obj.workspace_id, "workflows", obj.name)
            elif kind is JobRow:
                add_target(obj.workspace_id, "jobs", obj.number)
                if obj.task_id is not None:
                    task = session.get(TaskRow, obj.task_id)
                    if task is not None:
                        add_target(obj.workspace_id, "tasks", task.number)
        elif kind in _MESSAGE_ROWS:
            conversation = session.get(ConversationRow, obj.conversation_id)
            if conversation is not None:  # none: its Chat or Job was deleted, and that was noticed on its own
                areas = _MESSAGE_AREAS[conversation.kind]
                # a message only changes what a Chat or Job screen shows; a request also changes the Task's state
                groups.setdefault(conversation.workspace_id, set()).update(
                    areas if kind is AgentRequestRow else areas[:1]
                )
                primary_area, primary_num, task_num = target_of_conversation(conversation)
                add_target(conversation.workspace_id, primary_area, primary_num)
                if kind is AgentRequestRow and task_num is not None:
                    add_target(conversation.workspace_id, "tasks", task_num)
        elif kind in _SYSTEM_ROWS:
            area = _SYSTEM_ROWS[kind]
            groups.setdefault(None, set()).add(area)
            if kind is AgentToolRow:
                add_target(None, "definitions", obj.name)
            elif kind is KnowledgeRow:
                add_target(None, "knowledge", obj.id)
            elif kind is ApiTokenRow:
                add_target(None, "tokens", obj.name)
            elif kind is ClientPreferenceRow:
                add_target(None, "client_preferences", obj.namespace)
        # anything else (a running process, say) is nothing a screen shows
    result: list[tuple[int | None, str | None, frozenset[str], frozenset[Any], tuple[Any, ...]]] = []
    for workspace_id, group_areas in groups.items():
        workspace = workspace_of(workspace_id)
        if workspace_id is not None and workspace is None:
            continue  # the Workspace itself was deleted; there is no screen left to refresh
        raw_targets = target_groups.get(workspace_id, {})
        frozen_targets = tuple(
            (area, None if vals is None else tuple(_sort_targets(vals)))
            for area, vals in sorted(raw_targets.items())
            if area in group_areas
        )
        result.append(
            (
                workspace_id,
                None if workspace is None else workspace.name,
                frozenset(group_areas),
                frozenset(),
                frozen_targets,
            )
        )
    if requirements:
        result.append((None, None, frozenset({"notifications"}), frozenset(requirements), ()))
    return result


def _may_see_system_area(principal, area: str) -> bool:
    if area in {"tokens", "audit"}:
        return principal.has_role("admin")
    return True


def visible(principal, change: Change) -> Change | None:
    """The part of ``change`` that ``principal`` may see, or None."""
    if "notifications" in change.areas:
        if not any(notifications.allowed(principal, requirement) for requirement in change.requirements):
            return None
        return Change(change.revision, None, None, frozenset({"notifications"}))
    if change.workspace_id is None:
        areas = frozenset(a for a in change.areas if _may_see_system_area(principal, a))
        if not areas:
            return None
        targets = tuple((area, vals) for area, vals in change.targets if area in areas)
        return Change(change.revision, None, None, areas, targets=targets)
    return change if principal.sees(change.workspace_id) else None


def _event(name: str, data: str, event_id: int | None = None) -> str:
    return f"event: {name}\n" + (f"id: {event_id}\n" if event_id is not None else "") + f"data: {data}\n\n"


async def stream(
    subscription: Subscription,
    principal,
    *,
    revision: int,
    still_valid: Callable[[], bool],
    is_disconnected: Callable[[], object],
    keep_alive: float = KEEP_ALIVE_SECONDS,
    window: float = COALESCE_SECONDS,
):
    """The body of ``GET /api/v1/events``: ``hello``, then coalesced ``change`` events and keep-alive comments."""
    try:
        yield _event("hello", json.dumps({"revision": revision}))
        while True:
            if subscription.closed or await _await_bool(is_disconnected) or not still_valid():
                return
            try:
                first = await asyncio.wait_for(subscription.queue.get(), timeout=keep_alive)
            except TimeoutError:
                yield ": keep-alive\n\n"
                continue
            if first is None:
                return
            batch = [first]
            deadline = asyncio.get_running_loop().time() + window
            while (left := deadline - asyncio.get_running_loop().time()) > 0:
                try:
                    more = await asyncio.wait_for(subscription.queue.get(), timeout=left)
                except TimeoutError:
                    break
                if more is None:
                    return
                batch.append(more)
            if subscription.closed:
                return
            if subscription.overflowed:  # events were dropped: tell the client to read everything again
                subscription.overflowed = False
                yield _event("hello", json.dumps({"revision": batch[-1].revision}))
                continue
            merged: dict[int | None, tuple[str | None, set[str], int, dict[str, set[str | int] | None]]] = {}
            for change in batch:
                part = visible(principal, change)
                if part is not None:
                    name, areas, latest, targets = merged.get(part.workspace_id, (part.workspace, set(), 0, {}))
                    for area, vals in part.targets:
                        if vals is None:
                            targets[area] = None
                        elif area not in targets or targets[area] is not None:
                            bucket = targets.setdefault(area, set())
                            if bucket is None:
                                continue
                            bucket.update(vals)
                            if len(bucket) > MAX_TARGETS_PER_AREA:
                                targets[area] = None
                    merged[part.workspace_id] = (name, areas | part.areas, max(latest, part.revision), targets)
            for _workspace_id, (name, areas, latest, targets) in sorted(merged.items(), key=lambda item: item[1][2]):
                data: dict = {"revision": latest, "workspace": name, "areas": sorted(areas)}
                clean_targets = {
                    area: _sort_targets(vals) for area, vals in sorted(targets.items()) if vals is not None and vals
                }
                if clean_targets:
                    data["targets"] = clean_targets
                yield _event("change", json.dumps(data), latest)
    finally:
        subscription.close()


async def _await_bool(value: Callable[[], object]) -> bool:
    result = value()
    if asyncio.iscoroutine(result):
        result = await result
    return bool(result)
