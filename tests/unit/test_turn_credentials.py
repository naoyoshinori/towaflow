"""The Turn credential and the MCP server's Daemon client (no Daemon, no Agent)."""

from __future__ import annotations

import unittest

import pytest

from towaflow_runtime.mcp_server import Bridge, BridgeError, task_list

from towaflow.execution.turn_credentials import ENV_HOST, ENV_TOKEN, ENV_URL, Endpoint, TurnCredentials

pytestmark = [pytest.mark.domain_agent_acl, pytest.mark.quick]


class CredentialTests(unittest.TestCase):
    def test_a_secret_finds_its_grant_until_it_is_revoked(self):
        credentials = TurnCredentials()
        secret = credentials.issue("turn-1")
        other = credentials.issue("turn-2")

        self.assertEqual(credentials.find(secret), "turn-1")
        self.assertEqual(credentials.find(other), "turn-2")
        credentials.revoke(secret)

        self.assertIsNone(credentials.find(secret))
        self.assertEqual(credentials.find(other), "turn-2")
        self.assertIsNone(credentials.find("guess"))

    def test_the_environment_names_the_daemon_only_when_its_address_is_known(self):
        credentials = TurnCredentials()
        self.assertEqual(credentials.environment("s"), {})

        credentials.endpoint = Endpoint("http://127.0.0.1:9", "host.example:9")

        self.assertEqual(
            credentials.environment("s"), {ENV_URL: "http://127.0.0.1:9", ENV_TOKEN: "s", ENV_HOST: "host.example:9"}
        )


class BridgeTests(unittest.TestCase):
    def test_outside_a_turn_the_server_says_what_is_missing(self):
        with self.assertRaisesRegex(BridgeError, "TOWAFLOW_TURN_URL"):
            Bridge.from_environment({})

    def test_the_address_must_be_http_or_https(self):
        with self.assertRaises(BridgeError):
            Bridge("ftp://127.0.0.1:1", "s")

    def test_an_unreachable_daemon_is_an_error_for_the_tool(self):
        bridge = Bridge("http://127.0.0.1:1", "s")

        with self.assertRaisesRegex(BridgeError, "cannot reach TowaFlow"):
            task_list(bridge)


if __name__ == "__main__":
    unittest.main()
