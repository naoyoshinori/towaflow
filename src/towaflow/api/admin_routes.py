"""Audit log, notification and API token routes with typed responses and unified envelopes."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import FastAPI, Query, Request, Response

from ..services.audit import AuditService
from ..services.notifications import (
    NotificationConflict,
    NotificationForbidden,
    NotificationNotFound,
    NotificationService,
)
from ..infra.paging import slice_page
from ..services.tokens import TokenService
from .authentication import actor
from .errors import error_response
from .pagination import PagedResponse, PageNumber, PageSize, SortOrder, paged
from .params import PositiveNumber
from .schemas import (
    AuditEntryResponse,
    NotificationListResponse,
    TokenCreate,
    TokenCreatedResponse,
    TokenResponse,
)


def register_admin_routes(
    app: FastAPI,
    *,
    tokens: TokenService | None,
    audit: AuditService | None,
    notification_store: NotificationService | None,
) -> None:
    if audit is not None:

        @app.get(
            "/api/v1/audit",
            response_model=PagedResponse[AuditEntryResponse],
            operation_id="listAuditEntries",
        )
        def list_audit(
            kind: str | None = None,
            who: str | None = None,
            client: str | None = None,
            from_: Annotated[str | None, Query(alias="from")] = None,
            to: str | None = None,
            q: str | None = None,
            sort: Literal["id", "created_at", "kind", "who", "client"] = "id",
            order: SortOrder | None = None,
            page: int = PageNumber,
            page_size: int = PageSize,
        ):
            result = audit.list(
                kind=kind,
                who=who,
                client=client,
                since=from_,
                until=to,
                q=q,
                sort=sort,
                order=order,
                page=page,
                page_size=page_size,
            )
            return paged(result, page, page_size, [asdict(item) for item in result.items])

        @app.get(
            "/api/v1/audit/{entry_id}",
            response_model=AuditEntryResponse,
            operation_id="getAuditEntry",
        )
        def get_audit_entry(entry_id: PositiveNumber):
            entry = audit.get(entry_id)
            if entry is None:
                return error_response(404, "not_found", f"Audit entry {entry_id} not found")
            return asdict(entry)

    if notification_store is not None:

        @app.get(
            "/api/v1/notifications",
            response_model=NotificationListResponse,
            response_model_exclude_none=True,
            operation_id="listNotifications",
        )
        def list_notifications(request: Request):
            items, count = notification_store.list(request.state.principal)
            return {"items": items, "active_count": count}

        @app.post(
            "/api/v1/notifications/{notification_id}/dismiss",
            status_code=204,
            operation_id="dismissNotification",
        )
        def dismiss_notification(notification_id: PositiveNumber, request: Request):
            try:
                notification_store.dismiss(request.state.principal, notification_id)
            except NotificationNotFound as exc:
                return error_response(404, "not_found", str(exc))
            except NotificationForbidden as exc:
                return error_response(403, "forbidden", str(exc))
            except NotificationConflict as exc:
                return error_response(409, "conflict", str(exc))
            return Response(status_code=204)

    if tokens is not None:

        @app.get(
            "/api/v1/tokens",
            response_model=PagedResponse[TokenResponse],
            operation_id="listTokens",
        )
        def list_tokens(
            request: Request,
            status: Annotated[list[Literal["active", "revoked", "expired"]] | None, Query()] = None,
            q: str | None = None,
            sort: Literal["name", "status", "expires_at", "last_used", "created_at"] = "name",
            order: SortOrder | None = None,
            page: int = PageNumber,
            page_size: int = PageSize,
        ):
            shown = tokens.search(request.state.principal, status=status, q=q, sort=sort, order=order)
            result = slice_page(shown, page, page_size)
            return paged(result, page, page_size, [asdict(item) for item in result.items])

        @app.post(
            "/api/v1/tokens",
            status_code=201,
            response_model=TokenCreatedResponse,
            operation_id="createToken",
        )
        def create_token(body: TokenCreate, request: Request):
            created = tokens.create(**body.model_dump(), who=actor(request), client="web-api")
            return {"token": asdict(created.token), "secret": created.secret}

        @app.post(
            "/api/v1/tokens/{name}/revoke",
            response_model=TokenResponse,
            operation_id="revokeToken",
        )
        def revoke_token(name: str, request: Request):
            return asdict(tokens.revoke(name, who=actor(request), client="web-api"))

        @app.delete(
            "/api/v1/tokens/{name}",
            status_code=204,
            operation_id="deleteToken",
        )
        def delete_token(name: str, request: Request):
            tokens.delete(name, who=actor(request), client="web-api")
            return Response(status_code=204)
