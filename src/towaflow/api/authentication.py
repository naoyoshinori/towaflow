"""Who is calling: the credential of a request, turned into a Principal.

Four credentials are accepted: the start-up (launch) token, an issued API token, a web session cookie, and (exclusively
on SSE endpoints) a short-lived single-use SSE ticket bound to the issuing principal.
"""

from __future__ import annotations

import re

from starlette.requests import Request
from starlette.responses import JSONResponse

from ..infra import auth
from ..services.sessions import COOKIE, Sessions
from ..services.tokens import TokenService
from .errors import error_response
from .sse_tickets import SseTicketStore, TicketRecord

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_AGENT_EVENTS_RE = re.compile(r"^/api/v1/workspaces/[^/]+/(?:chats|jobs)/\d+/agent-events$")


def sse_stream_for(method: str, path: str) -> str | None:
    """Which SSE ticket stream a request accepts, or None when tickets are not accepted on this route."""
    if method.upper() != "GET":
        return None
    if path == "/api/v1/events":
        return "events"
    if _AGENT_EVENTS_RE.fullmatch(path):
        return "agent_events"
    return None


class Authenticator:
    def __init__(
        self,
        *,
        launch_token: str,
        tokens: TokenService | None,
        sessions: Sessions,
        sse_tickets: SseTicketStore | None = None,
    ) -> None:
        self.launch_token = launch_token
        self.tokens = tokens
        self.sessions = sessions
        self.sse_tickets = sse_tickets

    def authenticate(self, request: Request) -> auth.Principal | JSONResponse:
        """The Principal of the request, or the error answer when there is none (401) or a cookie request is not allowed
        to change state (403)."""
        authorization = request.headers.get("authorization")
        principal = None
        if auth.token_matches(authorization, self.launch_token):
            principal = auth.everything("daemon")
        elif authorization is not None and authorization.startswith("Bearer ") and self.tokens is not None:
            principal = self.tokens.authenticate_principal(authorization[7:])
        elif authorization is None:
            session_id = request.cookies.get(COOKIE)
            session = self.sessions.get(session_id) if session_id else None
            if session is not None:
                if request.method not in SAFE_METHODS and request.headers.get("origin") is None:
                    return error_response(403, "forbidden", "a request that changes state must include Origin")
                if session.source is None:
                    principal = auth.everything("daemon")
                elif self.tokens is not None:
                    # a session holds no permissions: they are the source token's, as they are now
                    principal = self.tokens.session_principal(session.source)
                    if principal is None and session_id is not None:
                        self.sessions.end(session_id)  # its token was revoked or has expired
            else:
                stream = sse_stream_for(request.method, request.url.path)
                ticket = request.query_params.get("ticket")
                if stream is not None and ticket and self.sse_tickets is not None:
                    record = self.sse_tickets.consume(ticket, stream=stream)
                    if record is not None:
                        principal = self._principal_for_ticket(record)
                        if principal is not None:
                            request.state.sse_ticket_record = record
        if principal is None:
            return error_response(401, "unauthorized", "authentication required")
        return principal

    def credential_identity(self, request: Request) -> tuple[str, str | None]:
        """Identify the credential that authenticated ``request``, for binding a short-lived SSE ticket."""
        authorization = request.headers.get("authorization")
        if auth.token_matches(authorization, self.launch_token):
            return "daemon", None
        if authorization is not None and authorization.startswith("Bearer "):
            name = request.state.principal.name.removeprefix("token:")
            return "token", name
        session_id = request.cookies.get(COOKIE)
        if session_id:
            return "session", session_id
        return "daemon", None

    def _principal_for_ticket(self, record: TicketRecord) -> auth.Principal | None:
        if record.kind == "daemon":
            return auth.everything("daemon")
        if record.kind == "token":
            if self.tokens is None or not record.source:
                return None
            return self.tokens.session_principal(record.source)
        if record.kind == "session":
            if not record.source:
                return None
            session = self.sessions.get(record.source)
            if session is None:
                return None
            if session.source is None:
                return auth.everything("daemon")
            if self.tokens is None:
                return None
            return self.tokens.session_principal(session.source)
        return None

    def still_valid(self, request: Request) -> bool:
        """Whether the credential of a request that opened an event stream is still good. Read-only: an open stream
        must not keep a token or a session awake."""
        record = getattr(request.state, "sse_ticket_record", None)
        if isinstance(record, TicketRecord):
            if record.kind == "daemon":
                return True
            if record.kind == "token":
                return (
                    record.source is not None
                    and bool(record.source)
                    and self.tokens is not None
                    and self.tokens.name_is_valid(record.source)
                )
            if record.kind == "session":
                if not record.source:
                    return False
                is_alive, source = self.sessions.peek(record.source)
                if not is_alive:
                    return False
                return source is None or (self.tokens is not None and self.tokens.name_is_valid(source))
            return False
        authorization = request.headers.get("authorization")
        if auth.token_matches(authorization, self.launch_token):
            return True
        if authorization is not None:
            return (
                authorization.startswith("Bearer ")
                and self.tokens is not None
                and self.tokens.is_valid(authorization[7:])
            )
        session_id = request.cookies.get(COOKIE)
        if session_id is None:
            return False
        is_alive, source = self.sessions.peek(session_id)
        if not is_alive:
            return False
        return source is None or (self.tokens is not None and self.tokens.name_is_valid(source))


def actor(request: Request) -> str:
    """Who to record as the author of a change made through this request."""
    return request.state.principal.name
