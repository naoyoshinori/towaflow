"""The credential of one Agent turn: lets the Agent's own MCP server (`towaflow mcp`) access Tasks and Knowledge
for that turn's Chat or Job, and nothing else.

A credential is a random secret that lives in the Daemon's memory only. It is issued when an Agent turn (or persistent
ACP session) starts, handed to the Agent process in its environment, and revoked when the turn or session ends (or the
Daemon stops). It is separate from API tokens: it has no permissions, no Workspace scope and no name; what it can do is
fixed by the routes that accept it (src/towaflow/api/turn_routes.py). It keeps the model's tool calls inside their own
Chat or Job; it is not a defence against an Agent that is itself hostile (Agents run as the same operating-system user).
"""

from __future__ import annotations

import hashlib
import secrets
import threading
from dataclasses import dataclass
from typing import Any

from towaflow_runtime.mcp_server import ENV_HOST, ENV_TLS_CERT, ENV_TOKEN, ENV_URL

__all__ = ["ENV_HOST", "ENV_TLS_CERT", "ENV_TOKEN", "ENV_URL", "Endpoint", "SessionGrant", "TurnCredentials"]


@dataclass(frozen=True)
class Endpoint:
    """Where a process on this machine reaches the Daemon: set when the listener is bound."""

    url: str  # scheme://address:port, no path
    host_header: str = ""
    tls_cert: str = ""


class SessionGrant:
    """Session-scoped MCP credential grant for a persistent ACP session.

    The secret lives as long as the ACP subprocess (so ``towaflow mcp`` keeps working across turns), while each
    incoming MCP request is routed only to the currently active turn's ``TurnRecorder``. Requests arriving outside an
    active turn resolve to ``None`` and are rejected with HTTP 401.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: Any | None = None

    def bind(self, recorder: Any) -> None:
        with self._lock:
            self._active = recorder

    def unbind(self, recorder: Any | None = None) -> None:
        with self._lock:
            if recorder is None or self._active is recorder:
                self._active = None

    def current(self) -> Any | None:
        with self._lock:
            return self._active


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("utf-8")).digest()


class TurnCredentials:
    def __init__(self) -> None:
        self.endpoint: Endpoint | None = None
        self._lock = threading.Lock()
        self._grants: dict[bytes, Any] = {}

    def issue(self, grant: Any) -> str:
        secret = secrets.token_urlsafe(32)
        digest = _digest(secret)
        with self._lock:
            self._grants[digest] = grant
        return secret

    def revoke(self, secret: str) -> None:
        digest = _digest(secret)
        with self._lock:
            self._grants.pop(digest, None)

    def find(self, secret: str) -> Any | None:
        """The grant of a secret, or None, looked up in O(1) by SHA-256 digest."""
        digest = _digest(secret)
        with self._lock:
            return self._grants.get(digest)

    def environment(self, secret: str) -> dict[str, str]:
        if self.endpoint is None:
            return {}
        env = {ENV_URL: self.endpoint.url, ENV_TOKEN: secret}
        if self.endpoint.host_header:
            env[ENV_HOST] = self.endpoint.host_header
        if self.endpoint.tls_cert:
            env[ENV_TLS_CERT] = self.endpoint.tls_cert
        return env
