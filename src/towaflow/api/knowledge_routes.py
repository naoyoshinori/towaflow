"""Knowledge library routes with opaque cursor pagination and ETag concurrency."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import FastAPI, Query, Request, Response

from ..services.knowledge import KnowledgeError, KnowledgeService
from .authentication import actor
from .concurrency import if_match_header, parse_if_match, set_etag
from .pagination import (
    CursorLimit,
    CursorResponse,
    ListResponse,
    cursor_envelope,
    decode_knowledge_cursor,
    encode_knowledge_cursor,
)
from .params import PositiveNumber, QueryFlag
from .schemas import (
    KnowledgeCreate,
    KnowledgePinOrderUpdate,
    KnowledgeResponse,
    KnowledgeSummaryResponse,
    KnowledgeType,
    KnowledgeUpdate,
)


def register_knowledge_routes(app: FastAPI, *, knowledge: KnowledgeService | None) -> None:
    if knowledge is None:
        return

    @app.get(
        "/api/v1/knowledge",
        response_model=CursorResponse[KnowledgeSummaryResponse],
        operation_id="listKnowledge",
    )
    def list_knowledge(
        type: Annotated[list[KnowledgeType] | None, Query()] = None,
        q: str | None = None,
        archive: Literal["active", "archived", "all"] = "active",
        pinned: QueryFlag | None = None,
        favorite: QueryFlag | None = None,
        limit: int = CursorLimit,
        cursor: str | None = None,
    ):
        before_pinned: bool | None = None
        before_pin_order: int | None = None
        before_pinned_at: str | None = None
        before_updated_at: str | None = None
        before_id: int | None = None
        if cursor is not None:
            before_pinned, before_pin_order, before_pinned_at, before_updated_at, before_id = decode_knowledge_cursor(
                cursor
            )
        items, has_more = knowledge.list(
            type=type,
            q=q,
            archive=archive,
            pinned=pinned,
            favorite=favorite,
            limit=limit,
            before_updated_at=before_updated_at,
            before_id=before_id,
            before_pinned=before_pinned,
            before_pin_order=before_pin_order,
            before_pinned_at=before_pinned_at,
            with_more=True,
        )
        tail = items[-1] if items else None
        next_cursor = (
            encode_knowledge_cursor(
                updated_at=tail.updated_at,
                key=tail.id,
                pinned_at=tail.pinned_at,
                pin_order=tail.pin_order,
            )
            if has_more and tail
            else None
        )
        return cursor_envelope([asdict(item) for item in items], has_more=has_more, next_cursor=next_cursor)

    @app.put(
        "/api/v1/knowledge/pin-order",
        response_model=ListResponse[KnowledgeSummaryResponse],
        operation_id="reorderPinnedKnowledge",
    )
    def reorder_pinned_knowledge(body: KnowledgePinOrderUpdate, request: Request):
        ordered = knowledge.reorder_pinned(type=body.type, ids=body.ids, who=actor(request), client="web-api")
        return {"items": [asdict(item) for item in ordered]}

    @app.post(
        "/api/v1/knowledge",
        status_code=201,
        response_model=KnowledgeResponse,
        operation_id="createKnowledge",
    )
    def create_knowledge(body: KnowledgeCreate, request: Request, response: Response):
        created = knowledge.create(**body.model_dump(), who=actor(request), client="web-api")
        set_etag(response, created.version)
        return asdict(created)

    @app.get(
        "/api/v1/knowledge/{knowledge_id}",
        response_model=KnowledgeResponse,
        operation_id="getKnowledge",
    )
    def get_knowledge(knowledge_id: PositiveNumber, response: Response):
        item = knowledge.get(knowledge_id)
        set_etag(response, item.version)
        return asdict(item)

    @app.patch(
        "/api/v1/knowledge/{knowledge_id}",
        response_model=KnowledgeResponse,
        operation_id="updateKnowledge",
    )
    def update_knowledge(knowledge_id: PositiveNumber, body: KnowledgeUpdate, request: Request, response: Response):
        changes = body.model_dump(exclude_unset=True)
        if not changes:
            raise KnowledgeError("at least one field is required")
        updated = knowledge.update(
            knowledge_id,
            **changes,
            expected_version=parse_if_match(if_match_header(request)),
            who=actor(request),
            client="web-api",
        )
        set_etag(response, updated.version)
        return asdict(updated)

    @app.post(
        "/api/v1/knowledge/{knowledge_id}/duplicate",
        status_code=201,
        response_model=KnowledgeResponse,
        operation_id="duplicateKnowledge",
    )
    def duplicate_knowledge(knowledge_id: PositiveNumber, request: Request, response: Response):
        created = knowledge.duplicate(knowledge_id, who=actor(request), client="web-api")
        set_etag(response, created.version)
        return asdict(created)

    @app.delete(
        "/api/v1/knowledge/{knowledge_id}",
        status_code=204,
        operation_id="deleteKnowledge",
    )
    def delete_knowledge(knowledge_id: PositiveNumber, request: Request):
        knowledge.delete(
            knowledge_id,
            expected_version=parse_if_match(if_match_header(request)),
            who=actor(request),
            client="web-api",
        )
        return Response(status_code=204)
