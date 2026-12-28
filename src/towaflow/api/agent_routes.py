"""Agent request and Agent event-stream routes (Chat and Job) with unified ListResponse envelopes."""

from __future__ import annotations

from ..infra.safe_io import parse_ascii_uint

from dataclasses import asdict

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from ..services.agent_requests import AgentRequestService, RequestInvalid
from ..orchestration.agent_turns import AgentTurns
from ..orchestration.turn_channel import stream_events
from ..services.chats import ChatService
from ..services.jobs import JobService
from .authentication import Authenticator, actor
from .pagination import ListResponse
from .params import PositiveNumber, WorkspaceName
from .schemas import AgentRequestReply, AgentRequestResponse


def _reply_payload(body: AgentRequestReply) -> dict:
    given = {key: value for key, value in body.model_dump().items() if value is not None}
    if len(given) != 1:
        raise RequestInvalid("give either decision (a permission) or answers (a question)")
    return given


def register_agent_routes(
    app: FastAPI,
    *,
    chats: ChatService | None,
    turns: AgentTurns | None,
    requests: AgentRequestService | None,
    jobs: JobService | None,
    authenticator: Authenticator,
) -> None:
    _ = (chats, jobs)
    if turns is not None and requests is not None:

        def register_for(owner: str, plural: str, camel: str) -> None:
            base = f"/api/v1/workspaces/{{workspace_name}}/{plural}/{{number}}"

            def key(workspace_name: str, number: int):
                return (owner, workspace_name, number)

            def list_requests(workspace_name: WorkspaceName, number: PositiveNumber):
                return {"items": [asdict(item) for item in requests.list(owner, workspace_name, number)]}

            def reply_request(
                workspace_name: WorkspaceName,
                number: PositiveNumber,
                request_id: PositiveNumber,
                body: AgentRequestReply,
                request: Request,
            ):
                turns.reply(
                    key(workspace_name, number), request_id, _reply_payload(body), who=actor(request), client="web-api"
                )
                current = [item for item in requests.list(owner, workspace_name, number) if item.id == request_id]
                return asdict(current[0])

            async def agent_events(workspace_name: WorkspaceName, number: PositiveNumber, request: Request):
                requests.list(owner, workspace_name, number)  # 404 for a missing Workspace or Chat/Job
                last = request.headers.get("last-event-id")
                body = stream_events(
                    turns.get(key(workspace_name, number)),
                    parse_ascii_uint(last),
                    is_disconnected=request.is_disconnected,
                    still_valid=lambda: authenticator.still_valid(request),
                )
                return StreamingResponse(
                    body,
                    media_type="text/event-stream",
                    headers={"cache-control": "no-store", "x-accel-buffering": "no"},
                )

            list_requests.__name__ = f"list_{owner}_requests"
            reply_request.__name__ = f"reply_{owner}_request"
            agent_events.__name__ = f"{owner}_agent_events"
            app.add_api_route(
                base + "/requests",
                list_requests,
                methods=["GET"],
                response_model=ListResponse[AgentRequestResponse],
                operation_id=f"list{camel}Requests",
            )
            app.add_api_route(
                base + "/requests/{request_id}/reply",
                reply_request,
                methods=["POST"],
                response_model=AgentRequestResponse,
                operation_id=f"reply{camel}Request",
            )
            app.add_api_route(
                base + "/agent-events",
                agent_events,
                methods=["GET"],
                operation_id=f"stream{camel}AgentEvents",
            )

        register_for("chat", "chats", "Chat")
        register_for("job", "jobs", "Job")
