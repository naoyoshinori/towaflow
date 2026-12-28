"""Pure ASGI middleware for every HTTP request: security headers, error envelope, size limit,
credential, permission, Workspace scope, and Idempotency-Key handling."""

from __future__ import annotations

from collections.abc import Awaitable
from ..infra.safe_io import parse_ascii_uint

import json
import logging
import re
from collections.abc import Callable

from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from ..infra import access, auth
from ..infra.logs import event as log_event
from ..infra.request_policy import RequestPolicy
from ..infra.text_limits import MAX_UPLOAD_FILE_BYTES
from .authentication import SAFE_METHODS, Authenticator
from ..services.idempotency import IdempotencyConflict, IdempotencyService
from .concurrency import (
    IdempotencyError,
    etag_for,
    hash_request_body,
    supports_idempotency,
    validate_idempotency_key,
)
from .errors import error_response
from .params import IDENTIFIER_PATTERN
from .policy import API_PREFIX, required, workspace_name_in_path
from .turn_routes import TURN_PREFIX

MAX_REQUEST_BYTES = 256 * 1024
MAX_UPLOAD_REQUEST_BYTES = MAX_UPLOAD_FILE_BYTES + 1024 * 1024  # 50 MiB file + 1 MiB multipart framing headroom
_WORKSPACE_FILE_UPLOAD_RE = re.compile(r"^/api/v1/workspaces/[^/]+/files$")
SESSION_EXCHANGE_PATH = f"{API_PREFIX}/auth/session"  # public: the route checks its own credential
_CORS_ALLOW_METHODS = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
_CORS_ALLOW_HEADERS = "Authorization, Content-Type, If-Match, Idempotency-Key"
_CORS_EXPOSE_HEADERS = "ETag, Idempotency-Replayed"
_CORS_MAX_AGE = "600"

_LOG = logging.getLogger("towaflow.api")

# Scripts and styles come from this origin only; Markdown images may come from this origin or any https origin
# (the browser sends no Referer with them: the Referrer-Policy and each image's referrerpolicy).
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https:; "
        "object-src 'none'; base-uri 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def _release_now(idempotency: IdempotencyService, scope: tuple[str, str, str, str]) -> None:
    try:
        idempotency.release(*scope)
    except Exception:  # the request's own failure is what the caller must see
        _LOG.exception("could not release an Idempotency-Key: %s %s", scope[1], scope[2])


async def _release(idempotency: IdempotencyService, scope: tuple[str, str, str, str]) -> None:
    await run_in_threadpool(_release_now, idempotency, scope)


def _apply_headers(message: Message, *, cors_origin: str | None) -> None:
    if message["type"] != "http.response.start":
        return
    headers = MutableHeaders(scope=message)
    for name, value in SECURITY_HEADERS.items():
        headers.setdefault(name, value)
    if cors_origin:
        headers["Access-Control-Allow-Origin"] = cors_origin
        headers["Vary"] = "Origin"
        headers["Access-Control-Expose-Headers"] = _CORS_EXPOSE_HEADERS


async def _read_bounded_body(receive: Receive, limit: int) -> bytes | None:
    """Read the full HTTP request body up to *limit* bytes, returning None if it exceeds *limit*."""
    chunks = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            break
        if message["type"] != "http.request":
            continue
        chunk = message.get("body", b"")
        if chunk:
            chunks.extend(chunk)
            if len(chunks) > limit:
                return None
        if not message.get("more_body", False):
            break
    return bytes(chunks)


def _replay_receive(body: bytes, original: Receive) -> Receive:
    """Return an ASGI receive callable that yields *body* once and then delegates to *original*."""
    sent = False

    async def _receive() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await original()

    return _receive


class ApiMiddleware:
    """Single pure-ASGI middleware replacing stacked BaseHTTPMiddleware layers.

    Streams (SSE) pass straight through without buffering or wrapper tasks; only Idempotency-Key
    requests buffer their JSON response body so it can be cached for replay.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        authenticator: Authenticator,
        workspace_id: Callable[[str], int | None],
        policy: RequestPolicy | None = None,
        idempotency: IdempotencyService | None = None,
    ) -> None:
        self.app = app
        self.authenticator = authenticator
        self.workspace_id = workspace_id
        self.policy = policy
        self.idempotency = idempotency

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False
        cors_origin: str | None = None

        async def wrapped_send(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                _apply_headers(message, cors_origin=cors_origin)
            await send(message)

        async def send_response(response: Response, *, allow_cors: bool = True) -> None:
            async def _send(message: Message) -> None:
                nonlocal response_started
                if message["type"] == "http.response.start":
                    response_started = True
                    _apply_headers(message, cors_origin=cors_origin if allow_cors else None)
                await send(message)

            await response(scope, receive, _send)

        request = Request(scope, receive)
        try:
            origin = request.headers.get("origin")
            cors_origin = (
                origin if (self.policy is not None and origin and self.policy.is_allowed_origin(origin)) else None
            )
            if self.policy is not None:
                scheme, refusal = self.policy.check(
                    peer=request.client.host if request.client else None,
                    hosts=request.headers.getlist("host"),
                    origins=request.headers.getlist("origin"),
                    forwarded_proto=request.headers.getlist("x-forwarded-proto"),
                    connection_scheme=request.url.scheme,
                )
                if refusal is not None:
                    await send_response(error_response(refusal.status, refusal.code, refusal.message), allow_cors=False)
                    return
                request.state.scheme = scheme

            path = request.url.path
            method = request.method
            if method == "OPTIONS" and path.startswith(API_PREFIX) and cors_origin is not None:
                await send_response(
                    Response(
                        status_code=204,
                        headers={
                            "Access-Control-Allow-Origin": cors_origin,
                            "Vary": "Origin",
                            "Access-Control-Allow-Methods": _CORS_ALLOW_METHODS,
                            "Access-Control-Allow-Headers": _CORS_ALLOW_HEADERS,
                            "Access-Control-Expose-Headers": _CORS_EXPOSE_HEADERS,
                            "Access-Control-Max-Age": _CORS_MAX_AGE,
                        },
                    ),
                    allow_cors=False,
                )
                return

            is_file_upload = method == "POST" and _WORKSPACE_FILE_UPLOAD_RE.fullmatch(path) is not None
            lengths = request.headers.getlist("content-length")
            if len(lengths) > 1:
                await send_response(
                    error_response(400, "invalid_request", "multiple Content-Length headers are not allowed")
                )
                return
            if lengths:
                parsed_length = parse_ascii_uint(lengths[0].strip())
                if parsed_length is None:
                    await send_response(error_response(400, "invalid_request", "invalid Content-Length header"))
                    return
                if is_file_upload:
                    if parsed_length > MAX_UPLOAD_REQUEST_BYTES:
                        await send_response(error_response(413, "too_large", "uploaded file exceeds 50 MiB"))
                        return
                elif parsed_length > MAX_REQUEST_BYTES:
                    await send_response(error_response(413, "too_large", "request body exceeds 256 KiB"))
                    return

            next_receive = receive
            cached_body: bytes | None = None
            if method not in SAFE_METHODS and not is_file_upload:
                cached_body = await _read_bounded_body(receive, MAX_REQUEST_BYTES)
                if cached_body is None:
                    await send_response(error_response(413, "too_large", "request body exceeds 256 KiB"))
                    return
                next_receive = _replay_receive(cached_body, receive)

            if not path.startswith(API_PREFIX) or path == SESSION_EXCHANGE_PATH or path.startswith(TURN_PREFIX + "/"):
                if not path.startswith(API_PREFIX):
                    cors_origin = None
                await self.app(scope, next_receive, wrapped_send)
                return

            principal = await run_in_threadpool(self.authenticator.authenticate, request)
            if not isinstance(principal, auth.Principal):
                reason = None
                try:
                    raw_body = getattr(principal, "body", None)
                    body = json.loads(bytes(raw_body).decode("utf-8")) if raw_body else {}
                    reason = body.get("error", {}).get("message")
                except (ValueError, AttributeError):
                    reason = None
                log_event(
                    "api",
                    "API request rejected",
                    level=logging.WARNING,
                    method=method,
                    path=path,
                    status=principal.status_code,
                    reason=reason,
                )
                await send_response(principal)  # 401, or 403 for a cookie request without Origin
                return

            # Order: credential (401); a Workspace the credential has no role in, or that does not exist (404, the same
            # answer so existence is not revealed; a malformed name is the route's 400); then the role or grant (403).
            name = workspace_name_in_path(path)
            found = None
            malformed = name is not None and (
                "\n" in name or "\r" in name or re.fullmatch(IDENTIFIER_PATTERN, name) is None
            )
            if name is not None and not malformed:
                found = await run_in_threadpool(self.workspace_id, name)
                if principal.role_in(found) is None:
                    await send_response(error_response(404, "not_found", f"workspace not found: {name}"))
                    return
            need = required(method, path)
            if need is not None and not malformed and not access.permits(principal, need, found):
                log_event(
                    "api",
                    "API request rejected",
                    level=logging.WARNING,
                    method=method,
                    path=path,
                    status=403,
                    actor=principal.name,
                    reason=f"missing permission: {need}",
                )
                await send_response(error_response(403, "forbidden", f"missing permission: {need}"))
                return

            request.state.principal = principal
            request.state.workspace_id = found

            raw_key = request.headers.get("idempotency-key")
            if raw_key is not None and self.idempotency is not None and supports_idempotency(method, path):
                await self._handle_idempotent(
                    scope,
                    next_receive,
                    wrapped_send,
                    send_response,
                    raw_key=raw_key,
                    principal_name=principal.name,
                    method=method,
                    path=path,
                    cached_body=cached_body,
                )
                return

            await self.app(scope, next_receive, wrapped_send)
        except Exception:
            _LOG.exception("unhandled error: %s %s", request.method, request.url.path)
            if not response_started:
                await send_response(error_response(500, "internal_error", "internal error"), allow_cors=False)

    async def _handle_idempotent(
        self,
        scope: Scope,
        receive: Receive,
        wrapped_send: Send,
        send_response: Callable[..., Awaitable[None]],
        *,
        raw_key: str,
        principal_name: str,
        method: str,
        path: str,
        cached_body: bytes | None,
    ) -> None:
        idempotency = self.idempotency
        if idempotency is None:
            raise RuntimeError("idempotency store is not configured")
        try:
            key = validate_idempotency_key(raw_key)
            if cached_body is None:
                raw_body = await _read_bounded_body(receive, MAX_REQUEST_BYTES)
                if raw_body is None:
                    await send_response(error_response(413, "too_large", "request body exceeds 256 KiB"))
                    return
                receive = _replay_receive(raw_body, receive)
            else:
                raw_body = cached_body
            req_hash = hash_request_body(raw_body)
            cached = await run_in_threadpool(idempotency.reserve, principal_name, method, path, key, req_hash)
        except IdempotencyError as exc:
            await send_response(error_response(400, "invalid_request", str(exc)))
            return
        except IdempotencyConflict as exc:
            await send_response(error_response(409, "conflict", str(exc)))
            return

        if cached is not None:
            status_code, cached_response_body = cached
            headers = {"Idempotency-Replayed": "true"}
            try:
                parsed = json.loads(cached_response_body)
                if isinstance(parsed, dict) and isinstance(parsed.get("version"), int):
                    headers["ETag"] = etag_for(parsed["version"])
            except ValueError:
                pass
            await send_response(
                Response(
                    content=cached_response_body.encode("utf-8"),
                    status_code=status_code,
                    media_type="application/json",
                    headers=headers,
                )
            )
            return

        key_scope = (principal_name, method, path, key)
        captured_start: Message | None = None
        captured_chunks: list[bytes] = []

        async def capture_send(message: Message) -> None:
            nonlocal captured_start
            if message["type"] == "http.response.start":
                captured_start = message
            elif message["type"] == "http.response.body":
                chunk = message.get("body", b"")
                if chunk:
                    captured_chunks.append(chunk)

        try:
            await self.app(scope, receive, capture_send)
        except Exception:
            await _release(idempotency, key_scope)
            raise
        except BaseException:  # cancelled: nothing can be awaited any more
            _release_now(idempotency, key_scope)
            raise

        if captured_start is None:
            await _release(idempotency, key_scope)
            return

        status_code = captured_start["status"]
        body_bytes = b"".join(captured_chunks)
        if 200 <= status_code < 300:
            try:
                await run_in_threadpool(
                    idempotency.complete, *key_scope, status_code, body_bytes.decode("utf-8", errors="replace")
                )
            except Exception:  # the operation happened: answer it, and keep the key reserved so it does not run twice
                _LOG.exception("could not store the response for an Idempotency-Key: %s %s", method, path)
        else:
            await _release(idempotency, key_scope)

        await wrapped_send(captured_start)
        await wrapped_send({"type": "http.response.body", "body": body_bytes, "more_body": False})


def install_middleware(
    app: FastAPI,
    *,
    authenticator: Authenticator,
    workspace_id: Callable[[str], int | None],
    policy: RequestPolicy | None = None,
    idempotency: IdempotencyService | None = None,
) -> None:
    """`workspace_id(name)` is the id of a Workspace, or None when there is none (the route answers 404 or 400 itself).

    `policy` holds the network checks (client address, Host, Origin). The Daemon always passes one; only in-process
    tests that call the app directly leave it out."""
    app.add_middleware(
        ApiMiddleware,
        authenticator=authenticator,
        workspace_id=workspace_id,
        policy=policy,
        idempotency=idempotency,
    )
