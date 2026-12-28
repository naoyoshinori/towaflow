"""Transport backend protocol decoupling ``AcpSession`` from host subprocess vs container execution."""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path, PurePath
from typing import Any, Protocol

from ...execution.process_registry import ProcessRegistry
from ...execution.process_runner import EnvPolicy
from ...execution.turn_credentials import SessionGrant
from ..contract import ExecutionTarget

__all__ = [
    "AcpBackendFactory",
    "AcpTransportBackend",
    "ExecutionTarget",
    "towaflow_mcp_server",
]


def towaflow_mcp_server(environment: dict[str, str]) -> list[dict[str, Any]]:
    """The ``mcpServers`` entry that gives an ACP Agent the built-in Task and Knowledge tools
    (``towaflow mcp``), or none when no credential is available."""
    if not environment:
        return []
    env = dict(environment)
    if os.environ.get("PYTHONPATH"):
        env["PYTHONPATH"] = os.environ["PYTHONPATH"]
    return [
        {
            "name": "towaflow",
            "command": sys.executable,
            "args": ["-m", "towaflow", "mcp"],
            "env": [{"name": name, "value": value} for name, value in env.items()],
        }
    ]


class AcpTransportBackend(Protocol):
    """Minimal transport surface used by ``AcpSession``, ``AcpRpcTransport``, ``AcpTurnRunner``, and ``probe_acp``."""

    @property
    def pid(self) -> int | None: ...

    @property
    def stderr_tail(self) -> str: ...

    @property
    def runtime_cwd(self) -> PurePath: ...

    @property
    def is_container(self) -> bool: ...

    def start(self, *, cancel: threading.Event | None = None) -> None: ...

    def stop(self, grace_sec: float = 2.0) -> None: ...

    def alive(self) -> bool: ...

    def reset_stderr(self) -> None: ...

    def descendant_pids(self) -> set[int]: ...

    def has_external_children(self, baseline_pids: set[int] | None = None) -> bool: ...

    def next_id(self) -> int: ...

    def write(self, payload: dict[str, Any]) -> None: ...

    def send_request(self, method: str, params: dict[str, Any]) -> int: ...

    def send_notification(self, method: str, params: dict[str, Any]) -> None: ...

    def send_result(self, req_id: Any, result: Any) -> None: ...

    def send_error(self, req_id: Any, code: int, message: str) -> None: ...

    def poll_message(self, timeout: float = 0.2) -> tuple[str, Any] | None: ...

    def call(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout: float = 30.0,
        on_update: Callable[[dict[str, Any]], Any] | None = None,
        cancel: threading.Event | None = None,
    ) -> Any: ...

    def mcp_servers_for(self, environment: dict[str, str]) -> list[dict[str, Any]]: ...


class AcpBackendFactory(Protocol):
    """Factory creating an ``AcpTransportBackend`` for an ACP session or probe."""

    def __call__(
        self,
        *,
        argv: Sequence[str],
        cwd: Path | None,
        owner_key: tuple[str, int] | None = None,
        execution_target: ExecutionTarget | None = None,
        mcp_enabled: bool = True,
        grant: SessionGrant | None = None,
        registry: ProcessRegistry | None = None,
        env_policy: EnvPolicy | None = None,
    ) -> AcpTransportBackend: ...
