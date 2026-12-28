"""Docker-free unit tests for ComposeRuntime, DockerComposeAcpClient, TurnMcpDispatcher, and orphan cleanup."""

from __future__ import annotations

import http.client
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

from towaflow.agents.acp.client import AcpProtocolError, AcpStartError
from towaflow.agents.acp.docker_client import DockerComposeAcpClient
from towaflow.agents.acp.session import AcpSession
from towaflow.agents.contract import ExecutionTarget, TurnObserver
from towaflow.database import Database
from towaflow.database.core import create_database
from towaflow.execution.compose_runtime import (
    MAX_COMPOSE_YAML_BYTES,
    ComposeCancelledError,
    ComposeSession,
    ComposeSpec,
    ComposeValidationError,
    build_override,
    compose_requires_work_directory,
    probe_compose_profile,
    validate_compose_yaml,
    work_directory_name,
)
from towaflow.execution.process_registry import ProcessRegistry
from towaflow.execution.process_runner import EnvPolicy
from towaflow.execution.turn_credentials import SessionGrant
from towaflow.infra.permission_policy import extract_permission_rule
from towaflow.orchestration.turn_mcp import TurnMcpDispatcher
from towaflow.services.knowledge import KnowledgeService
from towaflow.services.tasks import TaskService
from towaflow.services.workspaces import WorkspaceService

pytestmark = pytest.mark.domain_agent_acl

VALID_COMPOSE = """\
services:
  agent:
    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.1
    working_dir: /workspace
    volumes:
      - "${TOWAFLOW_WORK_DIR}:/workspace"
"""


def _write_fake_docker(
    folder: Path,
    log_file: Path,
    *,
    pull_sleep: float = 0.0,
    config_ports: list[dict[str, Any]] | None = None,
    hello_cwd: str | None = "/workspace",
    omit_hello_cwd: bool = False,
) -> Path:
    """Create an executable fake ``docker`` CLI that logs invocations and runs local ``towaflow-runner`` on ``run``."""
    script = folder / "docker"
    ports_json = json.dumps(config_ports or [])
    body = f"""#!{sys.executable}
import json, os, pathlib, subprocess, sys, time

LOG = pathlib.Path({str(log_file)!r})
args = sys.argv[1:]
with LOG.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{
        "argv": args,
        "env_keys": sorted(os.environ.keys()),
        "work_dir_env": os.environ.get("TOWAFLOW_WORK_DIR"),
    }}) + "\\n")

if args[:2] == ["compose", "version"]:
    print("Docker Compose version v2.99.0")
    sys.exit(0)

# Extract subcommand after `compose -p ... -f ...`
sub = None
i = 1
compose_files = []
while i < len(args):
    tok = args[i]
    if tok in ("-p", "--project-name"):
        i += 2
        continue
    if tok in ("-f", "--file"):
        compose_files.append(args[i + 1])
        i += 2
        continue
    sub = tok
    break

if sub == "config":
    svc_cfg = {{"image": "ghcr.io/naoyoshinori/towaflow-antigravity:0.1", "ports": {ports_json}}}
    print(json.dumps({{"services": {{"agent": svc_cfg}}}}))
    sys.exit(0)

if sub == "pull":
    if {pull_sleep!r} > 0:
        time.sleep({pull_sleep!r})
    sys.exit(0)

if sub == "down":
    if "-v" in args or "--volumes" in args:
        sys.stderr.write("FORBIDDEN -v flag passed\\n")
        sys.exit(99)
    sys.exit(0)

if sub == "run":
    env = dict(os.environ)
    virtual_cwd = {hello_cwd!r}
    omit_cwd = {omit_hello_cwd!r}
    host_work_dir = os.environ.get("TOWAFLOW_WORK_DIR")
    if host_work_dir:
        env["FAKE_DOCKER_HOST_WORK_DIR"] = host_work_dir
    if virtual_cwd is not None:
        env["FAKE_DOCKER_VIRTUAL_CWD"] = virtual_cwd
    if omit_cwd:
        env["FAKE_DOCKER_OMIT_CWD"] = "1"
    runner_bootstrap = (
        "import os\\n"
        "from towaflow_runner.worker import RunnerWorker\\n"
        "host_ws = os.environ.get('FAKE_DOCKER_HOST_WORK_DIR')\\n"
        "virt_cwd = os.environ.get('FAKE_DOCKER_VIRTUAL_CWD')\\n"
        "omit_cwd = os.environ.get('FAKE_DOCKER_OMIT_CWD') == '1'\\n"
        "orig_hello = RunnerWorker._handle_hello\\n"
        "def _hello(self, req_id, params):\\n"
        "    if omit_cwd:\\n"
        "        orig_send = self._send_result\\n"
        "        def _strip(rid, res):\\n"
        "            res = dict(res); res.pop('cwd', None)\\n"
        "            return orig_send(rid, res)\\n"
        "        self._send_result = _strip\\n"
        "        try:\\n"
        "            return orig_hello(self, req_id, params)\\n"
        "        finally:\\n"
        "            self._send_result = orig_send\\n"
        "    if virt_cwd is not None:\\n"
        "        orig_send = self._send_result\\n"
        "        def _override(rid, res):\\n"
        "            res = dict(res); res['cwd'] = virt_cwd\\n"
        "            return orig_send(rid, res)\\n"
        "        self._send_result = _override\\n"
        "        try:\\n"
        "            return orig_hello(self, req_id, params)\\n"
        "        finally:\\n"
        "            self._send_result = orig_send\\n"
        "    return orig_hello(self, req_id, params)\\n"
        "orig_start = RunnerWorker._handle_acp_start\\n"
        "def _mapped(self, req_id, params):\\n"
        "    if host_ws and virt_cwd and params.get('cwd') == virt_cwd:\\n"
        "        params = {{**params, 'cwd': host_ws}}\\n"
        "    return orig_start(self, req_id, params)\\n"
        "RunnerWorker._handle_hello = _hello\\n"
        "RunnerWorker._handle_acp_start = _mapped\\n"
        "raise SystemExit(RunnerWorker().run())\\n"
    )
    proc = subprocess.Popen(
        [{sys.executable!r}, "-u", "-c", runner_bootstrap],
        env=env,
        stdin=sys.stdin.buffer,
        stdout=sys.stdout.buffer,
        stderr=sys.stderr.buffer,
    )
    sys.exit(proc.wait())

sys.stderr.write(f"unexpected docker args: {{args}}\\n")
sys.exit(2)
"""
    script.write_text(body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return script


class ComposeValidationAndOverrideTests(unittest.TestCase):
    def test_static_yaml_validation_rejects_bad_inputs_and_towaflow_home_mounts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tf_home = Path(tmp) / "tf-home"
            tf_home.mkdir()

            with self.assertRaises(ComposeValidationError):
                validate_compose_yaml("", "agent")
            with self.assertRaises(ComposeValidationError):
                validate_compose_yaml("x" * (MAX_COMPOSE_YAML_BYTES + 1), "agent")
            with self.assertRaises(ComposeValidationError):
                validate_compose_yaml("- not-a-mapping\n", "agent")
            with self.assertRaises(ComposeValidationError):
                validate_compose_yaml("services:\n  other:\n    image: alpine\n", "agent")
            with self.assertRaises(ComposeValidationError):
                validate_compose_yaml(
                    "services:\n  agent:\n    image: alpine\n    volumes:\n      - $TOWAFLOW_HOME:/secret\n",
                    "agent",
                    towaflow_home=tf_home,
                )
            with self.assertRaises(ComposeValidationError):
                validate_compose_yaml(
                    f"services:\n  agent:\n    image: alpine\n    volumes:\n      - {tf_home}:/secret\n",
                    "agent",
                    towaflow_home=tf_home,
                )
            with self.assertRaises(ComposeValidationError):
                validate_compose_yaml(
                    (
                        "services:\n  agent:\n    image: alpine\n    volumes:\n"
                        f"      - type: bind\n        source: {tf_home / 'towaflow.db'}\n        target: /db\n"
                    ),
                    "agent",
                    towaflow_home=tf_home,
                )
            # ${TOWAFLOW_WORK_DIR} expanding inside or equal to TOWAFLOW_HOME is also rejected.
            nested_in_home = tf_home / "subdir"
            nested_in_home.mkdir()
            for bad_work in (tf_home, nested_in_home, Path(tmp)):
                with self.assertRaises(ComposeValidationError):
                    validate_compose_yaml(
                        VALID_COMPOSE,
                        "agent",
                        towaflow_home=tf_home,
                        work_directory=bad_work,
                    )

            disjoint_work = Path(tmp) / "project"
            disjoint_work.mkdir()
            parsed = validate_compose_yaml(
                VALID_COMPOSE,
                "agent",
                towaflow_home=tf_home,
                work_directory=disjoint_work,
            )
            self.assertIn("agent", parsed["services"])

    def test_override_delegates_volumes_workdir_and_user_while_filtering_env(self) -> None:
        filtered = {
            "PATH": "/host/venv/bin:/usr/bin",
            "HOME": "/home/hostuser",
            "VIRTUAL_ENV": "/host/venv",
            "PYTHONPATH": "/host/src",
            "TOWAFLOW_WORK_DIR": "/host/work",
            "TZ": "UTC",
            "ANTHROPIC_API_KEY": "sk-ant-super-secret-value",
        }
        ov = build_override(
            project_name="towaflow-chat-1-abcd1234",
            service="agent",
            filtered_env=filtered,
        )
        svc = ov["services"]["agent"]
        self.assertTrue(svc["init"])
        self.assertNotIn("volumes", svc)
        self.assertNotIn("working_dir", svc)
        self.assertNotIn("user", svc)
        self.assertEqual(svc["labels"]["towaflow.managed"], "true")
        self.assertEqual(svc["labels"]["towaflow.project"], "towaflow-chat-1-abcd1234")
        self.assertEqual(svc["environment"], ["ANTHROPIC_API_KEY", "TZ"])
        dumped = yaml.safe_dump(ov)
        self.assertNotIn("sk-ant-super-secret-value", dumped)
        self.assertNotIn("/host/venv", dumped)
        self.assertNotIn("TOWAFLOW_WORK_DIR", dumped)
        self.assertNotIn("/workspace", dumped)

    def test_compose_session_prepare_exposes_towaflow_work_dir_only_to_compose_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "my-work"
            work.mkdir()
            spec = ComposeSpec(
                project_name="towaflow-chat-2-12345678",
                compose_yaml=VALID_COMPOSE,
                service="agent",
                work_directory=work,
            )
            session = ComposeSession(spec)
            try:
                _compose_path, override_path = session.prepare()
                self.assertEqual(session._env["TOWAFLOW_WORK_DIR"], str(work.resolve()))
                self.assertEqual(session._env["TOWAFLOW_WORK_DIR_NAME"], "my-work")
                override_doc = yaml.safe_load(override_path.read_text(encoding="utf-8"))
                svc = override_doc["services"]["agent"]
                self.assertNotIn("volumes", svc)
                self.assertNotIn("working_dir", svc)
                self.assertNotIn("user", svc)
                self.assertNotIn("TOWAFLOW_WORK_DIR", svc.get("environment") or [])
                self.assertNotIn("TOWAFLOW_WORK_DIR_NAME", svc.get("environment") or [])
            finally:
                session.down()

        # Empty basename (e.g. filesystem root "/") falls back to "work".
        self.assertEqual(work_directory_name(Path("/")), "work")

    def test_compose_requires_work_directory_and_none_work_directory_validation(self) -> None:
        isolated_yaml = (
            "services:\n"
            "  agent:\n"
            "    # Comment mentioning ${TOWAFLOW_WORK_DIR} and ${TOWAFLOW_WORK_DIR_NAME} must be ignored.\n"
            "    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.1\n"
            "    working_dir: /home/towaflow\n"
            "    environment:\n"
            "      - LITERAL=$$TOWAFLOW_WORK_DIR\n"
        )
        mounted_dir_yaml = (
            "services:\n"
            "  agent:\n"
            "    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.1\n"
            "    working_dir: /workspace\n"
            "    volumes:\n"
            '      - "${TOWAFLOW_WORK_DIR}:/workspace"\n'
            "      - ~/.gemini:/home/towaflow/.gemini\n"
        )
        mounted_name_yaml = (
            "services:\n"
            "  agent:\n"
            "    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.1\n"
            "    working_dir: /workspace/${TOWAFLOW_WORK_DIR_NAME}\n"
        )

        self.assertFalse(compose_requires_work_directory(isolated_yaml))
        self.assertFalse(compose_requires_work_directory(mounted_dir_yaml))
        self.assertTrue(compose_requires_work_directory(mounted_name_yaml))

        # Saving a mounted profile without a Workspace work_directory stays valid when not launching.
        validate_compose_yaml(mounted_name_yaml, "agent", work_directory=None)

        # Launching with work_directory=None succeeds for isolated YAML and strips any inherited work_dir env vars.
        iso_session = ComposeSession(
            ComposeSpec(
                project_name="towaflow-iso-12345678",
                compose_yaml=isolated_yaml,
                service="agent",
                work_directory=None,
                env_policy=EnvPolicy(mode="inherit"),
            ),
            host_environ={
                "HOME": "/home/alice",
                "USERPROFILE": r"C:\Users\alice",
                "TOWAFLOW_WORK_DIR": "/stale/path",
                "TOWAFLOW_WORK_DIR_NAME": "stale",
            },
        )
        try:
            _compose_path, override_path = iso_session.prepare()
            self.assertNotIn("TOWAFLOW_WORK_DIR", iso_session._env)
            self.assertNotIn("TOWAFLOW_WORK_DIR_NAME", iso_session._env)
            self.assertEqual(iso_session._env.get("HOME"), "/home/alice")
            self.assertEqual(iso_session._env.get("USERPROFILE"), r"C:\Users\alice")
            override_doc = yaml.safe_load(override_path.read_text(encoding="utf-8"))
            env_list = override_doc["services"]["agent"].get("environment") or []
            self.assertNotIn("HOME", env_list)
            self.assertNotIn("USERPROFILE", env_list)
            self.assertNotIn("TOWAFLOW_WORK_DIR", env_list)
            self.assertNotIn("TOWAFLOW_WORK_DIR_NAME", env_list)
        finally:
            iso_session.down()

        # Launching with work_directory=None skips volume mounts referencing TOWAFLOW_WORK_DIR
        # and drops working_dir pointing into the skipped mount target, preserving other mounts.
        optional_mount_session = ComposeSession(
            ComposeSpec(
                project_name="towaflow-opt-12345678",
                compose_yaml=mounted_dir_yaml,
                service="agent",
                work_directory=None,
            )
        )
        try:
            compose_path, _override_path = optional_mount_session.prepare()
            materialized = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
            svc = materialized["services"]["agent"]
            self.assertEqual(svc.get("volumes"), ["~/.gemini:/home/towaflow/.gemini"])
            self.assertNotIn("working_dir", svc)
        finally:
            optional_mount_session.down()

        # Launching with work_directory=None still fails cleanly when non-volume fields reference work_dir vars.
        bad_session = ComposeSession(
            ComposeSpec(
                project_name="towaflow-bad-12345678",
                compose_yaml=mounted_name_yaml,
                service="agent",
                work_directory=None,
            )
        )
        with self.assertRaisesRegex(ComposeValidationError, "TOWAFLOW_WORK_DIR"):
            bad_session.prepare()

    def test_compose_session_prepare_keeps_windows_docker_cli_env_out_of_override(self) -> None:
        host_env = {
            "ProgramFiles": r"C:\Program Files",
            "PROGRAMDATA": r"C:\ProgramData",
            "ProgramFiles(x86)": r"C:\Program Files (x86)",
            "SystemDrive": "C:",
            "HOMEDRIVE": "C:",
            "HomePath": r"\Users\alice",
            "windir": r"C:\Windows",
            "DOCKER_HOST": "npipe:////./pipe/docker_engine",
            "ANTHROPIC_API_KEY": "sk-ant-secret",
        }
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "win-work"
            work.mkdir()
            for policy in (EnvPolicy(mode="allowlist", pass_env=("ANTHROPIC_API_KEY",)), EnvPolicy(mode="inherit")):
                spec = ComposeSpec(
                    project_name="towaflow-chat-3-12345678",
                    compose_yaml=VALID_COMPOSE,
                    service="agent",
                    work_directory=work,
                    env_policy=policy,
                )
                session = ComposeSession(spec, host_environ=host_env)
                try:
                    _compose_path, override_path = session.prepare()
                    for key, expected in host_env.items():
                        self.assertEqual(session._env.get(key), expected)
                    override_doc = yaml.safe_load(override_path.read_text(encoding="utf-8"))
                    env_list = override_doc["services"]["agent"].get("environment") or []
                    self.assertEqual(env_list, ["ANTHROPIC_API_KEY"])
                finally:
                    session.down()


class ComposeFakeDockerIntegrationTests(unittest.TestCase):
    def test_pull_cancellation_stops_before_run_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_file = root / "docker.log"
            fake_docker = _write_fake_docker(root, log_file, pull_sleep=5.0)
            work = root / "work"
            work.mkdir()
            spec = ComposeSpec(
                project_name="towaflow-chat-9-11223344",
                compose_yaml=VALID_COMPOSE,
                service="agent",
                work_directory=work,
                docker_executable=str(fake_docker),
            )
            session = ComposeSession(spec)
            session.prepare()
            cancel = threading.Event()
            stop_watcher = threading.Event()

            def _cancel_after_pull_starts() -> None:
                deadline = time.monotonic() + 4.0
                while not stop_watcher.is_set() and time.monotonic() < deadline:
                    if log_file.exists() and '"pull"' in log_file.read_text(encoding="utf-8"):
                        cancel.set()
                        return
                    time.sleep(0.02)
                cancel.set()

            watcher = threading.Thread(target=_cancel_after_pull_starts, daemon=True)
            watcher.start()
            try:
                with self.assertRaises(ComposeCancelledError):
                    session.pull_missing(cancel=cancel)
            finally:
                stop_watcher.set()
                watcher.join(timeout=2.0)
                session.down()

            entries = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line]
            self.assertTrue(any("pull" in e["argv"] for e in entries))
            self.assertFalse(any("run" in e["argv"] for e in entries))
            down_calls = [e["argv"] for e in entries if "down" in e["argv"]]
            self.assertEqual(len(down_calls), 1)
            self.assertIn("--remove-orphans", down_calls[0])
            self.assertIn("--timeout", down_calls[0])
            self.assertNotIn("-v", down_calls[0])
            self.assertNotIn("--volumes", down_calls[0])

    def test_probe_compose_profile_warns_on_fixed_ports_and_verifies_hello(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log_file = root / "docker.log"
            fake_docker = _write_fake_docker(
                root,
                log_file,
                config_ports=[{"published": "8080", "target": 80}],
            )
            res = probe_compose_profile(
                VALID_COMPOSE,
                "agent",
                docker_executable=str(fake_docker),
            )
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["result"]["protocol_version"], 1)
            self.assertEqual(res["result"]["cwd"], "/workspace")
            self.assertEqual(len(res["warnings"]), 1)
            self.assertIn("8080", res["warnings"][0])

    def test_docker_client_rejects_missing_or_relative_runner_hello_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            work.mkdir()
            for idx, kwargs in enumerate(
                ({"omit_hello_cwd": True}, {"hello_cwd": "relative/path"}),
            ):
                log_file = root / f"docker-{idx}.log"
                fake_docker = _write_fake_docker(root, log_file, **kwargs)
                client = DockerComposeAcpClient(
                    (sys.executable, "-c", "pass"),
                    work,
                    compose_yaml=VALID_COMPOSE,
                    service="agent",
                    docker_executable=str(fake_docker),
                )
                with self.assertRaises(AcpStartError) as ctx:
                    client.start()
                self.assertIsInstance(ctx.exception.__cause__, AcpProtocolError)

    def test_docker_compose_acp_client_end_to_end_with_fake_docker_and_mcp_auth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "towaflow.db"
            create_database(db_path)
            db = Database(db_path)
            self.addCleanup(db.close)

            work = root / "work"
            work.mkdir()
            (work / "src").mkdir()
            (work / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")

            ws_service = WorkspaceService(db)
            ws_service.create(name="alpha", display_name="Alpha", work_directory=str(work))
            tasks = TaskService(db)
            knowledge = KnowledgeService(db)
            dispatcher = TurnMcpDispatcher(tasks=tasks, knowledge=knowledge)

            log_file = root / "docker.log"
            fake_docker = _write_fake_docker(root, log_file)
            registry = ProcessRegistry(db)
            grant = SessionGrant()

            # Fake ACP script: handles initialize, session/new (records mcpServers), and session/prompt (calls proxy!).
            fake_acp = """\
import http.client, json, sys
from urllib.parse import urlsplit

mcp_env = {}
for raw in sys.stdin:
    msg = json.loads(raw)
    method = msg.get("method")
    req_id = msg.get("id")
    if method == "initialize":
        out = {"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": 1, "agentCapabilities": {}}}
    elif method == "session/new":
        servers = (msg.get("params") or {}).get("mcpServers") or []
        if servers:
            mcp_env = {e["name"]: e["value"] for e in servers[0].get("env", [])}
        out = {"jsonrpc": "2.0", "id": req_id, "result": {"sessionId": "docker-s1", "cwdSeen": msg["params"]["cwd"]}}
    elif method == "session/prompt":
        parts = urlsplit(mcp_env["TOWAFLOW_TURN_URL"])
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=5.0)
        conn.request(
            "GET",
            "/api/v1/agent-turn/knowledge?limit=5",
            headers={"Authorization": f"Bearer {mcp_env['TOWAFLOW_TURN_TOKEN']}"},
        )
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        conn.close()
        text = f"mcp_status={resp.status} count={len(json.loads(body)) if resp.status == 200 else 0}"
        chunk = {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}
        sys.stdout.write(json.dumps({
            "jsonrpc": "2.0",
            "method": "session/update",
            "params": {"sessionId": "docker-s1", "update": chunk},
        }) + "\\n")
        sys.stdout.flush()
        out = {"jsonrpc": "2.0", "id": req_id, "result": {"stopReason": "end_turn"}}
    else:
        out = {"jsonrpc": "2.0", "id": req_id, "result": {}}
    sys.stdout.write(json.dumps(out) + "\\n")
    sys.stdout.flush()
"""
            # Fake docker maps /workspace to the host work_directory so this test works even when /workspace is absent.
            target = ExecutionTarget(
                mode="docker",
                container_profile_id=1,
                container_profile_name="default",
                service="agent",
                compose_yaml=VALID_COMPOSE,
                compose_yaml_sha256="abc",
            )

            def backend_factory(**kwargs: Any) -> DockerComposeAcpClient:
                return DockerComposeAcpClient(
                    kwargs["argv"],
                    kwargs["cwd"],
                    compose_yaml=VALID_COMPOSE,
                    service="agent",
                    owner_key=kwargs["owner_key"],
                    mcp_enabled=kwargs["mcp_enabled"],
                    grant=kwargs["grant"],
                    mcp_handler=dispatcher.dispatch,
                    registry=registry,
                    env_policy=EnvPolicy(mode="allowlist", pass_env=("ANTHROPIC_API_KEY",)),
                    docker_executable=str(fake_docker),
                    host_environ={**os.environ, "ANTHROPIC_API_KEY": "sk-test-123"},
                )

            class _FakeChannel:
                key = ("chat", "alpha", 1)

                def publish(self, *_args: Any, **_kwargs: Any) -> None:
                    pass

            class _FakeRecorder(TurnObserver):
                workspace_name = "alpha"
                kind = "chat"
                channel = _FakeChannel()
                observed_runtime_cwd: Any = None
                observed_container_mode: bool | None = None

                def runtime_context(self, cwd: Any, *, container_mode: bool = False) -> None:
                    self.observed_runtime_cwd = cwd
                    self.observed_container_mode = container_mode

                def author(self) -> dict[str, Any]:
                    return {"type": "agent", "agent_name": "demo", "owner": "chat", "number": 1}

            recorder = _FakeRecorder()
            session = AcpSession(
                owner_key=("chat", 1),
                argv=(sys.executable, "-u", "-c", fake_acp),
                cwd=work,
                agent_name="demo",
                owner_label="Agent 'demo'",
                registry=registry,
                execution_target=target,
                backend_factory=backend_factory,
            )
            session.start(session_id=None, session_settings={}, observer=recorder)
            try:
                self.assertEqual(session.runtime_cwd, PurePosixPath("/workspace"))
                self.assertEqual(recorder.observed_runtime_cwd, PurePosixPath("/workspace"))
                self.assertTrue(recorder.observed_container_mode)

                # Out-of-turn MCP call via proxy must return 401!
                servers = session.client.mcp_servers_for({})
                env_map = {e["name"]: e["value"] for e in servers[0]["env"]}
                parts = urlsplit(env_map["TOWAFLOW_TURN_URL"])
                conn = http.client.HTTPConnection(parts.hostname or "127.0.0.1", parts.port or 80, timeout=5.0)
                conn.request(
                    "GET",
                    "/api/v1/agent-turn/tasks",
                    headers={"Authorization": f"Bearer {env_map['TOWAFLOW_TURN_TOKEN']}"},
                )
                out_of_turn = conn.getresponse()
                out_of_turn.read()
                conn.close()
                self.assertEqual(out_of_turn.status, 401)

                # In-turn prompt binds SessionGrant -> MCP returns 200 with seeded knowledge items!
                turn_result = session.run_turn("hello", recorder)
                self.assertTrue(turn_result.ok, turn_result)
                self.assertIn("mcp_status=200", turn_result.stdout)

                # Permission rule evaluation against negotiated runtime_cwd works in container mode.
                rule = extract_permission_rule(
                    {"kind": "edit", "name": "edit_file", "locations": [{"path": "/workspace/src/main.py"}]},
                    cwd=session.runtime_cwd,
                    container_mode=True,
                )
                self.assertIsNotNone(rule)
                assert rule is not None
                self.assertEqual(rule.match_target, '["src/main.py"]')
            finally:
                session.stop(close_session=False)

            # Verify TOWAFLOW_WORK_DIR was exposed to docker compose CLI, no -v flag, and --entrypoint "" was used.
            entries = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line]
            run_entries = [e for e in entries if "run" in e["argv"]]
            self.assertEqual(len(run_entries), 1)
            self.assertEqual(run_entries[0]["work_dir_env"], str(work.resolve()))
            self.assertIn("--entrypoint", run_entries[0]["argv"])
            self.assertIn("towaflow-runner", run_entries[0]["argv"])
            down_calls = [e["argv"] for e in entries if "down" in e["argv"]]
            self.assertTrue(down_calls)
            for call in down_calls:
                self.assertIn("--remove-orphans", call)
                self.assertNotIn("-v", call)
                self.assertNotIn("--volumes", call)
            _ = grant

    def test_orphan_compose_project_cleanup_uses_down_without_volumes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "towaflow.db"
            create_database(db_path)
            db = Database(db_path)
            self.addCleanup(db.close)

            log_file = root / "docker.log"
            fake_docker = _write_fake_docker(root, log_file)
            registry = ProcessRegistry(db)
            rec_id = registry.register_compose("towaflow-chat-42-deadbeef", purpose="acp")
            self.assertIsNotNone(rec_id)

            report = registry.terminate_orphans(docker_executable=str(fake_docker))
            self.assertEqual(len(report), 1)
            self.assertEqual(report[0]["action"], "compose_down")
            self.assertEqual(report[0]["compose_project"], "towaflow-chat-42-deadbeef")

            # Subsequent startup finds no leftover rows.
            self.assertEqual(registry.terminate_orphans(docker_executable=str(fake_docker)), [])

            entries = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line]
            self.assertEqual(len(entries), 1)
            argv = entries[0]["argv"]
            self.assertEqual(
                argv,
                ["compose", "-p", "towaflow-chat-42-deadbeef", "down", "--timeout", "5", "--remove-orphans"],
            )

    def test_docker_compose_acp_client_runs_with_work_directory_none_in_isolated_profile(self) -> None:
        isolated_compose = "services:\n  agent:\n    image: ghcr.io/naoyoshinori/towaflow-antigravity:0.1\n"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_home = root / "container-home"
            fake_home.mkdir()
            log_file = root / "docker.log"
            fake_docker = _write_fake_docker(root, log_file, hello_cwd=str(fake_home))
            fake_acp = (
                "import json, sys\n"
                "for raw in sys.stdin:\n"
                "    msg = json.loads(raw)\n"
                "    m, rid = msg.get('method'), msg.get('id')\n"
                "    if m == 'initialize':\n"
                "        res = {'protocolVersion': 1, 'agentCapabilities': {}}\n"
                "    elif m == 'session/new':\n"
                "        res = {'sessionId': 'iso-s1'}\n"
                "    elif m == 'session/prompt':\n"
                "        sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'method': 'session/update', "
                "'params': {'sessionId': 'iso-s1', 'update': {'sessionUpdate': 'agent_message_chunk', "
                "'content': {'type': 'text', 'text': 'isolated-ok'}}}}) + '\\n')\n"
                "        sys.stdout.flush()\n"
                "        res = {'stopReason': 'end_turn'}\n"
                "    else:\n"
                "        res = {}\n"
                "    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': rid, 'result': res}) + '\\n')\n"
                "    sys.stdout.flush()\n"
            )
            target = ExecutionTarget(
                mode="docker",
                container_profile_id=1,
                container_profile_name="towaflow-antigravity",
                service="agent",
                compose_yaml=isolated_compose,
                compose_yaml_sha256="iso",
            )

            def backend_factory(**kwargs: Any) -> DockerComposeAcpClient:
                return DockerComposeAcpClient(
                    kwargs["argv"],
                    kwargs["cwd"],
                    compose_yaml=isolated_compose,
                    service="agent",
                    owner_key=kwargs["owner_key"],
                    mcp_enabled=False,
                    docker_executable=str(fake_docker),
                )

            session = AcpSession(
                owner_key=("chat", 77),
                argv=(sys.executable, "-u", "-c", fake_acp),
                cwd=None,
                agent_name="antigravity-cli",
                owner_label="Agent 'antigravity-cli'",
                mcp_enabled=False,
                execution_target=target,
                backend_factory=backend_factory,
            )
            session.start(session_id=None, session_settings={}, observer=TurnObserver())
            try:
                self.assertTrue(
                    session.matches(
                        (sys.executable, "-u", "-c", fake_acp),
                        None,
                        "iso-s1",
                        mcp_enabled=False,
                        execution_target=target,
                    )
                )
                result = session.run_turn("ping", TurnObserver())
                self.assertTrue(result.ok, result)
                self.assertEqual(result.stdout, "isolated-ok")
            finally:
                session.stop(close_session=False)

            entries = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line]
            run_entries = [e for e in entries if "run" in e["argv"]]
            self.assertEqual(len(run_entries), 1)
            self.assertIsNone(run_entries[0]["work_dir_env"])
            self.assertNotIn("TOWAFLOW_WORK_DIR_NAME", run_entries[0]["env_keys"])
