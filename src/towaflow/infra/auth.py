"""Authentication helpers and Host / Origin checks.

Every protected request carries a token (the start-up token, kept in memory and in the private daemon file with the
``admin`` role for every Workspace, or an issued one) or a web session made from one, on every listener. Host and
Origin are always validated. See docs/design/security.md.
"""

from __future__ import annotations

from typing import Any
import dataclasses
import hmac
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import access
import contextlib

DAEMON_FILE = "daemon.json"


@dataclass(frozen=True)
class Principal:
    """Who is asking: a name, a role (``viewer``, ``user``, or ``admin``), and the Workspaces it can access.

    ``daemon`` is the start-up token (the command line, or a web session made from it), ``token:<name>`` an issued
    API token (or a web session made from it). ``everywhere`` is True when the credential applies to every Workspace
    (``*``, always True for ``admin``); otherwise ``workspace_ids`` holds the allowed Workspace IDs."""

    name: str
    role: str = "viewer"
    everywhere: bool = False
    workspace_ids: frozenset[int] = frozenset()

    def is_admin(self) -> bool:
        return self.role == "admin"

    def has_role(self, needed: str) -> bool:
        return access.at_least(self.role, needed)

    def role_in(self, workspace_id: int | None) -> str | None:
        """The role that applies in a Workspace (None: no access, so the Workspace is not visible)."""
        if self.everywhere or (workspace_id is not None and workspace_id in self.workspace_ids):
            return self.role
        return None

    def sees(self, workspace_id: int) -> bool:
        return self.everywhere or workspace_id in self.workspace_ids

    def can_in(self, workspace_id: int | None, role: str) -> bool:
        return access.at_least(self.role_in(workspace_id), role)


def everything(name: str) -> Principal:
    """A principal that holds ``admin`` in every Workspace (the start-up token)."""
    return Principal(name, role="admin", everywhere=True)


def token_matches(header: str | None, token: str) -> bool:
    """``Authorization: Bearer <token>``, compared in constant time."""
    if not header or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header[len("Bearer ") :].strip().encode(), token.encode())


def format_host_port(host: str, port: int) -> str:
    """Format host and port for URLs and Host headers, wrapping IPv6 literals in brackets."""
    bare = host.strip().strip("[]")
    formatted = f"[{bare}]" if ":" in bare else bare
    return f"{formatted}:{port}"


@dataclass(frozen=True)
class DaemonInfo:
    port: int
    pid: int
    # For the CLI on this machine (docs/design/security.md): how to reach the daemon, and the start-up token (new on
    # every start, all permissions). Same trust as the file itself: whoever can read it can read the database.
    startup_token: str = ""
    connect: str = "127.0.0.1"
    scheme: str = "http"
    host_header: str = ""
    listen: str = ""
    start_token: str = ""

    def link(self) -> str:
        """The address to open in a browser. The start-up token is in the fragment, which the browser never sends to
        a server: the page reads it, signs in once and removes it from the address bar."""
        host = self.host_header or format_host_port(self.connect or "127.0.0.1", self.port)
        token = f"#token={self.startup_token}" if self.startup_token else ""
        return f"{self.scheme}://{host}/{token}"


def write_daemon_file(state_dir: Path, info: DaemonInfo) -> Path:
    """Store port, the start-up token and pid for the ``towaflow`` command; directory 0700, file 0600."""
    state_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(state_dir, 0o700)
    path = state_dir / DAEMON_FILE
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=state_dir,
            prefix="daemon.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = handle.name
            if hasattr(os, "fchmod"):
                os.fchmod(handle.fileno(), 0o600)
            else:
                os.chmod(tmp_path, 0o600)
            json.dump(dataclasses.asdict(info), handle)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)
    return path


def read_daemon_file(state_dir: Path) -> DaemonInfo | None:
    path = state_dir / DAEMON_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        known = {f.name for f in dataclasses.fields(DaemonInfo)}
        kwargs: dict[str, Any] = {
            k: (int(v) if k in ("port", "pid") else str(v)) for k, v in data.items() if k in known
        }
        return DaemonInfo(**kwargs)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def remove_daemon_file(state_dir: Path, *, expected_pid: int | None = None) -> None:
    if expected_pid is not None:
        current = read_daemon_file(state_dir)
        if current is None or current.pid != expected_pid:
            return
    with contextlib.suppress(OSError):
        (state_dir / DAEMON_FILE).unlink()
