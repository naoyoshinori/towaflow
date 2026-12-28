"""Agent and Workflow definition routes with discriminated config envelopes and ETag concurrency."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import FastAPI, Query, Request, Response

from ..infra.command_contract import CommandContractError, preview_command
from ..services.agent_tools import AgentTool, AgentToolService
from ..services.definition_common import DefinitionError
from ..services.workflows import Workflow, WorkflowService
from ..infra.validation import FieldError, ValidationFailed
from .authentication import actor
from .concurrency import if_match_header, parse_if_match, set_etag
from .pagination import PagedResponse, PageNumber, PageSize, SortOrder, paged
from .params import AgentType, DefinitionIdentifier, WorkflowType, WorkspaceName
from .schemas import (
    AcpAgentToolDefinition,
    AgentProbe,
    AgentProbeResponse,
    AgentToolDefinition,
    AgentToolResponse,
    AgentToolSummaryResponse,
    CommandPreview,
    CommandPreviewResponse,
    WorkflowDefinition,
    WorkflowResponse,
    WorkflowSummaryResponse,
)

_CONFIG_FIELD_MAP = {
    "command": "config.command",
    "options": "config.options",
    "configs": "config.configs",
    "probe_result": "config.probe_result",
    "timeout_sec": "config.timeout_sec",
}


def _remap_validation(exc: ValidationFailed) -> ValidationFailed:
    remapped = [FieldError(_CONFIG_FIELD_MAP.get(item.name, item.name), item.message) for item in exc.errors]
    return ValidationFailed(remapped, conflict=exc.conflict)


def _preview(body: CommandPreview, kinds: tuple[str, ...]) -> dict:
    """The command line the options would start, with example values, or what is wrong with them."""
    if body.kind not in kinds:
        raise DefinitionError(f"kind must be one of: {', '.join(kinds)}")
    try:
        arguments = preview_command(body.command.strip() or "x", body.options, body.kind)
    except CommandContractError as exc:
        return {"ok": False, "message": str(exc), "arguments": None}
    return {"ok": True, "message": None, "arguments": list(arguments)}


def _agent_tool_view(request: Request, item: AgentTool) -> dict:
    return item.to_api_dict() if request.state.principal.has_role("admin") else item.to_summary_dict()


def _may_manage(request: Request) -> bool:
    """Whether the caller has user access in the Workspace: only then are a Workflow's command and options shown."""
    return request.state.principal.can_in(request.state.workspace_id, "user")


def _workflow_view(request: Request, item: Workflow) -> dict:
    return item.to_api_dict() if _may_manage(request) else item.to_summary_dict()


def _agent_tool_kwargs(body: AgentToolDefinition) -> dict:
    if isinstance(body, AcpAgentToolDefinition):
        return {
            "display_name": body.display_name,
            "type": "acp",
            "command": body.config.command,
            "options": body.config.options,
            "configs": (
                [item.model_dump() for item in body.config.configs]
                if "configs" in body.config.model_fields_set
                else None
            ),
            "probe_result": body.config.probe_result,
            "disable_towaflow_mcp": body.config.disable_towaflow_mcp,
        }
    return {
        "display_name": body.display_name,
        "type": "command",
        "command": body.config.command,
        "options": body.config.options,
        "configs": None,
        "probe_result": None,
    }


def _workflow_kwargs(body: WorkflowDefinition) -> dict:
    return {
        "display_name": body.display_name,
        "type": body.type,
        "command": body.config.command,
        "options": body.config.options,
        "timeout_sec": body.config.timeout_sec,
    }


def register_definition_routes(
    app: FastAPI,
    *,
    agent_tools: AgentToolService | None,
    workflows: WorkflowService | None,
    acp_pool=None,
) -> None:
    if agent_tools is not None:

        @app.get(
            "/api/v1/agent-tools",
            response_model=PagedResponse[AgentToolResponse | AgentToolSummaryResponse],
            operation_id="listAgentTools",
        )
        def list_agents(
            request: Request,
            type: Annotated[list[AgentType] | None, Query()] = None,
            q: str | None = None,
            sort: Literal["display_name", "name", "type", "updated_at", "created_at"] = "display_name",
            order: SortOrder | None = None,
            page: int = PageNumber,
            page_size: int = PageSize,
        ):
            result = agent_tools.page(
                type=type,
                q=q,
                search_command=request.state.principal.has_role("admin"),
                sort=sort,
                order=order,
                page=page,
                page_size=page_size,
            )
            return paged(result, page, page_size, [_agent_tool_view(request, item) for item in result.items])

        @app.post(
            "/api/v1/agent-tools/preview",
            response_model=CommandPreviewResponse,
            operation_id="previewAgentToolCommand",
        )
        def preview_agent_command(body: CommandPreview):
            return _preview(body, ("command", "acp"))

        @app.post(
            "/api/v1/agent-tools/probe",
            response_model=AgentProbeResponse,
            operation_id="probeAgentTool",
        )
        def probe_agent(body: AgentProbe):
            return agent_tools.probe(body.command, body.options)

        @app.post(
            "/api/v1/agent-tools",
            status_code=201,
            response_model=AgentToolResponse,
            operation_id="createAgentTool",
        )
        def create_agent(body: AgentToolDefinition, request: Request, response: Response):
            if body.name is None:
                raise DefinitionError("name is required")
            try:
                created = agent_tools.create(
                    name=body.name, **_agent_tool_kwargs(body), who=actor(request), client="web-api"
                )
            except ValidationFailed as exc:
                raise _remap_validation(exc) from exc
            set_etag(response, created.version)
            return created.to_api_dict()

        @app.get(
            "/api/v1/agent-tools/{agent_tool_name}",
            response_model=AgentToolResponse | AgentToolSummaryResponse,
            operation_id="getAgentTool",
        )
        def get_agent(agent_tool_name: DefinitionIdentifier, request: Request, response: Response):
            item = agent_tools.get(agent_tool_name)
            set_etag(response, item.version)
            return _agent_tool_view(request, item)

        @app.patch(
            "/api/v1/agent-tools/{agent_tool_name}",
            response_model=AgentToolResponse,
            operation_id="updateAgentTool",
        )
        def update_agent(
            agent_tool_name: DefinitionIdentifier, body: AgentToolDefinition, request: Request, response: Response
        ):
            if body.name is not None and body.name != agent_tool_name:
                raise DefinitionError("name is immutable")
            try:
                updated = agent_tools.replace(
                    agent_tool_name,
                    **_agent_tool_kwargs(body),
                    expected_version=parse_if_match(if_match_header(request)),
                    who=actor(request),
                    client="web-api",
                )
            except ValidationFailed as exc:
                raise _remap_validation(exc) from exc
            if acp_pool is not None:
                acp_pool.evict_idle_for_agent(agent_tool_name)
            set_etag(response, updated.version)
            return updated.to_api_dict()

        @app.delete(
            "/api/v1/agent-tools/{agent_tool_name}",
            status_code=204,
            operation_id="deleteAgentTool",
        )
        def delete_agent(agent_tool_name: DefinitionIdentifier, request: Request):
            agent_tools.delete(
                agent_tool_name,
                expected_version=parse_if_match(if_match_header(request)),
                who=actor(request),
                client="web-api",
            )
            if acp_pool is not None:
                acp_pool.evict_idle_for_agent(agent_tool_name)
            return Response(status_code=204)

    if workflows is not None:
        base = "/api/v1/workspaces/{workspace_name}/workflows"

        @app.get(
            base,
            response_model=PagedResponse[WorkflowResponse | WorkflowSummaryResponse],
            operation_id="listWorkflows",
        )
        def list_workflows(
            workspace_name: WorkspaceName,
            request: Request,
            type: Annotated[list[WorkflowType] | None, Query()] = None,
            q: str | None = None,
            sort: Literal["display_name", "name", "type", "updated_at", "created_at"] = "display_name",
            order: SortOrder | None = None,
            page: int = PageNumber,
            page_size: int = PageSize,
        ):
            result = workflows.page(
                workspace_name,
                type=type,
                q=q,
                search_command=_may_manage(request),
                sort=sort,
                order=order,
                page=page,
                page_size=page_size,
            )
            return paged(result, page, page_size, [_workflow_view(request, item) for item in result.items])

        @app.post(
            f"{base}/preview",
            response_model=CommandPreviewResponse,
            operation_id="previewWorkflowCommand",
        )
        def preview_workflow_command(workspace_name: WorkspaceName, body: CommandPreview):  # noqa: ARG001 - FastAPI path param
            return _preview(body, ("workflow",))

        @app.post(
            base,
            status_code=201,
            response_model=WorkflowResponse,
            operation_id="createWorkflow",
        )
        def create_workflow(
            workspace_name: WorkspaceName, body: WorkflowDefinition, request: Request, response: Response
        ):
            if body.name is None:
                raise DefinitionError("name is required")
            try:
                created = workflows.create(
                    workspace_name, name=body.name, **_workflow_kwargs(body), who=actor(request), client="web-api"
                )
            except ValidationFailed as exc:
                raise _remap_validation(exc) from exc
            set_etag(response, created.version)
            return created.to_api_dict()

        @app.get(
            f"{base}/{{workflow_name}}",
            response_model=WorkflowResponse | WorkflowSummaryResponse,
            operation_id="getWorkflow",
        )
        def get_workflow(
            workspace_name: WorkspaceName, workflow_name: DefinitionIdentifier, request: Request, response: Response
        ):
            item = workflows.get(workspace_name, workflow_name)
            set_etag(response, item.version)
            return _workflow_view(request, item)

        @app.patch(
            f"{base}/{{workflow_name}}",
            response_model=WorkflowResponse,
            operation_id="updateWorkflow",
        )
        def update_workflow(
            workspace_name: WorkspaceName,
            workflow_name: DefinitionIdentifier,
            body: WorkflowDefinition,
            request: Request,
            response: Response,
        ):
            if body.name is not None and body.name != workflow_name:
                raise DefinitionError("name is immutable")
            try:
                updated = workflows.replace(
                    workspace_name,
                    workflow_name,
                    **_workflow_kwargs(body),
                    expected_version=parse_if_match(if_match_header(request)),
                    who=actor(request),
                    client="web-api",
                )
            except ValidationFailed as exc:
                raise _remap_validation(exc) from exc
            set_etag(response, updated.version)
            return updated.to_api_dict()

        @app.delete(
            f"{base}/{{workflow_name}}",
            status_code=204,
            operation_id="deleteWorkflow",
        )
        def delete_workflow(workspace_name: WorkspaceName, workflow_name: DefinitionIdentifier, request: Request):
            workflows.delete(
                workspace_name,
                workflow_name,
                expected_version=parse_if_match(if_match_header(request)),
                who=actor(request),
                client="web-api",
            )
            return Response(status_code=204)
