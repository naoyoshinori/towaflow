"""The published OpenAPI document, through the Web API.

The committed copy (``docs/generated/openapi-v1.json``) is what the daemon serves, every endpoint the design document
lists is served, 100% of JSON 2xx responses (except 204) have non-empty typed schemas, every operation carries a unique
camelCase ``operationId``, SSE routes publish ``x-sse-events``, ``ErrorResponse`` documents optional ``details``, and
the published models match ``towaflow.api.schemas``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from tests.support.app import BackendCase

pytestmark = pytest.mark.domain_architecture

ROOT = Path(__file__).resolve().parents[3]
METHODS = {"get", "post", "put", "patch", "delete"}
CAMEL_CASE = re.compile(r"^[a-z][A-Za-z0-9]*$")

TYPED = {
    ("get", "/api/v1/agent-tools"): "AcpAgentToolResponse",
    ("post", "/api/v1/agent-tools"): "CommandAgentToolResponse",
    ("get", "/api/v1/agent-tools/{agent_tool_name}"): "AgentToolSummaryResponse",
    ("patch", "/api/v1/agent-tools/{agent_tool_name}"): "AcpAgentToolResponse",
    ("get", "/api/v1/workspaces/{workspace_name}/workflows"): "WorkflowResponse",
    ("post", "/api/v1/workspaces/{workspace_name}/workflows"): "WorkflowResponse",
    ("get", "/api/v1/workspaces/{workspace_name}/workflows/{workflow_name}"): "WorkflowSummaryResponse",
    ("patch", "/api/v1/workspaces/{workspace_name}/workflows/{workflow_name}"): "WorkflowResponse",
    ("get", "/api/v1/workspaces"): "WorkspaceResponse",
    ("post", "/api/v1/workspaces"): "WorkspaceResponse",
    ("get", "/api/v1/workspaces/{workspace_name}/tasks"): "TaskSummaryResponse",
    ("post", "/api/v1/workspaces/{workspace_name}/tasks"): "TaskResponse",
    ("get", "/api/v1/workspaces/{workspace_name}/tasks/{task_number}"): "TaskResponse",
    ("patch", "/api/v1/workspaces/{workspace_name}/tasks/{task_number}"): "TaskResponse",
    ("post", "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/tasks"): "TaskResponse",
    ("get", "/api/v1/workspaces/{workspace_name}/chats"): "ChatResponse",
    ("get", "/api/v1/workspaces/{workspace_name}/chats/{chat_number}/messages"): "MessageItem",
    ("get", "/api/v1/workspaces/{workspace_name}/queues"): "QueueResponse",
    ("get", "/api/v1/workspaces/{workspace_name}/jobs"): "JobSummaryResponse",
    ("get", "/api/v1/notifications"): "NotificationListResponse",
    ("get", "/api/v1/agent-presets"): "PresetResponse",
    ("get", "/api/v1/system/settings/runtime"): "SystemRuntimeSettingsResponse",
    ("get", "/api/v1/system/settings/retry"): "SystemRetrySettingsResponse",
    ("get", "/api/v1/client-preferences/{namespace}"): "ClientPreferencesResponse",
}

SSE_ROUTES = {
    "/api/v1/events",
    "/api/v1/workspaces/{workspace_name}/chats/{number}/agent-events",
    "/api/v1/workspaces/{workspace_name}/jobs/{number}/agent-events",
}


class OpenApiTests(BackendCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.served = cls.app.get("/openapi.json")

    def test_the_committed_document_is_the_one_the_daemon_serves(self):
        committed = json.loads((ROOT / "docs/generated/openapi-v1.json").read_text(encoding="utf-8"))

        self.assertEqual(committed, self.served, "regenerate it with tools/export_openapi.py")

    def test_the_generated_api_reference_matches_the_served_openapi_document(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location("export_api_docs", ROOT / "tools" / "export_api_docs.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        committed = (ROOT / "docs/generated/web-api-v1.md").read_text(encoding="utf-8")
        rendered = module.render_api_docs(self.served)

        self.assertEqual(committed, rendered, "regenerate it with PYTHONPATH=src python3 tools/export_api_docs.py")

    def test_creating_a_workspace_documents_the_common_error_shape_for_every_failure(self):
        schemas = self.served["components"]["schemas"]
        self.assertIn("ErrorResponse", schemas)
        self.assertIn("ErrorDetail", schemas)
        detail = schemas["ErrorDetail"]
        self.assertIn("details", detail["properties"])
        self.assertNotIn("details", detail.get("required", []))

        responses = self.served["paths"]["/api/v1/workspaces"]["post"]["responses"]
        for status in ("400", "401", "403", "409", "413"):
            with self.subTest(status=status):
                schema = responses[status]["content"]["application/json"]["schema"]
                self.assertEqual(schema["$ref"], "#/components/schemas/ErrorResponse")

    def test_every_json_2xx_response_has_a_non_empty_typed_schema(self):
        checked = 0
        for path, ops in self.served["paths"].items():
            for method, operation in ops.items():
                if method not in METHODS:
                    continue
                for status, response in operation.get("responses", {}).items():
                    if not status.startswith("2") or status == "204":
                        continue
                    content = response.get("content", {})
                    if "text/event-stream" in content:
                        continue
                    with self.subTest(method=method, path=path, status=status):
                        self.assertIn("application/json", content)
                        schema = content["application/json"].get("schema")
                        self.assertIsInstance(schema, dict)
                        self.assertTrue(schema, "2xx JSON response schema must not be empty")
                        self.assertTrue(
                            any(k in schema for k in ("$ref", "anyOf", "oneOf", "allOf", "type", "properties")),
                            f"untyped schema: {schema}",
                        )
                    checked += 1
        self.assertGreater(checked, 60)

    def test_every_operation_has_a_unique_camel_case_operation_id(self):
        seen: dict[str, tuple[str, str]] = {}
        for path, ops in self.served["paths"].items():
            for method, operation in ops.items():
                if method not in METHODS:
                    continue
                op_id = operation.get("operationId")
                with self.subTest(method=method, path=path):
                    self.assertIsInstance(op_id, str)
                    self.assertRegex(op_id, CAMEL_CASE)
                    self.assertNotIn(op_id, seen, f"duplicate operationId {op_id} also used by {seen.get(op_id)}")
                    self.assertIn("x-permission", operation)
                    self.assertNotIn("422", operation.get("responses", {}))
                seen[op_id] = (method, path)
        self.assertGreater(len(seen), 70)
        self.assertIn("ChangeEventUpdate", self.served["components"]["schemas"])

    def test_sse_routes_carry_x_sse_events(self):
        schemas = self.served["components"]["schemas"]
        found_sse: set[str] = set()
        for path, ops in self.served["paths"].items():
            for method, operation in ops.items():
                if method not in METHODS:
                    continue
                content = operation.get("responses", {}).get("200", {}).get("content", {})
                if "text/event-stream" not in content:
                    continue
                found_sse.add(path)
                events = operation.get("x-sse-events")
                with self.subTest(path=path):
                    self.assertIsInstance(events, dict)
                    self.assertTrue(events)
                    for event_name, ref_obj in events.items():
                        ref = ref_obj.get("$ref", "")
                        self.assertTrue(
                            ref.startswith("#/components/schemas/"),
                            f"{path} event {event_name} has invalid ref: {ref_obj}",
                        )
                        schema_name = ref.removeprefix("#/components/schemas/")
                        self.assertIn(schema_name, schemas)
        self.assertEqual(found_sse, SSE_ROUTES)

    def test_the_routes_name_their_response_models(self):
        for (method, path), model in TYPED.items():
            with self.subTest(method=method, path=path):
                responses = self.served["paths"][path][method]["responses"]
                code = next(c for c in responses if c.startswith("2"))
                self.assertIn(model, json.dumps(responses[code]))

    def test_the_models_match_the_schemas(self):
        from towaflow.api import schemas

        entity_models = (
            schemas.WorkspaceResponse,
            schemas.AcpAgentToolResponse,
            schemas.CommandAgentToolResponse,
            schemas.AgentToolSummaryResponse,
            schemas.WorkflowResponse,
            schemas.WorkflowSummaryResponse,
            schemas.TaskSummaryResponse,
            schemas.TaskResponse,
            schemas.ChatResponse,
            schemas.QueueResponse,
            schemas.JobSummaryResponse,
            schemas.JobResponse,
        )
        other_models = (
            schemas.ChatRuntimeResponse,
            schemas.MessageItem,
            schemas.ReferenceSummary,
            schemas.NotificationListResponse,
            schemas.SystemRuntimeSettingsResponse,
            schemas.PresetResponse,
            schemas.ClientPreferencesResponse,
            schemas.ErrorResponse,
            schemas.ErrorDetail,
        )
        published = self.served["components"]["schemas"]

        for model in entity_models:
            with self.subTest(entity=model.__name__):
                self.assertNotIn("id", model.model_fields)
                self.assertEqual(set(published[model.__name__]["properties"]), set(model.model_fields))

        for model in other_models:
            with self.subTest(model=model.__name__):
                self.assertEqual(set(published[model.__name__]["properties"]), set(model.model_fields))

    def test_security_schemes_headers_and_agents_md_errors_are_declared(self):
        components = self.served["components"]
        schemes = components.get("securitySchemes", {})
        self.assertIn("bearerAuth", schemes)
        self.assertEqual(schemes["bearerAuth"]["type"], "http")
        self.assertEqual(schemes["bearerAuth"]["scheme"], "bearer")
        self.assertIn("sessionCookie", schemes)
        self.assertEqual(schemes["sessionCookie"]["name"], "towaflow_session")
        self.assertEqual(self.served.get("security"), [{"bearerAuth": []}, {"sessionCookie": []}])
        self.assertEqual(self.served["paths"]["/api/v1/auth/session"]["post"].get("security"), [])

        # If-Match / Idempotency-Key request headers and ETag / Idempotency-Replayed response headers.
        patch_ws = self.served["paths"]["/api/v1/workspaces/{workspace_name}"]["patch"]
        self.assertIn({"$ref": "#/components/parameters/IfMatchHeader"}, patch_ws.get("parameters", []))
        self.assertIn("ETag", patch_ws["responses"]["200"].get("headers", {}))

        create_task = self.served["paths"]["/api/v1/workspaces/{workspace_name}/tasks"]["post"]
        self.assertIn({"$ref": "#/components/parameters/IdempotencyKeyHeader"}, create_task.get("parameters", []))
        self.assertIn("Idempotency-Replayed", create_task["responses"]["201"].get("headers", {}))
        self.assertIn("ETag", create_task["responses"]["201"].get("headers", {}))

        # agents-md PUT/DELETE declare 409, 412, and If-Match header.
        for method in ("put", "delete"):
            op = self.served["paths"]["/api/v1/workspaces/{workspace_name}/agents-md"][method]
            self.assertIn("409", op["responses"])
            self.assertIn("412", op["responses"])
            self.assertIn({"$ref": "#/components/parameters/IfMatchHeader"}, op.get("parameters", []))
