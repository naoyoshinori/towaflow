"""The command line talking to a daemon that is already running on this machine.

When a daemon runs for the same database, queues are started and stopped through it (so a workspace runs one queue
at a time and the event log says who started them). The CLI authenticates with the start-up token in
``daemon.json`` (all permissions, new on every start); the file is private (mode 0600) like the database itself.
"""

from __future__ import annotations

import http.client
import json
import ssl
from collections.abc import Callable
from pathlib import Path

from ..infra import auth, network, platform


class DaemonError(Exception):
    def __init__(self, message: str, status: int = 0, code: str = "") -> None:
        super().__init__(message)
        self.status, self.code = status, code


class DaemonClient:
    def __init__(self, info: auth.DaemonInfo) -> None:
        self.info = info

    def request(self, method: str, path: str, body: dict | None = None, timeout: float = 30.0) -> object:
        if self.info.scheme == "https":
            context = ssl.create_default_context()
            context.check_hostname, context.verify_mode = False, ssl.CERT_NONE  # our own process, on this machine
            conn: http.client.HTTPConnection = http.client.HTTPSConnection(
                self.info.connect, self.info.port, timeout=timeout, context=context
            )
        else:
            conn = http.client.HTTPConnection(self.info.connect, self.info.port, timeout=timeout)
        headers = {
            "Authorization": f"Bearer {self.info.startup_token}",
            "Host": self.info.host_header or auth.format_host_port(self.info.connect or "127.0.0.1", self.info.port),
        }
        payload = None
        if body is not None:
            payload = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        try:
            conn.request(method, "/api/v1" + path, payload, headers)
            response = conn.getresponse()
            raw = response.read()
        except (OSError, http.client.HTTPException) as exc:
            raise DaemonError(f"cannot reach the daemon: {exc}") from exc
        finally:
            conn.close()
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            data = None
        if response.status >= 400:
            error = (data or {}).get("error", {}) if isinstance(data, dict) else {}
            raise DaemonError(error.get("message") or f"HTTP {response.status}", response.status, error.get("code", ""))
        return data


def find(state_dir: Path, pid_alive: Callable[[int], bool] | None = None) -> DaemonClient | None:
    """A client for this database's daemon, or ``None`` when none is running (or it predates the start-up token)."""
    info = auth.read_daemon_file(state_dir)
    if info is None or not info.startup_token:
        return None
    if pid_alive is not None:
        if not pid_alive(info.pid):
            return None
        if info.start_token:
            current = platform.process_start_token(info.pid)
            if current is not None and current != info.start_token:
                return None
    elif not network.daemon_alive(info):
        return None
    return DaemonClient(info)
