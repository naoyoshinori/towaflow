"""OpenAPI 3.1 document for Web API v1: 100% typed responses, per-route errors, x-permission, and SSE schemas."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from .policy import required
from .schemas import (
    AgentEventEmpty,
    AgentEventKnowledgeCreated,
    AgentEventKnowledgeUpdated,
    AgentEventRequestAsked,
    AgentEventRequestSettled,
    AgentEventStarted,
    AgentEventStatus,
    AgentEventStderrDelta,
    AgentEventTaskCreated,
    AgentEventTaskUpdated,
    AgentEventTerminal,
    AgentEventTextDelta,
    AgentEventTextSnapshot,
    AgentEventTool,
    ChangeEventHello,
    ChangeEventUpdate,
    ErrorDetail,
    ErrorField,
    ErrorResponse,
)

_SSE_SCHEMAS = (
    ErrorField,
    ErrorDetail,
    ErrorResponse,
    ChangeEventHello,
    ChangeEventUpdate,
    AgentEventStarted,
    AgentEventStatus,
    AgentEventTextDelta,
    AgentEventTextSnapshot,
    AgentEventStderrDelta,
    AgentEventTool,
    AgentEventRequestAsked,
    AgentEventRequestSettled,
    AgentEventTaskCreated,
    AgentEventTaskUpdated,
    AgentEventKnowledgeCreated,
    AgentEventKnowledgeUpdated,
    AgentEventTerminal,
    AgentEventEmpty,
)

_AGENT_SSE_EVENTS = {
    "agent.started": {"$ref": "#/components/schemas/AgentEventStarted"},
    "agent.status": {"$ref": "#/components/schemas/AgentEventStatus"},
    "agent.text.delta": {"$ref": "#/components/schemas/AgentEventTextDelta"},
    "agent.text.snapshot": {"$ref": "#/components/schemas/AgentEventTextSnapshot"},
    "agent.stderr.delta": {"$ref": "#/components/schemas/AgentEventStderrDelta"},
    "agent.tool.started": {"$ref": "#/components/schemas/AgentEventTool"},
    "agent.tool.updated": {"$ref": "#/components/schemas/AgentEventTool"},
    "agent.tool.completed": {"$ref": "#/components/schemas/AgentEventTool"},
    "agent.request.asked": {"$ref": "#/components/schemas/AgentEventRequestAsked"},
    "agent.request.settled": {"$ref": "#/components/schemas/AgentEventRequestSettled"},
    "agent.task.created": {"$ref": "#/components/schemas/AgentEventTaskCreated"},
    "agent.task.updated": {"$ref": "#/components/schemas/AgentEventTaskUpdated"},
    "agent.knowledge.created": {"$ref": "#/components/schemas/AgentEventKnowledgeCreated"},
    "agent.knowledge.updated": {"$ref": "#/components/schemas/AgentEventKnowledgeUpdated"},
    "agent.completed": {"$ref": "#/components/schemas/AgentEventTerminal"},
    "agent.failed": {"$ref": "#/components/schemas/AgentEventTerminal"},
    "agent.cancelled": {"$ref": "#/components/schemas/AgentEventTerminal"},
    "reset": {"$ref": "#/components/schemas/AgentEventEmpty"},
    "idle": {"$ref": "#/components/schemas/AgentEventEmpty"},
}

_SSE_EVENTS_BY_PATH = {
    "/api/v1/events": {
        "hello": {"$ref": "#/components/schemas/ChangeEventHello"},
        "change": {"$ref": "#/components/schemas/ChangeEventUpdate"},
    },
    "/api/v1/workspaces/{workspace_name}/chats/{number}/agent-events": _AGENT_SSE_EVENTS,
    "/api/v1/workspaces/{workspace_name}/jobs/{number}/agent-events": _AGENT_SSE_EVENTS,
}

_IF_MATCH_ROUTES = {
    ("patch", "/api/v1/workspaces/{workspace_name}"),
    ("put", "/api/v1/workspaces/{workspace_name}/agents-md"),
    ("delete", "/api/v1/workspaces/{workspace_name}/agents-md"),
    ("patch", "/api/v1/workspaces/{workspace_name}/tasks/{task_number}"),
    ("delete", "/api/v1/workspaces/{workspace_name}/tasks/{task_number}"),
    ("patch", "/api/v1/workspaces/{workspace_name}/chats/{chat_number}"),
    ("delete", "/api/v1/workspaces/{workspace_name}/chats/{chat_number}"),
    ("patch", "/api/v1/workspaces/{workspace_name}/queues/{queue_number}"),
    ("delete", "/api/v1/workspaces/{workspace_name}/queues/{queue_number}"),
    ("patch", "/api/v1/workspaces/{workspace_name}/jobs/{job_number}"),
    ("delete", "/api/v1/workspaces/{workspace_name}/jobs/{job_number}"),
    ("patch", "/api/v1/knowledge/{knowledge_id}"),
    ("delete", "/api/v1/knowledge/{knowledge_id}"),
    ("patch", "/api/v1/agent-tools/{agent_tool_name}"),
    ("delete", "/api/v1/agent-tools/{agent_tool_name}"),
    ("patch", "/api/v1/agent-presets/{preset_id}"),
    ("delete", "/api/v1/agent-presets/{preset_id}"),
    ("patch", "/api/v1/workspaces/{workspace_name}/workflows/{workflow_name}"),
    ("delete", "/api/v1/workspaces/{workspace_name}/workflows/{workflow_name}"),
}

_CONFLICT_ROUTES = {
    ("post", "/api/v1/workspaces"),
    ("patch", "/api/v1/workspaces/{workspace_name}"),
    ("delete", "/api/v1/workspaces/{workspace_name}/container"),
    ("put", "/api/v1/workspaces/{workspace_name}/agents-md"),
    ("delete", "/api/v1/workspaces/{workspace_name}/agents-md"),
    ("post", "/api/v1/container-profiles"),
    ("patch", "/api/v1/container-profiles/{profile_name}"),
    ("delete", "/api/v1/container-profiles/{profile_name}"),
    ("post", "/api/v1/agent-tools"),
    ("patch", "/api/v1/agent-tools/{agent_tool_name}"),
    ("delete", "/api/v1/agent-tools/{agent_tool_name}"),
    ("post", "/api/v1/workspaces/{workspace_name}/workflows"),
    ("patch", "/api/v1/workspaces/{workspace_name}/workflows/{workflow_name}"),
    ("delete", "/api/v1/workspaces/{workspace_name}/workflows/{workflow_name}"),
    ("delete", "/api/v1/agent-presets/{preset_id}"),
    ("post", "/api/v1/tokens"),
    ("post", "/api/v1/tokens/{name}/revoke"),
    ("delete", "/api/v1/tokens/{name}"),
    ("post", "/api/v1/notifications/{notification_id}/dismiss"),
    ("patch", "/api/v1/workspaces/{workspace_name}/tasks/{task_number}"),
    ("delete", "/api/v1/workspaces/{workspace_name}/tasks/{task_number}"),
    ("post", "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/messages"),
    ("post", "/api/v1/workspaces/{workspace_name}/jobs/{job_number}/messages"),
    ("post", "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/tasks"),
    ("post", "/api/v1/workspaces/{workspace_name}/queues/{queue_number}/start"),
    ("delete", "/api/v1/workspaces/{workspace_name}/queues/{queue_number}"),
    ("put", "/api/v1/workspaces/{workspace_name}/queues/{queue_number}/order"),
    ("post", "/api/v1/workspaces/{workspace_name}/jobs"),
    ("patch", "/api/v1/workspaces/{workspace_name}/jobs/{job_number}"),
    ("delete", "/api/v1/workspaces/{workspace_name}/jobs/{job_number}"),
    ("post", "/api/v1/workspaces/{workspace_name}/jobs/{job_number}/cancel"),
    ("post", "/api/v1/workspaces/{workspace_name}/chats/{number}/requests/{request_id}/reply"),
    ("post", "/api/v1/workspaces/{workspace_name}/jobs/{number}/requests/{request_id}/reply"),
}

_IDEMPOTENT_ROUTES = {
    ("post", "/api/v1/workspaces"),
    ("post", "/api/v1/workspaces/{workspace_name}/tasks"),
    ("post", "/api/v1/workspaces/{workspace_name}/chats"),
    ("post", "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/messages"),
    ("post", "/api/v1/workspaces/{workspace_name}/jobs/{job_number}/messages"),
    ("post", "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/tasks"),
    ("post", "/api/v1/workspaces/{workspace_name}/queues"),
    ("post", "/api/v1/workspaces/{workspace_name}/jobs"),
    ("post", "/api/v1/knowledge"),
    ("post", "/api/v1/knowledge/{knowledge_id}/duplicate"),
    ("post", "/api/v1/agent-tools"),
    ("post", "/api/v1/agent-presets"),
    ("post", "/api/v1/workspaces/{workspace_name}/workflows"),
}

_ERROR_DESCRIPTIONS = {
    "400": "Invalid request",
    "401": "Authentication required",
    "403": "Forbidden",
    "404": "Not found",
    "409": "Conflict",
    "412": "Precondition failed",
    "413": "Request body too large",
    "429": "Too many open event streams",
    "502": "Agent delivery failed",
    "503": "Execution precondition unavailable",
}


def _error_ref(status: str) -> dict:
    return {
        "description": _ERROR_DESCRIPTIONS.get(status, "TowaFlow error"),
        "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorResponse"}}},
    }


def _route_errors(method: str, path: str, operation: dict) -> list[str]:
    # RequestPolicy can refuse any route with 403 (client address, Host, Origin).
    statuses: list[str] = ["401", "403"]
    has_body = "requestBody" in operation
    has_params = bool(operation.get("parameters"))
    if has_body or has_params or method in {"post", "put", "patch"}:
        statuses.append("400")
    if "{" in path and not path.startswith("/api/v1/client-preferences/"):
        statuses.append("404")
    if (method, path) in _CONFLICT_ROUTES or (method, path) in _IDEMPOTENT_ROUTES:
        statuses.append("409")
    if (method, path) in _IF_MATCH_ROUTES:
        statuses.append("412")
    if has_body or method in {"post", "put", "patch"}:
        statuses.append("413")
    if path == "/api/v1/events":
        statuses.append("429")
    if path.endswith("/requests/{request_id}/reply"):
        statuses.append("502")
    if path.endswith(("/chats/{chat_number}/messages", "/jobs/{job_number}/messages", "/queues/{queue_number}/start")):
        statuses.append("503")
    return sorted(set(statuses), key=int)


_ETAG_ROUTES = {
    ("post", "/api/v1/workspaces"),
    ("get", "/api/v1/workspaces/{workspace_name}"),
    ("patch", "/api/v1/workspaces/{workspace_name}"),
    ("post", "/api/v1/workspaces/{workspace_name}/tasks"),
    ("get", "/api/v1/workspaces/{workspace_name}/tasks/{task_number}"),
    ("patch", "/api/v1/workspaces/{workspace_name}/tasks/{task_number}"),
    ("post", "/api/v1/workspaces/{workspace_name}/chats"),
    ("get", "/api/v1/workspaces/{workspace_name}/chats/{chat_number}"),
    ("patch", "/api/v1/workspaces/{workspace_name}/chats/{chat_number}"),
    ("post", "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/tasks"),
    ("post", "/api/v1/workspaces/{workspace_name}/queues"),
    ("get", "/api/v1/workspaces/{workspace_name}/queues/{queue_number}"),
    ("patch", "/api/v1/workspaces/{workspace_name}/queues/{queue_number}"),
    ("post", "/api/v1/workspaces/{workspace_name}/queues/{queue_number}/start"),
    ("post", "/api/v1/workspaces/{workspace_name}/jobs"),
    ("get", "/api/v1/workspaces/{workspace_name}/jobs/{job_number}"),
    ("patch", "/api/v1/workspaces/{workspace_name}/jobs/{job_number}"),
    ("post", "/api/v1/knowledge"),
    ("get", "/api/v1/knowledge/{knowledge_id}"),
    ("patch", "/api/v1/knowledge/{knowledge_id}"),
    ("post", "/api/v1/knowledge/{knowledge_id}/duplicate"),
    ("post", "/api/v1/agent-tools"),
    ("get", "/api/v1/agent-tools/{agent_tool_name}"),
    ("patch", "/api/v1/agent-tools/{agent_tool_name}"),
    ("post", "/api/v1/agent-presets"),
    ("get", "/api/v1/agent-presets/{preset_id}"),
    ("patch", "/api/v1/agent-presets/{preset_id}"),
    ("post", "/api/v1/workspaces/{workspace_name}/workflows"),
    ("get", "/api/v1/workspaces/{workspace_name}/workflows/{workflow_name}"),
    ("patch", "/api/v1/workspaces/{workspace_name}/workflows/{workflow_name}"),
}


def install_openapi(app: FastAPI) -> None:
    def custom_openapi():
        if app.openapi_schema is not None:
            return app.openapi_schema
        schema = get_openapi(title=app.title, version="1.0.0", routes=app.routes)
        root_components = schema.setdefault("components", {})
        root_components["securitySchemes"] = {
            "bearerAuth": {
                "type": "http",
                "scheme": "bearer",
                "description": "API token or daemon launch token passed in the Authorization header.",
            },
            "sessionCookie": {
                "type": "apiKey",
                "in": "cookie",
                "name": "towaflow_session",
                "description": "Browser session cookie exchanged via POST /api/v1/auth/session.",
            },
        }
        root_components.setdefault("parameters", {}).update(
            {
                "IfMatchHeader": {
                    "name": "If-Match",
                    "in": "header",
                    "required": False,
                    "description": 'Optimistic concurrency entity tag (for example `"v1"` or `*`).',
                    "schema": {"type": "string"},
                },
                "IdempotencyKeyHeader": {
                    "name": "Idempotency-Key",
                    "in": "header",
                    "required": False,
                    "description": "1-128 printable ASCII key enabling safe 24-hour retry replay for POST requests.",
                    "schema": {"type": "string", "minLength": 1, "maxLength": 128},
                },
            }
        )
        root_components.setdefault("headers", {}).update(
            {
                "ETag": {
                    "description": 'Current resource version entity tag (for example `"v1"`).',
                    "schema": {"type": "string"},
                },
                "IdempotencyReplayed": {
                    "description": 'Set to `"true"` when the response was replayed from a cached Idempotency-Key.',
                    "schema": {"type": "string", "enum": ["true"]},
                },
            }
        )
        schema["security"] = [{"bearerAuth": []}, {"sessionCookie": []}]
        components = root_components.setdefault("schemas", {})
        # Remove unused FastAPI default 422 validation schemas; TowaFlow always returns ErrorResponse (400).
        components.pop("HTTPValidationError", None)
        components.pop("ValidationError", None)
        for model in _SSE_SCHEMAS:
            raw = model.model_json_schema(ref_template="#/components/schemas/{model}")
            defs = raw.pop("$defs", None)
            if defs:
                for def_name, def_schema in defs.items():
                    components.setdefault(def_name, def_schema)
            components[model.__name__] = raw

        for path, operations in schema.get("paths", {}).items():
            for method, operation in operations.items():
                if not isinstance(operation, dict):
                    continue
                need = required(method, path)
                if need is not None:
                    operation["x-permission"] = need
                elif path == "/api/v1/auth/session":
                    operation["x-permission"] = "public"
                    operation["security"] = []
                else:
                    operation["x-permission"] = "authenticated"

                route_key = (method, path)
                if route_key in _IF_MATCH_ROUTES:
                    params = operation.setdefault("parameters", [])
                    ref = {"$ref": "#/components/parameters/IfMatchHeader"}
                    if ref not in params:
                        params.append(ref)
                if route_key in _IDEMPOTENT_ROUTES:
                    params = operation.setdefault("parameters", [])
                    ref = {"$ref": "#/components/parameters/IdempotencyKeyHeader"}
                    if ref not in params:
                        params.append(ref)

                if path in _SSE_EVENTS_BY_PATH and method == "get":
                    operation["x-sse-events"] = _SSE_EVENTS_BY_PATH[path]
                    responses = operation.setdefault("responses", {})
                    responses["200"] = {
                        "description": "Server-Sent Events stream",
                        "content": {"text/event-stream": {"schema": {"type": "string"}}},
                    }

                responses = operation.setdefault("responses", {})
                responses.pop("422", None)
                if route_key in _ETAG_ROUTES:
                    for ok_status in ("200", "201"):
                        if ok_status in responses and isinstance(responses[ok_status], dict):
                            responses[ok_status].setdefault("headers", {})["ETag"] = {
                                "$ref": "#/components/headers/ETag"
                            }
                if route_key in _IDEMPOTENT_ROUTES:
                    for ok_status in ("200", "201", "202"):
                        if ok_status in responses and isinstance(responses[ok_status], dict):
                            responses[ok_status].setdefault("headers", {})["Idempotency-Replayed"] = {
                                "$ref": "#/components/headers/IdempotencyReplayed"
                            }
                for status in _route_errors(method, path, operation):
                    responses.setdefault(status, _error_ref(status))
        app.openapi_schema = schema
        return schema

    app.openapi = custom_openapi  # type: ignore[method-assign]
