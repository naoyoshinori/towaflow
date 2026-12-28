"""Docker-free unit tests for WorkspaceContainerManager, resident compose overrides, and exec-mode ACP client."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

import pytest
import yaml

from towaflow.agents.acp.client import AcpStartError
from towaflow.agents.acp.docker_client import DockerComposeAcpClient
from towaflow.database import Database
from towaflow.database.core import create_database
from towaflow.execution.compose_runtime import (
    ComposeError,
    build_override,
)
from towaflow.execution.process_registry import ProcessRegistry
from towaflow.execution.workspace_containers import (
    WorkspaceContainerBusyError,
    WorkspaceContainerManager,
    WorkspaceContainerSpec,
    workspace_compose_project_name,
)
from towaflow.orchestration.execution_target import directories_match

pytestmark = [pytest.mark.domain_agent_acl, pytest.mark.quick]

VALID_COMPOSE = """\
services:
  agent:
    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.1
    working_dir: /workspace
    volumes:
      - "${TOWAFLOW_WORK_DIR}:/workspace"
"""

UPDATED_COMPOSE = """\
services:
  agent:
    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.2
    working_dir: /workspace
    volumes:
      - "${TOWAFLOW_WORK_DIR}:/workspace"
"""


def _write_fake_docker_for_workspace(
    folder: Path,
    log_file: Path,
    state_file: Path,
    *,
    hello_cwd: str = "/workspace",
) -> Path:
    """Create a stateful fake ``docker`` CLI supporting ``pull``, ``up -d``, ``ps``, ``exec -T``, ``run``, ``down``."""
    script = folder / "docker"
    body = f"""#!{sys.executable}
import json, os, pathlib, subprocess, sys

LOG = pathlib.Path({str(log_file)!r})
STATE = pathlib.Path({str(state_file)!r})
args = sys.argv[1:]

def load_state():
    if not STATE.exists():
        return {{}}
    return json.loads(STATE.read_text(encoding="utf-8"))

def save_state(data):
    STATE.write_text(json.dumps(data), encoding="utf-8")

# Parse project name, compose files, and subcommand after `compose`
project = None
compose_files = []
sub = None
i = 1
while i < len(args):
    tok = args[i]
    if tok in ("-p", "--project-name"):
        project = args[i + 1]
        i += 2
        continue
    if tok in ("-f", "--file"):
        compose_files.append(args[i + 1])
        i += 2
        continue
    sub = tok
    break

override_content = None
if len(compose_files) >= 2 and pathlib.Path(compose_files[1]).is_file():
    override_content = pathlib.Path(compose_files[1]).read_text(encoding="utf-8")

with LOG.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{
        "argv": args,
        "sub": sub,
        "project": project,
        "compose_files": compose_files,
        "work_dir_env": os.environ.get("TOWAFLOW_WORK_DIR"),
        "override": override_content,
    }}) + "\\n")

if args[:2] == ["compose", "version"]:
    print("Docker Compose version v2.99.0")
    sys.exit(0)

if sub == "pull":
    sys.exit(0)

if sub == "up":
    if "--wait" in args:
        sys.stderr.write("UNEXPECTED --wait flag\\n")
        sys.exit(98)
    data = load_state()
    data[project] = ["agent"]
    save_state(data)
    sys.exit(0)

if sub == "ps":
    data = load_state()
    for svc in data.get(project, []):
        print(svc)
    sys.exit(0)

if sub == "down":
    if "-v" in args or "--volumes" in args:
        sys.stderr.write("FORBIDDEN -v flag\\n")
        sys.exit(99)
    data = load_state()
    data.pop(project, None)
    save_state(data)
    sys.exit(0)

if sub in ("exec", "run"):
    if sub == "exec":
        data = load_state()
        if "agent" not in data.get(project, []):
            sys.stderr.write("service agent is not running\\n")
            sys.exit(1)
    env = dict(os.environ)
    host_work_dir = os.environ.get("TOWAFLOW_WORK_DIR")
    if host_work_dir:
        env["FAKE_DOCKER_HOST_WORK_DIR"] = host_work_dir
    env["FAKE_DOCKER_VIRTUAL_CWD"] = {hello_cwd!r}
    runner_bootstrap = (
        "import os\\n"
        "from towaflow_runner.worker import RunnerWorker\\n"
        "host_ws = os.environ.get('FAKE_DOCKER_HOST_WORK_DIR')\\n"
        "virt_cwd = os.environ.get('FAKE_DOCKER_VIRTUAL_CWD')\\n"
        "orig_hello = RunnerWorker._handle_hello\\n"
        "def _hello(self, req_id, params):\\n"
        "    orig_send = self._send_result\\n"
        "    def _override(rid, res):\\n"
        "        res = dict(res); res['cwd'] = virt_cwd\\n"
        "        return orig_send(rid, res)\\n"
        "    self._send_result = _override\\n"
        "    try:\\n"
        "        return orig_hello(self, req_id, params)\\n"
        "    finally:\\n"
        "        self._send_result = orig_send\\n"
        "orig_start = RunnerWorker._handle_acp_start\\n"
        "def _mapped(self, req_id, params):\\n"
        "    if host_ws and virt_cwd and params.get('cwd') == virt_cwd:\\n"
        "        params = {{**params, 'cwd': host_ws}}\\n"
        "    return orig_start(self, req_id, params)\\n"
        "RunnerWorker._handle_hello = _hello\\n"
        "RunnerWorker._handle_acp_start = _mapped\\n"
        "RunnerWorker().run()\\n"
    )
    proc = subprocess.run([sys.executable, "-u", "-c", runner_bootstrap], env=env)
    sys.exit(proc.returncode)

sys.exit(0)
"""
    script.write_text(body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


def _read_log(log_file: Path) -> list[dict[str, Any]]:
    if not log_file.exists():
        return []
    return [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]


class WorkspaceContainerUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.work = self.root / "work"
        self.work.mkdir()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        self.log_file = self.root / "docker.log"
        self.state_file = self.root / "docker-state.json"
        self.fake_docker = _write_fake_docker_for_workspace(self.bin_dir, self.log_file, self.state_file)
        create_database(self.home / "towaflow.db")
        self.db = Database(self.home / "towaflow.db")
        self.addCleanup(self.db.close)
        self.registry = ProcessRegistry(self.db)

    def _spec(
        self,
        *,
        workspace_id: int = 7,
        workspace_name: str = "alpha",
        compose_yaml: str = VALID_COMPOSE,
        work_directory: Path | None = None,
        profile_name: str = "towaflow-antigravity",
    ) -> WorkspaceContainerSpec:
        return WorkspaceContainerSpec(
            workspace_id=workspace_id,
            workspace_name=workspace_name,
            container_profile_name=profile_name,
            compose_yaml=compose_yaml,
            compose_yaml_sha256=hashlib.sha256(compose_yaml.encode("utf-8")).hexdigest(),
            service="agent",
            work_directory=work_directory,
            towaflow_home=self.home,
            docker_executable=str(self.fake_docker),
        )

    def test_build_override_resident_includes_standby_command_restart_no_and_labels(self) -> None:
        override = build_override(
            project_name="towaflow-ws-7",
            service="agent",
            filtered_env={"LANG": "C.UTF-8"},
            resident=True,
            workspace_name="alpha",
        )
        svc = override["services"]["agent"]
        self.assertTrue(svc["init"])
        self.assertEqual(svc["restart"], "no")
        self.assertEqual(svc["entrypoint"], ["/bin/sh", "-c"])
        self.assertEqual(len(svc["command"]), 1)
        self.assertIn("trap 'kill $pid", svc["command"][0])
        self.assertEqual(svc["labels"]["towaflow.scope"], "workspace")
        self.assertEqual(svc["labels"]["towaflow.workspace"], "alpha")
        self.assertEqual(svc["labels"]["towaflow.project"], "towaflow-ws-7")

    def test_on_demand_start_reuse_config_change_dead_detection_and_destroy(self) -> None:
        events: list[tuple[int, str, str]] = []
        manager = WorkspaceContainerManager(
            registry=self.registry,
            on_state_change=lambda ws_id, ws_name, st: events.append((ws_id, ws_name, st)),
            status_ttl_sec=0.0,
        )
        spec = self._spec(work_directory=self.work)

        # Initially stopped without invoking Docker CLI.
        self.assertEqual(manager.status("alpha", sync=False).state, "stopped")
        self.assertEqual(_read_log(self.log_file), [])

        # First ensure_running -> pull + up -d (no --wait), registers purpose="workspace".
        first = manager.ensure_running(spec)
        self.assertEqual(first.project_name, workspace_compose_project_name(7))
        self.assertEqual(manager.status("alpha", sync=False).state, "running")
        self.assertEqual(events, [(7, "alpha", "running")])
        temp_compose = first.compose.compose_files[0]
        self.assertTrue(temp_compose.is_file())

        entries = _read_log(self.log_file)
        subs = [e["sub"] for e in entries]
        self.assertEqual(subs, ["pull", "up"])
        parsed_override = yaml.safe_load(entries[1]["override"])
        self.assertEqual(parsed_override["services"]["agent"]["restart"], "no")

        # Second ensure_running with same spec reuses container (only `ps`, no second `up`).
        second = manager.ensure_running(spec)
        self.assertIs(first, second)
        subs = [e["sub"] for e in _read_log(self.log_file)]
        self.assertEqual(subs, ["pull", "up", "ps"])

        # Simulate external container kill -> ensure_running automatically runs down + pull + up.
        self.state_file.write_text("{}", encoding="utf-8")
        third = manager.ensure_running(spec)
        self.assertIsNot(third, first)
        self.assertFalse(temp_compose.exists())
        subs = [e["sub"] for e in _read_log(self.log_file)]
        self.assertEqual(subs, ["pull", "up", "ps", "ps", "down", "pull", "up"])

        # Config fingerprint change (new compose_yaml): busy callback blocks recreation.
        updated_spec = self._spec(compose_yaml=UPDATED_COMPOSE, work_directory=self.work)
        with self.assertRaises(WorkspaceContainerBusyError):
            manager.ensure_running(updated_spec, is_busy=lambda: True)

        # When idle, config change runs down -> pull -> up.
        fourth = manager.ensure_running(updated_spec, is_busy=lambda: False)
        self.assertIsNot(fourth, third)
        self.assertEqual(fourth.config_fingerprint, updated_spec.fingerprint())

        # Destroy removes container (never passing -v), deletes temp files, and is idempotent.
        temp_fourth = fourth.compose.compose_files[0]
        self.assertTrue(manager.destroy("alpha"))
        self.assertFalse(temp_fourth.exists())
        self.assertEqual(manager.status("alpha", sync=False).state, "stopped")
        self.assertFalse(manager.destroy("alpha"))
        self.assertEqual(events[-1], (7, "alpha", "stopped"))

    def test_host_work_directory_recreation_inode_change_recreates_container(self) -> None:
        manager = WorkspaceContainerManager(registry=self.registry)
        ws_dir = self.root / "recreated-ws"
        ws_dir.mkdir()
        first = manager.ensure_running(self._spec(work_directory=ws_dir))
        first_fp = first.config_fingerprint

        # Recreate directory at the exact same path -> inode changes on POSIX.
        shutil.rmtree(ws_dir)
        ws_dir.mkdir()
        second_spec = self._spec(work_directory=ws_dir)
        if second_spec.fingerprint() != first_fp:
            second = manager.ensure_running(second_spec)
            self.assertIsNot(second, first)
            subs = [e["sub"] for e in _read_log(self.log_file)]
            self.assertIn("down", subs)
        manager.destroy("alpha")

    def test_status_sync_reconciles_externally_stopped_container_while_non_sync_skips_docker(self) -> None:
        events: list[tuple[int, str, str]] = []
        manager = WorkspaceContainerManager(
            registry=self.registry,
            on_state_change=lambda ws_id, ws_name, st: events.append((ws_id, ws_name, st)),
            status_ttl_sec=0.0,
        )
        manager.ensure_running(self._spec(work_directory=self.work))
        self.log_file.write_text("", encoding="utf-8")

        # External stop
        self.state_file.write_text("{}", encoding="utf-8")

        # sync=False does not invoke Docker CLI (list endpoint fast path).
        self.assertEqual(manager.status("alpha", sync=False).state, "running")
        self.assertEqual(_read_log(self.log_file), [])

        # sync=True invokes `ps`, notices container is dead, runs `down`, and notifies stopped.
        self.assertEqual(manager.status("alpha", sync=True).state, "stopped")
        subs = [e["sub"] for e in _read_log(self.log_file)]
        self.assertEqual(subs, ["ps", "down"])
        self.assertEqual(events[-1], (7, "alpha", "stopped"))

    def test_check_work_directory_runs_before_up_and_before_every_exec(self) -> None:
        manager = WorkspaceContainerManager(registry=self.registry)
        missing_dir = self.root / "does-not-exist"
        with self.assertRaises(ComposeError):
            manager.ensure_running(self._spec(work_directory=missing_dir))
        self.assertEqual(_read_log(self.log_file), [])

        # Start container with an existing folder, then remove the folder before spawning exec.
        ws_dir = self.root / "vanishing"
        ws_dir.mkdir()
        running = manager.ensure_running(self._spec(work_directory=ws_dir))
        self.log_file.write_text("", encoding="utf-8")
        shutil.rmtree(ws_dir)

        with self.assertRaises(ComposeError):
            running.compose.spawn_exec_runner()
        # `docker compose exec` must never be invoked when the directory disappeared.
        self.assertEqual(_read_log(self.log_file), [])
        manager.destroy("alpha")

    def test_docker_compose_acp_client_exec_mode_keeps_container_alive_on_stop(self) -> None:
        manager = WorkspaceContainerManager(registry=self.registry)
        dummy_acp = self.root / "dummy_acp.py"
        dummy_acp.write_text(
            "import sys\nfor line in sys.stdin:\n    pass\n",
            encoding="utf-8",
        )
        client = DockerComposeAcpClient(
            [sys.executable, "-u", str(dummy_acp)],
            self.work,
            compose_yaml=VALID_COMPOSE,
            service="agent",
            owner_key=("chat", 1),
            mode="exec",
            workspace_containers=manager,
            workspace_id=7,
            workspace_name="alpha",
            container_profile_name="towaflow-antigravity",
            mcp_enabled=False,
            docker_executable=str(self.fake_docker),
        )
        client.start()
        self.assertEqual(client.project_name, "towaflow-ws-7")
        self.assertEqual(manager.status("alpha", sync=False).state, "running")
        client.stop()
        # Container stays running after exec client stops; no `down` was issued.
        self.assertEqual(manager.status("alpha", sync=False).state, "running")
        subs = [e["sub"] for e in _read_log(self.log_file)]
        self.assertIn("up", subs)
        self.assertIn("exec", subs)
        self.assertNotIn("down", subs)

        # Shutdown destroys all running Workspace containers.
        still = manager.destroy_all(time.monotonic() + 10.0)
        self.assertEqual(still, [])
        self.assertEqual(manager.status("alpha", sync=False).state, "stopped")
        self.assertIn("down", [e["sub"] for e in _read_log(self.log_file)])

    def test_docker_compose_acp_client_ephemeral_mode_runs_down_on_stop(self) -> None:
        dummy_acp = self.root / "dummy_acp.py"
        dummy_acp.write_text(
            "import sys\nfor line in sys.stdin:\n    pass\n",
            encoding="utf-8",
        )
        client = DockerComposeAcpClient(
            [sys.executable, "-u", str(dummy_acp)],
            self.work,
            compose_yaml=VALID_COMPOSE,
            service="agent",
            owner_key=("job", 9),
            mode="ephemeral",
            mcp_enabled=False,
            registry=self.registry,
            docker_executable=str(self.fake_docker),
        )
        client.start()
        client.stop()
        subs = [e["sub"] for e in _read_log(self.log_file)]
        self.assertIn("run", subs)
        self.assertIn("down", subs)

    def test_exec_mode_fails_cleanly_when_work_directory_removed_before_start(self) -> None:
        manager = WorkspaceContainerManager(registry=self.registry)
        ws_dir = self.root / "gone-before-exec"
        ws_dir.mkdir()
        manager.ensure_running(self._spec(work_directory=ws_dir))
        shutil.rmtree(ws_dir)

        client = DockerComposeAcpClient(
            [sys.executable, "-c", "pass"],
            ws_dir,
            compose_yaml=VALID_COMPOSE,
            service="agent",
            owner_key=("chat", 2),
            mode="exec",
            workspace_containers=manager,
            workspace_id=7,
            workspace_name="alpha",
            container_profile_name="towaflow-antigravity",
            mcp_enabled=False,
            docker_executable=str(self.fake_docker),
        )
        with self.assertRaises(AcpStartError):
            client.start()
        manager.destroy("alpha")

    def test_directories_match_normalizes_paths(self) -> None:
        self.assertTrue(directories_match(None, None))
        self.assertFalse(directories_match(self.work, None))
        self.assertFalse(directories_match(None, self.work))
        self.assertTrue(directories_match(str(self.work), str(self.work) + os.sep))
        other = self.root / "other"
        other.mkdir()
        self.assertFalse(directories_match(self.work, other))


if __name__ == "__main__":
    unittest.main()
