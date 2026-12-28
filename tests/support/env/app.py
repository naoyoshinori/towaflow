"""Scenario application wrapper (``RunningApp``) and backend test case base (``BackendCase``)."""

from __future__ import annotations

import http.client
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Any, NamedTuple

from tests.support.drivers.agents import workflow_body
from tests.support.drivers.cli import CliResult, run_cli
from tests.support.env.daemon import Daemon, InProcessDaemon
from tests.support.oracles.openapi_contract import validate_response, validate_sse_event
from tests.support.waiters.polling import wait_until


class Reply(NamedTuple):
    """An API answer as a client sees it: the HTTP status and the decoded JSON body (``None`` when there is none)."""

    status: int
    data: Any

    @property
    def error_code(self) -> str | None:
        return self.data.get("error", {}).get("code") if isinstance(self.data, dict) else None


class RunningApp:
    """Start with ``start()``, end with ``stop()``; or use it as a context manager."""

    def __init__(
        self,
        *,
        start_args: tuple[str, ...] = (),
        host: str | None = None,
        config: str | None = None,
        subprocess: bool | None = None,
    ) -> None:
        """``start_args`` are more ``towaflow start`` options (``--host``, ``--port``); ``host`` is the Host header the
        client sends, for a Daemon that allows other names than 127.0.0.1; ``config`` is an optional ``config.toml``
        string written before starting. Set ``subprocess=True`` when the scenario specifically tests CLI start options
        or OS-level daemon shutdown."""
        self.tag = uuid.uuid4().hex
        self.temporary = tempfile.TemporaryDirectory(prefix="towaflow-test-")
        use_subprocess = bool(start_args or config) if subprocess is None else subprocess
        daemon_cls = Daemon if use_subprocess else InProcessDaemon
        self.daemon: Daemon | InProcessDaemon = daemon_cls(
            Path(self.temporary.name), self.tag, start_args=start_args, host=host, config=config
        )
        self._stopped = False

    def __enter__(self) -> RunningApp:
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    def start(self) -> None:
        self._stopped = False
        self.daemon.start()

    def disconnect_event_streams(self) -> None:
        if isinstance(self.daemon, InProcessDaemon):
            self.daemon.disconnect_event_streams()

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        try:
            self.daemon.stop()
        finally:
            self.temporary.cleanup()

    @property
    def work_directory(self) -> Path:
        return self.daemon.work

    @property
    def address(self) -> str:
        """The address a browser opens: it carries the start-up token, so the page signs in by itself."""
        return f"http://127.0.0.1:{self.daemon.port}/#token={self.daemon.token}"

    # -- the API client ---------------------------------------------------------------------------------------

    def get(self, path: str, **kwargs):
        return self.daemon.request("GET", path, **kwargs)

    def post(self, path: str, body: dict | None = None, **kwargs):
        return self.daemon.request("POST", path, body if body is not None else {}, **kwargs)

    def put(self, path: str, body: dict, **kwargs):
        return self.daemon.request("PUT", path, body, **kwargs)

    def patch(self, path: str, body: dict, **kwargs):
        return self.daemon.request("PATCH", path, body, **kwargs)

    def delete(self, path: str, **kwargs):
        return self.daemon.request("DELETE", path, **kwargs)

    def call(
        self,
        method: str,
        path: str,
        body: dict | None = None,
        *,
        token: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> Reply:
        """Any request, whatever the status: failure paths are what a scenario asserts on.

        ``token`` is the Bearer secret to send: the Daemon's own by default, none at all when it is ``""``.
        """
        secret = self.daemon.token if token is None else token
        sent = {"Authorization": f"Bearer {secret}"} if secret else {}
        if headers:
            sent.update(headers)
        if self.daemon.host is not None:
            sent.setdefault("Host", self.daemon.host)
        payload = None
        if body is not None:
            sent["Content-Type"] = "application/json"
            payload = json.dumps(body)
        connection = http.client.HTTPConnection("127.0.0.1", self.daemon.port, timeout=10)
        try:
            connection.request(method, "/api/v1" + path, body=payload, headers=sent)
            response = connection.getresponse()
            raw = response.read()
        finally:
            connection.close()
        data = json.loads(raw) if raw else None
        validate_response(method, "/api/v1" + path, response.status, response.headers, data)
        return Reply(response.status, data)

    def event_stream(self, path: str) -> list[tuple[str, dict]]:
        """The frames of a finished turn's event stream (SSE) as (event, data) pairs, read to its end."""
        headers = {"Authorization": f"Bearer {self.daemon.token}"}
        connection = http.client.HTTPConnection("127.0.0.1", self.daemon.port, timeout=15)
        try:
            connection.request("GET", "/api/v1" + path, headers=headers)
            response = connection.getresponse()
            raw = response.read().decode()
        finally:
            connection.close()
        frames = []
        for block in raw.split("\n\n"):
            fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
            if "event" in fields:
                payload = json.loads(fields.get("data", "{}"))
                validate_sse_event("/api/v1" + path, fields["event"], payload)
                frames.append((fields["event"], payload))
        return frames

    def cli(self, *args: str, stdin: str | None = None) -> CliResult:
        """Run ``towaflow ARGS`` against this daemon's state directory, as a person at a terminal would."""
        return run_cli(self.daemon.env, *args, stdin=stdin)

    def state_files(self) -> list[Path]:
        """Every file of the Daemon home (the database among them): for scenarios about what is, and is not, stored."""
        return [path for path in self.daemon.home.rglob("*") if path.is_file()]

    def raw(self, method: str, path: str, body: dict | None = None, *, headers: dict | None = None):
        """A request with exactly the headers given (no Bearer unless you pass it): ``(status, headers, data)``.

        For what ``call`` cannot say: cookies, Origin, and reading ``Set-Cookie``.
        """
        sent = dict(headers or {})
        if self.daemon.host is not None:
            sent.setdefault("Host", self.daemon.host)
        payload = None
        if body is not None:
            sent.setdefault("Content-Type", "application/json")
            payload = json.dumps(body)
        connection = http.client.HTTPConnection("127.0.0.1", self.daemon.port, timeout=10)
        try:
            connection.request(method, "/api/v1" + path, body=payload, headers=sent)
            response = connection.getresponse()
            raw = response.read()
            data = json.loads(raw) if raw else None
            validate_response(method, "/api/v1" + path, response.status, response.headers, data)
            return response.status, response.headers, data
        finally:
            connection.close()

    def sign_in(self, secret: str | None = None) -> str:
        """Exchange a token (the Daemon's own by default) for a session; returns the ``Cookie`` header value."""
        status, headers, _ = self.raw(
            "POST", "/auth/session", headers={"Authorization": f"Bearer {secret or self.daemon.token}"}
        )
        assert status == 200, status
        return headers["Set-Cookie"].split(";")[0]

    def make_token(self, name: str, role: str = "viewer", workspaces=None) -> str:
        """Issue an API token and return its secret. ``role`` is ``viewer``, ``user`` or ``admin``."""
        created = self.post("/tokens", {"name": name, **grants(role, workspaces)})
        return created["secret"]

    def wait_until(self, condition, what: str, timeout: float = 30):
        return wait_until(condition, what, timeout)


def grants(role: str = "viewer", workspaces=None) -> dict:
    """The ``role`` and ``workspaces`` fields of a token."""
    ws = ["*"] if workspaces is None else list(workspaces)
    return {"role": role, "workspaces": ws}


class BackendCase(unittest.TestCase):
    """A backend scenario: one daemon for the class, every request through the HTTP API.

    The daemon is shared by the tests of a class, so a test makes its own Workspaces and Agents under names that
    ``unique()`` gives it and never depends on what another test left. A scenario that changes System-wide
    settings belongs in a class of its own.
    """

    app: RunningApp

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = RunningApp()
        cls.app.start()
        cls.addClassCleanup(cls.app.stop)

    _counter = 0

    @classmethod
    def unique(cls, stem: str = "p") -> str:
        """A name no other test of this daemon has used (lowercase letters, digits and hyphens only)."""
        BackendCase._counter += 1
        return f"{stem}-{BackendCase._counter}"

    def ensure_preset(self, agent_name: str, *, name: str | None = None) -> int:
        """Return the ID of a Preset targeting ``agent_name``, creating one if needed."""
        preset_name = name or f"Preset: {agent_name}"
        existing = self.app.get("/agent-presets")["items"]
        for item in existing:
            tool = item.get("agent_tool")
            if tool and tool.get("name") == agent_name and item.get("name") == preset_name:
                return item["id"]
        created = self.app.post("/agent-presets", {"name": preset_name, "agent_tool_name": agent_name})
        return created["id"]

    def make_workspace(self, stem: str = "p", **fields) -> str:
        """Create a Workspace with the daemon's work directory, and return its name."""
        name = self.unique(stem)
        defaults = dict(fields.pop("defaults", None) or {})
        if "default_chat_preset_id" in fields:
            defaults["chat_preset"] = fields.pop("default_chat_preset_id")
        if "default_job_preset_id" in fields:
            defaults["job_preset"] = fields.pop("default_job_preset_id")
        if "default_workflow_name" in fields:
            defaults["workflow"] = fields.pop("default_workflow_name")
        for old_key, role in (
            ("chat_agent", "chat_preset"),
            ("job_agent", "job_preset"),
        ):
            if old_key in defaults:
                agent_name = defaults.pop(old_key)
                defaults[role] = self.ensure_preset(agent_name) if agent_name is not None else None
        for old_key, role in (
            ("default_chat_agent_name", "chat_preset"),
            ("default_job_agent_name", "job_preset"),
        ):
            if old_key in fields:
                agent_name = fields.pop(old_key)
                defaults[role] = self.ensure_preset(agent_name) if agent_name is not None else None
        for deprecated_key in ("default_summary_agent_name", "default_review_agent_name"):
            fields.pop(deprecated_key, None)
        standard_workflows = fields.pop("standard_workflows", True)
        body = {"name": name, "display_name": name.upper(), "work_directory": str(self.app.work_directory), **fields}
        self.app.post("/workspaces", body)
        if standard_workflows:  # a Workflow belongs to one Workspace: each one gets the Workflows the scenarios use
            extra: dict[str, dict] = {}
            for klass in reversed(type(self).__mro__):  # a scenario class can add Workflows to those of its base
                extra.update(vars(klass).get("workspace_workflows", {}))
            for workflow in (workflow_body("verify"), *extra.values()):
                self.app.post(f"/workspaces/{name}/workflows", workflow)
        queue_patch = {}
        if defaults.get("job_preset") is not None:
            queue_patch["preset_id"] = defaults["job_preset"]
        if defaults.get("workflow") is not None:
            queue_patch["workflow_name"] = defaults["workflow"]
        if queue_patch:
            self.app.patch(f"/workspaces/{name}/queues/1", queue_patch)
        return name

    def assertReply(self, reply: Reply, status: int, code: str | None = None) -> Reply:
        self.assertEqual(reply.status, status, f"expected {status}, got {reply.status}: {str(reply.data)[:300]}")
        if code is not None:
            self.assertEqual(reply.error_code, code)
        return reply
