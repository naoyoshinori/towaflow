"""Backend scenario tests for Workspace container lifecycle, 409 active-Agent guards, RBAC, and ephemeral exceptions."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from towaflow.app import create_app
from towaflow.config.runtime import RuntimeConfig
from towaflow.database.core import create_database
from towaflow.database.tables import JobRow, WorkspaceRow
from towaflow.execution.workspace_containers import RunningWorkspaceContainer, WorkspaceContainerSpec
from towaflow.orchestration.chat_runtime import ChatExecution
from towaflow.orchestration.execution_target import directories_match
from towaflow.services.tokens import TokenService

pytestmark = [pytest.mark.domain_workspace, pytest.mark.fast]

PROFILE_A_YAML = """\
services:
  agent:
    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.1
    working_dir: /workspace
    volumes:
      - "${TOWAFLOW_WORK_DIR}:/workspace"
"""

PROFILE_B_YAML = """\
services:
  agent:
    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.2
    working_dir: /workspace
    volumes:
      - "${TOWAFLOW_WORK_DIR}:/workspace"
"""


class _FakeSession:
    """Minimal fake AcpSession for testing pool active/idle guards without spawning real subprocesses."""

    def __init__(
        self,
        *,
        workspace_name: str,
        profile_name: str,
        busy: bool = False,
        bg_activity: bool = False,
        open_tools: list[dict] | None = None,
    ) -> None:
        self.workspace_name = workspace_name
        self.execution_target = SimpleNamespace(container_profile_name=profile_name)
        self.busy = busy
        self._bg_activity = bg_activity
        self._open_tools = list(open_tools or [])
        self._alive = True
        self.stopped = False

    def alive(self) -> bool:
        return self._alive and not self.stopped

    def has_background_activity(self) -> bool:
        return self._bg_activity

    def open_background_tools(self) -> list[dict]:
        return list(self._open_tools)

    def stop(self, grace_sec: float = 2.0, *, close_session: bool = True) -> None:
        _ = (grace_sec, close_session)
        self.stopped = True
        self._alive = False


class WorkspaceContainerApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.work_a = self.root / "work-a"
        self.work_a.mkdir()
        self.work_b = self.root / "work-b"
        self.work_b.mkdir()
        create_database(self.home / "towaflow.db")
        self.launch_token = "test-launch-token-ws-containers"
        config = RuntimeConfig(home=self.home, launch_token=self.launch_token)
        self.app = create_app(config=config)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        self.admin_headers = {"Authorization": f"Bearer {self.launch_token}"}

        # Create a custom container profile and two workspaces (docker + host).
        r = self.client.post(
            "/api/v1/container-profiles",
            headers=self.admin_headers,
            json={
                "name": "prof-a",
                "display_name": "Profile A",
                "service": "agent",
                "compose_yaml": PROFILE_A_YAML,
            },
        )
        self.assertEqual(r.status_code, 201, r.text)
        r = self.client.post(
            "/api/v1/container-profiles",
            headers=self.admin_headers,
            json={
                "name": "prof-b",
                "display_name": "Profile B",
                "service": "agent",
                "compose_yaml": PROFILE_B_YAML,
            },
        )
        self.assertEqual(r.status_code, 201, r.text)

        r = self.client.post(
            "/api/v1/workspaces",
            headers=self.admin_headers,
            json={
                "name": "docker-ws",
                "display_name": "Docker WS",
                "work_directory": str(self.work_a),
                "execution_mode": "docker",
                "container_profile_name": "prof-a",
            },
        )
        self.assertEqual(r.status_code, 201, r.text)
        r = self.client.post(
            "/api/v1/workspaces",
            headers=self.admin_headers,
            json={
                "name": "host-ws",
                "display_name": "Host WS",
                "work_directory": str(self.work_a),
                "execution_mode": "host",
            },
        )
        self.assertEqual(r.status_code, 201, r.text)

        tokens = TokenService(self.app.state.database)
        user_tok = tokens.create(name="user-tok", role="user", workspaces=["docker-ws", "host-ws"])
        viewer_tok = tokens.create(name="viewer-tok", role="viewer", workspaces=["docker-ws", "host-ws"])
        self.user_headers = {"Authorization": f"Bearer {user_tok.secret}"}
        self.viewer_headers = {"Authorization": f"Bearer {viewer_tok.secret}"}

    def _seed_running_container(self, workspace_name: str = "docker-ws", *, is_running: bool = True) -> MagicMock:
        manager = self.app.state.workspace_containers
        with self.app.state.database.read() as session:
            from sqlalchemy import select

            ws = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == workspace_name))
            assert ws is not None
            ws_id = ws.id
        fake_compose = MagicMock()
        fake_compose.is_service_running.return_value = is_running
        spec = WorkspaceContainerSpec(
            workspace_id=ws_id,
            workspace_name=workspace_name,
            container_profile_name="prof-a",
            compose_yaml=PROFILE_A_YAML,
            compose_yaml_sha256=hashlib.sha256(PROFILE_A_YAML.encode("utf-8")).hexdigest(),
            service="agent",
            work_directory=self.work_a,
        )
        entry = RunningWorkspaceContainer(
            workspace_id=ws_id,
            workspace_name=workspace_name,
            project_name=f"towaflow-ws-{ws_id}",
            service="agent",
            container_profile_name="prof-a",
            work_directory=str(self.work_a.resolve()),
            config_fingerprint=spec.fingerprint(),
            compose=fake_compose,
        )
        with manager._lock:
            manager._containers[workspace_name] = entry
        return fake_compose

    def test_workspace_status_fields_and_destroy_endpoint_rbac_idempotency_and_audit(self) -> None:
        # Host workspace returns container_state=None; Docker workspace starts stopped.
        listed = self.client.get("/api/v1/workspaces", headers=self.admin_headers)
        self.assertEqual(listed.status_code, 200)
        by_name = {item["name"]: item for item in listed.json()["items"]}
        self.assertIsNone(by_name["host-ws"]["container_state"])
        self.assertFalse(by_name["host-ws"]["container_active"])
        self.assertEqual(by_name["docker-ws"]["container_state"], "stopped")
        self.assertFalse(by_name["docker-ws"]["container_active"])

        # RBAC: viewer and user receive 403 on DELETE .../container.
        for headers in (self.viewer_headers, self.user_headers):
            res = self.client.delete("/api/v1/workspaces/docker-ws/container", headers=headers)
            self.assertEqual(res.status_code, 403)

        # Idempotent 204 when already stopped.
        res = self.client.delete("/api/v1/workspaces/docker-ws/container", headers=self.admin_headers)
        self.assertEqual(res.status_code, 204)

        # Seed a running container and verify list endpoint does NOT invoke Docker CLI (`is_service_running`).
        fake_compose = self._seed_running_container("docker-ws", is_running=True)
        listed = self.client.get("/api/v1/workspaces", headers=self.admin_headers)
        by_name = {item["name"]: item for item in listed.json()["items"]}
        self.assertEqual(by_name["docker-ws"]["container_state"], "running")
        fake_compose.is_service_running.assert_not_called()

        # Destroy with an idle resident ACP session: succeeds, stops idle session, downs container, logs audit.
        idle_sess = _FakeSession(workspace_name="docker-ws", profile_name="prof-a", busy=False, bg_activity=False)
        with self.app.state.acp_pool._lock:
            self.app.state.acp_pool._sessions[("chat", 101)] = idle_sess

        res = self.client.delete("/api/v1/workspaces/docker-ws/container", headers=self.admin_headers)
        self.assertEqual(res.status_code, 204)
        self.assertTrue(idle_sess.stopped)
        fake_compose.down.assert_called_once()
        detail = self.client.get("/api/v1/workspaces/docker-ws", headers=self.admin_headers).json()
        self.assertEqual(detail["container_state"], "stopped")

        # Audit event recorded.
        audit = self.client.get("/api/v1/audit?kind=workspace.container_destroyed", headers=self.admin_headers).json()
        self.assertEqual(len(audit["items"]), 1)
        self.assertEqual(audit["items"][0]["detail"]["workspace_name"], "docker-ws")

    def test_active_chat_background_and_job_reject_all_protected_mutations_with_409(self) -> None:
        def assert_all_protected_return_409() -> None:
            # 1. Destroy container
            r = self.client.delete("/api/v1/workspaces/docker-ws/container", headers=self.admin_headers)
            self.assertEqual(r.status_code, 409, r.text)
            # 2. Change work_directory (both admin and user)
            for headers in (self.admin_headers, self.user_headers):
                r = self.client.patch(
                    "/api/v1/workspaces/docker-ws",
                    headers=headers,
                    json={"work_directory": str(self.work_b)},
                )
                self.assertEqual(r.status_code, 409, r.text)
            # 3. Change execution_mode
            r = self.client.patch(
                "/api/v1/workspaces/docker-ws",
                headers=self.admin_headers,
                json={"execution_mode": "host"},
            )
            self.assertEqual(r.status_code, 409, r.text)
            # 4. Change container_profile_name
            r = self.client.patch(
                "/api/v1/workspaces/docker-ws",
                headers=self.admin_headers,
                json={"container_profile_name": "prof-b"},
            )
            self.assertEqual(r.status_code, 409, r.text)
            # 5. Archive workspace
            r = self.client.patch(
                "/api/v1/workspaces/docker-ws",
                headers=self.admin_headers,
                json={"archived": True},
            )
            self.assertEqual(r.status_code, 409, r.text)
            # 6. Update referenced ContainerProfile compose_yaml / service
            r = self.client.patch(
                "/api/v1/container-profiles/prof-a",
                headers=self.admin_headers,
                json={"compose_yaml": PROFILE_B_YAML},
            )
            self.assertEqual(r.status_code, 409, r.text)
            # 7. Delete referenced ContainerProfile
            r = self.client.delete("/api/v1/container-profiles/prof-a", headers=self.admin_headers)
            self.assertEqual(r.status_code, 409, r.text)

            # Non-runtime metadata edits still succeed while active!
            r = self.client.patch(
                "/api/v1/workspaces/docker-ws",
                headers=self.admin_headers,
                json={"display_name": "Docker WS Renamed"},
            )
            self.assertEqual(r.status_code, 200, r.text)
            r = self.client.patch(
                "/api/v1/container-profiles/prof-a",
                headers=self.admin_headers,
                json={"display_name": "Profile A Renamed"},
            )
            self.assertEqual(r.status_code, 200, r.text)

        fake_compose = self._seed_running_container("docker-ws")

        # Case A: Reserved/running Chat turn in ChatAgentRuntime (before session even enters pool)
        with self.app.state.chat_agent._guard:
            self.app.state.chat_agent._executions[("chat", "docker-ws", 1)] = ChatExecution("docker-ws", 1)
        try:
            detail = self.client.get("/api/v1/workspaces/docker-ws", headers=self.admin_headers).json()
            self.assertTrue(detail["container_active"])
            assert_all_protected_return_409()
        finally:
            with self.app.state.chat_agent._guard:
                self.app.state.chat_agent._executions.pop(("chat", "docker-ws", 1), None)

        # Case B: Busy ACP session
        busy_sess = _FakeSession(workspace_name="docker-ws", profile_name="prof-a", busy=True)
        with self.app.state.acp_pool._lock:
            self.app.state.acp_pool._sessions[("chat", 201)] = busy_sess
        try:
            assert_all_protected_return_409()
        finally:
            with self.app.state.acp_pool._lock:
                self.app.state.acp_pool._sessions.pop(("chat", 201), None)

        # Case C: Background activity in ACP session (even when not busy)
        bg_sess = _FakeSession(workspace_name="docker-ws", profile_name="prof-a", busy=False, bg_activity=True)
        with self.app.state.acp_pool._lock:
            self.app.state.acp_pool._sessions[("chat", 202)] = bg_sess
        try:
            assert_all_protected_return_409()
        finally:
            with self.app.state.acp_pool._lock:
                self.app.state.acp_pool._sessions.pop(("chat", 202), None)

        # Case D: Active Job in database (running / verifying / user_input_required)
        task = self.client.post(
            "/api/v1/workspaces/docker-ws/tasks",
            headers=self.admin_headers,
            json={"title": "Task 1", "content": "Do work"},
        ).json()
        job = self.client.post(
            "/api/v1/workspaces/docker-ws/jobs",
            headers=self.admin_headers,
            json={"task_number": task["number"], "queue_number": 1},
        ).json()
        for active_state in ("running", "verifying", "user_input_required"):
            with self.app.state.database.transaction() as session:
                from sqlalchemy import select

                ws = session.scalar(select(WorkspaceRow).where(WorkspaceRow.name == "docker-ws"))
                assert ws is not None
                job_row = session.scalar(
                    select(JobRow).where(JobRow.workspace_id == ws.id, JobRow.number == job["number"])
                )
                assert job_row is not None
                job_row.state = active_state
            assert_all_protected_return_409()

        # Verify container was never destroyed during any rejected mutation.
        fake_compose.down.assert_not_called()

    def test_idle_workspace_settings_archive_and_profile_mutations_destroy_container(self) -> None:
        # 1. user role changes work_directory -> destroys running container and idle sessions
        fake_compose = self._seed_running_container("docker-ws")
        idle_sess = _FakeSession(workspace_name="docker-ws", profile_name="prof-a")
        with self.app.state.acp_pool._lock:
            self.app.state.acp_pool._sessions[("chat", 301)] = idle_sess

        r = self.client.patch(
            "/api/v1/workspaces/docker-ws",
            headers=self.user_headers,
            json={"work_directory": str(self.work_b)},
        )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["container_state"], "stopped")
        self.assertTrue(idle_sess.stopped)
        fake_compose.down.assert_called_once()

        # 2. ContainerProfile compose_yaml update -> destroys referencing workspace's container
        fake_compose_2 = self._seed_running_container("docker-ws")
        r = self.client.patch(
            "/api/v1/container-profiles/prof-a",
            headers=self.admin_headers,
            json={"compose_yaml": PROFILE_B_YAML},
        )
        self.assertEqual(r.status_code, 200, r.text)
        fake_compose_2.down.assert_called_once()
        self.assertEqual(
            self.client.get("/api/v1/workspaces/docker-ws", headers=self.admin_headers).json()["container_state"],
            "stopped",
        )

        # 3. Archive workspace -> destroys running container
        fake_compose_3 = self._seed_running_container("docker-ws")
        r = self.client.patch(
            "/api/v1/workspaces/docker-ws",
            headers=self.user_headers,
            json={"archived": True},
        )
        self.assertEqual(r.status_code, 200, r.text)
        fake_compose_3.down.assert_called_once()

        # Unarchive, seed container again, then delete ContainerProfile -> destroys running container
        self.client.patch("/api/v1/workspaces/docker-ws", headers=self.user_headers, json={"archived": False})
        fake_compose_4 = self._seed_running_container("docker-ws")
        r = self.client.delete("/api/v1/container-profiles/prof-a", headers=self.admin_headers)
        self.assertEqual(r.status_code, 204)
        fake_compose_4.down.assert_called_once()

    def test_probe_workspace_agent_and_queue_override_keep_ephemeral_mode(self) -> None:
        # Register an ACP agent tool.
        r = self.client.post(
            "/api/v1/agent-tools",
            headers=self.admin_headers,
            json={"name": "probe-acp", "display_name": "Probe ACP", "type": "acp", "config": {"command": "agy"}},
        )
        self.assertEqual(r.status_code, 201, r.text)

        fake_compose = self._seed_running_container("docker-ws")
        captured: list[dict] = []

        def fake_probe_acp(command, options, **kwargs):
            captured.append(kwargs)
            return {"ok": True, "message": None, "result": {"agentInfo": {"name": "agy"}}}

        with (
            patch("towaflow.orchestration.execution_target.docker_compose_available", return_value=True),
            patch("towaflow.orchestration.execution_target.probe_acp", side_effect=fake_probe_acp),
        ):
            r = self.client.post(
                "/api/v1/workspaces/docker-ws/probe-agent",
                headers=self.admin_headers,
                json={"agent_tool_name": "probe-acp"},
            )
        self.assertEqual(r.status_code, 200, r.text)
        self.assertTrue(r.json()["ok"])
        self.assertFalse(captured[0]["execution_target"].use_workspace_container)
        # Running workspace container untouched.
        fake_compose.down.assert_not_called()

        # Verify Queue work_directory override resolves to use_workspace_container=False.
        self.assertTrue(directories_match(self.work_a, self.work_a))
        self.assertFalse(directories_match(self.work_a, self.work_b))


if __name__ == "__main__":
    unittest.main()
