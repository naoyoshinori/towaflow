"""Task and Chat routes with unified envelopes, explicit Chat runtime state, and ETag concurrency."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import FastAPI, Query, Request, Response

from ..orchestration.chat_runtime import ChatAgentRuntime, ChatAgentUnavailable, ChatBusy
from ..services.chats import Chat, ChatError, ChatMessage, ChatService
from ..services.tasks import Task, TaskError, TaskService
from .authentication import actor
from .concurrency import if_match_header, parse_if_match, set_etag
from .errors import error_response
from .pagination import (
    CursorLimit,
    CursorResponse,
    PagedResponse,
    PageNumber,
    PageSize,
    SortOrder,
    StreamLimit,
    StreamResponse,
    cursor_envelope,
    decode_cursor,
    encode_cursor,
    paged,
    stream_envelope,
)
from .params import PositiveNumber, QueryFlag, TaskStatus, WorkspaceName
from .schemas import (
    ChatCreate,
    ChatMessageCreate,
    ChatResponse,
    ChatTaskCreate,
    ChatUpdate,
    MessageItem,
    MessageKind,
    MessageRole,
    TaskCreate,
    TaskResponse,
    TaskSummaryResponse,
    TaskUpdate,
)

_IDLE_RUNTIME = {"state": "idle", "phase": None, "active_turn_id": None, "open_request_count": 0}


def _task_view(item: Task) -> dict:
    return {
        "workspace_name": item.workspace_name,
        "chat_number": item.chat_number,
        "number": item.number,
        "title": item.title,
        "content": item.content,
        "status": item.status,
        "archived": item.archived,
        "version": item.version,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "pinned_at": item.pinned_at,
        "latest_job": item.latest_job,
    }


def _chat_view(item: Chat, runtime: dict) -> dict:
    return {
        "workspace_name": item.workspace_name,
        "number": item.number,
        "title": item.title,
        "agent_tool": item.agent_tool,
        "agent_config_name": item.agent_config_name,
        "agent_session_id": item.agent_session_id,
        "archived": item.archived,
        "version": item.version,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "pinned_at": item.pinned_at,
        "runtime": runtime,
    }


def _message_view(item: ChatMessage) -> dict:
    return {
        "id": item.id,
        "turn_id": item.turn_id,
        "role": item.role,
        "kind": item.kind,
        "content": item.content,
        "payload": item.payload,
        "created_at": item.created_at,
    }


def register_task_chat_routes(
    app: FastAPI,
    *,
    tasks: TaskService | None,
    chats: ChatService | None,
    chat_agent: ChatAgentRuntime | None,
) -> None:
    if chats is not None:

        def runtime_for(item: Chat) -> dict:
            if chat_agent is None:
                return dict(_IDLE_RUNTIME)
            return chat_agent.runtime_state(item.workspace_name, item.number, chat_id=item.id)

        @app.get(
            "/api/v1/workspaces/{workspace_name}/chats",
            response_model=CursorResponse[ChatResponse],
            operation_id="listChats",
        )
        def list_chats(
            workspace_name: WorkspaceName,
            archive: Literal["active", "archived", "all"] = "active",
            q: str | None = None,
            limit: int = CursorLimit,
            pinned: QueryFlag | None = None,
            cursor: str | None = None,
        ):
            before_updated_at, before_number = decode_cursor(cursor) if cursor is not None else (None, None)
            items, has_more = chats.list(
                workspace_name,
                archive=archive,
                q=q,
                limit=limit,
                pinned=pinned,
                before_updated_at=before_updated_at,
                before_number=before_number,
                with_more=True,
            )
            states = chat_agent.runtime_states(workspace_name, items) if chat_agent is not None else {}
            shaped = [_chat_view(item, states.get(item.id, dict(_IDLE_RUNTIME))) for item in items]
            next_cursor = (
                encode_cursor(items[-1].updated_at, items[-1].number)
                if pinned is False and has_more and items
                else None
            )
            return cursor_envelope(shaped, has_more=has_more, next_cursor=next_cursor)

        @app.post(
            "/api/v1/workspaces/{workspace_name}/chats",
            status_code=201,
            response_model=ChatResponse,
            operation_id="createChat",
        )
        def create_chat(workspace_name: WorkspaceName, body: ChatCreate, request: Request, response: Response):
            values = body.model_dump(exclude_unset=True)
            created = chats.create(workspace_name, **values, who=actor(request), client="web-api")
            set_etag(response, created.version)
            return _chat_view(created, runtime_for(created))

        @app.get(
            "/api/v1/workspaces/{workspace_name}/chats/{chat_number}",
            response_model=ChatResponse,
            operation_id="getChat",
        )
        def get_chat(workspace_name: WorkspaceName, chat_number: PositiveNumber, response: Response):
            chat = chats.get(workspace_name, chat_number)
            set_etag(response, chat.version)
            return _chat_view(chat, runtime_for(chat))

        @app.patch(
            "/api/v1/workspaces/{workspace_name}/chats/{chat_number}",
            response_model=ChatResponse,
            operation_id="updateChat",
        )
        def update_chat(
            workspace_name: WorkspaceName,
            chat_number: PositiveNumber,
            body: ChatUpdate,
            request: Request,
            response: Response,
        ):
            payload = body.model_dump(exclude_unset=True)
            if not payload:
                raise ChatError("at least one field is required")
            updated = chats.update(
                workspace_name,
                chat_number,
                **payload,
                expected_version=parse_if_match(if_match_header(request)),
                who=actor(request),
                client="web-api",
            )
            if chat_agent is not None and (payload.get("archived") is True or "agent_tool_name" in payload):
                chat_agent.close_session(updated.id, workspace_name, chat_number)
            set_etag(response, updated.version)
            return _chat_view(updated, runtime_for(updated))

        @app.delete(
            "/api/v1/workspaces/{workspace_name}/chats/{chat_number}",
            status_code=204,
            operation_id="deleteChat",
        )
        def delete_chat(workspace_name: WorkspaceName, chat_number: PositiveNumber, request: Request):
            existing = chats.get(workspace_name, chat_number)
            chats.delete(
                workspace_name,
                chat_number,
                expected_version=parse_if_match(if_match_header(request)),
                who=actor(request),
                client="web-api",
            )
            if chat_agent is not None:
                chat_agent.close_session(existing.id, workspace_name, chat_number)
            return Response(status_code=204)

        @app.post(
            "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/cancel",
            status_code=202,
            response_model=ChatResponse,
            operation_id="cancelChat",
        )
        def cancel_chat(workspace_name: WorkspaceName, chat_number: PositiveNumber, request: Request):
            _ = request
            chat = chats.get(workspace_name, chat_number)
            if chat_agent is not None:
                chat_agent.cancel(workspace_name, chat_number, chat_id=chat.id)
            return _chat_view(chat, runtime_for(chat))

        @app.get(
            "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/messages",
            response_model=StreamResponse[MessageItem],
            operation_id="listChatMessages",
        )
        def list_chat_messages(
            workspace_name: WorkspaceName,
            chat_number: PositiveNumber,
            after_id: int | None = Query(default=None, ge=0),
            before_id: int | None = Query(default=None, ge=1),
            tail: bool = Query(default=False),
            limit: int = StreamLimit,
            role: Annotated[list[MessageRole] | None, Query()] = None,
            kind: Annotated[list[MessageKind] | None, Query()] = None,
        ):
            items, has_more = chats.messages(
                workspace_name,
                chat_number,
                after_id=after_id,
                before_id=before_id,
                tail=tail,
                limit=limit,
                role=role,
                kind=kind,
                with_more=True,
            )
            next_after_id = items[-1].id if items else after_id
            return stream_envelope(
                [_message_view(item) for item in items], has_more=has_more, next_after_id=next_after_id
            )

        @app.post(
            "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/messages",
            status_code=202,
            response_model=MessageItem,
            operation_id="createChatMessage",
        )
        def create_chat_message(
            workspace_name: WorkspaceName, chat_number: PositiveNumber, body: ChatMessageCreate, request: Request
        ):
            instructions_data = list(body.instructions) if body.instructions else None
            chats.validate_message_input(role=body.role, text=body.content, instructions=instructions_data)
            if chat_agent is None or body.role != "user":
                message = chats.add_message(
                    workspace_name,
                    chat_number,
                    role=body.role,
                    text=body.content,
                    instructions=instructions_data,
                    who=actor(request),
                    client="web-api",
                )
                return _message_view(message)

            chats.get(workspace_name, chat_number)  # 404 before the Agent is resolved
            try:
                plan = chat_agent.check(workspace_name, chat_number, body.content, instructions=instructions_data)
            except ChatBusy as exc:
                return error_response(409, "conflict", str(exc))
            except ChatAgentUnavailable as exc:
                return error_response(503, "service_unavailable", str(exc))
            try:
                message = chats.add_message(
                    workspace_name,
                    chat_number,
                    role=body.role,
                    text=body.content,
                    instructions=instructions_data,
                    turn_id=plan["turn_id"],
                    who=actor(request),
                    client="web-api",
                )
            except BaseException:
                chat_agent.release(plan)
                raise
            chat_agent.start(plan)
            return _message_view(message)

        @app.post(
            "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/tasks",
            status_code=201,
            response_model=TaskResponse,
            operation_id="createTaskFromChat",
        )
        def create_chat_task(
            workspace_name: WorkspaceName,
            chat_number: PositiveNumber,
            body: ChatTaskCreate,
            request: Request,
            response: Response,
        ):
            created = chats.create_task(
                workspace_name, chat_number, **body.model_dump(), who=actor(request), client="web-api"
            )
            set_etag(response, created.version)
            return _task_view(created)

    if tasks is not None:

        @app.get(
            "/api/v1/workspaces/{workspace_name}/tasks",
            response_model=PagedResponse[TaskSummaryResponse],
            operation_id="listTasks",
        )
        def list_tasks(
            workspace_name: WorkspaceName,
            status: Annotated[list[TaskStatus] | None, Query()] = None,
            chat_number: int | None = Query(default=None, ge=1),
            archive: Literal["active", "archived", "all"] = "active",
            pinned: QueryFlag | None = None,
            q: str | None = None,
            sort: Literal["default", "number", "title", "status", "updated_at", "created_at"] = "default",
            order: SortOrder | None = None,
            page: int = PageNumber,
            page_size: int = PageSize,
        ):
            result = tasks.list(
                workspace_name,
                status=status,
                chat_number=chat_number,
                archive=archive,
                pinned=pinned,
                q=q,
                sort=sort,
                order=order,
                page=page,
                page_size=page_size,
            )
            return paged(result, page, page_size, [_task_view(item) for item in result.items])

        @app.post(
            "/api/v1/workspaces/{workspace_name}/tasks",
            status_code=201,
            response_model=TaskResponse,
            operation_id="createTask",
        )
        def create_task(workspace_name: WorkspaceName, body: TaskCreate, request: Request, response: Response):
            created = tasks.create(workspace_name, **body.model_dump(), who=actor(request), client="web-api")
            set_etag(response, created.version)
            return _task_view(created)

        @app.get(
            "/api/v1/workspaces/{workspace_name}/tasks/{task_number}",
            response_model=TaskResponse,
            operation_id="getTask",
        )
        def get_task(workspace_name: WorkspaceName, task_number: PositiveNumber, response: Response):
            item = tasks.get(workspace_name, task_number)
            set_etag(response, item.version)
            return _task_view(item)

        @app.patch(
            "/api/v1/workspaces/{workspace_name}/tasks/{task_number}",
            response_model=TaskResponse,
            operation_id="updateTask",
        )
        def update_task(
            workspace_name: WorkspaceName,
            task_number: PositiveNumber,
            body: TaskUpdate,
            request: Request,
            response: Response,
        ):
            payload = body.model_dump(exclude_unset=True)
            if not payload:
                raise TaskError("at least one field is required")
            updated = tasks.update(
                workspace_name,
                task_number,
                **payload,
                expected_version=parse_if_match(if_match_header(request)),
                who=actor(request),
                client="web-api",
            )
            set_etag(response, updated.version)
            return _task_view(updated)

        @app.delete(
            "/api/v1/workspaces/{workspace_name}/tasks/{task_number}",
            status_code=204,
            operation_id="deleteTask",
        )
        def delete_task(workspace_name: WorkspaceName, task_number: PositiveNumber, request: Request):
            tasks.delete(
                workspace_name,
                task_number,
                expected_version=parse_if_match(if_match_header(request)),
                who=actor(request),
                client="web-api",
            )
            return Response(status_code=204)
