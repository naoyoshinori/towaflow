"""Common routes: who am I, status, capabilities, the change event stream and the web session exchange."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from fastapi import FastAPI, Request, Response
from fastapi.responses import StreamingResponse

import logging

from .._version import __version__
from ..infra.logs import event as log_event
from ..infra import access, auth
from ..services.chats import MESSAGE_KINDS
from ..services.client_preferences import MAX_VALUE_BYTES
from ..services.agent_tools import AGENT_TYPES
from ..services.workflows import WORKFLOW_TYPES
from ..services.jobs import JOB_STATES
from ..services.knowledge import KNOWLEDGE_TYPES
from ..services.notifications import SEVERITY as NOTIFICATION_SEVERITY
from ..orchestration.notifier import ChangeNotifier, TooManyStreams
from ..orchestration.notifier import stream as change_stream
from ..infra.paging import MAX_PAGE_SIZE
from ..infra.text_limits import (
    MAX_ACP_PROMPT_BYTES,
    MAX_COMMAND_PROMPT_BYTES,
    MAX_COMMAND_PROMPT_CHARS,
    MAX_TEXT_CHARS,
    MAX_UPLOAD_FILE_BYTES,
)
from ..infra.permission_policy import PERMISSION_RULE_KINDS
from ..services.sessions import COOKIE, COOKIE_PATH, Sessions
from ..services.system_settings import (
    DEFAULT_BACKGROUND_WAIT_TIMEOUT_SEC,
    DEFAULT_MAX_CONCURRENT_RUNS,
    SystemSettingsService,
)
from ..services.tasks import TASK_STATUSES
from ..services.tokens import TokenService
from ..services.workspaces import EXECUTION_MODES, WorkspaceService
from .authentication import Authenticator
from .errors import error_response
from .middleware import MAX_REQUEST_BYTES
from .schemas import (
    CapabilitiesResponse,
    EventTicketCreate,
    EventTicketResponse,
    LogoutResponse,
    MeResponse,
    SessionResponse,
    StatusResponse,
)
from .sse_tickets import SSE_TICKET_TTL_SECONDS, SseTicketStore


def register_common_routes(
    app: FastAPI,
    *,
    service: WorkspaceService,
    tokens: TokenService | None,
    notifier: ChangeNotifier | None,
    launch_token: str,
    sessions: Sessions,
    authenticator: Authenticator,
    sse_tickets: SseTicketStore | None = None,
    ui_enabled: bool = True,
    system_settings: SystemSettingsService | None = None,
    schema_version: int,
    docker_compose_available: Callable[[], bool] | bool = False,
) -> None:
    @app.get("/api/v1/me", response_model=MeResponse, operation_id="getCurrentPrincipal")
    def me(request: Request):
        principal = request.state.principal
        if principal.everywhere:
            workspaces = [access.EVERYWHERE]
        else:
            workspaces = sorted(item.name for item in service.list(archive="all") if item.id in principal.workspace_ids)
        return {"name": principal.name, "role": principal.role, "workspaces": workspaces}

    @app.get("/api/v1/status", response_model=StatusResponse, operation_id="getStatus")
    def status():
        return {"status": "ok", "schema_version": schema_version, "api_version": "v1"}

    @app.get("/api/v1/capabilities", response_model=CapabilitiesResponse, operation_id="getCapabilities")
    def capabilities():
        runtime = (
            system_settings.get_runtime()
            if system_settings is not None
            else {
                "max_concurrent_runs": DEFAULT_MAX_CONCURRENT_RUNS,
                "background_wait_timeout_sec": DEFAULT_BACKGROUND_WAIT_TIMEOUT_SEC,
            }
        )
        has_docker = bool(
            docker_compose_available() if callable(docker_compose_available) else docker_compose_available
        )
        return {
            "server_version": __version__,
            "api_version": "v1",
            "schema_version": schema_version,
            "features": {
                "ui_enabled": ui_enabled,
                "etag": True,
                "idempotency_key": True,
                "sse_tickets": sse_tickets is not None,
                "docker_compose_available": has_docker,
            },
            "limits": {
                "max_request_bytes": MAX_REQUEST_BYTES,
                "max_upload_file_bytes": MAX_UPLOAD_FILE_BYTES,
                "max_text_chars": MAX_TEXT_CHARS,
                "max_acp_prompt_bytes": MAX_ACP_PROMPT_BYTES,
                "max_command_prompt_bytes": MAX_COMMAND_PROMPT_BYTES,
                "max_command_prompt_chars": MAX_COMMAND_PROMPT_CHARS,
                "max_page_size": MAX_PAGE_SIZE,
                "max_concurrent_runs": runtime["max_concurrent_runs"],
                "background_wait_timeout_sec": runtime["background_wait_timeout_sec"],
                "max_client_preference_bytes": MAX_VALUE_BYTES,
                "sse_ticket_ttl_seconds": sse_tickets.ttl_seconds
                if sse_tickets is not None
                else SSE_TICKET_TTL_SECONDS,
            },
            "enums": {
                "agent_types": list(AGENT_TYPES),
                "workflow_types": list(WORKFLOW_TYPES),
                "execution_modes": list(EXECUTION_MODES),
                "task_statuses": list(TASK_STATUSES),
                "job_states": list(JOB_STATES),
                "queue_states": ["running", "stopped"],
                "chat_runtime_states": ["idle", "running", "waiting_input"],
                "agent_runtime_phases": ["working", "waiting_background"],
                "knowledge_types": list(KNOWLEDGE_TYPES),
                "permission_rule_kinds": list(PERMISSION_RULE_KINDS),
                "message_kinds": list(MESSAGE_KINDS),
                "notification_kinds": list(NOTIFICATION_SEVERITY),
            },
        }

    @app.get("/api/v1/events", operation_id="streamEvents")
    async def events(request: Request):
        """A Server-Sent Events stream of change notifications (docs/design/web-api.md)."""
        if notifier is None:
            return error_response(404, "not_found", "change notifications are not enabled")
        try:
            subscription = notifier.subscribe(asyncio.get_running_loop())
        except TooManyStreams as exc:
            log_event(
                "api",
                "SSE stream rejected",
                level=logging.WARNING,
                path="/api/v1/events",
                status=429,
                actor=request.state.principal.name,
                reason=str(exc),
            )
            return error_response(429, "too_many_requests", str(exc))
        body = change_stream(
            subscription,
            request.state.principal,
            revision=notifier.revision,
            still_valid=lambda: authenticator.still_valid(request),
            is_disconnected=request.is_disconnected,
        )
        return StreamingResponse(
            body, media_type="text/event-stream", headers={"cache-control": "no-store", "x-accel-buffering": "no"}
        )

    if sse_tickets is not None:

        @app.post("/api/v1/events/ticket", response_model=EventTicketResponse, operation_id="createEventTicket")
        def create_event_ticket(request: Request, body: EventTicketCreate | None = None):
            stream_name = body.stream if body is not None else "events"
            kind, source = authenticator.credential_identity(request)
            ticket, expires_at = sse_tickets.issue(kind=kind, source=source, stream=stream_name)
            return {"ticket": ticket, "expires_at": expires_at}

    @app.post("/api/v1/auth/session", response_model=SessionResponse, operation_id="createAuthSession")
    def start_session(request: Request, response: Response):
        authorization = request.headers.get("authorization")
        if auth.token_matches(authorization, launch_token):
            source, name = None, "daemon"
        else:
            source = None
            if authorization is not None and authorization.startswith("Bearer ") and tokens is not None:
                source = tokens.session_source(authorization[7:])
            if source is None:
                return error_response(401, "unauthorized", "authentication required")
            name = f"token:{source}"
        session_id = sessions.create(source)
        response.set_cookie(
            COOKIE,
            session_id,
            path=COOKIE_PATH,
            httponly=True,
            samesite="strict",
            secure=getattr(request.state, "scheme", request.url.scheme) == "https",
        )
        return {"name": name}

    @app.post("/api/v1/auth/logout", response_model=LogoutResponse, operation_id="logoutAuthSession")
    def end_session(request: Request, response: Response):
        session_id = request.cookies.get(COOKIE)
        if session_id is not None:
            sessions.end(session_id)
        response.delete_cookie(
            COOKIE,
            path=COOKIE_PATH,
            httponly=True,
            samesite="strict",
            secure=getattr(request.state, "scheme", request.url.scheme) == "https",
        )
        return {"result": "ok"}
