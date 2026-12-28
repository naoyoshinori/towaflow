"""The routes of an Agent's own MCP server (`towaflow mcp`): Tasks and Knowledge in the active turn.

They accept only a Turn credential (src/towaflow/execution/turn_credentials.py), not an API token, a session or the
start-up token, and they are not part of the published API: the middleware lets them through and each route checks its
own credential. Actual authorization and service dispatch are shared with container-mode stdio MCP relay via
``TurnMcpDispatcher`` (``src/towaflow/orchestration/turn_mcp.py``).
"""

from __future__ import annotations

from typing import Annotated
from urllib.parse import urlencode

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from ..execution.turn_credentials import SessionGrant
from ..orchestration.agent_turns import AgentTurns, TurnRecorder
from ..orchestration.turn_mcp import (
    TurnKnowledgeCreate,
    TurnKnowledgeUpdate,
    TurnMcpDispatcher,
    TurnTaskCreate,
    TurnTaskUpdate,
)
from ..services.knowledge import KnowledgeService
from ..services.tasks import TaskService
from .policy import API_PREFIX

TURN_PREFIX = f"{API_PREFIX}/agent-turn"

__all__ = [
    "TURN_PREFIX",
    "TurnKnowledgeCreate",
    "TurnKnowledgeUpdate",
    "TurnTaskCreate",
    "TurnTaskUpdate",
    "register_turn_routes",
]


def register_turn_routes(
    app: FastAPI,
    *,
    turns: AgentTurns | None,
    tasks: TaskService | None = None,
    knowledge: KnowledgeService | None = None,
    dispatcher: TurnMcpDispatcher | None = None,
) -> None:
    if turns is None:
        return

    mcp = dispatcher or TurnMcpDispatcher(tasks=tasks, knowledge=knowledge)

    def grant_of(request: Request) -> TurnRecorder | None:
        header = request.headers.get("authorization") or ""
        if not header.startswith("Bearer "):
            return None
        grant = turns.credentials.find(header[7:])
        if isinstance(grant, SessionGrant):
            grant = grant.current()
        return grant if isinstance(grant, TurnRecorder) else None

    def respond(request: Request, method: str, path: str, body=None):
        status, payload = mcp.dispatch(grant_of(request), method, path, body)
        if status == 200:
            return payload
        return JSONResponse(status_code=status, content=payload)

    if tasks is not None:

        def task_list(
            request: Request,
            status: Annotated[list[str] | None, Query()] = None,
            q: str | None = None,
            chat_only: bool = False,
            limit: int = Query(default=20, ge=1, le=100),
        ):
            params: list[tuple[str, str]] = [("status", s) for s in status or []]
            if q is not None:
                params.append(("q", q))
            if chat_only:
                params.append(("chat_only", "true"))
            params.append(("limit", str(limit)))
            return respond(request, "GET", "/tasks?" + urlencode(params))

        def task_get(task_number: int, request: Request):
            return respond(request, "GET", f"/tasks/{task_number}")

        def task_create(request: Request, body: TurnTaskCreate):
            return respond(request, "POST", "/tasks", body.model_dump())

        def task_update(task_number: int, request: Request, body: TurnTaskUpdate):
            return respond(request, "PATCH", f"/tasks/{task_number}", body.model_dump(exclude_none=True))

        app.add_api_route(f"{TURN_PREFIX}/tasks", task_list, methods=["GET"], include_in_schema=False)
        app.add_api_route(f"{TURN_PREFIX}/tasks", task_create, methods=["POST"], include_in_schema=False)
        app.add_api_route(f"{TURN_PREFIX}/tasks/{{task_number}}", task_get, methods=["GET"], include_in_schema=False)
        app.add_api_route(
            f"{TURN_PREFIX}/tasks/{{task_number}}", task_update, methods=["PATCH"], include_in_schema=False
        )

    if knowledge is not None:

        def knowledge_list(
            request: Request,
            type: Annotated[list[str] | None, Query()] = None,
            q: str | None = None,
            limit: int = Query(default=20, ge=1, le=100),
        ):
            params: list[tuple[str, str]] = [("type", t) for t in type or []]
            if q is not None:
                params.append(("q", q))
            params.append(("limit", str(limit)))
            return respond(request, "GET", "/knowledge?" + urlencode(params))

        def knowledge_get(knowledge_id: int, request: Request):
            return respond(request, "GET", f"/knowledge/{knowledge_id}")

        def knowledge_create(request: Request, body: TurnKnowledgeCreate):
            return respond(request, "POST", "/knowledge", body.model_dump())

        def knowledge_update(knowledge_id: int, request: Request, body: TurnKnowledgeUpdate):
            return respond(request, "PATCH", f"/knowledge/{knowledge_id}", body.model_dump(exclude_none=True))

        app.add_api_route(f"{TURN_PREFIX}/knowledge", knowledge_list, methods=["GET"], include_in_schema=False)
        app.add_api_route(f"{TURN_PREFIX}/knowledge", knowledge_create, methods=["POST"], include_in_schema=False)
        app.add_api_route(
            f"{TURN_PREFIX}/knowledge/{{knowledge_id}}", knowledge_get, methods=["GET"], include_in_schema=False
        )
        app.add_api_route(
            f"{TURN_PREFIX}/knowledge/{{knowledge_id}}", knowledge_update, methods=["PATCH"], include_in_schema=False
        )
