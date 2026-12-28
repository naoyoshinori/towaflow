"""Unit tests for AcpTransportBackend injection, ExecutionTarget fingerprinting, and container-mode helpers."""

from __future__ import annotations

import queue
import tempfile
import threading
import unittest
from pathlib import Path, PurePath, PurePosixPath
from typing import Any

import pytest

from towaflow.agents.acp.adapter import AcpAdapter
from towaflow.agents.acp.client import AcpClient, HostAcpClient
from towaflow.agents.acp.pool import AcpSessionPool
from towaflow.agents.acp.probe import probe_acp
from towaflow.agents.acp.session import AcpSession
from towaflow.agents.acp.session_setup import AUTH_REQUIRED_CODE, with_sign_in_hint
from towaflow.agents.contract import AgentSpec, ExecutionTarget, TurnObserver

pytestmark = pytest.mark.domain_agent_acl


class StubBackend:
    """In-memory AcpTransportBackend stub verifying transport-agnostic session and probe orchestration."""

    def __init__(
        self,
        *,
        argv,
        cwd: Path | None,
        execution_target: ExecutionTarget | None = None,
        mcp_enabled: bool = True,
        **_kwargs: Any,
    ) -> None:
        self.argv = tuple(argv)
        self.cwd = Path(cwd) if cwd is not None else None
        self.execution_target = execution_target or ExecutionTarget()
        self.mcp_enabled = mcp_enabled
        self.started = False
        self.stopped = False
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._inbox: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._next_id = 1

    @property
    def pid(self) -> int | None:
        return 4242 if self.started and not self.stopped else None

    @property
    def stderr_tail(self) -> str:
        return ""

    @property
    def runtime_cwd(self) -> PurePath:
        if self.execution_target.is_docker:
            return PurePosixPath("/home/towaflow")
        assert self.cwd is not None
        return self.cwd

    @property
    def is_container(self) -> bool:
        return self.execution_target.is_docker

    def start(self, *, cancel: threading.Event | None = None) -> None:
        _ = cancel
        self.started = True

    def stop(self, grace_sec: float = 2.0) -> None:
        _ = grace_sec
        self.stopped = True
        self._inbox.put(("eof", None))

    def alive(self) -> bool:
        return self.started and not self.stopped

    def reset_stderr(self) -> None:
        pass

    def descendant_pids(self) -> set[int]:
        return set()

    def has_external_children(self, baseline_pids: set[int] | None = None) -> bool:
        _ = baseline_pids
        return False

    def next_id(self) -> int:
        current = self._next_id
        self._next_id += 1
        return current

    def write(self, payload: dict[str, Any]) -> None:
        _ = payload

    def send_request(self, method: str, params: dict[str, Any]) -> int:
        self.calls.append((method, params))
        return self.next_id()

    def send_notification(self, method: str, params: dict[str, Any]) -> None:
        self.calls.append((method, params))

    def send_result(self, req_id: Any, result: Any) -> None:
        _ = (req_id, result)

    def send_error(self, req_id: Any, code: int, message: str) -> None:
        _ = (req_id, code, message)

    def poll_message(self, timeout: float = 0.2) -> tuple[str, Any] | None:
        try:
            return self._inbox.get(timeout=timeout)
        except queue.Empty:
            return None

    def call(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float = 30.0,
        on_update=None,
        cancel: threading.Event | None = None,
    ) -> Any:
        _ = (timeout, on_update, cancel)
        self.calls.append((method, params))
        if method == "initialize":
            return {
                "protocolVersion": 1,
                "agentInfo": {"name": "stub-agent", "version": "1.0"},
                "agentCapabilities": {"sessionCapabilities": {"close": {}}},
                "authMethods": [],
            }
        if method == "session/new":
            return {"sessionId": "sess-1", "configOptions": [], "modes": None}
        if method == "session/close":
            return {}
        return {}

    def mcp_servers_for(self, environment: dict[str, str]) -> list[dict[str, Any]]:
        _ = environment
        if not self.mcp_enabled:
            return []
        return [{"name": "towaflow", "command": "towaflow-runner", "args": ["mcp"], "env": []}]


class AcpBackendTests(unittest.TestCase):
    def test_host_acp_client_alias_matches_acp_client(self) -> None:
        self.assertIs(HostAcpClient, AcpClient)

    def test_session_uses_injected_backend_runtime_cwd_and_fingerprint(self) -> None:
        created: list[StubBackend] = []

        def factory(**kwargs: Any) -> StubBackend:
            backend = StubBackend(**kwargs)
            created.append(backend)
            return backend

        target_v1 = ExecutionTarget(
            mode="docker",
            container_profile_id=7,
            container_profile_name="dev",
            service="agent",
            compose_yaml_sha256="aaa",
        )
        target_v2 = ExecutionTarget(
            mode="docker",
            container_profile_id=7,
            container_profile_name="dev",
            service="agent",
            compose_yaml_sha256="bbb",
        )

        with tempfile.TemporaryDirectory() as tmp:
            cwd = Path(tmp)
            session = AcpSession(
                owner_key=("chat", 1),
                argv=("nonexistent-container-cli", "--acp"),
                cwd=cwd,
                agent_name="demo",
                owner_label="Agent 'demo'",
                execution_target=target_v1,
                backend_factory=factory,
            )
            session.start(session_id=None, session_settings={}, observer=TurnObserver())
            try:
                self.assertEqual(len(created), 1)
                self.assertEqual(session.runtime_cwd, PurePosixPath("/home/towaflow"))
                self.assertTrue(session.is_container)
                new_call = next(params for method, params in created[0].calls if method == "session/new")
                self.assertEqual(new_call["cwd"], "/home/towaflow")
                self.assertEqual(new_call["mcpServers"][0]["command"], "towaflow-runner")
                self.assertTrue(
                    session.matches(("nonexistent-container-cli", "--acp"), cwd, "sess-1", execution_target=target_v1)
                )
                self.assertFalse(
                    session.matches(("nonexistent-container-cli", "--acp"), cwd, "sess-1", execution_target=target_v2)
                )
                self.assertFalse(
                    session.matches(
                        ("nonexistent-container-cli", "--acp"), cwd, "sess-1", execution_target=ExecutionTarget()
                    )
                )
            finally:
                session.stop(close_session=False)

    def test_pool_evicts_idle_sessions_by_container_profile(self) -> None:
        def factory(**kwargs: Any) -> StubBackend:
            return StubBackend(**kwargs)

        pool = AcpSessionPool(backend_factory=factory)
        target = ExecutionTarget(
            mode="docker",
            container_profile_id=3,
            container_profile_name="dev-profile",
            service="agent",
            compose_yaml_sha256="sha1",
        )
        with tempfile.TemporaryDirectory() as tmp:
            session = pool.acquire(
                ("chat", 10),
                argv=("container-cli",),
                cwd=Path(tmp),
                session_id=None,
                session_settings={},
                agent_name="demo",
                owner_label="Agent 'demo'",
                observer=TurnObserver(),
                execution_target=target,
            )
            self.assertTrue(session.alive())
            evicted = pool.evict_idle_for_container_profile("dev-profile")
            self.assertEqual(evicted, 1)
            self.assertFalse(session.alive())
            pool.request_shutdown()

    def test_ensure_runnable_skips_host_path_lookup_in_docker_mode(self) -> None:
        adapter = AcpAdapter()
        spec = AgentSpec(name="claude", type="acp", command="definitely-not-installed-on-host", options="")
        docker_target = ExecutionTarget(mode="docker", container_profile_id=1, service="agent")
        adapter.ensure_runnable(spec, execution_target=docker_target)

    def test_probe_acp_uses_backend_factory_in_docker_mode(self) -> None:
        created: list[StubBackend] = []

        def factory(**kwargs: Any) -> StubBackend:
            backend = StubBackend(**kwargs)
            created.append(backend)
            return backend

        target = ExecutionTarget(mode="docker", container_profile_id=1, service="agent")
        result = probe_acp(
            "definitely-not-installed-on-host",
            "--acp",
            execution_target=target,
            backend_factory=factory,
        )
        self.assertTrue(result["ok"])
        self.assertEqual(result["result"]["agentInfo"]["name"], "stub-agent")
        self.assertIsNone(created[0].cwd)
        self.assertTrue(created[0].stopped)
        new_call = next(params for method, params in created[0].calls if method == "session/new")
        self.assertEqual(new_call["cwd"], "/home/towaflow")

    def test_with_sign_in_hint_container_wording(self) -> None:
        host_msg = with_sign_in_hint("unauthorized", AUTH_REQUIRED_CODE, [], container=False)
        docker_msg = with_sign_in_hint("unauthorized", AUTH_REQUIRED_CODE, [], container=True)
        self.assertIn("machine that runs TowaFlow", host_msg)
        self.assertIn("Container Profile", docker_msg)
