"""Live Docker Compose E2E tests building a test-only runner image and exercising containerized ACP execution."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import pytest

from towaflow.agents.acp.pool import AcpSessionPool
from towaflow.agents.factory import AgentAdapterFactory
from towaflow.database import Database
from towaflow.database.core import create_database
from towaflow.execution.compose_runtime import probe_compose_profile
from towaflow.execution.process_registry import ProcessRegistry
from towaflow.execution.process_runner import EnvPolicy, ProcessRunner
from towaflow.orchestration.agent_runtime import AgentRuntime
from towaflow.orchestration.agent_turns import AgentTurns
from towaflow.orchestration.chat_runtime import ChatAgentRuntime
from towaflow.orchestration.execution_target import make_acp_backend_factory
from towaflow.orchestration.turn_mcp import TurnMcpDispatcher
from towaflow.services.agent_requests import AgentRequestService
from towaflow.services.agent_tools import AgentToolService
from towaflow.services.chats import ChatService
from towaflow.services.container_profiles import ContainerProfileService
from towaflow.services.jobs import JobService
from towaflow.services.knowledge import KnowledgeService
from towaflow.services.presets import PresetService
from towaflow.services.queues import QueueService
from towaflow.services.system_settings import SystemSettingsService
from towaflow.services.tasks import TaskService
from towaflow.services.workspaces import WorkspaceService

pytestmark = [pytest.mark.deep, pytest.mark.requires_docker, pytest.mark.domain_agent_acl]

REPO_ROOT = Path(__file__).resolve().parents[2]
E2E_PYTHON_BASE = os.environ.get("TOWAFLOW_E2E_BASE_IMAGE", "python:3.12-slim")
E2E_IMAGE_TAG = "towaflow-runner-e2e:test"


def _prepare_wheels(dest_dir: Path) -> None:
    """Populate ``dest_dir`` with ``towaflow-runtime`` and ``towaflow-runner`` wheels for the test image."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    wheel_dir_env = os.environ.get("TOWAFLOW_E2E_WHEEL_DIR")
    if wheel_dir_env:
        wheel_dir = Path(wheel_dir_env)
        if not wheel_dir.is_dir():
            raise AssertionError(f"TOWAFLOW_E2E_WHEEL_DIR does not exist: {wheel_dir}")
        runtime_wheels = sorted(wheel_dir.glob("towaflow_runtime-*.whl"))
        runner_wheels = sorted(wheel_dir.glob("towaflow_runner-*.whl"))
        if not runtime_wheels or not runner_wheels:
            raise AssertionError(
                f"TOWAFLOW_E2E_WHEEL_DIR ({wheel_dir}) must contain both towaflow_runtime-*.whl "
                f"and towaflow_runner-*.whl (found: {[p.name for p in sorted(wheel_dir.glob('*.whl'))]})"
            )
        shutil.copy2(runtime_wheels[-1], dest_dir / runtime_wheels[-1].name)
        shutil.copy2(runner_wheels[-1], dest_dir / runner_wheels[-1].name)
        return

    runtime_repo = REPO_ROOT.parent / "towaflow-runtime"
    runner_repo = REPO_ROOT.parent / "towaflow-runner"
    if (runtime_repo / "pyproject.toml").is_file() and (runner_repo / "pyproject.toml").is_file():
        built = subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--no-deps",
                "--wheel-dir",
                str(dest_dir),
                str(runtime_repo),
                str(runner_repo),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if built.returncode != 0:
            raise AssertionError(f"pip wheel for sibling packages failed:\n{built.stdout}\n{built.stderr}")
        if not list(dest_dir.glob("towaflow_runtime-*.whl")) or not list(dest_dir.glob("towaflow_runner-*.whl")):
            raise AssertionError(
                f"Expected built wheels in {dest_dir}, found: {[p.name for p in sorted(dest_dir.glob('*'))]}"
            )
        return

    raise AssertionError(
        "Cannot locate towaflow-runtime and towaflow-runner wheels for Docker E2E. "
        "Set TOWAFLOW_E2E_WHEEL_DIR to a directory containing both .whl files, "
        "set TOWAFLOW_E2E_IMAGE to a prebuilt runner image, "
        "or check out sibling repositories at ../towaflow-runtime and ../towaflow-runner."
    )


# Fake ACP script baked into the E2E test image (mirroring real container-only ACP CLIs).
FAKE_CONTAINER_ACP = """\
#!/usr/bin/env python3
import http.client, json, os, subprocess, sys, time
from urllib.parse import urlsplit

mcp_env = {}
turn_count = 0

def _mcp_call(method, path, body=None):
    parts = urlsplit(mcp_env["TOWAFLOW_TURN_URL"])
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=10.0)
    headers = {"Authorization": f"Bearer {mcp_env['TOWAFLOW_TURN_TOKEN']}"}
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    conn.request(method, "/api/v1/agent-turn" + path, payload, headers)
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    conn.close()
    return resp.status, json.loads(raw) if raw else None

def _send(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\\n")
    sys.stdout.flush()

for raw in sys.stdin:
    line = raw.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    req_id = msg.get("id")
    if method == "initialize":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {
            "protocolVersion": 1,
            "agentInfo": {"name": "fake-container-acp", "version": "1.0"},
            "agentCapabilities": {"sessionCapabilities": {"close": {}}},
        }})
    elif method == "session/new":
        servers = (msg.get("params") or {}).get("mcpServers") or []
        if servers:
            mcp_env = {e["name"]: e["value"] for e in servers[0].get("env", [])}
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": "docker-e2e-s1"}})
    elif method == "session/prompt":
        turn_count += 1
        prompt_text = ((msg.get("params") or {}).get("prompt") or [{}])[0].get("text", "")
        if "MCP_TEST" in prompt_text:
            st_t, task = _mcp_call("POST", "/tasks", {"title": "Container Task", "content": "from docker"})
            st_l, listed = _mcp_call("GET", "/tasks")
            st_u, _ = _mcp_call(
                "PATCH",
                f"/tasks/{task.get('number')}",
                {"expected_version": task.get("version"), "status": "in_progress"},
            )
            marker = ""
            if os.path.isfile("/workspace/host-marker.txt"):
                marker = open("/workspace/host-marker.txt", encoding="utf-8").read().strip()
            reply = (
                f"cwd={os.getcwd()} marker={marker} "
                f"task={st_t}:{task.get('number')} list={st_l}:{listed.get('total')} patch={st_u}"
            )
        elif "BG_TEST" in prompt_text and turn_count == 1:
            subprocess.Popen([sys.executable, "-c", "import time; time.sleep(0.8)"], start_new_session=True)
            reply = "started background job"
        elif "CANCEL_TEST" in prompt_text:
            time.sleep(15.0)
            reply = "should have been cancelled"
        else:
            reply = f"followup={turn_count} cwd={os.getcwd()} prompt={prompt_text[:40]}"
        _send({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {
                "sessionId": "docker-e2e-s1",
                "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": reply}},
            },
        })
        _send({"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}})
    elif method == "session/close":
        _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
    elif req_id is not None:
        _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
"""


class DockerComposeAcpE2ETests(unittest.TestCase):
    volume_name: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        override_image = os.environ.get("TOWAFLOW_E2E_IMAGE")
        with tempfile.TemporaryDirectory(prefix="towaflow-e2e-img-") as img_ctx:
            ctx = Path(img_ctx)
            (ctx / "fake-acp").write_text(FAKE_CONTAINER_ACP, encoding="utf-8")
            if override_image:
                (ctx / "Dockerfile").write_text(
                    f"FROM {override_image}\n"
                    "USER root\n"
                    "COPY fake-acp /usr/local/bin/fake-acp\n"
                    "RUN chmod +x /usr/local/bin/fake-acp\n"
                    "USER towaflow\n",
                    encoding="utf-8",
                )
            else:
                _prepare_wheels(ctx / "wheels")
                (ctx / "Dockerfile").write_text(
                    f"FROM {E2E_PYTHON_BASE}\n"
                    "COPY wheels/*.whl /tmp/wheels/\n"
                    "RUN pip install --no-cache-dir"
                    " /tmp/wheels/towaflow_runtime-*.whl"
                    " /tmp/wheels/towaflow_runner-*.whl \\\n"
                    "    && rm -rf /tmp/wheels \\\n"
                    "    && groupadd --gid 1000 towaflow \\\n"
                    "    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash towaflow \\\n"
                    "    && mkdir -p /home/towaflow /workspace \\\n"
                    "    && chown -R towaflow:towaflow /home/towaflow /workspace\n"
                    "COPY fake-acp /usr/local/bin/fake-acp\n"
                    "RUN chmod +x /usr/local/bin/fake-acp\n"
                    "USER towaflow\n"
                    "WORKDIR /home/towaflow\n",
                    encoding="utf-8",
                )
            build = subprocess.run(
                ["docker", "build", "-t", E2E_IMAGE_TAG, "."],
                cwd=ctx,
                capture_output=True,
                text=True,
                timeout=300,
                check=False,
            )
            if build.returncode != 0:
                raise AssertionError(f"docker build test image failed:\n{build.stdout}\n{build.stderr}")

        cls.volume_name = f"towaflow_e2e_vol_{os.urandom(4).hex()}"
        subprocess.run(["docker", "volume", "create", cls.volume_name], check=True, capture_output=True)
        # Seed a marker file inside the named volume to verify teardown never passes -v.
        subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "--user",
                "0:0",
                "-v",
                f"{cls.volume_name}:/persist",
                E2E_IMAGE_TAG,
                "python3",
                "-c",
                "open('/persist/keep.txt', 'w').write('preserved')",
            ],
            check=True,
            capture_output=True,
        )

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.volume_name:
            subprocess.run(["docker", "volume", "rm", "-f", cls.volume_name], capture_output=True, check=False)

    def _compose_yaml(self) -> str:
        return (
            "services:\n"
            "  agent:\n"
            f"    image: {E2E_IMAGE_TAG}\n"
            "    working_dir: /workspace\n"
            "    volumes:\n"
            '      - "${TOWAFLOW_WORK_DIR}:/workspace"\n'
            f"      - {self.volume_name}:/persist\n"
            "volumes:\n"
            f"  {self.volume_name}:\n"
            "    external: true\n"
        )

    def _isolated_compose_yaml(self) -> str:
        return f"services:\n  agent:\n    image: {E2E_IMAGE_TAG}\n"

    def _assert_volume_preserved(self) -> None:
        check = subprocess.run(
            [
                "docker",
                "run",
                "--rm",
                "-v",
                f"{self.volume_name}:/persist",
                E2E_IMAGE_TAG,
                "python3",
                "-c",
                "print(open('/persist/keep.txt').read())",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(check.stdout.strip(), "preserved")

    def test_real_docker_profile_probe_chat_mcp_background_cancel_and_job(self) -> None:
        compose_yaml = self._compose_yaml()

        # 1) Profile probes verify dynamic runner.hello cwd for /workspace and isolated /home/towaflow.
        probe = probe_compose_profile(compose_yaml, "agent")
        self.assertTrue(probe["ok"], probe)
        self.assertEqual(probe["result"]["protocol_version"], 1)
        self.assertEqual(probe["result"]["cwd"], "/workspace")

        iso_probe = probe_compose_profile(self._isolated_compose_yaml(), "agent")
        self.assertTrue(iso_probe["ok"], iso_probe)
        self.assertEqual(iso_probe["result"]["cwd"], "/home/towaflow")

        with tempfile.TemporaryDirectory(prefix="towaflow-docker-e2e-") as tmp:
            root = Path(tmp)
            root.chmod(0o755)
            home = root / "home"
            home.mkdir()
            work = root / "work"
            work.mkdir()
            work.chmod(0o777)
            (work / "host-marker.txt").write_text("from-host-work-dir\n", encoding="utf-8")

            create_database(home / "towaflow.db")
            db = Database(home / "towaflow.db")
            self.addCleanup(db.close)

            registry = ProcessRegistry(db)
            requests = AgentRequestService(db)
            turns = AgentTurns(requests)
            tasks = TaskService(db)
            knowledge = KnowledgeService(db)
            profiles = ContainerProfileService(db, towaflow_home=home)
            workspaces = WorkspaceService(db)
            agent_tools = AgentToolService(db)
            chats = ChatService(db)
            presets = PresetService(db)
            queues = QueueService(db)
            jobs = JobService(db)
            system_settings = SystemSettingsService(db)

            profiles.create(
                name="e2e-runner",
                display_name="E2E Runner",
                service="agent",
                compose_yaml=compose_yaml,
            )
            workspaces.create(
                name="alpha",
                display_name="Alpha",
                work_directory=str(work),
                execution_mode="docker",
                container_profile_name="e2e-runner",
            )
            agent_tools.create(
                name="fake-acp",
                display_name="Fake ACP",
                type="acp",
                command="fake-acp",
                options="",
            )

            dispatcher = TurnMcpDispatcher(tasks=tasks, knowledge=knowledge)
            backend_factory = make_acp_backend_factory(mcp_handler=dispatcher.dispatch, towaflow_home=home)
            env_policy = EnvPolicy()
            runner = ProcessRunner(registry=registry, env_policy=env_policy)
            acp_pool = AcpSessionPool(
                registry=registry,
                credentials=turns.credentials,
                env_policy=env_policy,
                backend_factory=backend_factory,
            )

            def _shutdown_pool() -> None:
                acp_pool.request_shutdown()
                acp_pool.wait_for_shutdown(time.monotonic() + 20.0)

            self.addCleanup(_shutdown_pool)
            factory = AgentAdapterFactory(
                runner=runner,
                registry=registry,
                credentials=turns.credentials,
                acp_pool=acp_pool,
                system_settings=system_settings,
            )
            chat_rt = ChatAgentRuntime(db, turns=turns, factory=factory)
            job_rt = AgentRuntime(db, turns=turns, factory=factory, requests=requests)

            # 2) Chat turn with MCP Task create/list/patch calls inside real container.
            chat1 = chats.create("alpha", agent_tool_name="fake-acp")
            plan1 = chat_rt.check("alpha", chat1.number, "MCP_TEST")
            t1 = chat_rt.start(plan1)
            t1.join(timeout=60.0)
            self.assertFalse(t1.is_alive())
            msgs1 = [m.content for m in chats.messages("alpha", chat1.number) if m.role == "assistant"]
            self.assertTrue(
                any(
                    "cwd=/workspace" in m
                    and "marker=from-host-work-dir" in m
                    and "task=200:" in m
                    and "list=200:1" in m
                    and "patch=200" in m
                    for m in msgs1
                ),
                msgs1,
            )
            self.assertTrue(
                any(t.title == "Container Task" and t.status == "in_progress" for t in tasks.list("alpha").items)
            )

            # 3) Chat turn with background process wait + automatic follow-up.
            chat2 = chats.create("alpha", agent_tool_name="fake-acp")
            plan2 = chat_rt.check("alpha", chat2.number, "BG_TEST")
            t2 = chat_rt.start(plan2)
            t2.join(timeout=60.0)
            self.assertFalse(t2.is_alive())
            all_msgs2 = chats.messages("alpha", chat2.number)
            self.assertTrue(any(m.kind == "auto_followup" for m in all_msgs2), all_msgs2)
            self.assertTrue(any(m.role == "assistant" and "followup=2" in m.content for m in all_msgs2), all_msgs2)

            # 4) Cancel stops running containerized turn and tears down cleanly.
            chat3 = chats.create("alpha", agent_tool_name="fake-acp")
            plan3 = chat_rt.check("alpha", chat3.number, "CANCEL_TEST")
            t3 = chat_rt.start(plan3)
            threading.Timer(1.0, lambda: chat_rt.cancel("alpha", chat3.number)).start()
            t3.join(timeout=30.0)
            self.assertFalse(t3.is_alive())
            self.assertFalse(acp_pool.has_session(("chat", chat3.id)))

            # 5) Job turn executes in a fresh container and tears down immediately when finished.
            preset = presets.create(name="e2e-preset", agent_tool_name="fake-acp")
            queue = queues.list("alpha")[0]
            queues.update("alpha", queue.number, preset_id=preset.id)
            task = tasks.create("alpha", title="Job Docker Task", content="MCP_TEST")
            job = jobs.create("alpha", task_number=task.number, queue_number=queue.number, preset_id=preset.id)
            queues.start("alpha", queue.number)
            started_job = jobs.begin_next("alpha", queue.number)
            self.assertIsNotNone(started_job)
            job_res = job_rt.execute("alpha", job.number)
            self.assertTrue(job_res.ok, job_res)
            self.assertIn("cwd=/workspace", job_res.stdout)
            self.assertIn("marker=from-host-work-dir", job_res.stdout)
            self.assertFalse(acp_pool.has_session(("job", job.id)))

            # Stop all resident chat containers cleanly and assert named volume survived untouched!
            acp_pool.request_shutdown()
            remaining = acp_pool.wait_for_shutdown(time.monotonic() + 20.0)
            self.assertEqual(remaining, [])
            self._assert_volume_preserved()
