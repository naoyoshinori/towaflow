"""Tests for PR 4: kind='template' messages, logging, and workspace AGENTS.md read/write API."""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import tempfile
import time
import unittest
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from towaflow.app import create_app
from towaflow.database.core import create_database
from towaflow.services.tokens import TokenService
from towaflow.services.workspaces import WorkspaceService

pytestmark = [pytest.mark.domain_conversation, pytest.mark.domain_workspace]

FAKE_ACP = Path(__file__).resolve().parents[1] / "support" / "fake_acp.py"


class Pr4TemplatesAndAgentsMdTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.work_dir = self.root / "repo"
        self.work_dir.mkdir()
        create_database(self.home / "towaflow.db")
        self.app = create_app(home=self.home)
        self.client = TestClient(self.app)
        WorkspaceService(self.app.state.database).create(
            name="demo", display_name="Demo", work_directory=str(self.work_dir)
        )
        token = TokenService(self.app.state.database).create(
            name="admin",
            role="admin",
            workspaces=["*"],
        )
        self.headers = {"Authorization": f"Bearer {token.secret}"}

    def tearDown(self) -> None:
        self.app.state.chat_agent.request_shutdown()
        self.app.state.chat_agent.wait_idle(timeout=5)
        self.app.state.acp_pool.request_shutdown()
        self.app.state.acp_pool.wait_for_shutdown(time.monotonic() + 5)
        self._tmp.cleanup()

    def test_agents_md_read_create_conflict_and_force_overwrite(self) -> None:
        # 1. Initially missing
        res = self.client.get("/api/v1/workspaces/demo/agents-md", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        data = res.json()
        self.assertFalse(data["exists"])
        self.assertIsNone(data["sha256"])
        self.assertEqual(data["content"], "")

        # 2. Create AGENTS.md
        body_v1 = "# Workspace Guidelines\nUse unittest.\n"
        res = self.client.put(
            "/api/v1/workspaces/demo/agents-md",
            headers=self.headers,
            json={"content": body_v1, "expected_sha256": None, "force": False},
        )
        self.assertEqual(res.status_code, 200, res.text)
        v1 = res.json()
        self.assertTrue(v1["exists"])
        self.assertEqual(v1["content"], body_v1)
        expected_hash = hashlib.sha256(body_v1.encode("utf-8")).hexdigest()
        self.assertEqual(v1["sha256"], expected_hash)
        self.assertEqual((self.work_dir / "AGENTS.md").read_text(encoding="utf-8"), body_v1)

        # 3. Conflict when stale expected_sha256 is sent
        res = self.client.put(
            "/api/v1/workspaces/demo/agents-md",
            headers=self.headers,
            json={"content": "stale write", "expected_sha256": "0" * 64, "force": False},
        )
        self.assertEqual(res.status_code, 409, res.text)
        err = res.json()["error"]
        self.assertEqual(err["code"], "conflict")
        self.assertEqual(err["details"]["current"]["sha256"], expected_hash)

        # 4. Update succeeds with matching If-Match header
        body_v2 = "# Updated Guidelines\n"
        res = self.client.put(
            "/api/v1/workspaces/demo/agents-md",
            headers={**self.headers, "If-Match": f'"{expected_hash}"'},
            json={"content": body_v2},
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["content"], body_v2)

        # 5. Force overwrite bypasses hash mismatch
        body_v3 = "# Forced Guidelines\n"
        res = self.client.put(
            "/api/v1/workspaces/demo/agents-md",
            headers=self.headers,
            json={"content": body_v3, "expected_sha256": "0" * 64, "force": True},
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual((self.work_dir / "AGENTS.md").read_text(encoding="utf-8"), body_v3)

        # 6. Audit log recorded workspace.agents_md.updated
        audit_res = self.client.get("/api/v1/audit?kind=workspace.agents_md.updated", headers=self.headers)
        self.assertEqual(audit_res.status_code, 200, audit_res.text)
        self.assertGreaterEqual(len(audit_res.json()["items"]), 3)

        # 7. Delete conflict when stale expected_sha256 is sent
        res = self.client.delete(
            "/api/v1/workspaces/demo/agents-md?expected_sha256=" + ("0" * 64),
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 409, res.text)
        self.assertTrue((self.work_dir / "AGENTS.md").is_file())

        # 8. Delete succeeds with matching expected_sha256 and records audit event
        v3_hash = hashlib.sha256(body_v3.encode("utf-8")).hexdigest()
        res = self.client.delete(
            f"/api/v1/workspaces/demo/agents-md?expected_sha256={v3_hash}",
            headers=self.headers,
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertFalse(res.json()["exists"])
        self.assertIsNone(res.json()["sha256"])
        self.assertFalse((self.work_dir / "AGENTS.md").exists())

        # 9. Deleting again when already absent is idempotent
        res = self.client.delete("/api/v1/workspaces/demo/agents-md", headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        self.assertFalse(res.json()["exists"])

        audit_del = self.client.get("/api/v1/audit?kind=workspace.agents_md.deleted", headers=self.headers)
        self.assertEqual(audit_del.status_code, 200, audit_del.text)
        self.assertGreaterEqual(len(audit_del.json()["items"]), 1)

    def test_agents_md_rejects_symlink(self) -> None:
        outside = self.root / "outside.md"
        outside.write_text("secret", encoding="utf-8")
        (self.work_dir / "AGENTS.md").symlink_to(outside)
        res = self.client.get("/api/v1/workspaces/demo/agents-md", headers=self.headers)
        self.assertEqual(res.status_code, 400, res.text)

    def test_template_message_persists_two_rows_logs_and_forwards_to_acp(self) -> None:
        log_file = self.root / "fake_acp_log.jsonl"
        shim = self.root / "fake-acp.sh"
        shim.write_text(
            f'#!/bin/sh\nexport FAKE_ACP_CALLS="{log_file}"\nexec "{sys.executable}" "{FAKE_ACP}" "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)
        res = self.client.post(
            "/api/v1/agent-tools",
            headers=self.headers,
            json={
                "name": "acp-thin",
                "display_name": "ACP Thin",
                "type": "acp",
                "config": {
                    "command": str(shim),
                    "disable_towaflow_mcp": True,
                },
            },
        )
        self.assertEqual(res.status_code, 201, res.text)

        chat_res = self.client.post(
            "/api/v1/workspaces/demo/chats",
            headers=self.headers,
            json={"agent_tool_name": "acp-thin"},
        )
        self.assertEqual(chat_res.status_code, 201, chat_res.text)
        chat_num = chat_res.json()["number"]

        with self.assertLogs("towaflow.agent", level=logging.INFO) as captured:
            res = self.client.post(
                f"/api/v1/workspaces/demo/chats/{chat_num}/messages",
                headers=self.headers,
                json={
                    "role": "user",
                    "content": "Please review README.md",
                    "instructions": ["Chat Instructions\n\nBe concise and clear."],
                },
            )
            self.assertEqual(res.status_code, 202, res.text)
            self.app.state.chat_agent.wait_idle(timeout=10)

        # Verify DB has kind="instruction" row immediately before kind="text" user row
        msgs_res = self.client.get(f"/api/v1/workspaces/demo/chats/{chat_num}/messages", headers=self.headers)
        self.assertEqual(msgs_res.status_code, 200, msgs_res.text)
        msgs = msgs_res.json()["items"]
        self.assertGreaterEqual(len(msgs), 2)
        self.assertEqual(msgs[0]["role"], "user")
        self.assertEqual(msgs[0]["kind"], "instruction")
        self.assertEqual(msgs[0]["content"], "Chat Instructions\n\nBe concise and clear.")
        self.assertIsNone(msgs[0]["payload"])
        self.assertEqual(msgs[1]["role"], "user")
        self.assertEqual(msgs[1]["kind"], "text")
        self.assertEqual(msgs[1]["content"], "Please review README.md")

        # Verify daemon log recorded template & user message metadata
        joined_logs = "\n".join(captured.output)
        self.assertIn("instruction_count=1", joined_logs)
        self.assertIn("user_message_chars=", joined_logs)

        # Verify ACP received the composed template + user message (and no hidden MCP)
        events = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        prompt_events = [e for e in events if e.get("method") == "session/prompt"]
        self.assertEqual(len(prompt_events), 1)
        sent_text = prompt_events[0]["params"]["prompt"][0]["text"]
        self.assertIn("Be concise and clear.", sent_text)
        self.assertIn("Please review README.md", sent_text)

        # Verify kind="instruction" filter works via API
        inst_res = self.client.get(
            f"/api/v1/workspaces/demo/chats/{chat_num}/messages?kind=instruction",
            headers=self.headers,
        )
        self.assertEqual(inst_res.status_code, 200, inst_res.text)
        self.assertEqual(len(inst_res.json()["items"]), 1)
        self.assertEqual(inst_res.json()["items"][0]["kind"], "instruction")


if __name__ == "__main__":
    unittest.main()
