"""Daemon lifecycle environments (subprocess ``Daemon``, thread ``InProcessDaemon``, and ``EndToEnd`` base)."""

from __future__ import annotations

import http.client
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from typing import Any, cast

from tests.support.argline import argline
from tests.support.diagnostics import (
    capture_daemon_log_tail,
    unittest_case_failed,
    unittest_case_nodeid,
)
from tests.support.drivers.cli import SOURCE, run_cli
from tests.support.env.process_groups import (
    TAG,
    TrackedProcessGroup,
    register_process,
    register_tag,
    terminate_group,
    terminate_tagged,
    unregister_tag,
)
from tests.support.oracles.openapi_contract import validate_response
from tests.support.waiters.polling import WAIT_TIMEOUT, wait_until
from towaflow import daemon_server
from towaflow.infra import auth, logs
from towaflow.initialize import initialize_home

TESTS_ROOT = Path(__file__).resolve().parents[2]
E2E_DIR = TESTS_ROOT / "e2e"
AGENT = E2E_DIR / "agents" / "agent.py"
VERIFY = E2E_DIR / "agents" / "verify.py"

REQUEST_TIMEOUT = 10  # seconds for one HTTP request or one CLI call
START_TIMEOUT = 30

requires_linux = unittest.skipUnless(sys.platform.startswith("linux"), "the E2E tests need /proc and process groups")
skipped_by_request = unittest.skipIf(os.environ.get("TOWAFLOW_SKIP_E2E"), "TOWAFLOW_SKIP_E2E is set")

_ACTIVE_LOCK = threading.Lock()
_ACTIVE_DAEMONS = 0


class ApiError(AssertionError):
    pass


def _api_request(
    port: int,
    token: str,
    host: str | None,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    ok: tuple[int, ...] = (200, 201, 202, 204),
    timeout: float = REQUEST_TIMEOUT,
) -> Any:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    headers = {"Authorization": f"Bearer {token}"}
    if host is not None:
        headers["Host"] = host
    payload = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        payload = json.dumps(body)
    try:
        connection.request(method, "/api/v1" + path, body=payload, headers=headers)
        response = connection.getresponse()
        raw = response.read()
    finally:
        connection.close()
    data = json.loads(raw) if raw else None
    validate_response(method, "/api/v1" + path, response.status, response.headers, data)
    if response.status not in ok:
        raise ApiError(f"{method} {path} -> {response.status}: {data}")
    return data


def _build_daemon_env(home: Path, tag: str) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        TOWAFLOW_HOME=str(home),
        PYTHONPATH=str(SOURCE) + os.pathsep + env.get("PYTHONPATH", ""),
        PYTHONUNBUFFERED="1",
    )
    env[TAG] = tag
    env.pop("TOWAFLOW_LAUNCH_TOKEN", None)
    return env


class Daemon:
    """One real daemon (``towaflow start``) in an isolated subprocess group with its own state directory and port."""

    def __init__(
        self,
        root: Path,
        tag: str,
        *,
        start_args: tuple[str, ...] = (),
        host: str | None = None,
        config: str | None = None,
    ) -> None:
        self.root, self.tag = root, tag
        self.start_args = start_args  # more `towaflow start` options (--host, --port)
        self.host = host  # the Host header every request sends; None keeps the client's own (127.0.0.1:port)
        self.config = config
        self.home = root / "home"
        self.work = root / "work"
        self.work.mkdir(exist_ok=True)
        self.process: subprocess.Popen[bytes] | None = None
        self._tracked: TrackedProcessGroup | None = None
        self.port = 0
        self.token = ""
        self.log_path: Path | None = None

    @property
    def env(self) -> dict[str, str]:
        return _build_daemon_env(self.home, self.tag)

    def cli(self, *args: str) -> str:
        done = run_cli(self.env, *args, timeout=REQUEST_TIMEOUT * 3)
        if done.code != 0:
            raise AssertionError(f"towaflow {' '.join(args)} failed ({done.code}): {done.err}")
        return done.out

    def start(self) -> None:
        if not (self.home / "towaflow.db").exists():
            self.cli("init")
        if self.config is not None:
            (self.home / "config.toml").write_text(self.config, encoding="utf-8")
        self.log_path = self.root / f"daemon-{uuid.uuid4().hex[:6]}.log"
        log = open(self.log_path, "wb")  # noqa: SIM115 - handed to the child
        self.process = subprocess.Popen(
            [sys.executable, "-m", "towaflow", "start", "--port", "0", *self.start_args],
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
        log.close()
        self._tracked = register_process(self.process, tag=self.tag, label="daemon")
        pid = self.process.pid

        def published():
            if self.process is not None and self.process.poll() is not None:
                raise AssertionError(f"the daemon exited early with {self.process.returncode}; see {self.root}")
            info = auth.read_daemon_file(self.home)
            return info if info is not None and info.pid == pid else None

        info = wait_until(published, "the daemon to publish its address", START_TIMEOUT)
        self.port, self.token = info.port, info.startup_token
        wait_until(lambda: self._answers(), "the daemon to answer", START_TIMEOUT)

    def _answers(self) -> bool:
        try:
            self.request("GET", "/status")
            return True
        except (OSError, ApiError):
            return False

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        ok: tuple[int, ...] = (200, 201, 202, 204),
    ) -> Any:
        return _api_request(self.port, self.token, self.host, method, path, body, ok=ok, timeout=REQUEST_TIMEOUT)

    def kill(self) -> None:
        """SIGKILL, as a crash or `kill -9` would: no shutdown handler runs."""
        assert self.process is not None
        if self._tracked is not None:
            terminate_group(self._tracked, grace_sec=REQUEST_TIMEOUT, force=True)
            self._tracked = None
        else:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.process.wait(timeout=REQUEST_TIMEOUT)

    def stop(self) -> None:
        if self._tracked is not None:
            terminate_group(self._tracked, grace_sec=REQUEST_TIMEOUT)
            self._tracked = None
        elif self.process is not None and self.process.poll() is None:
            os.killpg(self.process.pid, signal.SIGTERM)
            try:
                self.process.wait(timeout=REQUEST_TIMEOUT)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=REQUEST_TIMEOUT)


class InProcessDaemon:
    """One real uvicorn/FastAPI daemon running in a background thread on a temporary home."""

    def __init__(
        self,
        root: Path,
        tag: str,
        *,
        start_args: tuple[str, ...] = (),
        host: str | None = None,
        config: str | None = None,
    ) -> None:
        self.root, self.tag = root, tag
        self.start_args = start_args
        self.host = host
        self.config = config
        self.home = root / "home"
        self.work = root / "work"
        self.work.mkdir(exist_ok=True)
        self.port = 0
        self.token = ""
        self._daemon: daemon_server.Daemon | None = None
        self._thread: threading.Thread | None = None
        self._error: BaseException | None = None

    @property
    def env(self) -> dict[str, str]:
        return _build_daemon_env(self.home, self.tag)

    def cli(self, *args: str) -> str:
        done = run_cli(self.env, *args, timeout=30)
        if done.code != 0:
            raise AssertionError(f"towaflow {' '.join(args)} failed ({done.code}): {done.err}")
        return done.out

    def start(self) -> None:
        global _ACTIVE_DAEMONS
        if not (self.home / "towaflow.db").exists():
            initialize_home(self.home)
        if self.config is not None:
            (self.home / "config.toml").write_text(self.config, encoding="utf-8")
        daemon = daemon_server.build(home=self.home, environ={"TOWAFLOW_HOME": str(self.home)}, port=0)
        cast(Any, daemon.server).install_signal_handlers = lambda: None
        self._daemon = daemon
        self._error = None

        def run_server() -> None:
            try:
                daemon.run()
            except BaseException as exc:  # surfaced when start() checks thread liveness
                self._error = exc

        with _ACTIVE_LOCK:
            _ACTIVE_DAEMONS += 1
        thread = threading.Thread(target=run_server, name=f"test-daemon-{self.tag[:6]}", daemon=True)
        self._thread = thread
        thread.start()

        try:
            deadline = time.monotonic() + START_TIMEOUT
            while not getattr(daemon.server, "started", False):
                if self._error is not None:
                    raise AssertionError(f"in-process daemon failed to start: {self._error}") from self._error
                if not thread.is_alive():
                    raise AssertionError("in-process daemon exited early before serving")
                if time.monotonic() >= deadline:
                    raise AssertionError(f"timed out after {START_TIMEOUT:.0f}s waiting for in-process daemon")
                time.sleep(0.005)
            self.port = daemon.info.port
            self.token = daemon.info.startup_token
            wait_until(lambda: self._answers(), "the daemon to answer", START_TIMEOUT, every=0.01)
        except BaseException:
            self.stop()
            raise

    def _answers(self) -> bool:
        try:
            self.request("GET", "/status")
            return True
        except (OSError, ApiError):
            return False

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        ok: tuple[int, ...] = (200, 201, 202, 204),
    ) -> Any:
        return _api_request(self.port, self.token, self.host, method, path, body, ok=ok, timeout=REQUEST_TIMEOUT)

    def disconnect_event_streams(self) -> None:
        """Close open SSE subscriber streams without marking the notifier closed, so clients reconnect."""
        daemon = self._daemon
        if daemon is None:
            return
        notifier = getattr(getattr(daemon.server.config.app, "state", None), "notifier", None)
        if notifier is None:
            return
        with notifier._lock:
            subscribers = list(notifier._subscribers)
        for sub in subscribers:
            notifier._end(sub)

    def stop(self) -> None:
        global _ACTIVE_DAEMONS
        daemon, self._daemon = self._daemon, None
        thread, self._thread = self._thread, None
        if daemon is None:
            return
        try:
            notifier = getattr(getattr(daemon.server.config.app, "state", None), "notifier", None)
            if notifier is not None:
                notifier.close_all()
            daemon.server.should_exit = True
            if thread is not None and thread.is_alive():
                thread.join(timeout=10)
            daemon.close()
        finally:
            with _ACTIVE_LOCK:
                _ACTIVE_DAEMONS = max(0, _ACTIVE_DAEMONS - 1)
                if _ACTIVE_DAEMONS == 0:
                    logs.reset_logging()


class EndToEnd(unittest.TestCase):
    """A fresh subprocess daemon per test, and nothing left running afterwards."""

    def setUp(self):
        self.tag = uuid.uuid4().hex
        register_tag(self.tag)
        self.temporary = tempfile.TemporaryDirectory(prefix="towaflow-e2e-")
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self.reap)
        self.daemon = Daemon(Path(self.temporary.name), self.tag)
        self.daemon.start()

    def reap(self):
        """End the daemon and every process of this test, and make sure none is left."""
        self.daemon.stop()
        remaining = terminate_tagged(self.tag, grace_sec=3.0)
        if remaining or unittest_case_failed(self):
            capture_daemon_log_tail(unittest_case_nodeid(self), self.daemon)
        if remaining:
            raise AssertionError(f"processes of the test are still running: {remaining}")
        unregister_tag(self.tag)

    # -- the system the scenarios build on -------------------------------------------------------------------

    def agent(self, identifier: str, mode: str) -> str:
        body = {
            "name": identifier,
            "display_name": identifier,
            "type": "command",
            "config": {"command": sys.executable, "options": argline(str(AGENT), mode)},
        }
        self.daemon.request("POST", "/agent-tools", body)
        return identifier

    def workflow(self, workspace: str, identifier: str = "verify") -> str:
        self.daemon.request(
            "POST",
            f"/workspaces/{workspace}/workflows",
            {
                "name": identifier,
                "display_name": identifier,
                "type": "command",
                "config": {"command": sys.executable, "options": argline(str(VERIFY)), "timeout_sec": 30},
            },
        )
        return identifier

    def workspace(self, name: str = "demo", *, agent: str | None = None, workflow: str | None = None) -> str:
        body: dict[str, Any] = {"name": name, "display_name": name, "work_directory": str(self.daemon.work)}
        self.daemon.request("POST", "/workspaces", body)
        queue_defaults: dict[str, Any] = {}
        if agent is not None:
            preset = self.daemon.request(
                "POST", "/agent-presets", {"name": f"{name}-{agent}", "agent_tool_name": agent}
            )
            queue_defaults["preset_id"] = preset["id"]
        if workflow is not None:
            queue_defaults["workflow_name"] = self.workflow(name, workflow)
        if not hasattr(self, "_queue_defaults"):
            self._queue_defaults: dict[str, dict[str, Any]] = {}
        self._queue_defaults[name] = queue_defaults
        return name

    def queue(self, workspace: str) -> int:
        defaults = getattr(self, "_queue_defaults", {}).get(workspace, {})
        return self.daemon.request("POST", f"/workspaces/{workspace}/queues", {"name": "main", **defaults})["number"]

    def job(self, workspace: str, queue: int, title: str, **choice) -> dict[str, Any]:
        task = self.daemon.request("POST", f"/workspaces/{workspace}/tasks", {"title": title, "content": "Do it."})
        return self.daemon.request(
            "POST", f"/workspaces/{workspace}/jobs", {"task_number": task["number"], "queue_number": queue, **choice}
        )

    def get_job(self, workspace: str, number: int) -> dict[str, Any]:
        return self.daemon.request("GET", f"/workspaces/{workspace}/jobs/{number}")

    def get_queue(self, workspace: str, number: int) -> dict[str, Any]:
        return self.daemon.request("GET", f"/workspaces/{workspace}/queues/{number}")

    def start_queue(self, workspace: str, queue: int) -> None:
        self.daemon.request("POST", f"/workspaces/{workspace}/queues/{queue}/start", {})

    def wait_job(self, workspace: str, number: int, state: str) -> dict[str, Any]:
        found: dict[str, Any] = {}

        def reached():
            found.update(self.get_job(workspace, number))
            return found["state"] == state

        wait_until(reached, f"Job #{number} to be {state} (last seen: {found.get('state')})", WAIT_TIMEOUT)
        return found

    def wait_queue(self, workspace: str, number: int, state: str) -> dict[str, Any]:
        found: dict[str, Any] = {}

        def reached():
            found.update(self.get_queue(workspace, number))
            return found["state"] == state

        wait_until(reached, f"Queue #{number} to be {state} (last seen: {found.get('state')})", WAIT_TIMEOUT)
        return found

    def waiting_jobs(self, workspace: str, queue: int) -> list[dict[str, Any]]:
        return self.daemon.request("GET", f"/workspaces/{workspace}/queues/{queue}/jobs")["items"]
