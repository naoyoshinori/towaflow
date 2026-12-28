"""The one shape of every API failure, and the mapping from exceptions to it (docs/design/web-api.md)."""

from __future__ import annotations

from dataclasses import asdict

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse

from ..services.agent_requests import DeliveryFailed
from ..infra.errors import ConflictError, DomainError, NotFoundError
from ..infra.redaction import redact_text, redact_value
from ..infra.validation import ValidationFailed
from ..infra.versioning import VersionConflict
from ..services.workspace_files import WorkspaceFileTooLarge
from ..services.workspaces import AgentsMdConflict


def error_response(
    status: int,
    code: str,
    message: str,
    fields: list[dict] | None = None,
    details: dict | None = None,
) -> JSONResponse:
    """``fields`` says which request fields a 400 or 409 is about, as ``[{"name", "message"}]``; ``details`` carries
    optional structured context (such as ``{"current": ...}`` on a 412 memory precondition failure)."""
    # Every error answer passes here, so a secret that an exception message happens to quote never leaves the API.
    error: dict = {"code": code, "message": redact_text(message)}
    if fields:
        error["fields"] = [{**field, "message": redact_text(str(field.get("message", "")))} for field in fields]
    if details is not None:
        error["details"] = redact_value(details)
    return JSONResponse({"error": error}, status_code=status)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request, exc):
        codes = {404: "not_found", 405: "method_not_allowed"}
        return error_response(exc.status_code, codes.get(exc.status_code, "invalid_request"), str(exc.detail))

    @app.exception_handler(ValidationFailed)
    async def invalid_input(_request, exc):
        fields = [{"name": item.name, "message": item.message} for item in exc.errors]
        status, code = (409, "conflict") if exc.conflict else (400, "invalid_request")
        return error_response(status, code, str(exc), fields)

    @app.exception_handler(RequestValidationError)
    async def invalid(_request, exc):
        fields = []
        for item in exc.errors():
            where = [str(part) for part in item["loc"][1:]] if item["loc"][:1] == ("body",) else []
            message = str(item["msg"]).removeprefix("Value error, ")
            if where:
                fields.append({"name": ".".join(where), "message": message})
        first = str(exc.errors()[0]["msg"]).removeprefix("Value error, ")
        return error_response(400, "invalid_request", first, fields)

    @app.exception_handler(VersionConflict)
    async def precondition_failed(_request, exc):
        return error_response(412, "precondition_failed", str(exc), details=exc.details)

    @app.exception_handler(AgentsMdConflict)
    async def agents_md_conflict(_request, exc):
        return error_response(
            409,
            "conflict",
            str(exc),
            [{"name": "expected_sha256", "message": str(exc)}],
            details={"current": asdict(exc.current)},
        )

    # One answer per kind of failure: the HTTP status is the category and the code is one of the common error codes.
    def _answer(status, code):
        async def handler(_request, exc):
            return error_response(status, code, str(exc))

        return handler

    for status, code, kind in (
        (413, "too_large", WorkspaceFileTooLarge),
        (400, "invalid_request", DomainError),
        (404, "not_found", NotFoundError),
        (409, "conflict", ConflictError),
        (502, "delivery_failed", DeliveryFailed),
    ):
        app.add_exception_handler(kind, _answer(status, code))
