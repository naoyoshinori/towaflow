"""Ask an ACP CLI what it offers, without keeping anything: start it, ``initialize``, ``session/new``, stop it.

The Agent form's "Test connection" shows the answer so a person can write the ``session_settings`` of a config from
the settings the CLI reports (``configOptions`` and ``modes``). The run happens in an empty temporary directory and
nothing is stored."""

from __future__ import annotations

import contextlib
import tempfile
from pathlib import Path
from typing import Any

from ..._version import __version__
from ...infra import executables
from ...infra.command_contract import CommandContractError, split_options
from ...infra.redaction import redact_text, redact_value
from ...execution.process_runner import EnvPolicy
from ..contract import DEFAULT_EXECUTION_TARGET, ExecutionTarget
from .adapter import with_sign_in_hint
from .backend import AcpBackendFactory, AcpTransportBackend
from .client import AcpClient, AcpError
from .session_setup import supports_close

#: What of the ``initialize`` and ``session/new`` answers is shown (the rest of the answers is not needed to set up).
_INITIALIZE_KEYS = ("protocolVersion", "agentInfo", "agentCapabilities", "authMethods")
_SESSION_KEYS = ("modes", "configOptions")


def probe_acp(
    command: str,
    options: str,
    *,
    timeout: float = 30.0,
    registry=None,
    env_policy: EnvPolicy | None = None,
    cwd: Path | None = None,
    execution_target: ExecutionTarget | None = None,
    backend_factory: AcpBackendFactory | None = None,
) -> dict[str, Any]:
    """``{"ok": True, "result": ...}`` or ``{"ok": False, "message": ...}``; never raises for a problem of the CLI."""
    command = command.strip()
    target = execution_target or DEFAULT_EXECUTION_TARGET
    try:
        if not command:
            raise ValueError("command must not be empty")
        if "\x00" in command:
            raise CommandContractError("command must not contain NUL")
        if not target.is_docker:
            executables.check(command, "ACP Agent")
        if "{{" in options:
            raise ValueError("options of an ACP Agent cannot use template variables")
        arguments = split_options(options)
        if "\x00" in options:
            raise CommandContractError("command arguments must not contain NUL")
    except (ValueError, CommandContractError, executables.ExecutableError) as exc:
        return _failed(str(exc))

    auth_methods: list = []
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    try:
        work_dir: Path | None
        if cwd is None:
            if target.is_docker:
                work_dir = None
            else:
                temp_dir = tempfile.TemporaryDirectory(prefix="towaflow-acp-probe-")
                work_dir = Path(temp_dir.name)
        else:
            work_dir = Path(cwd)

        client: AcpTransportBackend
        if backend_factory is not None:
            client = backend_factory(
                argv=(command, *arguments),
                cwd=work_dir,
                owner_key=None,
                execution_target=target,
                mcp_enabled=False,
                grant=None,
                registry=registry,
                env_policy=env_policy,
            )
        else:
            if work_dir is None:
                return _failed("workspace work directory is not configured")
            client = AcpClient((command, *arguments), work_dir, registry=registry, env_policy=env_policy)
        session_id = None
        try:
            client.start()
            init = client.call(
                "initialize",
                {
                    "protocolVersion": 1,
                    "clientCapabilities": {"elicitation": {"form": {}}},
                    "clientInfo": {"name": "towaflow", "version": __version__},
                },
                timeout=timeout,
            )
            init = init if isinstance(init, dict) else {}
            auth_methods = init.get("authMethods") or []
            session = client.call("session/new", {"cwd": str(client.runtime_cwd), "mcpServers": []}, timeout=timeout)
            session = session if isinstance(session, dict) else {}
            session_id = session.get("sessionId")
            result = {key: init[key] for key in _INITIALIZE_KEYS if key in init}
            result.update({key: session[key] for key in _SESSION_KEYS if session.get(key)})
            _close_session(client, init, session_id, timeout)
            return {"ok": True, "message": None, "result": redact_value(result)}
        except AcpError as exc:
            return _failed(
                with_sign_in_hint(str(exc), getattr(exc, "code", None), auth_methods, container=client.is_container)
            )
        finally:
            client.stop()
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


def _close_session(client: AcpTransportBackend, init: dict, session_id, timeout: float) -> None:
    """Close the probe's session when the CLI says it can (a CLI that does not declare it is never sent the call)."""
    if session_id and supports_close(init.get("agentCapabilities") or {}):
        with contextlib.suppress(AcpError):  # the process is stopped next anyway
            client.call("session/close", {"sessionId": session_id}, timeout=min(timeout, 5.0))


def _failed(message: str) -> dict[str, Any]:
    return {"ok": False, "message": redact_text(message), "result": None}
