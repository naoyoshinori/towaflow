"""HTTP-independent dispatcher for ``/api/v1/agent-turn/*`` MCP tool calls.

Shared by host-mode HTTP turn routes (``towaflow.api.turn_routes``) and container-mode stdio MCP reverse RPC
(``DockerComposeAcpClient`` via an injected callback port from the composition root).
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ..infra.validation import ValidationFailed
from ..infra.versioning import VersionConflict
from ..services.knowledge import KnowledgeError, KnowledgeNotFound, KnowledgeService
from ..services.tasks import TaskError, TaskNotFound, TaskService
from .agent_turns import TurnRecorder

MAX_TURN_MCP_BYTES = 256 * 1024

_TASK_ITEM_RE = re.compile(r"^/tasks/(\d+)$")
_KNOWLEDGE_ITEM_RE = re.compile(r"^/knowledge/(\d+)$")


class TurnTaskCreate(BaseModel):
    """A Task the Agent proposes in this Workspace (a Chat's turn links it to that Chat)."""

    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1)
    content: str = ""
    status: str = "todo"


class TurnTaskUpdate(BaseModel):
    """Partial update of an existing Task with optimistic concurrency."""

    model_config = ConfigDict(extra="forbid")
    expected_version: int
    title: str | None = None
    content: str | None = None
    status: str | None = None


class TurnKnowledgeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["task", "instruction", "preset", "note"]
    title: str = Field(min_length=1)
    content: str


class TurnKnowledgeUpdate(BaseModel):
    """Partial update of an existing Knowledge item with optimistic concurrency."""

    model_config = ConfigDict(extra="forbid")
    expected_version: int
    type: Literal["task", "instruction", "preset", "note"] | None = None
    title: str | None = None
    content: str | None = None


def _err(status: int, code: str, message: str, details: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    body: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        body["details"] = details
    return status, {"error": body}


def _parse_limit(query: dict[str, list[str]]) -> int:
    raw_limit = (query.get("limit") or ["20"])[0]
    try:
        limit = int(raw_limit)
    except ValueError as exc:
        raise ValueError("limit must be an integer between 1 and 100") from exc
    if not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    return limit


def _task_snapshot(task: Any) -> dict[str, Any]:
    return {
        "number": task.number,
        "status": task.status,
        "title": task.title,
        "content": task.content,
        "version": task.version,
        "chat_number": task.chat_number,
        "updated_at": task.updated_at,
    }


def _knowledge_snapshot(item: Any) -> dict[str, Any]:
    return {
        "id": item.id,
        "type": item.type,
        "title": item.title,
        "content": item.content,
        "version": item.version,
        "updated_at": item.updated_at,
    }


class TurnMcpDispatcher:
    """Authorizes and dispatches ``/api/v1/agent-turn/*`` operations against a bound ``TurnRecorder``."""

    def __init__(
        self,
        *,
        tasks: TaskService | None = None,
        knowledge: KnowledgeService | None = None,
    ) -> None:
        self.tasks = tasks
        self.knowledge = knowledge

    def dispatch(
        self,
        recorder: TurnRecorder | None,
        method: str,
        path: str,
        body: Any = None,
    ) -> tuple[int, Any]:
        if recorder is None:
            return _err(401, "unauthorized", "the Turn credential is not valid (the turn may have ended)")
        if not isinstance(method, str) or not isinstance(path, str) or not path.startswith("/"):
            return _err(400, "invalid_request", "invalid MCP request method or path")
        if body is not None:
            try:
                if len(json.dumps(body, ensure_ascii=False).encode("utf-8")) > MAX_TURN_MCP_BYTES:
                    return _err(413, "payload_too_large", "request body exceeds 256 KiB limit")
            except (TypeError, ValueError):
                return _err(400, "invalid_request", "request body must be JSON-serializable")

        verb = method.upper()
        parts = urlsplit(path)
        subpath = parts.path
        query = parse_qs(parts.query)

        try:
            status, payload = self._route(recorder, verb, subpath, query, body)
        except (TaskNotFound, KnowledgeNotFound) as exc:
            return _err(404, "not_found", str(exc))
        except ValidationFailed as exc:
            return _err(
                409 if exc.conflict else 400,
                "conflict" if exc.conflict else "invalid_request",
                str(exc),
                details={"fields": [{"field": item.name, "message": item.message} for item in exc.errors]},
            )
        except (TaskError, KnowledgeError, ValueError) as exc:
            return _err(400, "invalid_request", str(exc))

        if payload is not None:
            encoded_len = len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            if encoded_len > MAX_TURN_MCP_BYTES:
                return _err(500, "response_too_large", "MCP response exceeds 256 KiB limit")
        return status, payload

    def _route(
        self,
        recorder: TurnRecorder,
        verb: str,
        subpath: str,
        query: dict[str, list[str]],
        body: Any,
    ) -> tuple[int, Any]:
        if subpath == "/tasks":
            if self.tasks is None:
                return _err(404, "not_found", "Task service is not enabled")
            if verb == "GET":
                statuses = query.get("status") or None
                q_vals = query.get("q")
                q = q_vals[0] if q_vals else None
                chat_only_raw = (query.get("chat_only") or ["false"])[0].lower()
                chat_only = chat_only_raw in {"1", "true", "yes"}
                limit = _parse_limit(query)
                chat_number = recorder.channel.key[2] if (chat_only and recorder.kind == "chat") else None
                if chat_only and chat_number is None:
                    return 200, {"items": [], "total": 0}
                page = self.tasks.list(
                    recorder.workspace_name,
                    status=statuses,
                    chat_number=chat_number,
                    archive="active",
                    q=q,
                    page=1,
                    page_size=limit,
                )
                return 200, {
                    "items": [
                        {
                            "number": t.number,
                            "status": t.status,
                            "title": t.title,
                            "version": t.version,
                            "chat_number": t.chat_number,
                            "updated_at": t.updated_at,
                        }
                        for t in page.items
                    ],
                    "total": page.total,
                }
            if verb == "POST":
                try:
                    parsed_task = TurnTaskCreate.model_validate(body if isinstance(body, dict) else {})
                except ValidationError as exc:
                    return _err(400, "invalid_request", str(exc))
                chat_number = recorder.channel.key[2] if recorder.kind == "chat" else None
                task = self.tasks.create(
                    recorder.workspace_name,
                    title=parsed_task.title,
                    content=parsed_task.content,
                    status=parsed_task.status,
                    chat_number=chat_number,
                    who="agent",
                    client="agent-turn",
                )
                recorder.channel.publish("agent.task.created", {"task_number": task.number, "title": task.title})
                return 200, {
                    "number": task.number,
                    "title": task.title,
                    "status": task.status,
                    "version": task.version,
                    "chat_number": task.chat_number,
                }
            return _err(405, "method_not_allowed", f"method {verb} not allowed for /tasks")

        task_match = _TASK_ITEM_RE.match(subpath)
        if task_match is not None:
            if self.tasks is None:
                return _err(404, "not_found", "Task service is not enabled")
            task_number = int(task_match.group(1))
            if verb == "GET":
                task = self.tasks.get(recorder.workspace_name, task_number)
                return 200, _task_snapshot(task)
            if verb == "PATCH":
                try:
                    parsed_update = TurnTaskUpdate.model_validate(body if isinstance(body, dict) else {})
                except ValidationError as exc:
                    return _err(400, "invalid_request", str(exc))
                kwargs: dict[str, Any] = {}
                if parsed_update.title is not None:
                    kwargs["title"] = parsed_update.title
                if parsed_update.content is not None:
                    kwargs["content"] = parsed_update.content
                if parsed_update.status is not None:
                    kwargs["status"] = parsed_update.status
                if not kwargs:
                    return _err(400, "invalid_request", "provide at least one of title, content, or status to update")
                try:
                    updated = self.tasks.update(
                        recorder.workspace_name,
                        task_number,
                        expected_version=(parsed_update.expected_version,),
                        who="agent",
                        client="agent-turn",
                        **kwargs,
                    )
                except VersionConflict as exc:
                    current = self.tasks.get(recorder.workspace_name, task_number)
                    return _err(409, "conflict", str(exc), details={"current": _task_snapshot(current)})
                recorder.channel.publish("agent.task.updated", {"task_number": updated.number, "title": updated.title})
                return 200, {
                    "number": updated.number,
                    "title": updated.title,
                    "status": updated.status,
                    "version": updated.version,
                    "chat_number": updated.chat_number,
                    "updated_at": updated.updated_at,
                }
            return _err(405, "method_not_allowed", f"method {verb} not allowed for {subpath}")

        if subpath == "/knowledge":
            if self.knowledge is None:
                return _err(404, "not_found", "Knowledge service is not enabled")
            if verb == "GET":
                types = query.get("type") or None
                q_vals = query.get("q")
                q = q_vals[0] if q_vals else None
                limit = _parse_limit(query)
                items = [
                    {
                        "id": i.id,
                        "type": i.type,
                        "title": i.title,
                        "excerpt": i.excerpt,
                        "version": i.version,
                        "updated_at": i.updated_at,
                    }
                    for i in self.knowledge.list(type=types, q=q, archive="active", limit=limit)
                ]
                return 200, items
            if verb == "POST":
                try:
                    parsed_k = TurnKnowledgeCreate.model_validate(body if isinstance(body, dict) else {})
                except ValidationError as exc:
                    return _err(400, "invalid_request", str(exc))
                item = self.knowledge.create(
                    type=parsed_k.type,
                    title=parsed_k.title,
                    content=parsed_k.content,
                    who="agent",
                    client="agent-turn",
                )
                recorder.channel.publish(
                    "agent.knowledge.created", {"knowledge_id": item.id, "type": item.type, "title": item.title}
                )
                return 200, {"id": item.id, "type": item.type, "title": item.title, "version": item.version}
            return _err(405, "method_not_allowed", f"method {verb} not allowed for /knowledge")

        match = _KNOWLEDGE_ITEM_RE.match(subpath)
        if match is not None:
            if self.knowledge is None:
                return _err(404, "not_found", "Knowledge service is not enabled")
            knowledge_id = int(match.group(1))
            if verb == "GET":
                item = self.knowledge.get(knowledge_id)
                return 200, _knowledge_snapshot(item)
            if verb == "PATCH":
                try:
                    parsed_k_update = TurnKnowledgeUpdate.model_validate(body if isinstance(body, dict) else {})
                except ValidationError as exc:
                    return _err(400, "invalid_request", str(exc))
                kwargs = {}
                if parsed_k_update.type is not None:
                    kwargs["type"] = parsed_k_update.type
                if parsed_k_update.title is not None:
                    kwargs["title"] = parsed_k_update.title
                if parsed_k_update.content is not None:
                    kwargs["content"] = parsed_k_update.content
                if not kwargs:
                    return _err(400, "invalid_request", "provide at least one of type, title, or content to update")
                try:
                    updated_k = self.knowledge.update(
                        knowledge_id,
                        expected_version=(parsed_k_update.expected_version,),
                        who="agent",
                        client="agent-turn",
                        **kwargs,
                    )
                except VersionConflict as exc:
                    current_k = self.knowledge.get(knowledge_id)
                    return _err(409, "conflict", str(exc), details={"current": _knowledge_snapshot(current_k)})
                recorder.channel.publish(
                    "agent.knowledge.updated",
                    {"knowledge_id": updated_k.id, "type": updated_k.type, "title": updated_k.title},
                )
                return 200, {
                    "id": updated_k.id,
                    "type": updated_k.type,
                    "title": updated_k.title,
                    "version": updated_k.version,
                    "updated_at": updated_k.updated_at,
                }
            return _err(405, "method_not_allowed", f"method {verb} not allowed for {subpath}")

        return _err(404, "not_found", f"unknown turn MCP path: {subpath}")
