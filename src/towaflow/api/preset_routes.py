"""Agent Preset routes: CRUD and drag-and-drop ordering."""

from __future__ import annotations

from dataclasses import asdict

from fastapi import FastAPI, Request, Response

from ..services.presets import PresetError, PresetService
from .authentication import actor
from .concurrency import if_match_header, parse_if_match, set_etag
from .pagination import ListResponse
from .params import PositiveNumber
from .schemas import PresetCreate, PresetOrderUpdate, PresetResponse, PresetUpdate


def register_preset_routes(app: FastAPI, *, presets: PresetService | None) -> None:
    if presets is None:
        return

    @app.get(
        "/api/v1/agent-presets",
        response_model=ListResponse[PresetResponse],
        operation_id="listPresets",
    )
    def list_presets():
        return {"items": [asdict(item) for item in presets.list()]}

    @app.post(
        "/api/v1/agent-presets",
        status_code=201,
        response_model=PresetResponse,
        operation_id="createPreset",
    )
    def create_preset(body: PresetCreate, request: Request, response: Response):
        created = presets.create(**body.model_dump(), who=actor(request), client="web-api")
        set_etag(response, created.version)
        return asdict(created)

    @app.put(
        "/api/v1/agent-presets/order",
        response_model=ListResponse[PresetResponse],
        operation_id="reorderPresets",
    )
    def reorder_presets(body: PresetOrderUpdate, request: Request):
        ordered = presets.reorder(body.ids, who=actor(request), client="web-api")
        return {"items": [asdict(item) for item in ordered]}

    @app.get(
        "/api/v1/agent-presets/{preset_id}",
        response_model=PresetResponse,
        operation_id="getPreset",
    )
    def get_preset(preset_id: PositiveNumber, response: Response):
        item = presets.get(preset_id)
        set_etag(response, item.version)
        return asdict(item)

    @app.patch(
        "/api/v1/agent-presets/{preset_id}",
        response_model=PresetResponse,
        operation_id="updatePreset",
    )
    def update_preset(preset_id: PositiveNumber, body: PresetUpdate, request: Request, response: Response):
        changes = body.model_dump(exclude_unset=True)
        if not changes:
            raise PresetError("at least one field is required")
        updated = presets.update(
            preset_id,
            **changes,
            expected_version=parse_if_match(if_match_header(request)),
            who=actor(request),
            client="web-api",
        )
        set_etag(response, updated.version)
        return asdict(updated)

    @app.delete(
        "/api/v1/agent-presets/{preset_id}",
        status_code=204,
        operation_id="deletePreset",
    )
    def delete_preset(preset_id: PositiveNumber, request: Request):
        presets.delete(
            preset_id,
            expected_version=parse_if_match(if_match_header(request)),
            who=actor(request),
            client="web-api",
        )
        return Response(status_code=204)
