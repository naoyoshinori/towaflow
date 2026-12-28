"""Backend scenario tests for Container Profiles, Workspace execution_mode switching, RBAC, and probe-agent."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from towaflow.app import create_app
from towaflow.config.runtime import RuntimeConfig
from towaflow.database.core import create_database
from towaflow.services.tokens import TokenService

pytestmark = [pytest.mark.domain_catalog, pytest.mark.fast]

VALID_COMPOSE = """\
services:
  agent:
    image: your-agent-image:latest
"""

UPDATED_COMPOSE = """\
services:
  dev:
    image: your-agent-image:latest
"""


class ContainerProfileApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.work = self.root / "work"
        self.work.mkdir()
        create_database(self.home / "towaflow.db")
        self.launch_token = "test-launch-token-12345"
        config = RuntimeConfig(home=self.home, launch_token=self.launch_token)
        self.app = create_app(config=config)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.admin_headers = {"Authorization": f"Bearer {self.launch_token}"}

        # Create a workspace and scoped viewer/user tokens.
        resp = self.client.post(
            "/api/v1/workspaces",
            headers=self.admin_headers,
            json={"name": "alpha", "display_name": "Alpha", "work_directory": str(self.work)},
        )
        self.assertEqual(resp.status_code, 201, resp.text)
        tokens = TokenService(self.app.state.database)
        user_tok = tokens.create(name="user-tok", role="user", workspaces=["alpha"])
        viewer_tok = tokens.create(name="viewer-tok", role="viewer", workspaces=["alpha"])
        self.user_headers = {"Authorization": f"Bearer {user_tok.secret}"}
        self.viewer_headers = {"Authorization": f"Bearer {viewer_tok.secret}"}

    def test_capabilities_exposes_docker_compose_available_and_execution_modes(self) -> None:
        res = self.client.get("/api/v1/capabilities", headers=self.admin_headers)
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertIsInstance(body["features"]["docker_compose_available"], bool)
        self.assertEqual(body["enums"]["execution_modes"], ["host", "docker"])

    def test_seeded_default_profile_crud_etag_rbac_and_validation(self) -> None:
        # Seeded Antigravity profile exists on a fresh DB.
        listed_admin = self.client.get("/api/v1/container-profiles", headers=self.admin_headers)
        self.assertEqual(listed_admin.status_code, 200)
        items = listed_admin.json()["items"]
        self.assertEqual([i["name"] for i in items], ["towaflow-antigravity"])
        self.assertEqual(items[0]["display_name"], "TowaFlow Antigravity")
        self.assertIn("compose_yaml", items[0])
        self.assertIn("working_dir: /workspace", items[0]["compose_yaml"])
        self.assertIn("${TOWAFLOW_WORK_DIR}:/workspace", items[0]["compose_yaml"])

        # Viewer and user receive summary view (without compose_yaml) and 403 on mutations/probe.
        listed_viewer = self.client.get("/api/v1/container-profiles", headers=self.viewer_headers)
        self.assertEqual(listed_viewer.status_code, 200)
        self.assertNotIn("compose_yaml", listed_viewer.json()["items"][0])

        for headers in (self.viewer_headers, self.user_headers):
            self.assertEqual(
                self.client.post(
                    "/api/v1/container-profiles",
                    headers=headers,
                    json={
                        "name": "custom",
                        "display_name": "Custom",
                        "service": "agent",
                        "compose_yaml": VALID_COMPOSE,
                    },
                ).status_code,
                403,
            )
            self.assertEqual(
                self.client.post(
                    "/api/v1/container-profiles/probe",
                    headers=headers,
                    json={"service": "agent", "compose_yaml": VALID_COMPOSE},
                ).status_code,
                403,
            )

        # Reject TOWAFLOW_HOME bind mount statically.
        bad = self.client.post(
            "/api/v1/container-profiles",
            headers=self.admin_headers,
            json={
                "name": "bad-mount",
                "display_name": "Bad",
                "service": "agent",
                "compose_yaml": f"services:\n  agent:\n    image: alpine\n    volumes:\n      - {self.home}:/secret\n",
            },
        )
        self.assertEqual(bad.status_code, 400)

        # Admin create -> get -> patch (ETag / 412) -> delete.
        created = self.client.post(
            "/api/v1/container-profiles",
            headers=self.admin_headers,
            json={
                "name": "custom-dev",
                "display_name": "Custom Dev",
                "service": "agent",
                "compose_yaml": VALID_COMPOSE,
            },
        )
        self.assertEqual(created.status_code, 201, created.text)
        etag = created.headers["etag"]
        self.assertEqual(created.json()["version"], 1)

        stale = self.client.patch(
            "/api/v1/container-profiles/custom-dev",
            headers={**self.admin_headers, "If-Match": '"99"'},
            json={"display_name": "Stale"},
        )
        self.assertEqual(stale.status_code, 412)

        updated = self.client.patch(
            "/api/v1/container-profiles/custom-dev",
            headers={**self.admin_headers, "If-Match": etag},
            json={"display_name": "Updated Dev", "service": "dev", "compose_yaml": UPDATED_COMPOSE},
        )
        self.assertEqual(updated.status_code, 200, updated.text)
        self.assertEqual(updated.json()["version"], 2)
        self.assertEqual(updated.json()["service"], "dev")

        deleted = self.client.delete(
            "/api/v1/container-profiles/custom-dev",
            headers={**self.admin_headers, "If-Match": updated.headers["etag"]},
        )
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(
            self.client.get("/api/v1/container-profiles/custom-dev", headers=self.admin_headers).status_code, 404
        )

    def test_workspace_execution_mode_rbac_deleted_profile_issue_and_turn_error(self) -> None:
        # User cannot switch workspace execution_mode to docker (admin-only).
        ws_before = self.client.get("/api/v1/workspaces/alpha", headers=self.admin_headers)
        self.assertEqual(ws_before.json()["execution_mode"], "host")
        self.assertIsNone(ws_before.json()["container_profile_name"])

        forbidden_switch = self.client.patch(
            "/api/v1/workspaces/alpha",
            headers=self.user_headers,
            json={"execution_mode": "docker", "container_profile_name": "towaflow-antigravity"},
        )
        self.assertEqual(forbidden_switch.status_code, 403)

        # User can still update display_name.
        ok_user_patch = self.client.patch(
            "/api/v1/workspaces/alpha",
            headers=self.user_headers,
            json={"display_name": "Alpha Renamed"},
        )
        self.assertEqual(ok_user_patch.status_code, 200)

        # Admin cannot set docker mode without a container_profile_name.
        missing_prof = self.client.patch(
            "/api/v1/workspaces/alpha",
            headers=self.admin_headers,
            json={"execution_mode": "docker"},
        )
        self.assertEqual(missing_prof.status_code, 400)

        # Admin switches workspace to docker mode with towaflow-antigravity.
        switched = self.client.patch(
            "/api/v1/workspaces/alpha",
            headers=self.admin_headers,
            json={"execution_mode": "docker", "container_profile_name": "towaflow-antigravity"},
        )
        self.assertEqual(switched.status_code, 200, switched.text)
        self.assertEqual(switched.json()["execution_mode"], "docker")
        self.assertEqual(switched.json()["container_profile_name"], "towaflow-antigravity")

        # Deleting the referenced ContainerProfile succeeds (ON DELETE SET NULL) and raises missing_container_profile.
        del_prof = self.client.delete("/api/v1/container-profiles/towaflow-antigravity", headers=self.admin_headers)
        self.assertEqual(del_prof.status_code, 204)

        ws_after = self.client.get("/api/v1/workspaces/alpha", headers=self.admin_headers)
        self.assertEqual(ws_after.json()["execution_mode"], "docker")
        self.assertIsNone(ws_after.json()["container_profile_name"])

        notifs = self.client.get("/api/v1/notifications", headers=self.admin_headers).json()["items"]
        self.assertTrue(
            any(
                n["kind"] == "configuration_issue"
                and n["source"].get("type") == "workspace"
                and n["source"].get("issue") == "missing_container_profile"
                for n in notifs
            ),
            notifs,
        )

        # Register an ACP agent tool and create a Chat -> sending a message fails with a clear error naming alpha.
        agent_res = self.client.post(
            "/api/v1/agent-tools",
            headers=self.admin_headers,
            json={
                "name": "acp-demo",
                "display_name": "ACP Demo",
                "type": "acp",
                "config": {"command": "claude", "options": "--acp"},
            },
        )
        self.assertEqual(agent_res.status_code, 201, agent_res.text)
        chat_res = self.client.post(
            "/api/v1/workspaces/alpha/chats",
            headers=self.admin_headers,
            json={"agent_tool_name": "acp-demo"},
        )
        self.assertEqual(chat_res.status_code, 201, chat_res.text)
        chat_num = chat_res.json()["number"]

        msg_res = self.client.post(
            f"/api/v1/workspaces/alpha/chats/{chat_num}/messages",
            headers=self.admin_headers,
            json={"role": "user", "content": "hello"},
        )
        self.assertEqual(msg_res.status_code, 503, msg_res.text)
        self.assertIn("alpha", msg_res.json()["error"]["message"])
        self.assertIn("Container Profile", msg_res.json()["error"]["message"])

    def test_workspace_probe_agent_rbac_and_saved_or_unsaved_overrides(self) -> None:
        self.client.post(
            "/api/v1/agent-tools",
            headers=self.admin_headers,
            json={
                "name": "acp-demo",
                "display_name": "ACP Demo",
                "type": "acp",
                "config": {"command": "claude", "options": "--acp"},
            },
        )

        # Viewer and user get 403 on probe-agent (admin only).
        for headers in (self.viewer_headers, self.user_headers):
            res = self.client.post(
                "/api/v1/workspaces/alpha/probe-agent",
                headers=headers,
                json={"agent_tool_name": "acp-demo"},
            )
            self.assertEqual(res.status_code, 403)

        # Admin probe with unsaved docker override invokes probe_acp with ExecutionTarget(mode="docker", ...).
        captured: list[dict] = []

        def fake_probe_acp(command, options, **kwargs):
            captured.append({"command": command, "options": options, **kwargs})
            return {"ok": True, "message": None, "result": {"agentInfo": {"name": "demo"}}}

        with (
            patch("towaflow.orchestration.execution_target.docker_compose_available", return_value=True),
            patch("towaflow.orchestration.execution_target.probe_acp", side_effect=fake_probe_acp),
        ):
            res = self.client.post(
                "/api/v1/workspaces/alpha/probe-agent",
                headers=self.admin_headers,
                json={
                    "agent_tool_name": "acp-demo",
                    "execution_mode": "docker",
                    "container_profile_name": "towaflow-antigravity",
                },
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()["ok"])
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["execution_target"].mode, "docker")
        self.assertEqual(captured[0]["execution_target"].container_profile_name, "towaflow-antigravity")
        self.assertEqual(os.path.realpath(captured[0]["cwd"]), os.path.realpath(self.work))

    def test_workspace_probe_agent_without_work_directory_allows_optional_mount_and_rejects_required_var(self) -> None:
        self.assertEqual(
            self.client.post(
                "/api/v1/container-profiles",
                headers=self.admin_headers,
                json={
                    "name": "requires-workdir-name",
                    "display_name": "Requires Workdir Name",
                    "service": "agent",
                    "compose_yaml": (
                        "services:\n"
                        "  agent:\n"
                        "    image: alpine\n"
                        "    working_dir: /workspace/${TOWAFLOW_WORK_DIR_NAME}\n"
                    ),
                },
            ).status_code,
            201,
        )
        resp = self.client.post(
            "/api/v1/workspaces",
            headers=self.admin_headers,
            json={
                "name": "isolated-ws",
                "display_name": "Isolated WS",
                "work_directory": None,
                "execution_mode": "docker",
                "container_profile_name": "towaflow-antigravity",
            },
        )
        self.assertEqual(resp.status_code, 201, resp.text)

        captured: list[dict] = []

        def fake_probe_acp(command, options, **kwargs):
            captured.append({"command": command, "options": options, **kwargs})
            return {"ok": True, "message": None, "result": {"agentInfo": {"name": "agy"}}}

        with (
            patch("towaflow.orchestration.execution_target.docker_compose_available", return_value=True),
            patch("towaflow.orchestration.execution_target.probe_acp", side_effect=fake_probe_acp),
        ):
            optional_mount = self.client.post(
                "/api/v1/workspaces/isolated-ws/probe-agent",
                headers=self.admin_headers,
                json={"agent_tool_name": "antigravity-cli"},
            )
            required_var = self.client.post(
                "/api/v1/workspaces/isolated-ws/probe-agent",
                headers=self.admin_headers,
                json={
                    "agent_tool_name": "antigravity-cli",
                    "execution_mode": "docker",
                    "container_profile_name": "requires-workdir-name",
                },
            )
        self.assertEqual(optional_mount.status_code, 200, optional_mount.text)
        self.assertTrue(optional_mount.json()["ok"])
        self.assertEqual(len(captured), 1)
        self.assertIsNone(captured[0]["cwd"])
        self.assertEqual(captured[0]["execution_target"].container_profile_name, "towaflow-antigravity")

        self.assertEqual(required_var.status_code, 200, required_var.text)
        self.assertFalse(required_var.json()["ok"])
        self.assertIn("TOWAFLOW_WORK_DIR", required_var.json()["message"])

    def test_unsaved_workspace_probe_agent_endpoint_and_rbac(self) -> None:
        for headers in (self.viewer_headers, self.user_headers):
            denied = self.client.post(
                "/api/v1/workspaces/probe-agent",
                headers=headers,
                json={
                    "agent_tool_name": "antigravity-cli",
                    "execution_mode": "docker",
                    "container_profile_name": "towaflow-antigravity",
                },
            )
            self.assertEqual(denied.status_code, 403)

        captured: list[dict] = []

        def fake_probe_acp(command, options, **kwargs):
            captured.append({"command": command, "options": options, **kwargs})
            return {"ok": True, "message": None, "result": {"agentInfo": {"name": "agy"}}}

        with (
            patch("towaflow.orchestration.execution_target.docker_compose_available", return_value=True),
            patch("towaflow.orchestration.execution_target.probe_acp", side_effect=fake_probe_acp),
        ):
            res = self.client.post(
                "/api/v1/workspaces/probe-agent",
                headers=self.admin_headers,
                json={
                    "agent_tool_name": "antigravity-cli",
                    "work_directory": str(self.work),
                    "execution_mode": "docker",
                    "container_profile_name": "towaflow-antigravity",
                },
            )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertTrue(res.json()["ok"])
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["execution_target"].mode, "docker")
        self.assertEqual(captured[0]["execution_target"].container_profile_name, "towaflow-antigravity")
        self.assertEqual(os.path.realpath(captured[0]["cwd"]), os.path.realpath(self.work))

    def test_seeded_antigravity_profile_varies_by_host_platform(self) -> None:
        from sqlalchemy import select

        from towaflow.database import Database
        from towaflow.database.core import create_database
        from towaflow.database.seeds import (
            ANTIGRAVITY_COMPOSE_YAML_POSIX,
            ANTIGRAVITY_COMPOSE_YAML_WINDOWS,
            antigravity_compose_yaml,
        )
        from towaflow.database.tables import ContainerProfileRow
        from towaflow.execution.compose_runtime import validate_compose_yaml

        self.assertEqual(antigravity_compose_yaml("linux"), ANTIGRAVITY_COMPOSE_YAML_POSIX)
        self.assertEqual(antigravity_compose_yaml("darwin"), ANTIGRAVITY_COMPOSE_YAML_POSIX)
        self.assertEqual(antigravity_compose_yaml("win32"), ANTIGRAVITY_COMPOSE_YAML_WINDOWS)

        for compose_yaml in (ANTIGRAVITY_COMPOSE_YAML_POSIX, ANTIGRAVITY_COMPOSE_YAML_WINDOWS):
            validate_compose_yaml(compose_yaml, "agent", work_directory=None)

        with tempfile.TemporaryDirectory() as tmpdir:
            win_db_path = Path(tmpdir) / "win-seed.db"
            with patch("towaflow.database.seeds.sys.platform", "win32"):
                create_database(win_db_path)
            win_db = Database(win_db_path)
            try:
                with win_db.read() as session:
                    win_profile = session.scalar(
                        select(ContainerProfileRow).where(ContainerProfileRow.name == "towaflow-antigravity")
                    )
                    assert win_profile is not None
                    self.assertIn('user: "0:0"', win_profile.compose_yaml)
                    self.assertIn("~/.gemini:/root/.gemini", win_profile.compose_yaml)
                    self.assertIn("~/.config/antigravity:/root/.config/antigravity", win_profile.compose_yaml)
            finally:
                win_db.close()

            posix_db_path = Path(tmpdir) / "posix-seed.db"
            with patch("towaflow.database.seeds.sys.platform", "linux"):
                create_database(posix_db_path)
            posix_db = Database(posix_db_path)
            try:
                with posix_db.read() as session:
                    posix_profile = session.scalar(
                        select(ContainerProfileRow).where(ContainerProfileRow.name == "towaflow-antigravity")
                    )
                    assert posix_profile is not None
                    self.assertNotIn('user: "0:0"', posix_profile.compose_yaml)
                    self.assertIn("~/.gemini:/home/towaflow/.gemini", posix_profile.compose_yaml)
                    self.assertIn(
                        "~/.config/antigravity:/home/towaflow/.config/antigravity",
                        posix_profile.compose_yaml,
                    )
            finally:
                posix_db.close()
