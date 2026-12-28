"""Newline-delimited JSON-RPC 2.0 client for a local ACP Agent subprocess (standard library only)."""

from __future__ import annotations

import contextlib
import json
import logging
import queue
import subprocess
import threading
import time
from collections.abc import Sequence
from pathlib import Path, PurePath
from typing import Any

from towaflow_runtime.process import is_mcp_helper, kill_remaining, posix_descendants

from ...execution.process_registry import ProcessRegistry
from ...execution.process_runner import EnvPolicy, ProcessRunner
from ...infra.executables import resolve_argv
from ...infra.platform import IS_WINDOWS, ProcessTree, process_start_token
from ...infra.redaction import redact_text
from .backend import towaflow_mcp_server

MAX_STDERR_CHARS = 4096


class AcpError(RuntimeError):
    """Base error for ACP transport and protocol failures."""


class AcpStartError(AcpError):
    """The ACP subprocess could not be started."""


class AcpCancelledError(AcpError):
    """The ACP handshake or session startup was cancelled."""


class AcpProtocolError(AcpError):
    """The ACP subprocess closed its stream or sent an error. `code` is the JSON-RPC error code, when it sent one."""

    def __init__(self, message: str, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code


class AcpClient:
    """Manages one ACP subprocess and its newline-delimited JSON-RPC 2.0 stdio transport."""

    def __init__(
        self,
        argv: Sequence[str],
        cwd: Path,
        *,
        registry: ProcessRegistry | None = None,
        env_policy: EnvPolicy | None = None,
    ) -> None:
        self.argv = tuple(argv)
        self.cwd = Path(cwd)
        self.registry = registry
        self.env_policy = env_policy or EnvPolicy()
        self._record: int | None = None
        self.process: subprocess.Popen[bytes] | None = None
        self._tree: ProcessTree | None = None
        self._write_lock = threading.Lock()
        self._inbox: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._next_id = 1
        self._stderr_tail = ""
        self._closed = False
        self._stdout_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None

    @property
    def pid(self) -> int | None:
        return self.process.pid if self.process else None

    @property
    def stderr_tail(self) -> str:
        return redact_text(self._stderr_tail.strip())

    @property
    def runtime_cwd(self) -> PurePath:
        return self.cwd

    @property
    def is_container(self) -> bool:
        return False

    def mcp_servers_for(self, environment: dict[str, str]) -> list[dict[str, Any]]:
        return towaflow_mcp_server(environment)

    def reset_stderr(self) -> None:
        """Clear buffered stderr at the start of a new turn on a persistent session."""
        self._stderr_tail = ""

    def descendant_pids(self) -> set[int]:
        """Return live non-zombie descendant PIDs of this subprocess (including children that started their own
        process group/session, as some ACP CLIs do for shell commands). Empty on Windows."""
        proc = self.process
        if proc is None or proc.poll() is not None or IS_WINDOWS:
            return set()
        return posix_descendants(proc.pid)

    def has_external_children(self, baseline_pids: set[int] | None = None) -> bool:
        """True when the subprocess has live descendants beyond the baseline set recorded after session open
        (ignoring ``towaflow mcp`` helper processes)."""
        extra = self.descendant_pids() - (baseline_pids or set())
        if not extra:
            return False
        return any(not is_mcp_helper(pid) for pid in extra)

    def start(self, *, cancel: threading.Event | None = None) -> None:
        if cancel is not None and cancel.is_set():
            raise AcpCancelledError("cancelled before starting the ACP Agent")
        env = ProcessRunner._environment(None, env_policy=self.env_policy)
        env["PWD"] = str(self.cwd.resolve())
        try:
            self.process = subprocess.Popen(  # noqa: S603  # shell=False; argv resolved via resolve_argv
                resolve_argv(self.argv),
                cwd=self.cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                **ProcessTree.popen_options(),
            )
        except OSError as exc:
            raise AcpStartError(f"cannot start the ACP Agent: {exc}") from exc
        self._tree = ProcessTree(self.process)
        if self.registry is not None:
            self._record = self.registry.register(self.process.pid, "acp")
        self._stdout_thread = threading.Thread(target=self._read_stdout, name="acp-stdout", daemon=True)
        self._stderr_thread = threading.Thread(target=self._read_stderr, name="acp-stderr", daemon=True)
        self._stdout_thread.start()
        self._stderr_thread.start()

    def _read_stdout(self) -> None:
        if not self.process or not self.process.stdout:
            return
        try:
            while True:
                line = self.process.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    message = json.loads(text)
                except ValueError:
                    continue  # ignore stray non-JSON stdout lines rather than dropping the turn
                if isinstance(message, dict):
                    self._inbox.put(("msg", message))
        except (OSError, ValueError):
            pass
        finally:
            self._inbox.put(("eof", None))

    def _read_stderr(self) -> None:
        if not self.process or not self.process.stderr:
            return
        try:
            while True:
                line = self.process.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace")
                self._stderr_tail = (self._stderr_tail + text)[-MAX_STDERR_CHARS:]
        except (OSError, ValueError):
            pass

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def next_id(self) -> int:
        with self._write_lock:
            current = self._next_id
            self._next_id += 1
            return current

    def write(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        encoded = line.encode("utf-8")
        try:
            with self._write_lock:
                process = self.process
                if process is None or process.stdin is None or self._closed:
                    raise AcpProtocolError("the ACP Agent process is not running")
                process.stdin.write(encoded)
                process.stdin.flush()
        except (OSError, ValueError) as exc:
            raise AcpProtocolError(f"could not write to the ACP Agent: {exc}") from exc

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
        on_update=None,
        cancel: threading.Event | None = None,
    ) -> Any:
        """Send one JSON-RPC request and wait for its matching response (used for handshake/session calls)."""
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
                        str(err.get("message") or f"ACP {method!r} failed"), code if isinstance(code, int) else None
                    )
                return msg.get("result")
            if "method" in msg and "id" in msg:
                self.send_error(msg["id"], -32601, f"Method not supported during {method}: {msg['method']}")
            elif "method" in msg and on_update is not None:
                on_update(msg)

    def stop(self, grace_sec: float = 2.0) -> None:
        process = self.process
        tree = self._tree
        # Snapshot descendants with start tokens before stopping so any detached-session child (different PGID) left
        # behind if the ACP CLI is killed can still be cleaned up without risking PID-reuse false kills.
        tracked_descendants: dict[int, str | None] = (
            {pid: process_start_token(pid) for pid in self.descendant_pids()}
            if process is not None and tree is not None and not IS_WINDOWS
            else {}
        )
        with self._write_lock:
            self._closed = True
            if process is not None and process.stdin is not None:
                with contextlib.suppress(OSError, ValueError):
                    process.stdin.close()
        if process is None or tree is None:
            return
        if process.poll() is None:
            try:
                process.wait(timeout=min(1.5, grace_sec))
            except subprocess.TimeoutExpired:
                tree.terminate()
                try:
                    process.wait(timeout=grace_sec)
                except subprocess.TimeoutExpired:
                    tree.kill()
                    self._wait_after_kill(process, grace_sec)
        tree.kill()  # the leader is gone (even after a quick clean exit): nothing it started may stay in its group
        if not IS_WINDOWS and tracked_descendants:
            kill_remaining(tracked_descendants)
        current = threading.current_thread()
        for reader in (self._stdout_thread, self._stderr_thread):
            if reader is not None and reader is not current and reader.is_alive():
                reader.join(timeout=0.5)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError, ValueError):
                    stream.close()
        tree.close()
        # Forget the process only once it is known to be gone: a record that stays is ended by the next start
        # (``terminate_orphans``).
        if self.registry is not None and process.poll() is not None:
            self.registry.release(self._record)
            self._record = None

    @staticmethod
    def _wait_after_kill(process: subprocess.Popen, grace_sec: float) -> None:
        """Wait a bounded time for a killed process to be reaped; a process that stays is reported, never waited for."""
        try:
            process.wait(timeout=min(2.0, max(0.2, grace_sec)))
        except subprocess.TimeoutExpired:
            logging.getLogger("towaflow.agent").warning(
                "the ACP Agent process %s did not end after it was killed", process.pid
            )


HostAcpClient = AcpClient
