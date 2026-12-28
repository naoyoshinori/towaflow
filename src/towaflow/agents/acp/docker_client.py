"""``AcpTransportBackend`` implementation running ACP Agents inside Docker Compose via ``towaflow-runner``."""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import posixpath
import queue
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from towaflow_runtime.protocol import (
    METHOD_ACP_DESCENDANTS,
    METHOD_ACP_EOF,
    METHOD_ACP_MESSAGE,
    METHOD_ACP_SEND,
    METHOD_ACP_START,
    METHOD_ACP_STDERR,
    METHOD_ACP_STOP,
    METHOD_MCP_REQUEST,
    METHOD_RUNNER_HELLO,
    PROTOCOL_VERSION,
    decode_frame,
    encode_frame,
    make_request,
    make_result,
)

from ..._version import __version__
from ...execution.compose_runtime import (
    DEFAULT_PULL_TIMEOUT_SEC,
    ComposeCancelledError,
    ComposeError,
    ComposeSession,
    ComposeSpec,
)
from ...execution.process_registry import ProcessRegistry
from ...execution.process_runner import EnvPolicy
from ...execution.turn_credentials import SessionGrant
from ...execution.workspace_containers import (
    WorkspaceContainerBusyError,
    WorkspaceContainerManager,
    WorkspaceContainerSpec,
    workspace_compose_project_name,
)
from ...infra.redaction import redact_text
from .client import MAX_STDERR_CHARS, AcpCancelledError, AcpProtocolError, AcpStartError

McpRequestHandler = Callable[[Any | None, str, str, Any], tuple[int, Any]]

_LOG = logging.getLogger("towaflow.agent")


def make_compose_project_name(owner_key: tuple[str, int] | None) -> str:
    suffix = os.urandom(4).hex()
    if owner_key is not None:
        kind, owner_id = owner_key
        safe_kind = "".join(ch for ch in str(kind).lower() if ch.isalnum()) or "run"
        return f"towaflow-{safe_kind}-{int(owner_id)}-{suffix}"
    return f"towaflow-probe-{suffix}"


class DockerComposeAcpClient:
    """Manages one ``towaflow-runner`` stdio JSON-RPC tunnel on either a resident Workspace container (``mode="exec"``)
    or an ephemeral one-off ``run --rm`` Compose session (``mode="ephemeral"``)."""

    def __init__(
        self,
        argv: Sequence[str],
        cwd: Path | None,
        *,
        compose_yaml: str,
        service: str,
        owner_key: tuple[str, int] | None = None,
        mode: Literal["ephemeral", "exec"] = "ephemeral",
        workspace_containers: WorkspaceContainerManager | None = None,
        workspace_id: int | None = None,
        workspace_name: str | None = None,
        container_profile_name: str | None = None,
        compose_yaml_sha256: str | None = None,
        mcp_enabled: bool = True,
        grant: SessionGrant | None = None,
        mcp_handler: McpRequestHandler | None = None,
        registry: ProcessRegistry | None = None,
        env_policy: EnvPolicy | None = None,
        towaflow_home: Path | None = None,
        pull_timeout_sec: float = DEFAULT_PULL_TIMEOUT_SEC,
        runner_timeout_sec: float = 30.0,
        docker_executable: str = "docker",
        host_environ: Mapping[str, str] | None = None,
    ) -> None:
        self.argv = tuple(argv)
        self.cwd = Path(cwd) if cwd is not None else None
        self.compose_yaml = compose_yaml
        self.service = service
        self.owner_key = owner_key
        self.mode: Literal["ephemeral", "exec"] = mode
        self._workspace_containers = workspace_containers
        self.workspace_id = workspace_id
        self.workspace_name = workspace_name
        self.container_profile_name = container_profile_name or ""
        self.compose_yaml_sha256 = (
            compose_yaml_sha256
            if compose_yaml_sha256 is not None
            else hashlib.sha256(compose_yaml.encode("utf-8")).hexdigest()
        )
        if mode == "exec" and workspace_id is not None:
            self.project_name = workspace_compose_project_name(workspace_id)
        else:
            self.project_name = make_compose_project_name(owner_key)
        self.mcp_enabled = mcp_enabled
        self._grant = grant
        self._mcp_handler = mcp_handler
        self.registry = registry
        self.env_policy = env_policy or EnvPolicy()
        self.towaflow_home = towaflow_home
        self.pull_timeout_sec = pull_timeout_sec
        self.runner_timeout_sec = runner_timeout_sec
        self.docker_executable = docker_executable
        self._host_environ = host_environ

        self._compose: ComposeSession | None = None
        self.process: subprocess.Popen[bytes] | None = None
        self._acp_pid: int | None = None
        self._runtime_cwd: PurePosixPath | None = None
        self._acp_alive = False
        self._mcp_servers: list[dict[str, Any]] = []
        self._write_lock = threading.Lock()
        self._runner_lock = threading.Lock()
        self._runner_seq = 0
        self._runner_waiters: dict[int, queue.Queue[dict[str, Any] | None]] = {}
        self._acp_seq = 1
        self._inbox: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._stderr_tail = ""
        self._closed = False
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None

    @property
    def pid(self) -> int | None:
        return self._acp_pid if self._acp_pid is not None else (self.process.pid if self.process else None)

    @property
    def stderr_tail(self) -> str:
        return redact_text(self._stderr_tail.strip())

    @property
    def runtime_cwd(self) -> PurePosixPath:
        if self._runtime_cwd is None:
            raise RuntimeError("container runtime_cwd is not available before start()")
        return self._runtime_cwd

    @property
    def is_container(self) -> bool:
        return True

    def reset_stderr(self) -> None:
        self._stderr_tail = ""

    def mcp_servers_for(self, environment: dict[str, str]) -> list[dict[str, Any]]:
        _ = environment
        return [dict(item) for item in self._mcp_servers]

    def start(self, *, cancel: threading.Event | None = None) -> None:
        if cancel is not None and cancel.is_set():
            raise AcpCancelledError("cancelled before starting the containerized ACP Agent")
        try:
            if self.mode == "exec":
                if self._workspace_containers is None or self.workspace_id is None or not self.workspace_name:
                    raise AcpStartError("workspace container manager and workspace identity are required for exec mode")
                ws_spec = WorkspaceContainerSpec(
                    workspace_id=self.workspace_id,
                    workspace_name=self.workspace_name,
                    container_profile_name=self.container_profile_name,
                    compose_yaml=self.compose_yaml,
                    compose_yaml_sha256=self.compose_yaml_sha256,
                    service=self.service,
                    work_directory=self.cwd,
                    env_policy=self.env_policy,
                    pull_timeout_sec=self.pull_timeout_sec,
                    towaflow_home=self.towaflow_home,
                    docker_executable=self.docker_executable,
                )
                if cancel is not None and cancel.is_set():
                    raise AcpCancelledError("cancelled before starting the Workspace container")
                running, proc = self._workspace_containers.spawn_exec_runner(ws_spec, cancel=cancel)
                self.project_name = running.project_name
                self.process = proc
            else:
                spec = ComposeSpec(
                    project_name=self.project_name,
                    compose_yaml=self.compose_yaml,
                    service=self.service,
                    work_directory=self.cwd,
                    env_policy=self.env_policy,
                    pull_timeout_sec=self.pull_timeout_sec,
                    towaflow_home=self.towaflow_home,
                    docker_executable=self.docker_executable,
                )
                compose = ComposeSession(spec, registry=self.registry, host_environ=self._host_environ)
                self._compose = compose
                compose.prepare()
                compose.register(purpose="acp")
                compose.pull_missing(cancel=cancel)
                if cancel is not None and cancel.is_set():
                    raise AcpCancelledError("cancelled before spawning towaflow-runner")
                self.process = compose.spawn_runner()
            self._stdout_thread = threading.Thread(
                target=self._read_runner_stdout, name=f"runner-stdout-{self.project_name}", daemon=True
            )
            self._stderr_thread = threading.Thread(
                target=self._read_runner_stderr, name=f"runner-stderr-{self.project_name}", daemon=True
            )
            self._stdout_thread.start()
            self._stderr_thread.start()

            hello = self._call_runner(
                METHOD_RUNNER_HELLO,
                {"host_version": __version__, "protocol_version": PROTOCOL_VERSION},
                timeout=self.runner_timeout_sec,
                cancel=cancel,
            )
            if not isinstance(hello, dict) or hello.get("protocol_version") != PROTOCOL_VERSION:
                got_ver = hello.get("protocol_version") if isinstance(hello, dict) else None
                raise AcpStartError(f"incompatible towaflow-runner protocol version: {got_ver!r}")
            raw_cwd = hello.get("cwd")
            if not isinstance(raw_cwd, str) or not raw_cwd.startswith("/") or "\x00" in raw_cwd:
                raise AcpProtocolError(
                    f"towaflow-runner returned an invalid working directory in runner.hello: {raw_cwd!r}"
                )
            self._runtime_cwd = PurePosixPath(posixpath.normpath(raw_cwd))

            started = self._call_runner(
                METHOD_ACP_START,
                {
                    "argv": list(self.argv),
                    "cwd": str(self._runtime_cwd),
                    "mcp_enabled": self.mcp_enabled,
                },
                timeout=self.runner_timeout_sec,
                cancel=cancel,
            )
            if not isinstance(started, dict):
                raise AcpStartError("towaflow-runner returned an invalid acp.start response")
            raw_pid = started.get("pid")
            self._acp_pid = int(raw_pid) if isinstance(raw_pid, int) else None
            servers = started.get("mcp_servers")
            self._mcp_servers = (
                [item for item in servers if isinstance(item, dict)] if isinstance(servers, list) else []
            )
            self._acp_alive = True
        except ComposeCancelledError as exc:
            self.stop(grace_sec=1.0)
            raise AcpCancelledError(str(exc)) from exc
        except AcpCancelledError:
            self.stop(grace_sec=1.0)
            raise
        except (ComposeError, WorkspaceContainerBusyError, AcpStartError, AcpProtocolError) as exc:
            self.stop(grace_sec=1.0)
            raise AcpStartError(str(exc)) from exc
        except Exception as exc:
            self.stop(grace_sec=1.0)
            raise AcpStartError(f"cannot start containerized ACP Agent: {exc}") from exc

    def _send_runner_frame(self, payload: dict[str, Any]) -> None:
        encoded = encode_frame(payload)
        try:
            with self._write_lock:
                proc = self.process
                if proc is None or proc.stdin is None or self._closed:
                    raise AcpProtocolError("the containerized ACP runner is not running")
                proc.stdin.write(encoded)
                proc.stdin.flush()
        except (OSError, ValueError) as exc:
            raise AcpProtocolError(f"could not write to towaflow-runner: {exc}") from exc

    def _call_runner(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float = 30.0,
        cancel: threading.Event | None = None,
    ) -> Any:
        if cancel is not None and cancel.is_set():
            raise AcpCancelledError(f"cancelled before runner {method!r}")
        waiter: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=1)
        with self._runner_lock:
            self._runner_seq += 1
            req_id = self._runner_seq
            self._runner_waiters[req_id] = waiter
        try:
            self._send_runner_frame(make_request(req_id, method, params))
            deadline = time.monotonic() + timeout
            while True:
                if cancel is not None and cancel.is_set():
                    raise AcpCancelledError(f"cancelled while waiting for runner {method!r}")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AcpProtocolError(f"timed out waiting for runner {method!r}")
                try:
                    msg = waiter.get(timeout=min(0.1 if cancel is not None else 0.2, remaining))
                except queue.Empty:
                    if self.process is None or self.process.poll() is not None:
                        tail = f": {self.stderr_tail[-300:]}" if self.stderr_tail else ""
                        raise AcpProtocolError(f"towaflow-runner closed stdout during {method!r}{tail}") from None
                    continue
                if msg is None:
                    tail = f": {self.stderr_tail[-300:]}" if self.stderr_tail else ""
                    raise AcpProtocolError(f"towaflow-runner closed stdout during {method!r}{tail}")
                if "error" in msg:
                    err = msg.get("error") or {}
                    code = err.get("code")
                    raise AcpProtocolError(
                        str(err.get("message") or f"runner {method!r} failed"),
                        code if isinstance(code, int) else None,
                    )
                return msg.get("result")
        finally:
            with self._runner_lock:
                self._runner_waiters.pop(req_id, None)

    def _read_runner_stdout(self) -> None:
        proc = self.process
        if proc is None or proc.stdout is None:
            return
        eof_posted = False
        try:
            while True:
                line = proc.stdout.readline()
                if not line:
                    break
                try:
                    frame = decode_frame(line)
                except ValueError:
                    continue
                if frame is None:
                    continue
                if "id" in frame and "method" not in frame:
                    req_id = frame.get("id")
                    if isinstance(req_id, int):
                        with self._runner_lock:
                            waiter = self._runner_waiters.get(req_id)
                        if waiter is not None:
                            with contextlib.suppress(queue.Full):
                                waiter.put_nowait(frame)
                    continue
                method = frame.get("method")
                raw_params = frame.get("params")
                params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
                if method == METHOD_ACP_MESSAGE:
                    inner = params.get("message")
                    if isinstance(inner, dict):
                        self._inbox.put(("msg", inner))
                elif method == METHOD_ACP_STDERR:
                    chunk = params.get("text")
                    if isinstance(chunk, str) and chunk:
                        self._stderr_tail = (self._stderr_tail + chunk)[-MAX_STDERR_CHARS:]
                elif method == METHOD_ACP_EOF:
                    self._acp_alive = False
                    if not eof_posted:
                        eof_posted = True
                        self._inbox.put(("eof", None))
                elif method == METHOD_MCP_REQUEST and "id" in frame:
                    threading.Thread(
                        target=self._handle_mcp_request,
                        args=(frame["id"], params),
                        name=f"runner-mcp-{self.project_name}",
                        daemon=True,
                    ).start()
        except (OSError, ValueError):
            pass
        finally:
            self._acp_alive = False
            with self._runner_lock:
                waiters = list(self._runner_waiters.values())
                self._runner_waiters.clear()
            for waiter in waiters:
                with contextlib.suppress(queue.Full):
                    waiter.put_nowait(None)
            if not eof_posted:
                self._inbox.put(("eof", None))

    def _read_runner_stderr(self) -> None:
        proc = self.process
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                line = proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace")
                if text:
                    self._stderr_tail = (self._stderr_tail + text)[-MAX_STDERR_CHARS:]
        except (OSError, ValueError):
            pass

    def _handle_mcp_request(self, req_id: Any, params: dict[str, Any]) -> None:
        method = params.get("method")
        path = params.get("path")
        body = params.get("body")
        recorder = self._grant.current() if self._grant is not None else None
        if self._mcp_handler is None:
            status, response_body = (
                401,
                {"error": {"code": "unauthorized", "message": "MCP handler is not configured"}},
            )
        elif not isinstance(method, str) or not isinstance(path, str):
            status, response_body = (
                400,
                {"error": {"code": "invalid_request", "message": "invalid mcp.request parameters"}},
            )
        else:
            try:
                status, response_body = self._mcp_handler(recorder, method, path, body)
            except Exception as exc:
                _LOG.exception("host MCP dispatcher raised unexpectedly for %s %s", method, path)
                status, response_body = (
                    500,
                    {"error": {"code": "internal_error", "message": redact_text(str(exc))}},
                )
        with contextlib.suppress(AcpProtocolError, OSError):
            self._send_runner_frame(make_result(req_id, {"status": int(status), "body": response_body}))

    def alive(self) -> bool:
        return self._acp_alive and self.process is not None and self.process.poll() is None

    def descendant_pids(self) -> set[int]:
        if not self.alive():
            return set()
        try:
            res = self._call_runner(METHOD_ACP_DESCENDANTS, {}, timeout=5.0)
        except (AcpProtocolError, AcpCancelledError):
            return set()
        pids = res.get("pids") if isinstance(res, dict) else None
        return {int(p) for p in pids if isinstance(p, int)} if isinstance(pids, list) else set()

    def has_external_children(self, baseline_pids: set[int] | None = None) -> bool:
        if not self.alive():
            return False
        try:
            res = self._call_runner(METHOD_ACP_DESCENDANTS, {}, timeout=5.0)
        except (AcpProtocolError, AcpCancelledError):
            return False
        external = res.get("external_pids") if isinstance(res, dict) else None
        if not isinstance(external, list):
            return False
        extra = {int(p) for p in external if isinstance(p, int)} - (baseline_pids or set())
        return bool(extra)

    def next_id(self) -> int:
        with self._write_lock:
            current = self._acp_seq
            self._acp_seq += 1
            return current

    def write(self, payload: dict[str, Any]) -> None:
        self._call_runner(METHOD_ACP_SEND, {"message": payload}, timeout=10.0)

    def send_request(self, method: str, params: dict[str, Any]) -> int:
        req_id = self.next_id()
        self.write({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        return req_id

    def send_notification(self, method: str, params: dict[str, Any]) -> None:
        self.write({"jsonrpc": "2.0", "method": method, "params": params})

    def send_result(self, req_id: Any, result: Any) -> None:
        self.write({"jsonrpc": "2.0", "id": req_id, "result": result})

    def send_error(self, req_id: Any, code: int, message: str) -> None:
        self.write({"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}})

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
        on_update: Callable[[dict[str, Any]], Any] | None = None,
        cancel: threading.Event | None = None,
    ) -> Any:
        if cancel is not None and cancel.is_set():
            raise AcpCancelledError(f"cancelled before ACP {method!r}")
        req_id = self.send_request(method, params)
        deadline = time.monotonic() + timeout
        while True:
            if cancel is not None and cancel.is_set():
                raise AcpCancelledError(f"cancelled while waiting for ACP {method!r}")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AcpProtocolError(f"timed out waiting for ACP {method!r}")
            item = self.poll_message(min(0.1 if cancel is not None else 0.2, remaining))
            if item is None:
                continue
            kind, msg = item
            if kind == "eof":
                tail = f": {self.stderr_tail[-300:]}" if self.stderr_tail else ""
                raise AcpProtocolError(f"the ACP Agent closed stdout during {method!r}{tail}")
            if "id" in msg and "method" not in msg and msg["id"] == req_id:
                if "error" in msg:
                    err = msg["error"] or {}
                    code = err.get("code")
                    raise AcpProtocolError(
                        str(err.get("message") or f"ACP {method!r} failed"),
                        code if isinstance(code, int) else None,
                    )
                return msg.get("result")
            if "method" in msg and "id" in msg:
                self.send_error(msg["id"], -32601, f"Method not supported during {method}: {msg['method']}")
            elif "method" in msg and on_update is not None:
                on_update(msg)

    def stop(self, grace_sec: float = 2.0) -> None:
        proc = self.process
        compose = self._compose
        if proc is not None and proc.poll() is None and not self._closed and self._acp_alive:
            with contextlib.suppress(AcpProtocolError, AcpCancelledError):
                self._call_runner(
                    METHOD_ACP_STOP, {"grace_sec": grace_sec}, timeout=min(max(grace_sec + 1.0, 2.0), 5.0)
                )
        with self._write_lock:
            self._closed = True
            self._acp_alive = False
            if proc is not None and proc.stdin is not None:
                with contextlib.suppress(OSError, ValueError):
                    proc.stdin.close()
        if proc is not None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=min(2.0, max(0.2, grace_sec)))
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=1.0)
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.kill()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=1.0)
        if compose is not None and self.mode != "exec":
            compose.down()
        current = threading.current_thread()
        for reader in (self._stdout_thread, self._stderr_thread):
            if reader is not None and reader is not current and reader.is_alive():
                reader.join(timeout=0.5)
        if proc is not None:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    with contextlib.suppress(OSError, ValueError):
                        stream.close()
