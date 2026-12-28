"""Global Container Profile catalog routes with ETag concurrency and admin-only mutations."""

from __future__ import annotations

from typing import Literal

from fastapi import FastAPI, Request, Response

from ..orchestration.workspace_container_coordinator import WorkspaceContainerCoordinator
from ..services.container_profiles import ContainerProfile, ContainerProfileError, ContainerProfileService
from .authentication import actor
from .concurrency import if_match_header, parse_if_match, set_etag
from .pagination import PagedResponse, PageNumber, PageSize, SortOrder, paged
from .params import DefinitionIdentifier
from .schemas import (
    ContainerProfileCreate,
    ContainerProfileProbe,
    ContainerProfileProbeResponse,
    ContainerProfileResponse,
    ContainerProfileSummaryResponse,
    ContainerProfileUpdate,
)


def _profile_view(request: Request, item: ContainerProfile) -> dict:
    return item.to_api_dict() if request.state.principal.has_role("admin") else item.to_summary_dict()


def register_container_profile_routes(
    app: FastAPI,
    *,
    container_profiles: ContainerProfileService | None,
    acp_pool=None,
    container_coordinator: WorkspaceContainerCoordinator | None = None,
) -> None:
    if container_profiles is None:
        return

    @app.get(
        "/api/v1/container-profiles",
        response_model=PagedResponse[ContainerProfileResponse | ContainerProfileSummaryResponse],
        operation_id="listContainerProfiles",
    )
    def list_container_profiles(
        request: Request,
        q: str | None = None,
        sort: Literal["display_name", "name", "service", "updated_at", "created_at"] = "display_name",
        order: SortOrder | None = None,
        page: int = PageNumber,
        page_size: int = PageSize,
    ):
        result = container_profiles.page(
            q=q,
            search_yaml=request.state.principal.has_role("admin"),
            sort=sort,
            order=order,
            page=page,
            page_size=page_size,
        )
        return paged(result, page, page_size, [_profile_view(request, item) for item in result.items])

    @app.post(
        "/api/v1/container-profiles/probe",
        response_model=ContainerProfileProbeResponse,
        operation_id="probeContainerProfile",
    )
    def probe_container_profile(body: ContainerProfileProbe):
        return container_profiles.probe(body.compose_yaml, body.service)

    @app.post(
        "/api/v1/container-profiles",
        status_code=201,
        response_model=ContainerProfileResponse,
        operation_id="createContainerProfile",
    )
    def create_container_profile(body: ContainerProfileCreate, request: Request, response: Response):
        created = container_profiles.create(
            name=body.name,
            display_name=body.display_name,
            service=body.service,
            compose_yaml=body.compose_yaml,
            probe_result=body.probe_result,
            who=actor(request),
            client="web-api",
        )
        set_etag(response, created.version)
        return created.to_api_dict()

    @app.get(
        "/api/v1/container-profiles/{profile_name}",
        response_model=ContainerProfileResponse | ContainerProfileSummaryResponse,
        operation_id="getContainerProfile",
    )
    def get_container_profile(profile_name: DefinitionIdentifier, request: Request, response: Response):
        item = container_profiles.get(profile_name)
        set_etag(response, item.version)
        return _profile_view(request, item)

    @app.patch(
        "/api/v1/container-profiles/{profile_name}",
        response_model=ContainerProfileResponse,
        operation_id="updateContainerProfile",
    )
    def update_container_profile(
        profile_name: DefinitionIdentifier,
        body: ContainerProfileUpdate,
        request: Request,
        response: Response,
    ):
        payload = body.model_dump(exclude_unset=True)
        if not payload:
            raise ContainerProfileError("at least one field is required")
        before = container_profiles.get(profile_name)
        service_changed = "service" in payload and payload["service"].strip() != before.service
        yaml_changed = "compose_yaml" in payload and payload["compose_yaml"] != before.compose_yaml
        affects_runtime = service_changed or yaml_changed
        who = actor(request)
        expected_version = parse_if_match(if_match_header(request))

        def _do_update() -> ContainerProfile:
            return container_profiles.update(
                profile_name,
                **payload,
                expected_version=expected_version,
                who=who,
                client="web-api",
            )

        if affects_runtime and container_coordinator is not None:
            updated = container_coordinator.guard_container_profile_mutation(
                profile_name,
                action_label="update this Container Profile",
                mutate_fn=_do_update,
                who=who,
                client="web-api",
                reason="container_profile_updated",
            )
        else:
            updated = _do_update()
            if affects_runtime and acp_pool is not None:
                acp_pool.evict_idle_for_container_profile(profile_name)
        set_etag(response, updated.version)
        return updated.to_api_dict()

    @app.delete(
        "/api/v1/container-profiles/{profile_name}",
        status_code=204,
        operation_id="deleteContainerProfile",
    )
    def delete_container_profile(profile_name: DefinitionIdentifier, request: Request):
        who = actor(request)
        expected_version = parse_if_match(if_match_header(request))

        def _do_delete() -> None:
            container_profiles.delete(
                profile_name,
                expected_version=expected_version,
                who=who,
                client="web-api",
            )

        if container_coordinator is not None:
            container_coordinator.guard_container_profile_mutation(
                profile_name,
                action_label="delete this Container Profile",
                mutate_fn=_do_delete,
                who=who,
                client="web-api",
                reason="container_profile_deleted",
            )
        else:
            _do_delete()
            if acp_pool is not None:
                acp_pool.evict_idle_for_container_profile(profile_name)
        return Response(status_code=204)
