"""Unit tests for the runtime OpenAPI 3.1 response and SSE validator."""

from __future__ import annotations

import unittest

import pytest

from tests.support.openapi_contract import _match_operation, validate_response, validate_sse_event

pytestmark = [pytest.mark.domain_architecture, pytest.mark.quick]


class OpenApiContractValidatorTests(unittest.TestCase):
    def test_literal_paths_match_before_parameter_templates(self):
        matched = _match_operation("POST", "/api/v1/agent-tools/preview")
        self.assertIsNotNone(matched)
        self.assertEqual(matched[0], "/api/v1/agent-tools/preview")

        probe = _match_operation("POST", "/api/v1/agent-tools/probe")
        self.assertIsNotNone(probe)
        self.assertEqual(probe[0], "/api/v1/agent-tools/probe")

        ticket = _match_operation("POST", "/api/v1/events/ticket")
        self.assertIsNotNone(ticket)
        self.assertEqual(ticket[0], "/api/v1/events/ticket")

        by_id = _match_operation("GET", "/api/v1/agent-tools/my-agent")
        self.assertIsNotNone(by_id)
        self.assertEqual(by_id[0], "/api/v1/agent-tools/{agent_tool_name}")

    def test_valid_response_and_sse_events_pass(self):
        validate_response(
            "GET",
            "/api/v1/status",
            200,
            {"Content-Type": "application/json"},
            {"status": "ok", "schema_version": 1, "api_version": "v1"},
        )
        validate_response(
            "POST",
            "/api/v1/notifications/1/dismiss",
            204,
            {},
            None,
        )
        validate_response(
            "PATCH",
            "/api/v1/workspaces/demo",
            400,
            {"Content-Type": "application/json", "ETag": '"v2"'},
            {"error": {"code": "invalid_request", "message": "bad request"}},
        )
        validate_sse_event("/api/v1/events", "hello", {"revision": 1})
        validate_sse_event(
            "/api/v1/events",
            "change",
            {"revision": 2, "workspace": "demo", "areas": ["tasks"]},
        )
        validate_sse_event("/api/v1/workspaces/demo/chats/1/agent-events", "idle", {})

    def test_invalid_response_and_undocumented_status_fail(self):
        with self.assertRaisesRegex(AssertionError, "OpenAPI response schema violation"):
            validate_response(
                "GET",
                "/api/v1/status",
                200,
                {"Content-Type": "application/json"},
                {"unexpected": True},
            )

        with self.assertRaisesRegex(AssertionError, "Undocumented status 418"):
            validate_response(
                "GET",
                "/api/v1/status",
                418,
                {"Content-Type": "application/json"},
                {"error": {"code": "teapot", "message": "nope"}},
            )

        with self.assertRaisesRegex(AssertionError, "Invalid ETag header"):
            validate_response(
                "GET",
                "/api/v1/workspaces/demo",
                200,
                {"ETag": "invalid-etag"},
                {"error": {"code": "bad", "message": "not reached"}},
            )

    def test_unknown_sse_event_and_invalid_payload_fail(self):
        with self.assertRaisesRegex(AssertionError, "Undocumented SSE event"):
            validate_sse_event("/api/v1/events", "unknown.event", {})

        with self.assertRaisesRegex(AssertionError, "OpenAPI SSE schema violation"):
            validate_sse_event("/api/v1/events", "change", {"revision": "not-an-int"})
