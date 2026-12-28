"""Workspace and Workspace sub-resource routes (defaults, instructions, permissions)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Any, Literal

from fastapi import FastAPI, Query, Request, Response

from ..infra.paging import slice_page
from ..infra.validation import FieldError, ValidationFailed
from ..orchestration.workspace_container_coordinator import WorkspaceContainerCoordinator
from ..services.workspace_files import WorkspaceFileService
from ..services.workspaces import Workspace, WorkspaceError, WorkspaceService
from .authentication import actor
from .errors import error_response
from .upload_stream import stream_single_file_upload
from .concurrency import PreconditionFailed, if_match_header, parse_if_match, set_etag
from .pagination import PagedResponse, PageNumber, PageSize, SortOrder, paged
from .params import PositiveNumber, WorkspaceName
from .schemas import (
    AgentProbeResponse,
    PermissionRuleResponse,
    WorkspaceAgentProbe,
    WorkspaceAgentsMdResponse,
    WorkspaceAgentsMdUpdate,
    WorkspaceCreate,
    WorkspaceFileListResponse,
    WorkspaceFileResponse,
    WorkspaceResponse,
    WorkspaceUpdate,
)

_UNSET = object()

WorkspaceAgentProbePort = Callable[..., dict[str, Any]]


def _workspace_view(
    item: Workspace,
    *,
    container_state: str | None = None,
    container_active: bool = False,
) -> dict:
    resolved_state = container_state if item.execution_mode == "docker" else None
    if item.execution_mode == "docker" and resolved_state is None:
        resolved_state = "stopped"
    return {
        "name": item.name,
        "display_name": item.display_name,
        "work_directory": item.work_directory,
        "execution_mode": item.execution_mode,
        "container_profile_name": item.container_profile_name,
        "container_state": resolved_state,
        "container_active": bool(container_active) if item.execution_mode == "docker" else False,
        "archived": item.archived,
        "version": item.version,
        "created_at": item.created_at,
        "updated_at": item.updated_at,
        "last_agent_tool": item.last_agent_tool,
        "last_agent_config_name": item.last_agent_config_name,
    }


def _normalized_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned or None
    return str(value)


def register_workspace_routes(
    app: FastAPI,
    *,
    service: WorkspaceService,
    files: WorkspaceFileService | None = None,
    acp_pool=None,
    workspace_agent_probe: WorkspaceAgentProbePort | None = None,
    container_coordinator: WorkspaceContainerCoordinator | None = None,
) -> None:
    file_service = files if files is not None else WorkspaceFileService(service)

    def _single_view(item: Workspace, *, sync: bool = False) -> dict:
        if container_coordinator is None:
            return _workspace_view(item)
        state, active = container_coordinator.workspace_container_info(item.name, item.execution_mode, sync=sync)
        return _workspace_view(item, container_state=state, container_active=active)

    @app.get(
        "/api/v1/workspaces",
        response_model=PagedResponse[WorkspaceResponse],
        operation_id="listWorkspaces",
    )
    def list_workspaces(
        request: Request,
        archive: Literal["active", "archived", "all"] = Query("active"),
        q: str | None = None,
        sort: Literal["name", "display_name", "work_directory", "archived", "created_at"] = "name",
        order: SortOrder | None = None,
        page: int = PageNumber,
        page_size: int = PageSize,
    ):
        principal = request.state.principal
        shown = [item for item in service.search(archive, q=q, sort=sort, order=order) if principal.sees(item.id)]
        result = slice_page(shown, page, page_size)
        if container_coordinator is not None:
            info = container_coordinator.workspace_container_info_batch(
                [(item.name, item.execution_mode) for item in result.items]
            )
            views = [
                _workspace_view(item, container_state=info[item.name][0], container_active=info[item.name][1])
                for item in result.items
            ]
        else:
            views = [_workspace_view(item) for item in result.items]
        return paged(result, page, page_size, views)

    @app.post(
        "/api/v1/workspaces",
        status_code=201,
        response_model=WorkspaceResponse,
        operation_id="createWorkspace",
    )
    def create_workspace(body: WorkspaceCreate, request: Request, response: Response):
        payload = body.model_dump(exclude_unset=True)
        created = service.create(**payload, who=actor(request), client="web-api")
        set_etag(response, created.version)
        return _single_view(created, sync=False)

    @app.get(
        "/api/v1/workspaces/{workspace_name}",
        response_model=WorkspaceResponse,
        operation_id="getWorkspace",
    )
    def get_workspace(workspace_name: WorkspaceName, response: Response):
        ws = service.get(workspace_name)
        set_etag(response, ws.version)
        return _single_view(ws, sync=True)

    @app.patch(
        "/api/v1/workspaces/{workspace_name}",
        response_model=WorkspaceResponse,
        operation_id="updateWorkspace",
    )
    def update_workspace(workspace_name: WorkspaceName, body: WorkspaceUpdate, request: Request, response: Response):
        payload = body.model_dump(exclude_unset=True)
        if not payload:
            raise WorkspaceError("at least one field is required")
        if (
            "execution_mode" in payload or "container_profile_name" in payload
        ) and not request.state.principal.has_role("admin"):
            return error_response(
                403,
                "forbidden",
                "changing workspace execution_mode or container_profile_name requires admin role",
            )
        before = service.get(workspace_name)
        work_dir_changed = "work_directory" in payload and _normalized_optional_str(payload["work_directory"]) != (
            before.work_directory
        )
        mode_changed = "execution_mode" in payload and payload["execution_mode"] != before.execution_mode
        profile_changed = "container_profile_name" in payload and _normalized_optional_str(
            payload["container_profile_name"]
        ) != (before.container_profile_name)
        archiving = payload.get("archived") is True and not before.archived
        affects_container = work_dir_changed or mode_changed or profile_changed or archiving

        who = actor(request)
        expected_version = parse_if_match(if_match_header(request))

        def _do_update() -> Workspace:
            return service.update(
                workspace_name,
                **payload,
                expected_version=expected_version,
                who=who,
                client="web-api",
            )

        if affects_container and container_coordinator is not None:
            action_label = (
                "archive the Workspace"
                if archiving and not (work_dir_changed or mode_changed or profile_changed)
                else "change Workspace execution settings"
            )
            reason = "workspace_archived" if archiving else "workspace_updated"
            updated = container_coordinator.guard_workspace_mutation(
                workspace_name,
                action_label=action_label,
                mutate_fn=_do_update,
                who=who,
                client="web-api",
                reason=reason,
            )
        else:
            updated = _do_update()
            if acp_pool is not None and (
                before.work_directory != updated.work_directory
                or before.execution_mode != updated.execution_mode
                or before.container_profile_name != updated.container_profile_name
            ):
                acp_pool.evict_idle_for_workspace(workspace_name)
        set_etag(response, updated.version)
        return _single_view(updated, sync=False)

    @app.delete(
        "/api/v1/workspaces/{workspace_name}/container",
        status_code=204,
        operation_id="destroyWorkspaceContainer",
    )
    def destroy_workspace_container(workspace_name: WorkspaceName, request: Request):
        service.get(workspace_name)
        if container_coordinator is not None:
            container_coordinator.destroy_workspace_container(
                workspace_name,
                who=actor(request),
                client="web-api",
                reason="manual",
            )
        elif acp_pool is not None:
            acp_pool.evict_idle_for_workspace(workspace_name)
        return Response(status_code=204)

    def _probe_kwargs(body: WorkspaceAgentProbe) -> dict[str, Any]:
        payload = body.model_dump(exclude_unset=True)
        kwargs: dict[str, Any] = {"agent_tool_name": body.agent_tool_name}
        if "work_directory" in payload:
            kwargs["work_directory"] = body.work_directory
        if "execution_mode" in payload:
            kwargs["execution_mode"] = body.execution_mode
        if "container_profile_name" in payload:
            kwargs["container_profile_name"] = body.container_profile_name
        return kwargs

    @app.post(
        "/api/v1/workspaces/probe-agent",
        response_model=AgentProbeResponse,
        operation_id="probeUnsavedWorkspaceAgent",
    )
    def probe_unsaved_workspace_agent_route(body: WorkspaceAgentProbe):
        if workspace_agent_probe is None:
            return {"ok": False, "message": "workspace agent probe is not configured", "result": None}
        return workspace_agent_probe(None, **_probe_kwargs(body))

    @app.post(
        "/api/v1/workspaces/{workspace_name}/probe-agent",
        response_model=AgentProbeResponse,
        operation_id="probeWorkspaceAgent",
    )
    def probe_workspace_agent_route(workspace_name: WorkspaceName, body: WorkspaceAgentProbe):
        if workspace_agent_probe is None:
            return {"ok": False, "message": "workspace agent probe is not configured", "result": None}
        return workspace_agent_probe(workspace_name, **_probe_kwargs(body))

    @app.get(
        "/api/v1/workspaces/{workspace_name}/agents-md",
        response_model=WorkspaceAgentsMdResponse,
        operation_id="getWorkspaceAgentsMd",
    )
    def get_workspace_agents_md(workspace_name: WorkspaceName):
        # A file on disk, not a versioned resource: its `sha256` in the body is the token for `expected_sha256`.
        return asdict(service.get_agents_md(workspace_name))

    def _agents_md_precondition(
        request: Request,
        expected_sha256: str | None,
        force: bool,
        *,
        for_delete: bool = False,
    ) -> tuple[str | None, bool]:
        expected = expected_sha256
        header = if_match_header(request)
        if header is not None:
            raw = header.strip()
            if not raw:
                raise PreconditionFailed("If-Match header must not be empty")
            if raw == "*":
                force = True
            else:
                unquoted = raw[2:].strip() if raw.startswith("W/") else raw
                if len(unquoted) >= 2 and unquoted[0] == '"' and unquoted[-1] == '"':
                    unquoted = unquoted[1:-1]
                if not unquoted:
                    raise PreconditionFailed("If-Match header must not be empty")
                header_expected = (
                    "missing"
                    if (for_delete and unquoted == "missing")
                    else (None if unquoted == "missing" else unquoted)
                )
                if not force and expected is not None and header_expected != expected:
                    raise ValidationFailed(
                        [FieldError("expected_sha256", "expected_sha256 must match the If-Match header")]
                    )
                if expected is None:
                    expected = header_expected
        return expected, force

    @app.put(
        "/api/v1/workspaces/{workspace_name}/agents-md",
        response_model=WorkspaceAgentsMdResponse,
        operation_id="replaceWorkspaceAgentsMd",
    )
    def replace_workspace_agents_md(
        workspace_name: WorkspaceName,
        body: WorkspaceAgentsMdUpdate,
        request: Request,
    ):
        expected, force = _agents_md_precondition(request, body.expected_sha256, body.force)
        updated = service.replace_agents_md(
            workspace_name,
            body.content,
            expected_sha256=expected,
            force=force,
            who=actor(request),
            client="web-api",
        )
        return asdict(updated)

    @app.delete(
        "/api/v1/workspaces/{workspace_name}/agents-md",
        response_model=WorkspaceAgentsMdResponse,
        operation_id="deleteWorkspaceAgentsMd",
    )
    def delete_workspace_agents_md(
        workspace_name: WorkspaceName,
        request: Request,
        expected_sha256: str | None = None,
        force: bool = False,
    ):
        expected, force = _agents_md_precondition(request, expected_sha256, force, for_delete=True)
        deleted = service.delete_agents_md(
            workspace_name,
            expected_sha256=expected,
            force=force,
            who=actor(request),
            client="web-api",
        )
        return asdict(deleted)

    @app.get(
        "/api/v1/workspaces/{workspace_name}/permissions",
        response_model=PagedResponse[PermissionRuleResponse],
        operation_id="listWorkspacePermissions",
    )
    def list_workspace_permissions(
        workspace_name: WorkspaceName,
        q: str | None = None,
        sort: Literal["id", "kind", "label", "created_at", "created_by"] = "id",
        order: SortOrder | None = None,
        page: int = PageNumber,
        page_size: int = PageSize,
    ):
        result = service.search_permission_rules(
            workspace_name,
            q=q,
            sort=sort,
            order=order,
            page=page,
            page_size=page_size,
        )
        return paged(result, page, page_size, [asdict(rule) for rule in result.items])

    @app.delete(
        "/api/v1/workspaces/{workspace_name}/permissions/{rule_id}",
        status_code=204,
        operation_id="deleteWorkspacePermission",
    )
    def delete_workspace_permission(workspace_name: WorkspaceName, rule_id: PositiveNumber, request: Request):
        service.delete_permission_rule(workspace_name, rule_id, who=actor(request), client="web-api")
        return Response(status_code=204)

    @app.get(
        "/api/v1/workspaces/{workspace_name}/files",
        response_model=WorkspaceFileListResponse,
        operation_id="listWorkspaceFiles",
    )
    def list_workspace_files(workspace_name: WorkspaceName):
        return {"items": [asdict(item) for item in file_service.list_files(workspace_name)]}

    @app.post(
        "/api/v1/workspaces/{workspace_name}/files",
        status_code=201,
        response_model=WorkspaceFileResponse,
        operation_id="uploadWorkspaceFile",
        openapi_extra={
            "requestBody": {
                "required": True,
                "content": {
                    "multipart/form-data": {
                        "schema": {
                            "type": "object",
                            "required": ["file"],
                            "properties": {
                                "file": {
                                    "type": "string",
                                    "format": "binary",
                                    "description": (
                                        "Single file to store under {work_directory}/.towaflow/files/ (max 50 MiB)."
                                    ),
                                }
                            },
                        }
                    }
                },
            }
        },
    )
    async def upload_workspace_file(workspace_name: WorkspaceName, request: Request):
        uploaded = await stream_single_file_upload(
            request,
            files=file_service,
            workspace_name=workspace_name,
            who=actor(request),
            client="web-api",
        )
        return asdict(uploaded)
